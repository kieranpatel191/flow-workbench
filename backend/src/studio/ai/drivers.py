"""把一轮对话交给智能体，产出统一的流式事件。

协议与参数移植自作者本人的 sdown（acp_gateway.rs）：
- acp-stdio：标准 ACP（JSON-RPC 2.0 over stdio）：initialize → session/new（可带 MCP 工具）→ session/prompt；
  权限请求自动选「允许」，免得无头子进程卡住（花积分的动作仍由工作台的批准把关）；
  agy 握手失败时退回 `agy -p` 单轮模式。
- claude-print：`claude -p --output-format stream-json`，只读项目级设置（不加载你全局的 hooks 和 CLAUDE.md）。
- codex-exec：`codex exec --json`，原生 --image 看图。
- dsh-headless / gemini / qwen / opencode / cursor-agent：非交互管道。
- api：OpenAI 兼容的 /chat/completions 流式接口（DeepSeek、Gemini、OpenAI、硅基流动、通义、Ollama……）。

事件（dict）：
  {"t": "text", "d": "..."}                 回答正文
  {"t": "think", "d": "..."}                思考过程
  {"t": "tool", "id", "name", "status", "detail"}   工具调用：running / done / failed
  {"t": "done", "usage": {...}}
  {"t": "error", "message": "..."}
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import mimetypes
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from studio.ai.catalog import SPEC_BY_ID, child_env, command_for, resolve_bin

Event = dict[str, Any]
TURN_TIMEOUT_S = 600


@dataclass
class Route:
    kind: str = "agent"            # agent / api
    agent: str = "agy"
    model: str = "default"
    effort: str = ""               # low / medium / high
    base_url: str = ""
    api_key: str = ""
    vision: bool = False


@dataclass
class Turn:
    system: str
    messages: list[dict[str, str]]          # [{"role": "user"/"assistant", "content": "..."}]，最后一条是这次的问题
    images: list[Path] = field(default_factory=list)
    mcp: list[str] | None = None            # 工作台工具（studio mcp）的启动命令；None 表示不给工具
    job_dir: Path = Path(".")
    env: dict[str, str] = field(default_factory=dict)   # 额外环境变量（例如让工具连到这个后端的端口）

    def transcript(self, with_system: bool = True) -> str:
        """给命令行智能体的一整段文字：系统说明 + 历史 + 这次的问题（命令行管道没有多轮消息结构）。"""
        parts = [f"<instructions>\n{self.system}\n</instructions>"] if with_system else []
        hist = self.messages[:-1]
        if hist:
            lines = [f"{'用户' if m['role'] == 'user' else '助手'}：{m['content']}" for m in hist[-16:]]
            parts.append("<conversation>\n" + "\n\n".join(lines) + "\n</conversation>")
        if self.images:
            parts.append("附带的图片（按顺序）：\n" + "\n".join(f"- {p}" for p in self.images))
        parts.append(f"<request>\n{self.messages[-1]['content']}\n</request>")
        return "\n\n".join(parts)


class ThinkSplitter:
    """把 <think>…</think> 片段分到「思考」里（dsh、部分模型会把推理过程混在正文里）。"""

    def __init__(self) -> None:
        self.buf, self.inside = "", False

    def feed(self, s: str) -> list[Event]:
        self.buf += s
        out: list[Event] = []
        while self.buf:
            tag = "</think>" if self.inside else "<think>"
            i = self.buf.find(tag)
            if i < 0:
                keep = max(0, len(self.buf) - len(tag) + 1)   # 标签可能被切在两块之间，留个尾巴
                chunk, self.buf = self.buf[:keep], self.buf[keep:]
                if chunk:
                    out.append({"t": "think" if self.inside else "text", "d": chunk})
                break
            if i:
                out.append({"t": "think" if self.inside else "text", "d": self.buf[:i]})
            self.buf, self.inside = self.buf[i + len(tag):], not self.inside
        return out

    def flush(self) -> list[Event]:
        out = [{"t": "think" if self.inside else "text", "d": self.buf}] if self.buf else []
        self.buf = ""
        return out


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
NOISE = ("(node:", "(Use `node --trace-warnings", "dsh: all_proxy names a SOCKS proxy", "Reading additional input from stdin")


NOISE_RE = re.compile(r"trace-warnings|ExperimentalWarning|EnvHttpProxyAgent|DeprecationWarning|^\(node:|^\(Use `", re.I)
AUTH_RE = re.compile(r"MISSING_CREDENTIAL|no api key|api key (?:is )?(?:missing|not set)|not logged in|please (?:run )?/?login|unauthori[sz]ed|401|auth(?:entication)? (?:required|failed)", re.I)


def _clean_err(s: str) -> str:
    lines = [ANSI.sub("", ln).strip() for ln in s.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith(NOISE) and not NOISE_RE.search(ln)]
    text = " ".join(lines[-3:])[-300:]
    if AUTH_RE.search(text):
        return f"还没登录或没配置密钥（{text[-120:]}）。先在终端里按这个工具的说明登录一次，再回来点「测试」"
    return text


async def _spawn(bin_path: Path, args: list[str], cwd: Path, stdin: bool,
                 env: dict[str, str] | None = None) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        *command_for(bin_path, args), cwd=str(cwd), env={**child_env(bin_path), **(env or {})},
        stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024)


async def _kill(proc: asyncio.subprocess.Process | None) -> None:
    if proc and proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)


def _b64(p: Path) -> tuple[str, str]:
    return mimetypes.guess_type(p.name)[0] or "image/png", base64.b64encode(p.read_bytes()).decode()


# ---------------------------------------------------------------- ACP
async def _acp(route: Route, turn: Turn, bin_path: Path) -> AsyncIterator[Event]:
    args = {"agy": ["acp", "--stdio", "--dangerously-skip-permissions", "--add-dir", str(turn.job_dir)],
            "traecli": ["acp", "serve"]}.get(route.agent, ["acp"])
    proc = await _spawn(bin_path, args, turn.job_dir, stdin=True, env=turn.env)
    got_output = False
    try:
        assert proc.stdin and proc.stdout
        seq = 0

        async def send(method: str, params: dict[str, Any]) -> int:
            nonlocal seq
            seq += 1
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": seq, "method": method, "params": params}, ensure_ascii=False) + "\n").encode())
            await proc.stdin.drain()
            return seq

        async def reply(mid: Any, result: Any = None, error: Any = None) -> None:
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": mid}
            msg.update({"error": error} if error else {"result": result})
            proc.stdin.write((json.dumps(msg) + "\n").encode())
            await proc.stdin.drain()

        tools: dict[str, str] = {}

        async def pump(wait_id: int) -> AsyncIterator[Event | dict[str, Any]]:
            """读到 wait_id 的响应为止；途中把流式更新变成事件，把权限请求自动应答。"""
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    err = _clean_err((await proc.stderr.read()).decode(errors="replace")) if proc.stderr else ""
                    raise RuntimeError(f"{route.agent} 提前退出了{('：' + err) if err else ''}")
                line = raw.decode(errors="replace").strip()
                if not line.startswith("{"):
                    continue
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                method = m.get("method")
                if method == "session/update":
                    u = (m.get("params") or {}).get("update") or {}
                    kind = u.get("sessionUpdate", "")
                    c = u.get("content")
                    text = c.get("text") if isinstance(c, dict) else None
                    if kind in ("agent_message_chunk", "message_chunk") and text:
                        yield {"t": "text", "d": text}
                    elif kind == "agent_thought_chunk" and text:
                        yield {"t": "think", "d": text}
                    elif kind == "tool_call":
                        tid = str(u.get("toolCallId") or len(tools))
                        tools[tid] = str(u.get("title") or u.get("kind") or "工具")
                        yield {"t": "tool", "id": tid, "name": tools[tid], "status": "running", "detail": ""}
                    elif kind == "tool_call_update" and u.get("status") in ("completed", "failed"):
                        tid = str(u.get("toolCallId"))
                        yield {"t": "tool", "id": tid, "name": tools.get(tid, str(u.get("title") or "工具")),
                               "status": "done" if u["status"] == "completed" else "failed", "detail": ""}
                elif method and "id" in m:
                    if method == "session/request_permission":
                        opts = (m.get("params") or {}).get("options") or []
                        pick = next((o for o in opts if "allow" in str(o.get("kind", ""))), opts[0] if opts else {})
                        await reply(m["id"], {"outcome": {"outcome": "selected", "optionId": pick.get("optionId", "allow_once")}})
                    else:
                        await reply(m["id"], error={"code": -32601, "message": f"Unsupported client method: {method}"})
                elif m.get("id") == wait_id:
                    if m.get("error"):
                        raise RuntimeError(str((m["error"] or {}).get("message") or m["error"])[:300])
                    yield {"_result": m.get("result") or {}}
                    return

        init = None
        async for ev in pump(await send("initialize", {"protocolVersion": 1, "clientInfo": {"name": "flow-studio", "version": "0.2"},
                                                        "clientCapabilities": {}})):
            init = ev.get("_result") if "_result" in ev else init
        can_image = bool(((init or {}).get("agentCapabilities") or {}).get("promptCapabilities", {}).get("image"))
        mcp_servers = []
        if turn.mcp:
            mcp_servers = [{"name": "flow-studio", "command": turn.mcp[0], "args": turn.mcp[1:], "env": []}]
        sess: dict[str, Any] = {}
        async for ev in pump(await send("session/new", {"cwd": str(turn.job_dir), "mcpServers": mcp_servers})):
            sess = ev.get("_result", sess)
        sid = sess.get("sessionId")
        if not sid:
            raise RuntimeError(f"{route.agent} 没有返回会话")
        avail = [x.get("modelId") for x in ((sess.get("models") or {}).get("availableModels") or []) if x.get("modelId")]
        if avail:
            yield {"t": "models", "models": avail}
        if route.model and route.model != "default":
            with contextlib.suppress(RuntimeError):
                async for _ in pump(await send("session/set_model", {"sessionId": sid, "modelId": route.model})):
                    pass
        blocks: list[dict[str, Any]] = [{"type": "text", "text": turn.transcript()}]
        if can_image:
            for p in turn.images:
                mime, data = _b64(p)
                blocks.append({"type": "image", "mimeType": mime, "data": data})
        async for ev in pump(await send("session/prompt", {"sessionId": sid, "prompt": blocks})):
            if "_result" in ev:
                yield {"t": "done", "usage": ev["_result"].get("usage") or {}}
                return
            if ev["t"] in ("text", "think"):
                got_output = True
            yield ev
    except RuntimeError as e:
        if route.agent == "agy" and not got_output:
            async for ev in _agy_print(route, turn, bin_path):   # sdown 的极速回退
                yield ev
            return
        yield {"t": "error", "message": str(e)}
    finally:
        await _kill(proc)


async def _agy_print(route: Route, turn: Turn, bin_path: Path) -> AsyncIterator[Event]:
    args = ["-p", "--mode", "auto", "--dangerously-skip-permissions", "--disable-slash-commands", "--add-dir", str(turn.job_dir)]
    if route.model and route.model != "default":
        args += ["--model", route.model]
    if route.effort in ("low", "medium", "high"):
        args += ["--effort", route.effort]
    async for ev in _pipe(route, turn, bin_path, args + [turn.transcript()], stdin_text=None):
        yield ev


# ---------------------------------------------------------------- 通用管道（整段或逐块文本）
async def _pipe(route: Route, turn: Turn, bin_path: Path, args: list[str], stdin_text: str | None) -> AsyncIterator[Event]:
    proc = await _spawn(bin_path, args, turn.job_dir, stdin=stdin_text is not None, env=turn.env)
    split, said = ThinkSplitter(), False
    try:
        if stdin_text is not None and proc.stdin:
            proc.stdin.write(stdin_text.encode())
            await proc.stdin.drain()
            proc.stdin.close()
        assert proc.stdout
        while True:
            chunk = await proc.stdout.read(512)
            if not chunk:
                break
            for ev in split.feed(ANSI.sub("", chunk.decode(errors="replace"))):
                said = said or bool(ev["d"].strip())
                yield ev
        for ev in split.flush():
            said = said or bool(ev["d"].strip())
            yield ev
        code = await proc.wait()
        err = _clean_err((await proc.stderr.read()).decode(errors="replace")) if proc.stderr else ""
        if code != 0 and not said:
            yield {"t": "error", "message": f"{route.agent} 执行失败：{err or f'退出码 {code}'}"}
        elif not said:
            yield {"t": "error", "message": f"{route.agent} 没有返回内容"}
        else:
            yield {"t": "done", "usage": {}}
    finally:
        await _kill(proc)


# ---------------------------------------------------------------- Claude Code
async def _claude(route: Route, turn: Turn, bin_path: Path) -> AsyncIterator[Event]:
    args = ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--setting-sources", "project", "--no-session-persistence", "--system-prompt", turn.system]
    if route.model and route.model != "default":
        args += ["--model", route.model]
    if route.effort in ("low", "medium", "high"):
        args += ["--effort", route.effort]
    allowed: list[str] = []
    if turn.images:
        args += ["--tools", "Read", "--add-dir", str(turn.job_dir)]
        allowed.append("Read")
        for p in {p.parent for p in turn.images}:
            args += ["--add-dir", str(p)]
    else:
        args += ["--tools", ""]
    if turn.mcp:
        cfg = {"mcpServers": {"flow-studio": {"command": turn.mcp[0], "args": turn.mcp[1:]}}}
        args += ["--mcp-config", json.dumps(cfg), "--strict-mcp-config"]
        allowed.append("mcp__flow-studio__*")
    if allowed:
        args += ["--allowedTools", ",".join(allowed)]
    prompt = turn.transcript(with_system=False)   # 系统说明已经用 --system-prompt 单独给了
    proc = await _spawn(bin_path, args, turn.job_dir, stdin=True, env=turn.env)
    tools: dict[str, str] = {}
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(prompt.encode())
        await proc.stdin.drain()
        proc.stdin.close()
        finished = False
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                m = json.loads(line)
            except ValueError:
                continue
            t = m.get("type")
            if t == "stream_event":
                e = m.get("event") or {}
                if e.get("type") == "content_block_delta":
                    d = e.get("delta") or {}
                    if d.get("type") == "text_delta":
                        yield {"t": "text", "d": d.get("text", "")}
                    elif d.get("type") == "thinking_delta":
                        yield {"t": "think", "d": d.get("thinking", "")}
                elif e.get("type") == "content_block_start" and (e.get("content_block") or {}).get("type") == "tool_use":
                    cb = e["content_block"]
                    tools[cb.get("id", "")] = cb.get("name", "工具")
                    yield {"t": "tool", "id": cb.get("id", ""), "name": cb.get("name", "工具"), "status": "running", "detail": ""}
            elif t == "user":
                for c in ((m.get("message") or {}).get("content") or []):
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        tid = c.get("tool_use_id", "")
                        yield {"t": "tool", "id": tid, "name": tools.get(tid, "工具"),
                               "status": "failed" if c.get("is_error") else "done", "detail": ""}
            elif t == "result":
                finished = True
                if m.get("is_error"):
                    yield {"t": "error", "message": str(m.get("result") or "Claude Code 出错了")[:300]}
                else:
                    yield {"t": "done", "usage": m.get("usage") or {}}
        if not finished:
            err = _clean_err((await proc.stderr.read()).decode(errors="replace")) if proc.stderr else ""
            yield {"t": "error", "message": f"Claude Code 提前退出了{('：' + err) if err else ''}"}
    finally:
        await _kill(proc)


# ---------------------------------------------------------------- Codex
async def _codex(route: Route, turn: Turn, bin_path: Path) -> AsyncIterator[Event]:
    args = ["exec", "--ephemeral", "--json", "--skip-git-repo-check", "--sandbox", "read-only",
            "-c", 'approval_policy="never"', "-C", str(turn.job_dir)]
    if route.model and route.model != "default":
        args += ["--model", route.model]
    if route.effort in ("low", "medium", "high"):
        args += ["-c", f'model_reasoning_effort="{route.effort}"']
    for p in turn.images:
        args += ["--image", str(p)]
    if turn.mcp:
        args += ["-c", f"mcp_servers.flow-studio.command={json.dumps(turn.mcp[0])}",
                 "-c", f"mcp_servers.flow-studio.args={json.dumps(turn.mcp[1:])}"]
    proc = await _spawn(bin_path, args + ["-"], turn.job_dir, stdin=True, env=turn.env)
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(turn.transcript().encode())
        await proc.stdin.drain()
        proc.stdin.close()
        finished = False
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                m = json.loads(line)
            except ValueError:
                continue
            t, it = m.get("type", ""), m.get("item") or {}
            kind = it.get("type")
            if t == "item.completed" and kind == "agent_message":
                yield {"t": "text", "d": it.get("text", "")}
            elif t == "item.completed" and kind == "reasoning":
                yield {"t": "think", "d": (it.get("text") or "") + "\n"}
            elif kind == "mcp_tool_call" and t in ("item.started", "item.completed"):
                st = "running" if t == "item.started" else ("failed" if it.get("status") == "failed" else "done")
                yield {"t": "tool", "id": it.get("id", ""), "name": it.get("tool", "工具"), "status": st, "detail": ""}
            elif t == "turn.completed":
                finished = True
                yield {"t": "done", "usage": m.get("usage") or {}}
            elif t in ("turn.failed", "error"):
                finished = True
                msg = (m.get("error") or {}).get("message") if isinstance(m.get("error"), dict) else m.get("message")
                yield {"t": "error", "message": f"Codex：{str(msg or '执行失败')[:300]}"}
        if not finished:
            err = _clean_err((await proc.stderr.read()).decode(errors="replace")) if proc.stderr else ""
            yield {"t": "error", "message": f"Codex 提前退出了{('：' + err) if err else ''}"}
    finally:
        await _kill(proc)


# ---------------------------------------------------------------- 模型 API（OpenAI 兼容）
def chat_url(base: str) -> str:
    b = base.strip().rstrip("/")
    return b if b.endswith("/chat/completions") else f"{b}/chat/completions"


async def _api(route: Route, turn: Turn, transport: httpx.AsyncBaseTransport | None = None) -> AsyncIterator[Event]:
    if not route.base_url or not route.model:
        yield {"t": "error", "message": "还没配好模型 API：在「设置 → AI 助手」里填地址、模型和密钥"}
        return
    msgs: list[dict[str, Any]] = [{"role": "system", "content": turn.system}]
    msgs += [{"role": m["role"], "content": m["content"]} for m in turn.messages[-17:-1]]
    last: Any = turn.messages[-1]["content"]
    if turn.images and route.vision:
        parts: list[dict[str, Any]] = [{"type": "text", "text": last}]
        for p in turn.images:
            mime, data = _b64(p)
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}})
        last = parts
    msgs.append({"role": "user", "content": last})
    headers = {"Authorization": f"Bearer {route.api_key}"} if route.api_key else {}
    body = {"model": route.model, "messages": msgs, "stream": True}
    split = ThinkSplitter()
    async with httpx.AsyncClient(timeout=httpx.Timeout(TURN_TIMEOUT_S, connect=20), transport=transport,
                                 trust_env=transport is None) as http:
        try:
            async with http.stream("POST", chat_url(route.base_url), json=body, headers=headers) as r:
                if r.status_code >= 400:
                    txt = (await r.aread()).decode(errors="replace")
                    with contextlib.suppress(ValueError):
                        j = json.loads(txt)
                        txt = str((j.get("error") or {}).get("message") or j)
                    yield {"t": "error", "message": f"模型 API 返回 {r.status_code}：{txt[:240]}"}
                    return
                usage: dict[str, Any] = {}
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    with contextlib.suppress(ValueError, IndexError, AttributeError):
                        j = json.loads(data)
                        usage = j.get("usage") or usage
                        d = (j.get("choices") or [{}])[0].get("delta") or {}
                        if d.get("reasoning_content"):
                            yield {"t": "think", "d": d["reasoning_content"]}
                        if d.get("content"):
                            for ev in split.feed(d["content"]):
                                yield ev
                for ev in split.flush():
                    yield ev
                yield {"t": "done", "usage": usage}
        except httpx.HTTPError as e:
            yield {"t": "error", "message": f"连不上模型 API：{type(e).__name__} {str(e)[:200]}"}


# ---------------------------------------------------------------- 入口
async def run(route: Route, turn: Turn, transport: httpx.AsyncBaseTransport | None = None) -> AsyncIterator[Event]:
    """统一入口：保证以 done 或 error 结束；超时也算 error。"""
    if route.kind == "api":
        gen = _api(route, turn, transport)
    else:
        spec = SPEC_BY_ID.get(route.agent)
        bin_path = resolve_bin(spec.bin) if spec else None
        if not spec or not bin_path:
            yield {"t": "error", "message": f"这台电脑上没找到 {spec.label if spec else route.agent}：先安装并登录，或在设置里换一个"}
            return
        turn.job_dir.mkdir(parents=True, exist_ok=True)
        p = spec.protocol
        if p == "acp-stdio":
            gen = _acp(route, turn, bin_path)
        elif p == "claude-print":
            gen = _claude(route, turn, bin_path)
        elif p == "codex-exec":
            gen = _codex(route, turn, bin_path)
        elif p == "dsh-headless":
            gen = _pipe(route, turn, bin_path, ["--profile", "headless", "--approval-policy", "never",
                                                "--permission-mode", "read-only", "-"], turn.transcript())
        elif p == "gemini-print":
            a = (["--model", route.model] if route.model not in ("", "default") else []) + ["-p", "按标准输入里的完整指令回答。"]
            gen = _pipe(route, turn, bin_path, a, turn.transcript())
        elif p == "opencode-run":
            a = ["run"] + (["--model", route.model] if route.model not in ("", "default") else []) + [turn.transcript()]
            gen = _pipe(route, turn, bin_path, a, None)
        else:
            a = ["-p"] + (["--model", route.model] if route.model not in ("", "default") else []) + [turn.transcript()]
            gen = _pipe(route, turn, bin_path, a, None)
    loop = asyncio.get_running_loop()
    end = loop.time() + TURN_TIMEOUT_S
    ended = False
    try:
        while True:
            left = end - loop.time()
            if left <= 0:
                yield {"t": "error", "message": f"超过 {TURN_TIMEOUT_S // 60} 分钟没答完，已停止"}
                return
            try:
                ev = await asyncio.wait_for(gen.__anext__(), left)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                yield {"t": "error", "message": f"超过 {TURN_TIMEOUT_S // 60} 分钟没答完，已停止"}
                return
            if ev.get("t") in ("done", "error"):
                ended = True
            yield ev
            if ended:
                return
        if not ended:
            yield {"t": "done", "usage": {}}
    except Exception as e:  # noqa: BLE001  子进程起不来等
        yield {"t": "error", "message": f"{route.agent}：{type(e).__name__} {str(e)[:240]}"}
    finally:
        with contextlib.suppress(Exception):
            await gen.aclose()
