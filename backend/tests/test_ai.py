"""导演助手：驱动（ACP / Claude / Codex / API）、接口与存储。用假的智能体脚本，不联网、不花钱。"""

from __future__ import annotations

import json
import os
import stat
import sys
import textwrap
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from studio.ai import catalog, drivers
from studio.ai.drivers import Route, ThinkSplitter, Turn
from studio.ai.store import AiStore, mask

IS_WIN = sys.platform == "win32"

FAKE_ACP = r'''
import json, sys, os
log = open(os.environ["FAKE_LOG"], "a", encoding="utf-8")
if "-p" in sys.argv:                                   # agy 的单轮回退
    log.write(json.dumps({"argv": sys.argv[1:]}) + "\n"); log.flush()
    print("回退模式的回答")
    sys.exit(0)
if os.environ.get("FAKE_ACP_BROKEN"):
    sys.exit(3)
def send(o): print(json.dumps(o, ensure_ascii=False), flush=True)
for line in sys.stdin:
    m = json.loads(line); log.write(line); log.flush()
    if "method" not in m:
        continue
    meth, mid = m["method"], m.get("id")
    if meth == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentCapabilities": {"promptCapabilities": {"image": True}}}})
    elif meth == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "s1", "models": {"availableModels": [{"modelId": "m-fast"}, {"modelId": "m-pro"}]}}})
    elif meth == "session/set_model":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif meth == "session/prompt":
        send({"jsonrpc": "2.0", "id": 99, "method": "session/request_permission",
              "params": {"options": [{"optionId": "deny", "kind": "reject_once"}, {"optionId": "ok", "kind": "allow_once"}]}})
        ans = json.loads(sys.stdin.readline()); log.write(json.dumps(ans) + "\n"); log.flush()
        up = lambda u: send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": u}})
        up({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "先想想"}})
        up({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "flow_quote", "status": "pending"})
        up({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})
        for piece in ["好的，", "给你两张卡片。"]:
            up({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": piece}})
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn", "usage": {"totalTokens": 42}}})
'''

FAKE_CLAUDE = r'''
import json, sys, os
open(os.environ["FAKE_LOG"], "a", encoding="utf-8").write(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read()}) + "\n")
def out(o): print(json.dumps(o, ensure_ascii=False), flush=True)
out({"type": "system", "subtype": "init"})
out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "嗯"}}})
out({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "id": "u1", "name": "mcp__flow-studio__flow_status"}}})
out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u1", "is_error": False}]}})
for t in ["你好", "，导演"]:
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": t}}})
out({"type": "result", "subtype": "success", "is_error": False, "usage": {"output_tokens": 3}})
'''

FAKE_CODEX = r'''
import json, sys, os
open(os.environ["FAKE_LOG"], "a", encoding="utf-8").write(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read()}) + "\n")
def out(o): print(json.dumps(o, ensure_ascii=False), flush=True)
out({"type": "thread.started"})
out({"type": "item.completed", "item": {"type": "reasoning", "text": "分析画面"}})
out({"type": "item.started", "item": {"id": "c1", "type": "mcp_tool_call", "tool": "flow_quote"}})
out({"type": "item.completed", "item": {"id": "c1", "type": "mcp_tool_call", "tool": "flow_quote", "status": "completed"}})
out({"type": "item.completed", "item": {"type": "agent_message", "text": "整段回答"}})
out({"type": "turn.completed", "usage": {"output_tokens": 9}})
'''


