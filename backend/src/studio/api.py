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
from typing import Any, Literal, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from studio.auth import Auth
from studio.engine import Engine, EngineError
from studio.platform import default_home
from studio.frames import FrameError, Frames
from studio.media import MediaLibrary
from studio.projects import ProjectsReader
from studio.models import TERMINAL_STAGES, Event, TaskView
from studio.policy import BudgetSettings, PaceSettings, PaceTier, Plan, Policy, Tier
from studio.policy_store import PolicyStore
from studio.quote import Quoter
from studio.watch import GflowDbReader, Watcher

UNDO_WINDOW_S = 3.0


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def studio_home() -> Path:
    p = Path(os.environ.get("FLOW_STUDIO_HOME") or default_home())
    p.mkdir(parents=True, exist_ok=True)
    return p


def gflow_db_path() -> Path:
    from gflow_cli.config import get_settings  # 只取路径，不做执行

    return get_settings().resolved_db_path()


SYNC_TOOLS = {"gflow_upscale_video": "upscale", "gflow_character_create": "character"}
SYNC_KINDS = ("upscale", "character")
CHAR_CACHE_S = 300


def _is_upload_flake(error: Any) -> bool:
    """上传请求发出去了但 Flow 没回（上游 KNOWN_ISSUES：约 1/4 的上传会这样，重跑通常就好，失败时不扣点）。
    条款对话框挡住的那种（detail 里有 dialog）重试没用，不算。"""
    if not isinstance(error, dict):
        return False
    t = str(error.get("type") or "").lower()
    d = str(error.get("detail") or "").lower()
    return t.endswith("media-upload-rejected") and error.get("charged") == "no" and "dialog" not in d


def _is_flow_refusal(error: Any) -> bool:
    """gflow 把 Flow 的风控拒绝报成 waf-rejection（api/refusal.py），限流报成 rate-limit。"""
    if not isinstance(error, dict):
        return False
    t = str(error.get("type") or "").lower()
    d = str(error.get("detail") or "").lower()
    return t.endswith("waf-rejection") or t.endswith("rate-limit") or "unusual activity" in d


# ---------- 只让本机的工作台、CLI 调用 ----------
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver"}   # testserver：测试客户端
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _host_only(value: str) -> str:
    v = value.strip().lower()
    if v.startswith("["):
        return v[: v.find("]") + 1] if "]" in v else v
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


