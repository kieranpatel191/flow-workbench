"""导演助手的 HTTP 接口：配置、智能体测试、会话、流式对话（SSE）。"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from studio.ai import drivers
from studio.ai.catalog import SPEC_BY_ID, list_agents, studio_mcp_command
from studio.ai.prompting import system_prompt
from studio.ai.store import CLOUD_PRESETS, AiStore, mask

MAX_IMAGES = 6


class Attachment(BaseModel):
    kind: str = "media"                 # media：作品库里的；path：工作台目录里的文件（拖进来的、抓的帧）
    id: str | None = None
    path: str | None = None
    label: str = ""
    look: bool = False                  # 视频：抽 3 帧给助手看（看片）


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    session_id: str | None = None
    attachments: list[Attachment] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)
    tools: bool | None = None           # 不填就用设置里的
    route: dict[str, Any] | None = None  # 临时换智能体 / 模型


class ConfigIn(BaseModel):
    route: dict[str, Any] | None = None
    api: dict[str, Any] | None = None
    tools: bool | None = None
    api_key: str | None = None


def _route(store: AiStore, override: dict[str, Any] | None = None) -> drivers.Route:
    cfg = store.config()
    r = {**cfg["route"], **(override or {})}
    if r.get("kind") == "api":
        a = cfg["api"]
        return drivers.Route(kind="api", agent=a.get("provider", "api"), model=r.get("model") if r.get("model") not in (None, "", "default") else a["model"],
                             base_url=a["base_url"], api_key=store.api_key(), vision=bool(a.get("vision")))
    return drivers.Route(kind="agent", agent=r.get("agent", "agy"), model=r.get("model") or "default", effort=r.get("effort") or "")


def _route_label(r: drivers.Route) -> str:
    if r.kind == "api":
        return f"{r.agent} · {r.model}"
    spec = SPEC_BY_ID.get(r.agent)
    return f"{spec.label if spec else r.agent}{'' if r.model in ('', 'default') else ' · ' + r.model}"


def register(app: FastAPI, s: Any, home: Path) -> None:
    store = AiStore(home)
    s.ai_store = store

    def public_config() -> dict[str, Any]:
        cfg = store.config()
        key = store.api_key()
        return {"config": cfg, "api_key": mask(key), "has_key": bool(key), "agents": list_agents(cfg.get("tested")),
                "presets": CLOUD_PRESETS, "tools_available": studio_mcp_command() is not None}

    @app.get("/api/ai/config")
    async def ai_config() -> dict[str, Any]:
        return public_config()

    @app.put("/api/ai/config")
    async def ai_config_put(body: ConfigIn) -> dict[str, Any]:
        store.update(body.model_dump(exclude_none=True, exclude={"api_key"}))
        if body.api_key is not None:
            store.set_api_key(body.api_key)
        return public_config()

    async def _probe(route: drivers.Route) -> dict[str, Any]:
        t0 = time.time()
        turn = drivers.Turn(system="这是连通性测试。", messages=[{"role": "user", "content": "只回复一个字：好"}],
                            job_dir=home / "assistant" / "jobs" / "probe")
        text, models, err = "", [], None
        async for ev in drivers.run(route, turn):
            if ev["t"] == "text":
                text += ev["d"]
            elif ev["t"] == "models":
                models = ev["models"]
            elif ev["t"] == "error":
                err = ev["message"]
        return {"ok": err is None and bool(text.strip()), "ms": int((time.time() - t0) * 1000), "at": time.time(),
                "reply": text.strip()[:40], "error": err, "models": models}

    @app.post("/api/ai/agents/{agent_id}/test")
    async def ai_test_agent(agent_id: str) -> dict[str, Any]:
        if agent_id not in SPEC_BY_ID:
            raise HTTPException(404, "没有这个智能体")
        res = await _probe(drivers.Route(kind="agent", agent=agent_id))
        store.record_test(agent_id, res)
        return res

    @app.post("/api/ai/api/test")
    async def ai_test_api() -> dict[str, Any]:
        return await _probe(_route(store, {"kind": "api"}))

    # ---------- 会话 ----------
    @app.get("/api/ai/sessions")
    async def ai_sessions() -> list[dict[str, Any]]:
        return store.list()

    @app.get("/api/ai/sessions/{sid}")
    async def ai_session(sid: str) -> dict[str, Any]:
        try:
            return store.get(sid)
        except KeyError:
            raise HTTPException(404, "没有这个对话") from None

    @app.delete("/api/ai/sessions/{sid}")
    async def ai_session_delete(sid: str) -> dict[str, Any]:
        try:
            store.delete(sid)
        except KeyError:
            raise HTTPException(404, "没有这个对话") from None
        return {"ok": True}

    # ---------- 附件 ----------
    async def _images(atts: list[Attachment]) -> list[Path]:
        out: list[Path] = []
        root = home.resolve()
        media = None
        for a in atts:
            if a.kind == "path" and a.path:
                p = Path(a.path).resolve()
                if root not in p.parents or not p.is_file():
                    raise HTTPException(400, "附件只能是工作台目录里的文件")
                out.append(p)
            elif a.kind == "media" and a.id:
                media = media if media is not None else s.media.list(limit=1000)
                it = next((m for m in media if m["id"] == a.id), None)
                if not it or not it.get("path"):
                    raise HTTPException(404, "作品库里没有这一条")
                src = Path(it["path"])
                if it.get("kind") == "video":
                    d = float(it.get("duration_s") or 4)
                    ats = [f"{d * 0.15:.2f}", f"{d * 0.5:.2f}", "last"] if a.look else ["last"]
                    for at in ats:
                        out.append(await s.frames.grab(src, a.id, at))
                else:
                    out.append(src)
        return out[:MAX_IMAGES]

    # ---------- 对话 ----------
    @app.post("/api/ai/chat")
    async def ai_chat(body: ChatIn, request: Request) -> EventSourceResponse:
        if body.session_id:
            try:
                sess = store.get(body.session_id)
            except KeyError:
                raise HTTPException(404, "没有这个对话") from None
        else:
            sess = store.new_session()
        images = await _images(body.attachments)
        cfg = store.config()
        route = _route(store, body.route)
        tools = cfg["tools"] if body.tools is None else body.tools
        mcp = studio_mcp_command() if tools else None
        user_msg = {"id": uuid.uuid4().hex[:10], "role": "user", "content": body.text, "at": time.time(),
                    "attachments": [{"label": a.label or "附件", "kind": a.kind, "id": a.id, "look": a.look} for a in body.attachments]}
        if not sess["messages"]:
            sess["title"] = body.text.strip().replace("\n", " ")[:24] or "新对话"
        sess["messages"].append(user_msg)
        store.save(sess)
        history = [{"role": m["role"], "content": m["content"]} for m in sess["messages"] if m.get("content")]
        if images:
            history[-1]["content"] += f"\n\n（附了 {len(images)} 张图片{'：视频抽的帧，按时间顺序' if any(a.look for a in body.attachments) else ''}）"
        port = request.url.port or 8780
        turn = drivers.Turn(system=system_prompt(body.context, bool(mcp)), messages=history, images=images, mcp=mcp,
                            job_dir=home / "assistant" / "jobs" / sess["id"], env={"FLOW_STUDIO_URL": f"http://127.0.0.1:{port}"})

        async def gen():
            t0 = time.time()
            reply = {"id": uuid.uuid4().hex[:10], "role": "assistant", "content": "", "think": "", "tools": [],
                     "agent": _route_label(route), "tools_on": bool(mcp), "at": t0}
            yield {"event": "session", "data": json.dumps({"id": sess["id"], "title": sess["title"], "user": user_msg,
                                                           "agent": reply["agent"]}, ensure_ascii=False)}
            ended = False
            think_t: list[float] = []   # [开始思考, 开始写正文]
            try:
                async for ev in drivers.run(route, turn):
                    t = ev["t"]
                    if t == "text":
                        reply["content"] += ev["d"]
                        if len(think_t) == 1:
                            think_t.append(time.time())
                    elif t == "think":
                        reply["think"] += ev["d"]
                        if not think_t:
                            think_t.append(time.time())
                    elif t == "tool":
                        old = next((x for x in reply["tools"] if x["id"] == ev["id"]), None)
                        if old:
                            old.update(status=ev["status"])
                        else:
                            reply["tools"].append({k: ev[k] for k in ("id", "name", "status")})
                    elif t == "error":
                        reply["error"] = ev["message"]
                    if t in ("done", "error"):
                        ended = True
                    yield {"event": "ai", "data": json.dumps(ev, ensure_ascii=False)}
            finally:
                reply["ms"] = int((time.time() - t0) * 1000)
                if think_t:
                    reply["thinkSec"] = max(1, round((think_t[1] if len(think_t) > 1 else time.time()) - think_t[0]))
                if not ended:
                    reply["stopped"] = True
                if reply["content"] or reply.get("error") or reply["tools"] or reply.get("stopped"):
                    sess["messages"].append(reply)
                    store.save(sess)
            yield {"event": "saved", "data": json.dumps({"id": reply["id"], "ms": reply["ms"]})}

        return EventSourceResponse(gen(), ping=10)