def _install(bindir: Path, name: str, code: str) -> None:
    script = bindir / f"{name}_impl.py"
    script.write_text(textwrap.dedent(code), encoding="utf-8")
    if IS_WIN:
        (bindir / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        p = bindir / name
        p.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setattr(catalog, "extra_bin_dirs", lambda h=None: [])
    _install(bindir, "agy", FAKE_ACP)
    _install(bindir, "claude", FAKE_CLAUDE)
    _install(bindir, "codex", FAKE_CODEX)
    if IS_WIN:
        real = drivers.command_for
        monkeypatch.setattr(drivers, "command_for", lambda b, a: [sys.executable, str(b.with_name(b.stem + "_impl.py")), *a]
                            if (b.parent == bindir) else real(b, a))
    return bindir, log


def _turn(tmp_path: Path, **kw: Any) -> Turn:
    return Turn(system="你是导演助手。", messages=[{"role": "user", "content": "写一镜红狐"}], job_dir=tmp_path / "job", **kw)


async def _collect(route: Route, turn: Turn, **kw: Any) -> list[dict[str, Any]]:
    return [ev async for ev in drivers.run(route, turn, **kw)]


def _log(log: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_think_splitter_handles_tags_split_across_chunks():
    sp = ThinkSplitter()
    evs = sp.feed("开头<thi") + sp.feed("nk>推理</th") + sp.feed("ink>正文") + sp.flush()
    text = "".join(e["d"] for e in evs if e["t"] == "text")
    think = "".join(e["d"] for e in evs if e["t"] == "think")
    assert text == "开头正文" and think == "推理"


async def test_acp_streams_text_thought_tools_and_auto_allows(tmp_path, fake_bin):
    _, log = fake_bin
    img = tmp_path / "f.png"
    img.write_bytes(b"\x89PNG fake")
    evs = await _collect(Route(agent="agy", model="m-pro"), _turn(tmp_path, images=[img], mcp=["/x/studio", "mcp"]))
    kinds = [e["t"] for e in evs]
    assert "".join(e["d"] for e in evs if e["t"] == "text") == "好的，给你两张卡片。"
    assert [e for e in evs if e["t"] == "think"][0]["d"] == "先想想"
    assert [(e["name"], e["status"]) for e in evs if e["t"] == "tool"] == [("flow_quote", "running"), ("flow_quote", "done")]
    assert {"t": "models", "models": ["m-fast", "m-pro"]} in evs and kinds[-1] == "done"
    sent = _log(log)
    new = next(x for x in sent if x.get("method") == "session/new")
    assert new["params"]["mcpServers"][0] == {"name": "flow-studio", "command": "/x/studio", "args": ["mcp"], "env": []}
    assert any(x.get("method") == "session/set_model" and x["params"]["modelId"] == "m-pro" for x in sent)
    prompt = next(x for x in sent if x.get("method") == "session/prompt")["params"]["prompt"]
    assert prompt[0]["type"] == "text" and "<instructions>" in prompt[0]["text"] and prompt[1]["type"] == "image"
    assert any(x.get("result", {}).get("outcome", {}).get("optionId") == "ok" for x in sent)   # 选了 allow，不是第一个 deny


async def test_agy_falls_back_to_print_mode_when_acp_breaks(tmp_path, fake_bin, monkeypatch):
    _, log = fake_bin
    monkeypatch.setenv("FAKE_ACP_BROKEN", "1")
    evs = await _collect(Route(agent="agy"), _turn(tmp_path))
    assert "".join(e["d"] for e in evs if e["t"] == "text").strip() == "回退模式的回答" and evs[-1]["t"] == "done"
    assert "-p" in _log(log)[-1]["argv"]


async def test_claude_isolated_from_user_settings_and_streams(tmp_path, fake_bin):
    _, log = fake_bin
    evs = await _collect(Route(agent="claude"), _turn(tmp_path, mcp=["/x/studio", "mcp"]))
    assert "".join(e["d"] for e in evs if e["t"] == "text") == "你好，导演" and evs[-1]["t"] == "done"
    assert [(e["name"], e["status"]) for e in evs if e["t"] == "tool"][-1][1] == "done"
    call = _log(log)[-1]
    argv = call["argv"]
    assert argv[argv.index("--setting-sources") + 1] == "project"          # 不加载用户全局 hooks / CLAUDE.md
    assert argv[argv.index("--system-prompt") + 1] == "你是导演助手。"
    assert "--strict-mcp-config" in argv and "mcp__flow-studio__*" in argv[argv.index("--allowedTools") + 1]
    assert "写一镜红狐" in call["stdin"] and "<instructions>" not in call["stdin"]


async def test_codex_whole_message_tools_and_images(tmp_path, fake_bin):
    _, log = fake_bin
    img = tmp_path / "f.png"
    img.write_bytes(b"x")
    evs = await _collect(Route(agent="codex"), _turn(tmp_path, images=[img]))
    assert [e["d"] for e in evs if e["t"] == "text"] == ["整段回答"]
    assert [e["status"] for e in evs if e["t"] == "tool"] == ["running", "done"]
    argv = _log(log)[-1]["argv"]
    assert argv[argv.index("--image") + 1] == str(img) and "read-only" in argv


async def test_missing_agent_is_a_clear_error(tmp_path, fake_bin):
    evs = await _collect(Route(agent="kimi"), _turn(tmp_path))
    assert evs == [{"t": "error", "message": evs[0]["message"]}] and "没找到" in evs[0]["message"]


async def test_api_streams_and_sends_images_to_vision_models(tmp_path):
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers.get("authorization"), json.loads(req.content)
        chunks = [{"choices": [{"delta": {"reasoning_content": "想"}}]},
                  {"choices": [{"delta": {"content": "红狐"}}]}, {"choices": [{"delta": {"content": "回头"}}]}]
        body = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    img = tmp_path / "f.png"
    img.write_bytes(b"\x89PNG")
    route = Route(kind="api", agent="gemini", model="gemini-2.5-flash", base_url="https://x.test/v1", api_key="sk-abc", vision=True)
    evs = await _collect(route, _turn(tmp_path, images=[img]), transport=httpx.MockTransport(handler))
    assert "".join(e["d"] for e in evs if e["t"] == "text") == "红狐回头" and evs[-1]["t"] == "done"
    assert seen["url"] == "https://x.test/v1/chat/completions" and seen["auth"] == "Bearer sk-abc"
    last = seen["body"]["messages"][-1]["content"]
    assert seen["body"]["messages"][0]["role"] == "system" and last[1]["image_url"]["url"].startswith("data:image/png;base64,")


async def test_api_error_is_readable(tmp_path):
    t = httpx.MockTransport(lambda r: httpx.Response(401, json={"error": {"message": "invalid key"}}))
    evs = await _collect(Route(kind="api", agent="deepseek", model="m", base_url="https://x.test/v1"), _turn(tmp_path), transport=t)
    assert evs[-1]["t"] == "error" and "401" in evs[-1]["message"] and "invalid key" in evs[-1]["message"]


def test_secrets_are_private_and_masked(tmp_path):
    st = AiStore(tmp_path)
    st.set_api_key("sk-1234567890abcd")
    assert st.api_key() == "sk-1234567890abcd" and mask(st.api_key()) == "sk-…abcd"
    if not IS_WIN:
        assert stat.S_IMODE(st.secret_path.stat().st_mode) == 0o600
    cfg = st.update({"route": {"agent": "claude", "bogus": 1}, "tools": True})
    assert cfg["route"]["agent"] == "claude" and "bogus" not in cfg["route"] and cfg["tools"] is True


def test_session_ids_cannot_escape(tmp_path):
    st = AiStore(tmp_path)
    with pytest.raises(KeyError):
        st.get("../ai-secrets")


# ---------------------------------------------------------------- 接口
@pytest.fixture
def client(tmp_path, fake_bin, monkeypatch):
    from tests.test_uploads_trash import FakeMedia, NoReader, RecEngine
    from studio.api import Studio, create_app
    from studio.policy import Policy
    from studio.policy_store import PolicyStore

    s = Studio(engine=RecEngine(), policy=Policy(PolicyStore(":memory:")), reader=NoReader(),  # type: ignore[arg-type]
               media=FakeMedia(), start_engine=False)  # type: ignore[arg-type]
    return TestClient(create_app(s)), s


def _sse(text: str) -> list[tuple[str, Any]]:
    out, ev = [], "message"
    for line in text.splitlines():
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            out.append((ev, json.loads(line[5:].strip())))
    return out


def test_chat_streams_and_persists_session(client):
    c, s = client
    c.put("/api/ai/config", json={"route": {"kind": "agent", "agent": "agy"}})
    r = c.post("/api/ai/chat", json={"text": "帮我写一镜：红狐在极光下回头", "context": {"composer": {"mode": "t2v"}}})
    assert r.status_code == 200
    evs = _sse(r.text)
    assert evs[0][0] == "session" and evs[-1][0] == "saved"
    sid = evs[0][1]["id"]
    text = "".join(d["d"] for e, d in evs if e == "ai" and d["t"] == "text")
    assert text == "好的，给你两张卡片。"
    sess = c.get(f"/api/ai/sessions/{sid}").json()
    assert sess["title"].startswith("帮我写一镜") and [m["role"] for m in sess["messages"]] == ["user", "assistant"]
    assert sess["messages"][1]["content"] == text and sess["messages"][1]["think"] == "先想想"
    # 第二轮：历史会带进去
    r2 = c.post("/api/ai/chat", json={"text": "再来一版", "session_id": sid})
    assert _sse(r2.text)[-1][0] == "saved" and len(c.get(f"/api/ai/sessions/{sid}").json()["messages"]) == 4
    assert c.get("/api/ai/sessions").json()[0]["id"] == sid
    assert c.delete(f"/api/ai/sessions/{sid}").status_code == 200


def test_config_reports_agents_and_masks_key(client):
    c, _ = client
    j = c.put("/api/ai/config", json={"api_key": "sk-secretsecret99"}).json()
    assert j["has_key"] and j["api_key"] == "sk-…et99" and "secret" not in json.dumps(j)
    agy = next(a for a in j["agents"] if a["id"] == "agy")
    assert agy["installed"] and agy["protocol"] == "acp-stdio"
    assert next(a for a in j["agents"] if a["id"] == "kimi")["auth"] == "missing"


def test_agent_test_records_result(client):
    c, _ = client
    r = c.post("/api/ai/agents/agy/test").json()
    assert r["ok"] and r["models"] == ["m-fast", "m-pro"]
    agy = next(a for a in c.get("/api/ai/config").json()["agents"] if a["id"] == "agy")
    assert agy["auth"] == "verified" and agy["models"] == ["m-fast", "m-pro"]


def test_attachment_outside_studio_home_is_refused(client, tmp_path):
    c, _ = client
    secret = tmp_path / "elsewhere.png"
    secret.write_bytes(b"x")
    r = c.post("/api/ai/chat", json={"text": "看看", "attachments": [{"kind": "path", "path": str(secret)}]})
    assert r.status_code == 400


def test_error_text_drops_node_noise_and_explains_login():
    from studio.ai.drivers import _clean_err
    raw = ("(node:123) ExperimentalWarning: EnvHttpProxyAgent is experimental\n"
           "(Use `node-harness --trace-warnings ...` to show where the warning was created)\n"
           "dsh: MISSING_CREDENTIAL: llm-deepseek: no API key configured\n")
    msg = _clean_err(raw)
    assert "trace-warnings" not in msg and "ExperimentalWarning" not in msg
    assert msg.startswith("还没登录或没配置密钥") and "MISSING_CREDENTIAL" in msg
    assert _clean_err("boom: disk full") == "boom: disk full"


def test_npm_cmd_shim_runs_node_script_directly(tmp_path):
    """Windows 的 npm 外壳：直接 node 跑脚本，不经 cmd.exe（多行的系统说明不会被截断）。"""
    from studio.ai.catalog import command_for, npm_shim_target
    pkg = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code"
    pkg.mkdir(parents=True)
    (pkg / "cli.js").write_text("// cli", encoding="utf-8")
    shim = tmp_path / "claude.cmd"
    shim.write_text('@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n'
                    'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n',
                    encoding="utf-8")
    node, script = npm_shim_target(shim)
    assert script == (pkg / "cli.js").resolve()
    cmd = command_for(shim, ["-p", "第一行\n第二行 | <x>"])
    assert cmd[1] == str((pkg / "cli.js").resolve()) and cmd[-1] == "第一行\n第二行 | <x>" and cmd[0] != "cmd"
    other = tmp_path / "tool.bat"
    other.write_text("@echo hi\r\n", encoding="utf-8")
    assert command_for(other, ["a"])[:2] == ["cmd", "/c"]


def test_child_env_forces_utf8_for_python_based_agents():
    """Windows 上 Python 子进程默认按系统代码页写管道，中文会让它崩溃（CI 实测）。"""
    from studio.ai.catalog import child_env
    env = child_env()
    assert env["PYTHONUTF8"] == "1" and env["PYTHONIOENCODING"] == "utf-8"