class LocalOnly:
    """后端会花积分、会动 Flow 上的作品，只接受本机来源的请求：
    - Host 必须是本机地址（挡 DNS 重绑定：外站域名解析到 127.0.0.1 再来读写）；
    - 会改东西的请求如果带了 Origin，必须来自本机页面（挡任意网页偷偷 POST 过来）。
    CLI（httpx）不带 Origin，照常放行；Mac 应用的窗口就是 http://127.0.0.1:端口，同源。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = _host_only(headers.get("host", ""))
        reason = None
        if host not in LOOPBACK_HOSTS:
            reason = "只接受本机地址的请求"
        elif scope.get("method", "GET") not in SAFE_METHODS:
            origin = headers.get("origin")
            if origin and origin != "null":
                o = origin.lower()
                ohost = _host_only(o.split("://", 1)[-1].split("/", 1)[0])
                if not (o.startswith(("http://", "https://")) and ohost in LOOPBACK_HOSTS) and o != "tauri://localhost":
                    reason = "拒绝来自其他网站的请求"
            elif origin == "null" or headers.get("sec-fetch-site") == "cross-site":
                reason = "拒绝来自其他网站的请求"
        if reason:
            body = json.dumps({"detail": reason}, ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


# ---------- 事件总线 ----------
class IdSet:
    """一组 ID，存成一个小 JSON 文件（按加入顺序，最多保留 limit 个）。"""

    def __init__(self, path: Path, limit: int = 5000) -> None:
        self.path, self.limit = path, limit
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self._ids: dict[str, None] = dict.fromkeys(str(x) for x in raw) if isinstance(raw, list) else {}
        except (OSError, ValueError):
            self._ids = {}

    def __contains__(self, x: object) -> bool:
        return x in self._ids

    def __iter__(self):
        return iter(list(self._ids))

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(list(self._ids)[-self.limit:]), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def add(self, x: str) -> None:
        if x in self._ids:
            return
        self._ids[x] = None
        if len(self._ids) > self.limit:
            self._ids = dict.fromkeys(list(self._ids)[-self.limit:])
        self._save()

    def discard(self, x: str) -> None:
        if x in self._ids:
            del self._ids[x]
            self._save()


HiddenSet = IdSet   # 收进废纸篓的作品 ID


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
    retries: int = 0               # 已自动重试的次数（只在明确未扣点的上传失败时重试，最多 1 次）
    retry_of: str | None = None
    source: Literal["app", "mcp"] = "app"   # 谁发起的：工作台界面 / Agent（经 studio mcp）
    label: str = ""                         # 给界面看的一句话（提示词开头）

    def public(self) -> dict[str, Any]:
        # 不能用 dataclasses.asdict：它会深拷贝等待批准用的 Future，抛 TypeError（批准接口因此返回过 500）
        return {f.name: getattr(self, f.name) for f in dataclasses.fields(self) if f.name != "approval"}


TOOLS = {
    "video": "gflow_generate_video",
    "image": "gflow_generate_image",
    "extend": "gflow_extend_video",    # 排队执行，进度由 watch 跟
    "upscale": "gflow_upscale_video",  # 上游同步执行（没有 wait 参数），进度由这里自己报
    "character": "gflow_character_create",  # 用本地图片建角色：同步执行；上游注明不生成、不扣点
}


class GenerateIn(BaseModel):
    kind: Literal["video", "image", "extend", "upscale", "character"] = "video"
    args: dict[str, Any] = Field(default_factory=dict, description="原样传给 gflow 的 MCP 工具参数")
    credits_est: int | None = Field(default=None, description="预估或已核价的点数；未知填 null")
    source: Literal["app", "mcp"] = Field(default="app", description="app：工作台界面；mcp：Agent 经 studio mcp 发起，按 Agent 规则管")


class QuoteIn(BaseModel):
    kind: Literal["video", "image"] = "video"
    args: dict[str, Any] = Field(default_factory=dict, description="MCP 风格的核价参数")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _parse_pace_settings(raw: dict[str, Any]) -> PaceSettings:
    defaults = PaceSettings()
    allowed = {"tier", "tiers", "cooldown_min", "cooldown_mode", "double_on_repeat"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"未知的节奏设置项：{', '.join(sorted(unknown))}")

    tier = raw.get("tier", defaults.tier)
    if not isinstance(tier, str):
        raise ValueError("档位 tier 必须是字符串")

    raw_tiers = raw.get("tiers")
    if raw_tiers is None:
        tiers = defaults.tiers
    else:
        if not isinstance(raw_tiers, dict) or not raw_tiers:
            raise ValueError("档位表 tiers 必须是非空对象")
        tiers = {}
        tier_fields = {"name", "min_gap_s", "max_per_10min"}
        for key, item in raw_tiers.items():
            if not isinstance(key, str) or not isinstance(item, dict):
                raise ValueError("档位配置格式不对")
            extra = set(item) - tier_fields
            missing = tier_fields - set(item)
            if extra or missing:
                raise ValueError(f"档位「{key}」缺少或包含多余字段")
            name, min_gap_s, max_per_10min = item["name"], item["min_gap_s"], item["max_per_10min"]
            if not isinstance(name, str) or not _is_int(min_gap_s) or not _is_int(max_per_10min):
                raise ValueError(f"档位「{key}」参数类型不对")
            tiers[key] = PaceTier(name=name, min_gap_s=min_gap_s, max_per_10min=max_per_10min)

    cooldown_min = raw.get("cooldown_min", defaults.cooldown_min)
    if not _is_int(cooldown_min):
        raise ValueError("冷却时长 cooldown_min 必须是整数")

    cooldown_mode = raw.get("cooldown_mode", defaults.cooldown_mode)
    if cooldown_mode not in ("queue", "downgrade"):
        raise ValueError(f"未知的冷却方式：{cooldown_mode}")

    double_on_repeat = raw.get("double_on_repeat", defaults.double_on_repeat)
    if not isinstance(double_on_repeat, bool):
        raise ValueError("重复拒绝加倍冷却开关必须是布尔值")

    return PaceSettings(
        tier=cast(Tier, tier),
        tiers=tiers,
        cooldown_min=cooldown_min,
        cooldown_mode=cooldown_mode,
        double_on_repeat=double_on_repeat,
    )


def _parse_budget_settings(raw: dict[str, Any]) -> BudgetSettings:
    defaults = BudgetSettings()
    allowed = {
        "plan",
        "daily_cap",
        "over_daily",
        "approve_over",
        "apply_to_app",
        "warn_terminal",
        "monthly_cap",
        "agent_spend_allowed",
    }
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"未知的预算设置项：{', '.join(sorted(unknown))}")

    plan = raw.get("plan", defaults.plan)
    if not isinstance(plan, str):
        raise ValueError("会员档位 plan 必须是字符串")

    daily_cap = raw.get("daily_cap", defaults.daily_cap)
    approve_over = raw.get("approve_over", defaults.approve_over)
    monthly_cap = raw.get("monthly_cap", defaults.monthly_cap)
    for label, val in (("每日上限", daily_cap), ("批准门槛", approve_over), ("每月预算", monthly_cap)):
        if not _is_int(val):
            raise ValueError(f"{label}必须是整数")

    over_daily = raw.get("over_daily", defaults.over_daily)
    if over_daily not in ("approve", "block"):
        raise ValueError(f"未知的超出每日上限处理方式：{over_daily}")

    apply_to_app = raw.get("apply_to_app", defaults.apply_to_app)
    warn_terminal = raw.get("warn_terminal", defaults.warn_terminal)
    agent_spend_allowed = raw.get("agent_spend_allowed", defaults.agent_spend_allowed)
    for label, val in (
        ("工作台同样需批准", apply_to_app),
        ("终端提醒", warn_terminal),
        ("允许 Agent 花积分", agent_spend_allowed),
    ):
        if not isinstance(val, bool):
            raise ValueError(f"{label}必须是布尔值")

    return BudgetSettings(
        plan=cast(Plan, plan),
        daily_cap=daily_cap,
        over_daily=over_daily,
        approve_over=approve_over,
        apply_to_app=apply_to_app,
        warn_terminal=warn_terminal,
        monthly_cap=monthly_cap,
        agent_spend_allowed=agent_spend_allowed,
    )


class Studio:
    """把引擎、策略、监视器装在一起。测试里可以替换其中任何一个。"""

    def __init__(self, *, engine: Engine | None = None, policy: Policy | None = None,
                 reader: GflowDbReader | None = None, media: MediaLibrary | None = None,
                 quoter: Quoter | None = None, auth: Auth | None = None, start_engine: bool = True) -> None:
        self.hub = Hub()
        self.engine = engine or Engine()
        self.auth = auth or Auth()
        self.auth.on_change = self._on_auth
        self._auth_ok = False
        self.policy = policy or Policy(PolicyStore(studio_home() / "studio.db"))
        self.jobs: dict[str, Job] = {}
        self.reader = reader or GflowDbReader(gflow_db_path(), app_task_ids=self._app_task_ids)
        self.watcher = Watcher(self.reader)
        thumbs_dir = studio_home() / "thumbs"
        self.media = media or MediaLibrary(gflow_db_path(), thumbs_dir)
        self.quoter = quoter or Quoter()
        self.frames = Frames(studio_home() / "frames")
        self.projects = ProjectsReader(gflow_db_path())
        self.hidden = HiddenSet(studio_home() / "hidden.json")   # 收进废纸篓的作品，媒体库里不再显示
        self.app_ids = IdSet(studio_home() / "app_tasks.json")   # 工作台发起过的 gflow 任务：重启后仍标成「工作台」
        with contextlib.suppress(Exception):   # 名单落盘之前就记过账的旧任务，从账本补回来
            for tid in self.policy.store.ledger_task_ids("app"):
                self.app_ids.add(tid)
        if hasattr(self.media, "hidden"):
            self.media.hidden = self.hidden
        self._char_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.start_engine = start_engine
        self._bg: set[asyncio.Task[Any]] = set()
        self._settled_tasks: set[str] = set()

    def _app_task_ids(self) -> set[str]:
        return {j.task_id for j in self.jobs.values() if j.task_id and j.source == "app"} | set(getattr(self, "app_ids", ()))

    def emit(self, type_: str, task_id: str | None = None, /, **data: Any) -> None:
        # 前两个参数只能按位置传：事件数据里常有名为 task_id 的字段，不能和它撞名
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
            self._spawn(self._check_then_warm())
        self._spawn(self._pump_watch())

    def _on_auth(self, snap: dict[str, Any]) -> None:
        """登录状态变了就告诉界面；刚登录成功时重启引擎、刷新余额，让新登录马上生效。"""
        self.emit("auth.status", **snap)
        was, self._auth_ok = self._auth_ok, snap.get("state") == "ok"
        if self._auth_ok and not was and self.start_engine:
            self._spawn(self._after_login())

    async def _after_login(self) -> None:
        # 有任务还在排队或在 Flow 上生成时不重启引擎（会打断它们），新登录下次启动时生效
        busy = any(j.state in ("scheduled", "awaiting_approval", "waiting_pace", "dispatching") for j in self.jobs.values()) \
            or any(t.stage not in TERMINAL_STAGES for t in self.watcher.latest())
        if self.engine.running and not busy:
            with contextlib.suppress(Exception):
                await self.engine.stop()
                await self.engine.start()
                self.emit("engine.status", running=True)
        await self._warm_balance()
        self.emit("credits.changed")

    async def _check_then_warm(self) -> None:
        """先确认登录，登录有效才预热余额：没登录时读余额会让 gflow 白白去启动浏览器。"""
        await self.auth.check()
        if self.auth.state == "ok":
            await self._warm_balance()

    async def credits(self, refresh: bool = False) -> dict[str, Any]:
        """余额。确定没登录（从没登录或已失效）时不调用 gflow，直接告诉界面要先登录。"""
        if self.auth.state == "checking":
            async with self.auth.checking:   # 启动时登录检查还在跑：等它出结果再决定
                pass
        if self.auth.state in ("none", "expired"):
            return {"credits": None, "at": now_iso(), "source": "error",
                    "error": {"type": "auth-required", "detail": self.auth.snapshot().get("detail") or "需要先登录 Google"}}
        return await self.quoter.balance(refresh=refresh)

    async def _warm_balance(self) -> None:
        """启动时先读一次余额（只读，不扣点），界面打开就能看到。"""
        with contextlib.suppress(Exception):
            await self.quoter.balance(refresh=True)

    async def stop(self) -> None:
        for t in list(self._bg):
            t.cancel()
        await self.auth.close()
        await self.engine.stop()
        self.reader.close()
        close_media = getattr(self.media, "close", None)
        if callable(close_media):
            close_media()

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
        if job and stage == "failed" and job.retries == 0 and _is_upload_flake(task.get("error")):
            self._retry(job, "上传没响应（Flow 没扣点），自动重试一次")
        if not job or job.spent_recorded or not job.credits_est:
            return
        # 完成的记账；失败或结果不明但「可能已扣点」的也按预估记账（宁多记，不漏记）
        charged_no = (task.get("error") or {}).get("charged") == "no"   # gflow 明确说没扣点（如上传被拒）
        if stage == "done" or (stage in ("failed", "unknown") and task.get("may_have_spent") is not False and not charged_no):
            self.policy.record_spend(job.source, ev.task_id, job.credits_est)
        job.spent_recorded = True  # 已结算：不再算在途

    def committed(self, exclude: str | None = None) -> int:
        """已批准或已交出、还没结算的点数。"""
        live = ("waiting_pace", "dispatching", "dispatched")
        return sum(j.credits_est or 0 for j in self.jobs.values()
                   if j.id != exclude and j.state in live and not j.spent_recorded)

    # ----- 工作台发起的生成 -----
    def submit(self, body: GenerateIn) -> Job:
        tool = TOOLS[body.kind]
        args = dict(body.args) if body.kind in SYNC_KINDS else {**body.args, "wait": False}
        label = str(body.args.get("prompt") or body.args.get("name") or "")[:40]
        job = Job(id=uuid.uuid4().hex[:12], tool=tool, args=args, credits_est=body.credits_est,
                  undo_until=time.time() + UNDO_WINDOW_S, source=body.source, label=label)
        self.jobs[job.id] = job
        self.emit("job.scheduled", job.id, undo_until=job.undo_until, credits_est=job.credits_est,
                  source=job.source, kind=body.kind, label=label)
        self._spawn(self._run_job(job))
        return job

    def _retry(self, old: Job, reason: str) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], tool=old.tool, args=dict(old.args), credits_est=old.credits_est,
                  undo_until=time.time(), retries=old.retries + 1, retry_of=old.id, source=old.source, label=old.label)
        self.jobs[job.id] = job
        self.emit("job.retry", job.id, retry_of=old.id, reason=reason)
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
        d = self.policy.check_spend(job.source, job.credits_est, committed=self.committed(exclude=job.id))
        if d.action == "block":
            job.state, job.reason = "rejected", "；".join(d.reasons)
            self.emit("job.rejected", job.id, reasons=list(d.reasons))
            return
        if d.action == "approve":
            job.state, job.reason = "awaiting_approval", "；".join(d.reasons)
            job.approval = asyncio.get_running_loop().create_future()
            self.emit("spend.approval", job.id, reasons=list(d.reasons), credits=job.credits_est)
            if not await job.approval:
                job.state, job.reason = "rejected", "你拒绝了"
                self.emit("job.rejected", job.id, reasons=["你拒绝了"])
                return
        # 3) 节奏。判定通过后立刻占位记一次提交（在任何 await 之前），避免两个请求同时通过
        job.state = "waiting_pace"
        while True:
            p = self.policy.check_pace(job.source)
            if p.ok:
                self.policy.record_submission(job.source, job.id)
                break
            job.reason = p.reason
            self.emit("pace.wait", job.id, wait_s=p.wait_s, reason=p.reason, cooling=p.cooling)
            await asyncio.sleep(min(max(p.wait_s, 1), 5))
        # 等节奏期间可能跨了天、改了设置或关了开关：交出前再查一次，只认「拦下」
        final = self.policy.check_spend(job.source, job.credits_est, committed=self.committed(exclude=job.id))
        if final.action == "block":
            job.state, job.reason = "rejected", "；".join(final.reasons)
            self.emit("job.rejected", job.id, reasons=list(final.reasons))
            return
        # 4) 交给 gflow
        job.state = "dispatching"
        if job.tool in SYNC_TOOLS:
            await self._run_sync_tool(job)
            return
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
        if job.source == "app":
            self.app_ids.add(str(task_id))
        self.emit("job.dispatched", job.id, task_id=task_id)

    async def _run_sync_tool(self, job: Job) -> None:
        """超分这类上游同步执行的工具：不进 gflow 队列，这里自己报阶段，并按同一套规则记账。"""
        kind = SYNC_TOOLS[job.tool]
        tid = kind[:2] + ":" + job.id
        job.task_id, job.state = tid, "dispatched"
        base = {"id": tid, "source": "app", "kind": kind, "raw_status": "sync",
                "created_at": now_iso(), "profile": "default", "model": None, "prompt_preview": None,
                "media_ids": [], "error": None}
        self.emit("job.dispatched", job.id, task_id=tid)
        self.hub.publish(Event(type="task.stage", at=now_iso(), task_id=tid,
                               data={"from": "queued", "to": "generating",
                                     "task": {**base, "stage": "generating", "updated_at": now_iso(), "may_have_spent": None}}))
        try:
            res = await self.engine.call(job.tool, job.args, timeout=900)
            data = res.data if isinstance(res.data, dict) else {}
            ok = res.ok and str(data.get("status", "ok")).lower() not in ("error", "fail", "failed")
            err = None if ok else (data.get("error") if isinstance(data.get("error"), dict) else {"type": "gflow-error", "detail": res.text[:200]})
        except EngineError as e:
            ok, err, data = False, {"type": "engine-error", "detail": str(e)[:200]}, {}
        charged = (err or {}).get("charged") if err else None
        task = {**base, "stage": "done" if ok else "failed", "updated_at": now_iso(),
                "may_have_spent": True if ok and job.credits_est else (False if charged == "no" else None), "error": err,
                "result": {k: data.get(k) for k in ("path", "out_file", "file", "media_id") if k in data}}
        ev = Event(type="task.stage", at=now_iso(), task_id=tid, data={"from": "generating", "to": task["stage"], "task": task})
        self.hub.publish(ev)
        self.on_task_event(ev)
        if kind == "character" and task["stage"] == "done":
            self._char_cache.pop(str(job.args.get("project")), None)   # 新角色要马上出现在列表里

    # ----- 快照 -----
    def state(self) -> dict[str, Any]:
        pace, budget = self.policy.pace(), self.policy.budget()
        return {
            "engine": {"running": self.engine.running},
            "auth": self.auth.snapshot(),
            "tasks": [dataclasses.asdict(t) for t in self.watcher.latest()],
            "jobs": [j.public() for j in self.jobs.values() if j.state not in ("undone",)][-50:],
            "pace": {"settings": dataclasses.asdict(pace), "heat": self.policy.heat(),
                     "next": dataclasses.asdict(self.policy.check_pace("app")),
                     "suggestion": self.policy.suggestion()},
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
    app.add_middleware(LocalOnly)

    # 导演助手：本机 ACP / CLI 智能体与模型 API（移植自 sdown）
    from studio.ai.routes import register as register_ai

    register_ai(app, s, studio_home())

    # 界面：仓库里的 app/ 目录（可用 FLOW_STUDIO_APP_DIR 改）。打开 http://127.0.0.1:8780/ 就是工作台
    app_dir = Path(os.environ.get("FLOW_STUDIO_APP_DIR", Path(__file__).resolve().parents[3] / "app"))
    if (app_dir / "index.html").exists():
        from fastapi.staticfiles import StaticFiles

        class _Revalidate(StaticFiles):
            """界面脚本每次都向后端核对（ETag 没变就 304），升级应用后不会用到 WebView 缓存里的旧脚本。"""

            def file_response(self, *a: Any, **k: Any) -> Any:
                resp = super().file_response(*a, **k)
                resp.headers["Cache-Control"] = "no-cache"
                return resp

        app.mount("/app", _Revalidate(directory=app_dir), name="app")

        @app.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(app_dir / "index.html", headers={"Cache-Control": "no-store"})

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

    @app.get("/api/jobs/{job_id}")
    async def job_status(job_id: str) -> dict[str, Any]:
        """一个请求的完整状态：排定/等批准/等节奏/已交给 gflow，以及交出后 gflow 那边的阶段、成片和错误。"""
        job = s.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "没有这个请求（后端重启过的话，请求记录会清空）")
        out = job.public()
        tv = next((t for t in s.watcher.latest() if job.task_id and t.id == job.task_id), None)
        out["task"] = dataclasses.asdict(tv) if tv else None
        if tv and tv.media_ids:
            ids = set(tv.media_ids)
            out["media"] = [{"id": m["id"], "kind": m.get("kind"), "path": m.get("path")}
                            for m in s.media.list(limit=200) if m.get("media_id") in ids and m.get("exists", True)]
        return out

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

    def _settings_payload() -> dict[str, Any]:
        return {
            "pace": dataclasses.asdict(s.policy.pace()),
            "budget": dataclasses.asdict(s.policy.budget()),
            "suggestion": s.policy.suggestion(),
        }

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return _settings_payload()

    @app.put("/api/settings/pace")
    async def put_settings_pace(body: dict[str, Any]) -> dict[str, Any]:
        try:
            s.policy.set_pace(_parse_pace_settings(body))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        s.emit("engine.status", settings_changed=True)
        return _settings_payload()

    @app.put("/api/settings/budget")
    async def put_settings_budget(body: dict[str, Any]) -> dict[str, Any]:
        try:
            s.policy.set_budget(_parse_budget_settings(body))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        s.emit("engine.status", settings_changed=True)
        return _settings_payload()

    @app.post("/api/settings/plan")
    async def post_settings_plan(body: dict[str, Any]) -> dict[str, Any]:
        plan = body.get("plan")
        if not isinstance(plan, str):
            raise HTTPException(422, "请提供会员档位 plan")
        try:
            s.policy.set_plan(cast(Plan, plan))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        s.emit("engine.status", settings_changed=True)
        return _settings_payload()

    @app.post("/api/quote")
    async def quote(body: QuoteIn) -> dict[str, Any]:
        return await s.quoter.quote(body.kind, body.args)

    @app.get("/api/auth")
    async def auth_status(refresh: bool = False) -> dict[str, Any]:
        return await s.auth.status(refresh=refresh)

    @app.post("/api/auth/login")
    async def auth_login() -> dict[str, Any]:
        try:
            return await s.auth.login()
        except OSError as e:
            raise HTTPException(500, f"gflow 没能运行：{e}") from None

    @app.post("/api/auth/cancel")
    async def auth_cancel() -> dict[str, Any]:
        await s.auth.cancel_login()
        return s.auth.snapshot()

    @app.get("/api/credits")
    async def credits(refresh: bool = False) -> dict[str, Any]:
        return await s.credits(refresh=refresh)

    @app.get("/api/media")
    async def media_list(limit: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        if limit is None or limit == "":
            parsed_limit = 200
        else:
            try:
                parsed_limit = int(limit)
            except ValueError:
                raise HTTPException(422, "limit 必须是整数") from None
        return s.media.list(limit=parsed_limit, kind=kind)

    @app.get("/api/media/{asset_id}/file")
    async def media_file(asset_id: str) -> FileResponse:
        path = s.media.file_path(asset_id)
        if path is None:
            raise HTTPException(404, "找不到这个作品的本地文件")
        return FileResponse(path)

    @app.get("/api/media/{asset_id}/thumb")
    async def media_thumb(asset_id: str, w: int = 480) -> FileResponse:
        path = await s.media.thumb(asset_id, width=w)
        if path is None:
            raise HTTPException(404, "无法生成缩略图")
        return FileResponse(path, media_type="image/jpeg")

    @app.post("/api/media/{asset_id}/frame")
    async def media_frame(asset_id: str, at: str = "last") -> dict[str, Any]:
        """从作品里抓一帧（last 或秒数），存成本地 PNG，返回路径（给图生视频用）和预览地址。"""
        src = s.media.file_path(asset_id)
        if src is None:
            raise HTTPException(404, "没有这个作品的本地文件")
        try:
            out = await s.frames.grab(src, asset_id, at)
        except FrameError as e:
            raise HTTPException(422, str(e)) from None
        return {"path": str(out), "url": f"/api/frames/{out.name}", "at": at}

    # ---------- 从访达拖进来的文件 ----------
    UPLOAD_EXT = {".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
                  ".mp4": "video", ".mov": "video", ".m4v": "video", ".webm": "video"}
    UPLOAD_MAX = 500 * 1024 * 1024

    @app.post("/api/uploads")
    async def upload(request: Request, name: str, frame: str | None = None) -> dict[str, Any]:
        """浏览器直接发文件内容（不走表单）。存到工作台自己的目录；视频可顺手抓一帧（last 或秒数）当首帧。"""
        ext = Path(name).suffix.lower()
        if ext not in UPLOAD_EXT:
            raise HTTPException(415, "只收图片（png/jpg/webp）和视频（mp4/mov/m4v/webm）")
        up_dir = studio_home() / "uploads"
        up_dir.mkdir(parents=True, exist_ok=True)
        fname = uuid.uuid4().hex[:16] + ext
        dst = up_dir / fname
        size = 0
        with dst.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > UPLOAD_MAX:
                    f.close()
                    dst.unlink(missing_ok=True)
                    raise HTTPException(413, "文件超过 500 MB")
                f.write(chunk)
        if size == 0:
            dst.unlink(missing_ok=True)
            raise HTTPException(400, "文件是空的")
        out: dict[str, Any] = {"path": str(dst), "url": f"/api/uploads/{fname}", "kind": UPLOAD_EXT[ext], "name": name}
        if UPLOAD_EXT[ext] == "video" and frame:
            try:
                fr = await s.frames.grab(dst, "up_" + fname.split(".")[0], frame)
            except FrameError as e:
                raise HTTPException(422, str(e)) from None
            out["frame"] = {"path": str(fr), "url": f"/api/frames/{fr.name}"}
        return out

    @app.get("/api/uploads/{fname}")
    async def upload_file(fname: str) -> FileResponse:
        up_dir = (studio_home() / "uploads").resolve()
        p = (up_dir / fname).resolve()
        if p.parent != up_dir or not p.is_file():
            raise HTTPException(404, "没有这个文件")
        return FileResponse(p)

    # ---------- 收进 Flow 废纸篓 / 恢复（上游注明不扣点、可恢复） ----------
    @app.post("/api/media/{asset_id}/trash")
    async def trash(asset_id: str) -> dict[str, Any]:
        item = next((m for m in s.media.list(limit=1000) if m["id"] == asset_id), None)
        if item is None or asset_id.startswith("d_"):
            raise HTTPException(404, "没有这个作品，或它不是 Flow 上的原片")
        args = {"media_id": item["media_id"], "confirm": True}
        if item.get("project_id"):
            args["project_id"] = item["project_id"]
        try:
            res = await s.engine.call("gflow_media_trash", args, timeout=180)
        except EngineError as e:
            raise HTTPException(502, str(e)[:200]) from None
        data = res.data if isinstance(res.data, dict) else {}
        if not res.ok or data.get("status") != "trashed":
            err = data.get("error") if isinstance(data.get("error"), dict) else {}
            raise HTTPException(502, str(err.get("detail") or res.text or "Flow 没有确认收进废纸篓")[:200])
        s.hidden.add(asset_id)
        return {"ok": True, "asset_id": asset_id}

    @app.post("/api/media/{asset_id}/restore")
    async def restore(asset_id: str) -> dict[str, Any]:
        item = next((m for m in s.media.list(limit=1000, include_hidden=True) if m["id"] == asset_id), None)
        if item is None:
            raise HTTPException(404, "没有这个作品")
        args = {"media_id": item["media_id"]}
        if item.get("project_id"):
            args["project_id"] = item["project_id"]
        try:
            res = await s.engine.call("gflow_media_restore", args, timeout=180)
        except EngineError as e:
            raise HTTPException(502, str(e)[:200]) from None
        data = res.data if isinstance(res.data, dict) else {}
        if not res.ok or data.get("status") != "restored":
            err = data.get("error") if isinstance(data.get("error"), dict) else {}
            raise HTTPException(502, str(err.get("detail") or res.text or "Flow 没有确认恢复")[:200])
        s.hidden.discard(asset_id)
        return {"ok": True, "asset_id": asset_id}

    @app.get("/api/projects")
    async def projects() -> list[dict[str, Any]]:
        return s.projects.list()

    @app.get("/api/characters")
    async def characters(project: str, refresh: bool = False) -> dict[str, Any]:
        """项目里的角色（上游读取不扣点，但会驱动浏览器），缓存 5 分钟。"""
        hit = s._char_cache.get(project)
        if hit and not refresh and time.time() - hit[0] < CHAR_CACHE_S:
            return {**hit[1], "cached": True}
        try:
            res = await s.engine.call("gflow_character_list", {"project": project}, timeout=300)
        except EngineError as e:
            return {"items": [], "error": {"type": "engine-error", "detail": str(e)[:200]}}
        data = res.data if isinstance(res.data, dict) else {}
        if not res.ok or data.get("status") not in (None, "ok"):
            err = data.get("error") if isinstance(data.get("error"), dict) else {"type": "gflow-error", "detail": res.text[:200]}
            return {"items": [], "error": {"type": err.get("type"), "detail": err.get("detail")}}
        items = [{"id": c.get("entity_id"), "name": c.get("display_name") or c.get("name"), "voice": c.get("voice"),
                  "thumbnail_media_id": c.get("thumbnail_media_id"), "raw": c} for c in data.get("characters", [])]
        out = {"items": items}
        s._char_cache[project] = (time.time(), out)
        return out

    @app.get("/api/frames/{name}")
    async def frame_file(name: str) -> FileResponse:
        p = s.frames.path_for(name)
        if p is None:
            raise HTTPException(404, "没有这一帧")
        return FileResponse(p, media_type="image/png")

    return app
