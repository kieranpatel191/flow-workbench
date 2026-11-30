"""项目分组与角色：只读项目列表、角色列表缓存、新建角色走流水线。不联网、不扣点。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import studio.api as api
from studio.api import GenerateIn, Studio, create_app
from studio.engine import ToolResult
from studio.policy import Policy
from studio.policy_store import PolicyStore
from studio.projects import ProjectsReader


@pytest.fixture
def gdb(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "gflow"))
    from gflow_cli.config import get_settings
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
    db = tmp_path / "gflow" / "gflow.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    with DataStore.open(db) as store:
        DataRepository(store).upsert_profile("default", tmp_path / "p")
        c = store.conn
        c.execute("INSERT INTO projects(id, profile_name, flow_project_id, title, source, created_at) VALUES('p1','default','proj-A','狐狸短片','generated','2026-11-30T00:00:00Z')")
        rows = [("o1", "proj-A", "succeeded", "2026-11-30T01:00:00Z"), ("o2", "proj-A", "succeeded", "2026-11-30T03:00:00Z"),
                ("o3", "proj-A", "failed", "2026-11-30T04:00:00Z"), ("o4", "proj-B", "succeeded", "2026-11-30T02:00:00Z")]
        for oid, pid, st, t in rows:
            c.execute("INSERT INTO operations(id, profile_name, flow_project_id, command, mode, status, started_at, completed_at, prompt_redacted) "
                      "VALUES(?,?,?,?,?,?,?,?,0)", (oid, "default", pid, "video t2v", "t2v", st, t, t))
        c.commit()
    return db


def test_projects_count_title_and_order(gdb):
    ps = ProjectsReader(gdb).list()
    assert [p["id"] for p in ps] == ["proj-A", "proj-B"]
    assert ps[0]["title"] == "狐狸短片" and ps[0]["count"] == 2      # 失败的不算
    assert ps[1]["title"] == "未命名项目" and ps[1]["count"] == 1


def test_projects_missing_db(tmp_path):
    assert ProjectsReader(tmp_path / "none.db").list() == []


class CharEngine:
    running = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = False

    async def start(self): ...
    async def stop(self): ...
    async def version(self): return "0.109.0"
    async def models(self): return {}

    async def call(self, tool, args=None, **_):
        self.calls.append((tool, args or {}))
        if self.fail:
            return ToolResult(ok=False, data={"status": "error", "error": {"type": "x/not-logged-in", "detail": "登录过期"}}, text="")
        if tool == "gflow_character_list":
            return ToolResult(ok=True, data={"status": "ok", "characters": [{"entity_id": "e1", "display_name": "伊万", "voice": "Puck"}]}, text="")
        if tool == "gflow_character_create":
            return ToolResult(ok=True, data={"status": "ok", "character": {"entity_id": "e2", "name": args["name"]}}, text="")
        return ToolResult(ok=True, data={}, text="")


class NoReader:
    def snapshot(self, limit=200): return []
    def close(self): ...


@pytest.fixture
def studio(monkeypatch):
    monkeypatch.setattr(api, "UNDO_WINDOW_S", 0.02)
    return Studio(engine=CharEngine(), policy=Policy(PolicyStore(":memory:")), reader=NoReader(), start_engine=False)  # type: ignore[arg-type]


def test_character_list_mapping_cache_and_refresh(studio):
    with TestClient(create_app(studio)) as c:
        r = c.get("/api/characters", params={"project": "proj-A"}).json()
        assert r["items"][0] == {**r["items"][0], "id": "e1", "name": "伊万", "voice": "Puck"}
        assert c.get("/api/characters", params={"project": "proj-A"}).json().get("cached") is True
        c.get("/api/characters", params={"project": "proj-A", "refresh": "true"})
    assert [t for t, _ in studio.engine.calls].count("gflow_character_list") == 2


def test_character_list_error_is_not_500(studio):
    studio.engine.fail = True
    with TestClient(create_app(studio)) as c:
        r = c.get("/api/characters", params={"project": "proj-A"})
    assert r.status_code == 200 and r.json()["items"] == [] and r.json()["error"]["detail"] == "登录过期"


async def test_create_character_goes_through_pipeline_and_clears_cache(studio):
    studio._char_cache["proj-A"] = (1e18, {"items": []})
    q = studio.hub.subscribe()
    job = studio.submit(GenerateIn(kind="character", args={"project": "proj-A", "name": "安娜", "image": "/x.png"}, credits_est=0))
    stages = []
    for _ in range(40):
        ev = await asyncio.wait_for(q.get(), 2)
        if ev.type == "task.stage":
            stages.append(ev.data["to"])
            if ev.data["to"] in ("done", "failed"):
                break
    assert stages[-1] == "done" and job.task_id.startswith("ch:")
    tool, args = [c for c in studio.engine.calls if c[0] == "gflow_character_create"][0]
    assert args == {"project": "proj-A", "name": "安娜", "image": "/x.png"}      # 同步工具不加 wait
    assert "proj-A" not in studio._char_cache
