"""给 AI Agent 用的 MCP 服务（stdio）：`studio mcp`。

Agent 通过它发起的生成走工作台的同一条流水线：3 秒撤回窗口 → 预算与批准（按「Agent」规则：
可在设置里一键禁止 Agent 花积分；单次超过门槛要你在工作台里按住批准）→ 节奏控制 → gflow。
它只调用本机工作台的 HTTP 接口，所以工作台（Mac 应用或 `studio serve`）要先开着。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

BASE_URL = os.environ.get("FLOW_STUDIO_URL", "http://127.0.0.1:8780")
TERMINAL = {"done", "failed", "cancelled", "unknown"}
NOT_RUNNING = "Flow 工作台没有在运行：先打开「Flow 工作台」应用，或在 backend 目录运行 uv run studio serve"


class StudioClient:
    """工作台接口的薄封装。测试里可以换成直连 ASGI 应用的 httpx 客户端。"""

    def __init__(self, client: httpx.AsyncClient | None = None, poll_s: float = 3.0) -> None:
        self.http = client or httpx.AsyncClient(base_url=BASE_URL, timeout=180, trust_env=False)
        self.poll_s = poll_s

    async def _req(self, method: str, url: str, **kw: Any) -> Any:
        try:
            r = await self.http.request(method, url, **kw)
        except httpx.ConnectError:
            raise RuntimeError(NOT_RUNNING) from None
        body = r.json() if r.content else {}
        if r.status_code >= 400:
            raise RuntimeError(str(body.get("detail") if isinstance(body, dict) else body) or r.reason_phrase)
        return body

    # ---------- 查询 ----------
    async def status(self) -> dict[str, Any]:
        st = await self._req("GET", "/api/state")
        cr = await self._req("GET", "/api/credits", params={"refresh": "false"})
        b, p = st["budget"], st["pace"]
        return {
            "engine_running": st["engine"].get("running"),
            "balance": cr.get("credits"),
            "today_spent": b["today"], "daily_cap": b["settings"]["daily_cap"],
            "month_spent": b["month"], "monthly_cap": b["settings"]["monthly_cap"],
            "agent_spend_allowed": b["settings"]["agent_spend_allowed"],
            "approval_over": b["settings"]["approve_over"],
            "can_submit_now": p["next"]["ok"], "next_submit_in_s": p["next"].get("wait_s", 0),
            "cooling_down": bool(p["next"].get("cooling")),
        }

    async def media(self, limit: int = 20, kind: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if kind:
            params["kind"] = kind
        items = await self._req("GET", "/api/media", params=params)
        keep = ("id", "kind", "path", "prompt_preview", "model", "duration_s", "created_at", "project_title")
        return [{k: m.get(k) for k in keep} for m in items if m.get("exists", True)]

    async def job(self, job_id: str) -> dict[str, Any]:
        j = await self._req("GET", f"/api/jobs/{job_id}")
        task = j.get("task") or {}
        return {
            "job_id": j["id"], "state": j["state"], "stage": task.get("stage"),
            "reason": j.get("reason") or None, "credits_est": j.get("credits_est"),
            "error": task.get("error"), "may_have_spent": task.get("may_have_spent"),
            "media": j.get("media") or [],
        }

    # ---------- 动作 ----------
    async def quote(self, kind: str, args: dict[str, Any]) -> dict[str, Any]:
        return await self._req("POST", "/api/quote", json={"kind": kind, "args": args})

    async def frame(self, media_id: str, at: str = "last") -> dict[str, Any]:
        return await self._req("POST", f"/api/media/{media_id}/frame", params={"at": at})

    async def generate(self, kind: str, args: dict[str, Any], credits_est: int | None,
                       wait: bool, timeout_s: float) -> dict[str, Any]:
        if kind == "video" and credits_est is None:
            q = await self.quote("video", args)               # 零扣点核价（--max-credits 0）
            credits_est = q.get("credits")
        if kind == "video" and credits_est is not None:
            args = {"max_credits": credits_est, **args}          # Flow 实际报价更高就不提交
        job = await self._req("POST", "/api/generate",
                              json={"kind": kind, "args": args, "credits_est": credits_est, "source": "mcp"})
        if not wait:
            return await self.job(job["id"])
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout_s
        while True:
            j = await self.job(job["id"])
            if j["state"] in ("rejected", "undone", "error") or j["stage"] in TERMINAL:
                return j
            if loop.time() > end:
                j["note"] = "等太久先返回了；任务还在继续，用 flow_job 查结果"
                return j
            await asyncio.sleep(self.poll_s)


def _video_args(prompt: str, mode: str, model: str | None, duration: int | None, aspect: str | None,
                resolution: str | None, count: int | None, initial_frame: str | None, end_frame: str | None,
                reference_images: list[str] | None) -> dict[str, Any]:
    a = {"prompt": prompt, "mode": mode, "model": model, "duration": duration, "aspect": aspect,
         "resolution": resolution, "count": count, "initial_frame": initial_frame, "end_frame": end_frame,
         "reference_images": reference_images}
    return {k: v for k, v in a.items() if v is not None}


def build_server(client: StudioClient | None = None) -> MCPServer:
    c = client or StudioClient()
    server = MCPServer(
        name="flow-studio",
        instructions=(
            "Generate videos and images with Google Flow through the user's local Flow Studio workbench. "
            "Every generation goes through the user's pacing and budget rules; large spends wait for the user "
            "to approve in the workbench. Call flow_status first to see balance, limits and whether you may spend. "
            "Video quotes are free (flow_quote). Outputs are local files (see media[].path)."
        ),
    )

    @server.tool()
    async def flow_status() -> dict[str, Any]:
        """Balance, today's/month's spend vs caps, whether agents may spend credits, approval threshold, and pacing (can submit now?)."""
        return await c.status()

    @server.tool()
    async def flow_quote(prompt: str, mode: str = "t2v", model: str | None = None, duration: int | None = None,
                         aspect: str | None = None, resolution: str | None = None, count: int | None = None) -> dict[str, Any]:
        """Free price check for a video (reads Flow's live quote, submits nothing). Returns {"credits": N}."""
        return await c.quote("video", _video_args(prompt, mode, model, duration, aspect, resolution, count, None, None, None))

    @server.tool()
    async def flow_generate_video(prompt: str, mode: str = "t2v", model: str | None = None, duration: int | None = None,
                                  aspect: str | None = None, resolution: str | None = None, count: int | None = None,
                                  initial_frame: str | None = None, end_frame: str | None = None,
                                  reference_images: list[str] | None = None, credits_est: int | None = None,
                                  wait: bool = True, timeout_s: int = 900) -> dict[str, Any]:
        """Generate a video. mode: t2v (text), i2v (initial_frame / end_frame = local image paths), r2v (reference_images).
        model e.g. "omni-1.2-flash"; duration in seconds; aspect "16:9"/"9:16"; resolution "360p"/"720p".
        If credits_est is omitted it is quoted first (free). With wait=true, returns when finished, including media[].path.
        state "awaiting_approval" means the user must approve in the workbench; "rejected" includes the reason."""
        args = _video_args(prompt, mode, model, duration, aspect, resolution, count, initial_frame, end_frame, reference_images)
        return await c.generate("video", args, credits_est, wait, timeout_s)

    @server.tool()
    async def flow_generate_image(prompt: str, model: str | None = None, aspect: str | None = None,
                                  count: int | None = None, wait: bool = True, timeout_s: int = 600) -> dict[str, Any]:
        """Generate an image (free on Flow). Returns media[].path when finished."""
        args = {k: v for k, v in {"prompt": prompt, "model": model, "aspect": aspect, "count": count}.items() if v is not None}
        return await c.generate("image", args, 0, wait, timeout_s)

    @server.tool()
    async def flow_job(job_id: str) -> dict[str, Any]:
        """Status of a request started with flow_generate_*: state, Flow stage, error, output media paths."""
        return await c.job(job_id)

    @server.tool()
    async def flow_media(limit: int = 20, kind: str | None = None) -> list[dict[str, Any]]:
        """Recent outputs in the local library (newest first) with file paths. kind: "video" or "image"."""
        return await c.media(limit, kind)

    @server.tool()
    async def flow_grab_frame(media_id: str, at: str = "last") -> dict[str, Any]:
        """Extract a still from a video locally (free): at = "last" or seconds like "2.5". Returns {"path"} usable as initial_frame — handy for chaining shots."""
        return await c.frame(media_id, at)

    return server


def run() -> None:
    build_server().run("stdio")
