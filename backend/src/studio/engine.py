"""引擎：管理上游 gflow-cli，只走它的公开面。

- 启停子进程 `gflow serve`（上游自带的 MCP HTTP 服务），只绑 127.0.0.1，并设一次性令牌；
- 通过 MCP 调它的工具（生成一律 wait=false，进度由 watch 从数据库读）；
- 读 `gflow --version`、`gflow capabilities --json`、`gflow models list --json`。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from studio.platform import venv_exe

log = structlog.get_logger(__name__)


def gflow_bin() -> str:
    """和工作台同一个环境里的 gflow，避免用到别处装的版本。"""
    cand = venv_exe("gflow")
    return str(cand) if cand.exists() else "gflow"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EngineError(RuntimeError):
    pass


@dataclass
class ToolResult:
    ok: bool
    data: Any            # 解析后的 JSON（工具返回的结构化内容或文本里的 JSON）
    text: str            # 原始文本，便于排查


async def _run(*args: str, env: dict[str, str] | None = None, timeout: float = 60) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        raise EngineError(f"{' '.join(args[:3])} 超时") from None
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


class Engine:
    def __init__(self, *, env: dict[str, str] | None = None, port: int | None = None) -> None:
        self.env = {**os.environ, **(env or {})}
        self.port = port or _free_port()
        self.token = secrets.token_urlsafe(24)
        self._proc: asyncio.subprocess.Process | None = None

    # ---------- 版本与能力（命令行 --json，不启动浏览器、不扣点） ----------
    async def version(self) -> str:
        code, out, err = await _run(gflow_bin(), "--version", env=self.env)
        if code:
            raise EngineError(err.strip() or "gflow --version 失败")
        return out.strip().split()[-1]

    async def _json_cmd(self, *args: str) -> Any:
        code, out, err = await _run(gflow_bin(), *args, env=self.env)
        if code:
            raise EngineError(f"gflow {' '.join(args)} 退出码 {code}: {err.strip()[:300]}")
        return json.loads(out)

    async def capabilities(self) -> Any:
        return await self._json_cmd("capabilities", "--json")

    async def models(self) -> Any:
        return await self._json_cmd("models", "list", "--json")

    # ---------- gflow serve 子进程 ----------
    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self, timeout: float = 30) -> None:
        if self.running:
            return
        env = {**self.env, "GFLOW_DAEMON_TOKEN": self.token}
        self._proc = await asyncio.create_subprocess_exec(
            gflow_bin(), "serve", "--host", "127.0.0.1", "--port", str(self.port),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, env=env,
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if self._proc.returncode is not None:
                err = (await self._proc.stderr.read()).decode(errors="replace") if self._proc.stderr else ""
                raise EngineError(f"gflow serve 启动失败：{err.strip()[-400:]}")
            with contextlib.suppress(OSError):
                _, w = await asyncio.open_connection("127.0.0.1", self.port)
                w.close()
                log.info("engine.started", port=self.port)
                return
            await asyncio.sleep(0.2)
        await self.stop()
        raise EngineError("gflow serve 在规定时间内没有就绪")

    async def stop(self) -> None:
        p, self._proc = self._proc, None
        if p and p.returncode is None:
            p.terminate()
            try:
                await asyncio.wait_for(p.wait(), 8)
            except TimeoutError:
                p.kill()
        log.info("engine.stopped")

    # ---------- MCP 调用 ----------
    async def call(self, tool: str, args: dict[str, Any] | None = None, *, timeout: float = 120) -> ToolResult:
        if not self.running:
            raise EngineError("gflow serve 未运行")
        import httpx2  # mcp 2.x 的 HTTP 客户端
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = {"Authorization": f"Bearer {self.token}"}
        # 本机回环，不走系统代理（本机环境可能设了 SOCKS 代理）
        async with httpx2.AsyncClient(headers=headers, timeout=timeout, trust_env=False) as http:
            async with streamable_http_client(self.url, http_client=http) as streams:
                read, write = streams[0], streams[1]
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    res = await session.call_tool(tool, args or {})
        text = "".join(getattr(c, "text", "") for c in (res.content or []))
        data: Any = getattr(res, "structuredContent", None)
        if data is None and text:
            with contextlib.suppress(ValueError):
                data = json.loads(text)
        return ToolResult(ok=not bool(getattr(res, "isError", False)), data=data, text=text)

    async def list_tools(self) -> list[str]:
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {self.token}"}, trust_env=False) as http:
            async with streamable_http_client(self.url, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    res = await session.list_tools()
        return [t.name for t in res.tools]
