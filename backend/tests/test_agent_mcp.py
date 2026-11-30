"""给 Agent 用的 studio mcp：经工作台接口生成，按 Agent 规则过预算与批准。不联网、不扣点。"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import httpx
import pytest

import studio.api as api
from studio.agent_mcp import NOT_RUNNING, StudioClient, build_server
from studio.api import Studio, create_app
from studio.engine import ToolResult
from studio.policy import Policy
from studio.policy_store import PolicyStore


class QueueEngine:
    running = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def version(self) -> str:
        return "0.109.0"

    async def call(self, tool: str, args: dict[str, Any] | None = None, **_: Any) -> ToolResult:
        self.calls.append((tool, args or {}))
        return ToolResult(ok=True, data={"status": "pending", "task_id": f"q-{len(self.calls)}"}, text="")


class NoReader:
    def snapshot(self, limit: int = 200):
        return []

    def close(self) -> None: ...


class Quoter:
    def __init__(self, credits: int = 24) -> None:
        self.credits, self.calls = credits, []

    async def quote(self, kind: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((kind, args))
        return {"credits": self.credits, "source": "flow"}

    async def balance(self, *, refresh: bool = False) -> dict[str, Any]:
        return {"credits": 25000, "source": "cache"}


@pytest.fixture
async def env(monkeypatch):
    monkeypatch.setattr(api, "UNDO_WINDOW_S", 0.01)
    policy = Policy(PolicyStore(":memory:"))
    s = Studio(engine=QueueEngine(), policy=policy, reader=NoReader(), quoter=Quoter(),  # type: ignore[arg-type]
               start_engine=False)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s)), base_url="http://127.0.0.1:8780")
    yield s, StudioClient(http, poll_s=0.02)
    for t in list(s._bg):
        t.cancel()
    await http.aclose()


def set_budget(s: Studio, **kw: Any) -> None:
    s.policy.set_budget(dataclasses.replace(s.policy.budget(), **kw))


async def settle(c: StudioClient, job_id: str, states: set[str]) -> dict[str, Any]:
    for _ in range(200):
        j = await c.job(job_id)
        if j["state"] in states:
            return j
        await asyncio.sleep(0.01)
    return j


async def test_agent_blocked_when_agent_spend_disabled(env):
    s, c = env
    set_budget(s, agent_spend_allowed=False)
    j = await c.generate("video", {"prompt": "fox", "mode": "t2v"}, 4, wait=True, timeout_s=5)
    assert j["state"] == "rejected" and "Agent" in (j["reason"] or "")
    assert s.engine.calls == []


async def test_agent_under_threshold_is_dispatched_with_quote_and_cap(env):
    s, c = env
    set_budget(s, agent_spend_allowed=True, approve_over=30)
    s.quoter.credits = 4
    j = await c.generate("video", {"prompt": "fox", "mode": "t2v"}, None, wait=False, timeout_s=5)
    j = await settle(c, j["job_id"], {"dispatched"})
    assert j["state"] == "dispatched"
    assert s.quoter.calls and s.quoter.calls[0][0] == "video"          # 没给预估就先零扣点核价
    tool, args = s.engine.calls[0]
    assert tool == "gflow_generate_video" and args["max_credits"] == 4  # Flow 报价更高就不提交
    job = s.jobs[j["job_id"]]
    assert job.source == "mcp" and job.task_id not in s.app_ids        # 不算成工作台自己的任务
    assert job.task_id not in s._app_task_ids()                          # 任务流里显示为 Agent，不是工作台


async def test_agent_over_threshold_waits_for_approval(env):
    s, c = env
    set_budget(s, agent_spend_allowed=True, approve_over=30)
    j = await c.generate("video", {"prompt": "fox"}, 40, wait=False, timeout_s=5)
    j = await settle(c, j["job_id"], {"awaiting_approval"})
    assert j["state"] == "awaiting_approval" and s.engine.calls == []
    await c._req("POST", f"/api/jobs/{j['job_id']}/decision", params={"approve": "true"})
    j = await settle(c, j["job_id"], {"dispatched"})
    assert j["state"] == "dispatched"


async def test_same_spend_from_app_needs_no_approval(env):
    """同样 40 点，工作台界面发起不受 Agent 门槛约束（默认 apply_to_app=False）。"""
    s, c = env
    set_budget(s, agent_spend_allowed=False, approve_over=30)
    r = await c._req("POST", "/api/generate", json={"kind": "video", "args": {"prompt": "x"}, "credits_est": 40})
    j = await settle(c, r["id"], {"dispatched"})
    assert j["state"] == "dispatched"


async def test_scheduled_event_says_who_asked(env):
    s, c = env
    set_budget(s, agent_spend_allowed=True)
    q = s.hub.subscribe()
    await c.generate("image", {"prompt": "cat"}, 0, wait=False, timeout_s=5)
    ev = await asyncio.wait_for(q.get(), 1)
    assert ev.type == "job.scheduled" and ev.data["source"] == "mcp" and ev.data["label"] == "cat"


async def test_server_exposes_tools(env):
    _, c = env
    names = {t.name for t in await build_server(c).list_tools()}
    assert {"flow_status", "flow_quote", "flow_generate_video", "flow_generate_image",
            "flow_job", "flow_media", "flow_grab_frame"} <= names


async def test_status_reads_limits(env):
    s, c = env
    set_budget(s, agent_spend_allowed=False, daily_cap=500)
    st = await c.status()
    assert st["agent_spend_allowed"] is False and st["daily_cap"] == 500 and st["balance"] == 25000


async def test_not_running_message():
    c = StudioClient(httpx.AsyncClient(base_url="http://127.0.0.1:9", trust_env=False))
    with pytest.raises(RuntimeError) as e:
        await c.status()
    assert str(e.value) == NOT_RUNNING


async def test_decision_endpoint_returns_ok_while_job_holds_future(env):
    """回归：批准接口曾因深拷贝 Future 返回 500。"""
    s, c = env
    set_budget(s, agent_spend_allowed=True, approve_over=30)
    j = await c.generate("video", {"prompt": "fox"}, 40, wait=False, timeout_s=5)
    await settle(c, j["job_id"], {"awaiting_approval"})
    r = await c.http.post(f"/api/jobs/{j['job_id']}/decision", params={"approve": "false"})
    assert r.status_code == 200 and r.json()["id"] == j["job_id"]
    j = await settle(c, j["job_id"], {"rejected"})
    assert j["state"] == "rejected" and j["reason"] == "你拒绝了"
