"""API 流水线测试：用假引擎、假数据库，不联网、不扣点。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import studio.api as api
from studio.api import GenerateIn, Studio
from studio.engine import ToolResult
from studio.policy import BudgetSettings, Policy
from studio.policy_store import PolicyStore


class FakeEngine:
    running = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def version(self) -> str:
        return "0.109.0"

    async def call(self, tool: str, args: dict[str, Any] | None = None, **_: Any) -> ToolResult:
        self.calls.append((tool, args or {}))
        return ToolResult(ok=True, data={"status": "pending", "task_id": f"t{len(self.calls)}"}, text="")


class FakeReader:
    def snapshot(self, limit: int = 200):
        return []

    def close(self) -> None: ...


@pytest.fixture
async def studio(monkeypatch):
    monkeypatch.setattr(api, "UNDO_WINDOW_S", 0.05)
    pol = Policy(PolicyStore(":memory:"))
    s = Studio(engine=FakeEngine(), policy=pol, reader=FakeReader(), start_engine=False)  # type: ignore[arg-type]
    yield s
    # 收尾：取消还在等节奏或等批准的后台请求，免得拖住下一个测试
    for t in list(s._bg):
        t.cancel()
    await asyncio.gather(*s._bg, return_exceptions=True)


async def _settle(s: Studio, job_id: str, states: set[str], timeout: float = 2.0) -> str:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if s.jobs[job_id].state in states:
            return s.jobs[job_id].state
        await asyncio.sleep(0.01)
    return s.jobs[job_id].state


async def test_dispatch_after_undo_window_uses_wait_false(studio):
    job = studio.submit(GenerateIn(kind="video", args={"prompt": "x"}, credits_est=8))
    assert job.state == "scheduled"
    assert await _settle(studio, job.id, {"dispatched"}) == "dispatched"
    tool, args = studio.engine.calls[0]
    assert tool == "gflow_generate_video" and args["wait"] is False
    assert job.task_id == "t1"


async def test_undo_within_window_never_dispatches(studio):
    job = studio.submit(GenerateIn(args={"prompt": "x"}, credits_est=8))
    studio.undo(job.id)
    await asyncio.sleep(0.15)
    assert job.state == "undone" and studio.engine.calls == []


async def test_over_daily_cap_needs_approval_and_deny_stops(studio):
    studio.policy.set_budget(BudgetSettings(daily_cap=10))
    job = studio.submit(GenerateIn(args={"prompt": "x"}, credits_est=20))
    assert await _settle(studio, job.id, {"awaiting_approval"}) == "awaiting_approval"
    studio.decide(job.id, False)
    assert await _settle(studio, job.id, {"rejected"}) == "rejected"
    assert studio.engine.calls == []


async def test_over_daily_cap_block_mode(studio):
    studio.policy.set_budget(BudgetSettings(daily_cap=10, over_daily="block"))
    job = studio.submit(GenerateIn(args={"prompt": "x"}, credits_est=20))
    assert await _settle(studio, job.id, {"rejected"}) == "rejected"
    assert studio.engine.calls == []


async def test_approve_then_dispatch(studio):
    studio.policy.set_budget(BudgetSettings(daily_cap=10))
    job = studio.submit(GenerateIn(args={"prompt": "x"}, credits_est=20))
    await _settle(studio, job.id, {"awaiting_approval"})
    studio.decide(job.id, True)
    assert await _settle(studio, job.id, {"dispatched"}) == "dispatched"


async def test_second_submit_waits_for_pace(studio):
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=1))
    await _settle(studio, a.id, {"dispatched"})
    b = studio.submit(GenerateIn(args={"prompt": "b"}, credits_est=1))
    assert await _settle(studio, b.id, {"waiting_pace"}) == "waiting_pace"
    assert len(studio.engine.calls) == 1


# ---------- 审查后补的：积分安全 ----------
from studio.models import Event  # noqa: E402


def _ev(type_: str, task_id: str, **task: Any) -> Event:
    return Event(type=type_, at="2026-11-30T00:00:00Z", task_id=task_id, data={"task": {"id": task_id, **task}})


async def test_inflight_credits_count_toward_daily_cap(studio):
    """两个请求同时在途：第二个要把第一个的点数算进每日上限。"""
    studio.policy.set_budget(BudgetSettings(daily_cap=30))
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=20))
    await _settle(studio, a.id, {"dispatched"})
    b = studio.submit(GenerateIn(args={"prompt": "b"}, credits_est=20))
    assert await _settle(studio, b.id, {"awaiting_approval"}) == "awaiting_approval"


async def test_concurrent_submits_do_not_both_pass_pace(studio):
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=1))
    b = studio.submit(GenerateIn(args={"prompt": "b"}, credits_est=1))
    await asyncio.sleep(0.3)
    assert len(studio.engine.calls) == 1
    assert {a.state, b.state} == {"dispatched", "waiting_pace"}


async def test_spend_recorded_when_first_seen_already_done(studio):
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=8))
    await _settle(studio, a.id, {"dispatched"})
    studio.on_task_event(_ev("task.created", a.task_id, stage="done", may_have_spent=True))
    assert studio.policy.today_spent() == 8
    studio.on_task_event(_ev("task.stage", a.task_id, stage="done", may_have_spent=True))
    assert studio.policy.today_spent() == 8          # 不重复记账
    assert studio.committed() == 0                   # 已结算，不再算在途


async def test_failed_after_submit_is_recorded_conservatively(studio):
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=8))
    await _settle(studio, a.id, {"dispatched"})
    studio.on_task_event(_ev("task.stage", a.task_id, stage="unknown", may_have_spent=None))
    assert studio.policy.today_spent() == 8


async def test_failed_before_submit_is_not_charged(studio):
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=8))
    await _settle(studio, a.id, {"dispatched"})
    studio.on_task_event(_ev("task.stage", a.task_id, stage="failed", may_have_spent=False))
    assert studio.policy.today_spent() == 0 and studio.committed() == 0


async def test_waf_rejection_starts_cooldown(studio):
    studio.on_task_event(_ev("task.stage", "x", stage="failed", may_have_spent=False,
                             error={"type": "https://gflow-cli.dev/errors/waf-rejection", "detail": "403"}))
    assert studio.policy.check_pace("app").cooling
    studio.policy.end_cooldown()
    studio.on_task_event(_ev("task.stage", "y", stage="failed", error={"type": "https://gflow-cli.dev/errors/bad-input"}))
    assert not studio.policy.check_pace("app").cooling


async def test_dispatched_event_carries_task_id(studio):
    """界面靠 job.dispatched 事件把请求和 gflow 任务对上号；事件必须真的发出且带 task_id。"""
    q = studio.hub.subscribe()
    job = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=1))
    await _settle(studio, job.id, {"dispatched"})
    seen = []
    while not q.empty():
        seen.append(q.get_nowait())
    ev = next(e for e in seen if e.type == "job.dispatched")
    assert ev.task_id == job.id and ev.data["task_id"] == job.task_id


async def test_failure_marked_not_charged_is_not_recorded(studio):
    """gflow 在失败记录里写明 charged=no（如 Flow 拒收上传）时，不记账，即使检查点说可能扣过。"""
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=4))
    await _settle(studio, a.id, {"dispatched"})
    studio.on_task_event(_ev("task.stage", a.task_id, stage="failed", may_have_spent=True,
                             error={"type": "https://gflow-cli.dev/errors/media-upload-rejected", "detail": "x", "charged": "no"}))
    assert studio.policy.today_spent() == 0


async def test_upload_flake_is_retried_once(studio):
    q = studio.hub.subscribe()
    a = studio.submit(GenerateIn(args={"prompt": "a", "mode": "i2v"}, credits_est=4))
    await _settle(studio, a.id, {"dispatched"})
    flake = {"type": "https://gflow-cli.dev/errors/media-upload-rejected", "charged": "no",
             "detail": "migrated host: no maseQ reply within 60s of choosing the file — the request left the page and Flow did not answer in time"}
    studio.on_task_event(_ev("task.stage", a.task_id, stage="failed", may_have_spent=True, error=flake))
    retry = next(j for j in studio.jobs.values() if j.retry_of == a.id)
    assert retry.retries == 1 and retry.args == a.args
    seen = []
    while not q.empty():
        seen.append(q.get_nowait())
    assert any(e.type == "job.retry" and e.data["retry_of"] == a.id for e in seen)
    assert studio.policy.today_spent() == 0                      # 明确未扣点：不记账
    # 重试也失败：不再重试
    await _settle(studio, retry.id, {"dispatched", "waiting_pace"}, timeout=1)
    retry.task_id = retry.task_id or "t-retry"
    studio.on_task_event(_ev("task.stage", retry.task_id, stage="failed", error=flake))
    assert sum(1 for j in studio.jobs.values() if j.retry_of) == 1


async def test_terms_dialog_is_not_retried(studio):
    a = studio.submit(GenerateIn(args={"prompt": "a"}, credits_est=4))
    await _settle(studio, a.id, {"dispatched"})
    studio.on_task_event(_ev("task.stage", a.task_id, stage="failed", error={
        "type": "https://gflow-cli.dev/errors/media-upload-rejected", "charged": "no",
        "detail": "a dialog opened after the file was chosen and no maseQ request left the page"}))
    assert not any(j.retry_of for j in studio.jobs.values())
