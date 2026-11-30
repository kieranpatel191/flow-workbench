"""HTTP + SSE 接口：工作台界面和 studio CLI 都通过它说话。只绑 127.0.0.1。

工作台发起一次生成（POST /api/generate）的流水线：
  排定（3 秒撤回窗口）→ 预算/批准 → 节奏等待 → 交给 gflow（MCP 工具，wait=false）→ 由 watch 跟进度
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from studio.engine import Engine, EngineError
from studio.models import TERMINAL_STAGES, Event, TaskView
from studio.policy import Policy
from studio.policy_store import PolicyStore
from studio.watch import GflowDbReader, Watcher

UNDO_WINDOW_S = 3.0


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def studio_home() -> Path:
    p = Path(os.environ.get("FLOW_STUDIO_HOME", Path.home() / "Library/Application Support/flow-studio"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def gflow_db_path() -> Path:
    from gflow_cli.config import get_settings  # 只取路径，不做执行

    return get_settings().resolved_db_path()


def _is_flow_refusal(error: Any) -> bool:
    """gflow 把 Flow 的风控拒绝报成 waf-rejection（api/refusal.py），限流报成 rate-limit。"""
    if not isinstance(error, dict):
        return False
    t = str(error.get("type") or "").lower()
    d = str(error.get("detail") or "").lower()
    return t.endswith("waf-rejection") or t.endswith("rate-limit") or "unusual activity" in d


# ---------- 事件总线 ----------
class Hub:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue[Event]] = set()
        self.recent: list[Event] = []

    def publish(self, ev: Event) -> None:
        self.recent = (self.recent + [ev])[-200:]
        for q in list(self._subs):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(ev)

    def subscribe(self) -> asyncio.Queue[Event]:
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Event]) -> None:
        self._subs.discard(q)


# ---------- 工作台自己的请求 ----------
JobState = Literal["scheduled", "awaiting_approval", "waiting_pace", "dispatching", "dispatched", "undone", "rejected", "error"]


@dataclasses.dataclass
class Job:
    id: str
    tool: str                      # gflow_generate_video / gflow_generate_image
    args: dict[str, Any]
    credits_est: int | None
    state: JobState = "scheduled"
    task_id: str | None = None     # gflow 队列任务 id
    reason: str = ""
    created: float = dataclasses.field(default_factory=time.time)
    undo_until: float = 0.0
    approval: asyncio.Future[bool] | None = dataclasses.field(default=None, repr=False)
    spent_recorded: bool = False

    def public(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d.pop("approval", None)
        return d


class GenerateIn(BaseModel):
    kind: Literal["video", "image"] = "video"
    args: dict[str, Any] = Field(default_factory=dict, description="原样传给 gflow 的 MCP 工具参数")
    credits_est: int | None = Field(default=None, description="预估或已核价的点数；未知填 null")


class Studio:
    """把引擎、策略、监视器装在一起。测试里可以替换其中任何一个。"""

    def __init__(self, *, engine: Engine | None = None, policy: Policy | None = None,
                 reader: GflowDbReader | None = None, start_engine: bool = True) -> None:
        self.hub = Hub()
        self.engine = engine or Engine()
        self.policy = policy or Policy(PolicyStore(studio_home() / "studio.db"))
        self.jobs: dict[str, Job] = {}
        self.reader = reader or GflowDbReader(gflow_db_path(), app_task_ids=self._app_task_ids)
        self.watcher = Watcher(self.reader)
        self.start_engine = start_engine
        self._bg: set[asyncio.Task[Any]] = set()
        self._settled_tasks: set[str] = set()

    def _app_task_ids(self) -> set[str]:
        return {j.task_id for j in self.jobs.values() if j.task_id}

    def emit(self, type_: str, task_id: str | None = None, **data: Any) -> None:
        self.hub.publish(Event(type=type_, at=now_iso(), task_id=task_id, data=data))  # type: ignore[arg-type]

    def _spawn(self, coro: Any) -> None:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    # ----- 生命周期 -----
    async def start(self) -> None:
        if self.start_engine:
            try:
                await self.engine.start()
                self.emit("engine.status", running=True, version=await self.engine.version())
            except EngineError as e:
                self.emit("engine.status", running=False, error=str(e))
        self._spawn(self._pump_watch())

    async def stop(self) -> None:
        for t in list(self._bg):
            t.cancel()
        await self.engine.stop()
        self.reader.close()

    async def _pump_watch(self) -> None:
        async for ev in self.watcher.events():
            self.hub.publish(ev)
            self.on_task_event(ev)

    def on_task_event(self, ev: Event) -> None:
        """任务第一次出现（可能已经是终态）或阶段变化时，处理冷却与记账。"""
        if ev.type not in ("task.created", "task.stage") or not ev.task_id:
            return
        task = ev.data.get("task") or {}
        stage = task.get("stage")
        if stage not in TERMINAL_STAGES or ev.task_id in self._settled_tasks:
            return
        self._settled_tasks.add(ev.task_id)
        if stage == "failed" and _is_flow_refusal(task.get("error")):
            # Flow 判定异常活动（gflow 的 waf-rejection / rate-limit）：进入冷却，绝不连续重试
            self.policy.record_rejection()
            self.emit("pace.cooldown", active=True, left_s=self.policy.cooldown_left())
        job = next((j for j in self.jobs.values() if j.task_id == ev.task_id), None)
        if not job or job.spent_recorded or not job.credits_est:
            return
        # 完成的记账；失败或结果不明但「可能已扣点」的也按预估记账（宁多记，不漏记）
        if stage == "done" or (stage in ("failed", "unknown") and task.get("may_have_spent") is not False):
            self.policy.record_spend("app", ev.task_id, job.credits_est)
        job.spent_recorded = True  # 已结算：不再算在途

    def committed(self, exclude: str | None = None) -> int:
        """已批准或已交出、还没结算的点数。"""
        live = ("waiting_pace", "dispatching", "dispatched")
        return sum(j.credits_est or 0 for j in self.jobs.values()
                   if j.id != exclude and j.state in live and not j.spent_recorded)

    # ----- 工作台发起的生成 -----
    def submit(self, body: GenerateIn) -> Job:
        tool = "gflow_generate_video" if body.kind == "video" else "gflow_generate_image"
        args = {**body.args, "wait": False}
        job = Job(id=uuid.uuid4().hex[:12], tool=tool, args=args, credits_est=body.credits_est,
                  undo_until=time.time() + UNDO_WINDOW_S)
        self.jobs[job.id] = job
        self.emit("job.scheduled", job.id, undo_until=job.undo_until, credits_est=job.credits_est)
        self._spawn(self._run_job(job))
        return job

    def undo(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "没有这个请求")
        if job.state != "scheduled" or time.time() > job.undo_until:
            raise HTTPException(409, "已经过了撤回时间")
        job.state = "undone"
        self.emit("job.undone", job.id)
        return job

    def decide(self, job_id: str, approve: bool) -> Job:
        job = self.jobs.get(job_id)
        if not job or job.state != "awaiting_approval" or not job.approval:
            raise HTTPException(409, "这个请求不在等待批准")
        if not job.approval.done():
            job.approval.set_result(approve)
        return job

    async def _run_job(self, job: Job) -> None:
        # 1) 撤回窗口
        await asyncio.sleep(max(0.0, job.undo_until - time.time()))
        if job.state == "undone":
            return
        # 2) 预算与批准（在途的点数算进去，防止几个请求一起把每日上限冲破）
        d = self.policy.check_spend("app", job.credits_est, committed=self.committed(exclude=job.id))
        if d.action == "block":
            job.state, job.reason = "rejected", "；".join(d.reasons)
            self.emit("job.rejected", job.id, reasons=list(d.reasons))
            return
        if d.action == "approve":
            job.state = "awaiting_approval"
            job.approval = asyncio.get_running_loop().create_future()
            self.emit("spend.approval", job.id, reasons=list(d.reasons), credits=job.credits_est)
            if not await job.approval:
                job.state, job.reason = "rejected", "你拒绝了"
                self.emit("job.rejected", job.id, reasons=["你拒绝了"])
                return
        # 3) 节奏。判定通过后立刻占位记一次提交（在任何 await 之前），避免两个请求同时通过
        job.state = "waiting_pace"
        while True:
            p = self.policy.check_pace("app")
            if p.ok:
                self.policy.record_submission("app", job.id)
                break
            job.reason = p.reason
            self.emit("pace.wait", job.id, wait_s=p.wait_s, reason=p.reason, cooling=p.cooling)
            await asyncio.sleep(min(max(p.wait_s, 1), 5))
        # 等节奏期间可能跨了天、改了设置或关了开关：交出前再查一次，只认「拦下」
        final = self.policy.check_spend("app", job.credits_est, committed=self.committed(exclude=job.id))
        if final.action == "block":
            job.state, job.reason = "rejected", "；".join(final.reasons)
            self.emit("job.rejected", job.id, reasons=list(final.reasons))
            return
        # 4) 交给 gflow
        job.state = "dispatching"
        try:
            res = await self.engine.call(job.tool, job.args)
        except EngineError as e:
            job.state, job.reason = "error", str(e)
            self.emit("job.error", job.id, error=str(e))
            return
        data = res.data if isinstance(res.data, dict) else {}
        task_id = data.get("task_id")
        if not res.ok or not task_id:
            job.state, job.reason = "error", (json.dumps(data, ensure_ascii=False)[:400] or res.text[:400])
            self.emit("job.error", job.id, error=job.reason)
            return
        job.task_id, job.state = task_id, "dispatched"
        self.emit("job.dispatched", job.id, task_id=task_id)

    # ----- 快照 -----
    def state(self) -> dict[str, Any]:
        pace, budget = self.policy.pace(), self.policy.budget()
        return {
            "engine": {"running": self.engine.running},
            "tasks": [dataclasses.asdict(t) for t in self.watcher.latest()],
            "jobs": [j.public() for j in self.jobs.values() if j.state not in ("undone",)][-50:],
            "pace": {"settings": dataclasses.asdict(pace), "heat": self.policy.heat(),
                     "next": dataclasses.asdict(self.policy.check_pace("app"))},
            "budget": {"settings": dataclasses.asdict(budget), "today": self.policy.today_spent(),
                       "month": self.policy.month_spent()},
            "terminal_stages": sorted(TERMINAL_STAGES),
        }


def create_app(studio: Studio | None = None) -> FastAPI:
    s = studio or Studio()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        await s.start()
        try:
            yield
        finally:
            await s.stop()

    app = FastAPI(title="Flow 工作台", lifespan=lifespan)
    app.state.studio = s

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "engine": s.engine.running}

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        return s.state()

    @app.get("/api/models")
    async def models() -> Any:
        return await s.engine.models()

    @app.get("/api/events")
    async def events():
        q = s.hub.subscribe()

        async def gen():
            try:
                while True:
                    ev = await q.get()
                    yield {"event": ev.type, "data": json.dumps(dataclasses.asdict(ev), ensure_ascii=False)}
            finally:
                s.hub.unsubscribe(q)

        return EventSourceResponse(gen(), ping=15)

    @app.post("/api/generate")
    async def generate(body: GenerateIn) -> dict[str, Any]:
        return s.submit(body).public()

    @app.post("/api/jobs/{job_id}/undo")
    async def undo(job_id: str) -> dict[str, Any]:
        return s.undo(job_id).public()

    @app.post("/api/jobs/{job_id}/decision")
    async def decision(job_id: str, approve: bool) -> dict[str, Any]:
        return s.decide(job_id, approve).public()

    @app.post("/api/pace/end-cooldown")
    async def end_cooldown() -> dict[str, Any]:
        s.policy.end_cooldown()
        s.emit("pace.cooldown", active=False)
        return {"ok": True}

    return app
