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
def studio(monkeypatch):
    monkeypatch.setattr(api, "UNDO_WINDOW_S", 0.05)
    pol = Policy(PolicyStore(":memory:"))
    s = Studio(engine=FakeEngine(), policy=pol, reader=FakeReader(), start_engine=False)  # type: ignore[arg-type]
    return s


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
