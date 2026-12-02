"""Google 登录：查 gflow 保存的登录是否还有效，并从界面里一键发起登录。

只调用 gflow 的公开命令：
- `gflow auth status`：拿保存的 cookie 去 Flow 验一次（不开浏览器、不扣点）。退出码 0 = 有效，1 = 失效，2 = 从没登录过。
- `gflow auth login --browser auto`：打开一个浏览器窗口让你本人登录（有 Google Chrome 就用 Chrome）。
账号密码只在那个浏览器窗口里由你本人输入，工作台不经手。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from collections.abc import Callable
from typing import Any

import structlog

from studio.engine import gflow_bin

log = structlog.get_logger(__name__)

# 和终端无关的纯文本输出，长行不折
_PLAIN = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "400", "GFLOW_CLI_UPDATE_CHECK": "0"}
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
STATUS_TTL_S = 600          # 有效的登录状态缓存 10 分钟
LOGIN_TIMEOUT_S = 15 * 60   # 等你在浏览器里登录，最多 15 分钟


def chrome_installed() -> bool:
    """装没装 Google Chrome（Google 常拦截自动化浏览器，用真 Chrome 登录最稳）。"""
    try:
        from gflow_cli.browser_manager import is_chrome_available

        return bool(is_chrome_available())
    except Exception:
        return False


def parse_status(code: int, out: str) -> dict[str, Any]:
    """把 `gflow auth status` 的退出码和输出翻成界面用的状态。"""
    text = _ANSI.sub("", out)
    if code == 0:
        m = re.search(r"verified as\s+(\S+@\S+?)\.?\s*$", text, re.M)
        return {"state": "ok", "email": m.group(1) if m else None, "detail": ""}
    last = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip()), "")
    if code == 2 or "has no session" in text or "No profiles" in text or "no profiles" in text:
        return {"state": "none", "email": None, "detail": "还没有登录过 Google"}
    if "network connectivity" in text or "not the network" in text:
        return {"state": "unknown", "email": None, "detail": "暂时验证不了登录（网络或浏览器占用），稍后会自动再查"}
    return {"state": "expired", "email": None, "detail": last[:200] or "保存的登录已失效"}


NO_CHROME = "这台电脑没有 Google Chrome，登录需要它（Google 会拦截其他浏览器的自动登录）。装好 Chrome 后再点「登录 Google」。"
_BOX = re.compile(r"[\u2500-\u257f]")


def parse_login_error(code: int, out: str) -> str:
    """把 `gflow auth login` 的失败输出翻成一句人话（原文的最后一行常常只是框线）。"""
    text = _ANSI.sub("", out)
    low = text.lower()
    if "executable doesn't exist" in low or "playwright install" in low or "chrome binary not found" in low:
        return NO_CHROME
    if "timed out" in low or "timeout" in low:
        return "等太久没有登录完成，浏览器窗口已关闭。需要时再点一次「登录 Google」"
    if "closed" in low and ("browser" in low or "window" in low or "target" in low):
        return "登录窗口在完成前被关掉了"
    lines = [_BOX.sub("", ln).strip(" |:") for ln in text.splitlines()]
    lines = [ln for ln in lines if re.search(r"[A-Za-z\u4e00-\u9fff]", ln) and not ln.startswith("{")]
    for ln in lines:
        if "error" in ln.lower():
            return ln[:240]
    return (lines[-1] if lines else f"登录没有完成（退出码 {code}）")[:240]


class Auth:
    def __init__(self, *, cmd: list[str] | None = None, env: dict[str, str] | None = None, on_change: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.cmd = cmd          # 测试里换成假的 gflow；默认用同一环境里的 gflow
        self.env = {**os.environ, **(env or {}), **_PLAIN}
        self.on_change = on_change or (lambda _s: None)
        self._status: dict[str, Any] = {"state": "checking", "email": None, "detail": ""}
        self._checked_at = 0.0
        self._lock = asyncio.Lock()
        self._login: asyncio.subprocess.Process | None = None
        self._login_task: asyncio.Task[None] | None = None
        self._login_error = ""

    def _gflow(self) -> list[str]:
        return self.cmd or [gflow_bin()]

    # ----- 状态 -----
    @property
    def checking(self) -> asyncio.Lock:
        """检查登录时持有的锁；别处可以等它释放来拿到检查结果。"""
        return self._lock

    @property
    def state(self) -> str:
        return self._status["state"]

    def snapshot(self) -> dict[str, Any]:
        return {**self._status, "login_running": self.login_running, "login_error": self._login_error,
                "chrome": chrome_installed()}

    async def status(self, refresh: bool = False) -> dict[str, Any]:
        fresh = self._status["state"] == "ok" and time.monotonic() - self._checked_at < STATUS_TTL_S
        if refresh or not fresh:
            await self.check()
        return self.snapshot()

    async def check(self) -> dict[str, Any]:
        async with self._lock:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self._gflow(), "auth", "status", env={**self.env, "GFLOW_CLI_BROWSER_VISIBILITY": "headless"},
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                )
                try:
                    out, _ = await asyncio.wait_for(proc.communicate(), 180)
                except TimeoutError:
                    proc.kill()
                    new = {"state": "unknown", "email": None, "detail": "验证登录超时，稍后会自动再查"}
                else:
                    new = parse_status(proc.returncode or 0, out.decode(errors="replace"))
            except OSError as e:
                new = {"state": "unknown", "email": None, "detail": f"gflow 没能运行：{e}"}
            changed = (new["state"], new.get("email")) != (self._status["state"], self._status.get("email"))
            self._status, self._checked_at = new, time.monotonic()
        log.info("auth.status", state=new["state"])
        if changed:
            self.on_change(self.snapshot())
        return new

    # ----- 登录 -----
    @property
    def login_running(self) -> bool:
        return self._login is not None and self._login.returncode is None

    async def login(self) -> dict[str, Any]:
        """打开浏览器窗口让你登录；立即返回，登录结束后通过 on_change 通知。"""
        if self.login_running:
            return self.snapshot()
        if not chrome_installed():
            self._login_error = NO_CHROME
            snap = self.snapshot()
            self.on_change(snap)
            return snap
        self._login_error = ""
        self._login = await asyncio.create_subprocess_exec(
            *self._gflow(), "auth", "login", "--browser", "auto", env=self.env,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        self._login_task = asyncio.create_task(self._await_login(self._login))
        snap = self.snapshot()
        self.on_change(snap)
        return snap

    async def _await_login(self, proc: asyncio.subprocess.Process) -> None:
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), LOGIN_TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            out = b""
            self._login_error = "等了 15 分钟还没登录完成，已经关掉。需要时再点一次「登录」"
        text = _ANSI.sub("", out.decode(errors="replace"))
        if proc.returncode and not self._login_error:
            self._login_error = parse_login_error(proc.returncode, text)
            log.warning("auth.login_failed", code=proc.returncode, output=text[-1500:])
        log.info("auth.login_done", code=proc.returncode)
        await self.check()
        self.on_change(self.snapshot())   # 无论状态变没变，都告诉界面「登录窗口已关」

    async def cancel_login(self) -> None:
        p = self._login
        if p and p.returncode is None:
            self._login_error = "已取消登录"
            p.terminate()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(p.wait(), 5)

    async def close(self) -> None:
        await self.cancel_login()
        if self._login_task:
            self._login_task.cancel()
