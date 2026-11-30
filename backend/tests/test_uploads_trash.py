"""访达拖入（上传）和两版对比里的「收进废纸篓 / 恢复」。不联网、不扣点。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from studio.api import HiddenSet, Studio, create_app
from studio.engine import ToolResult
from studio.policy import Policy
from studio.policy_store import PolicyStore


class RecEngine:
    running = True

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def version(self) -> str:
        return "0.109.0"

    async def call(self, tool: str, args: dict[str, Any] | None = None, **_: Any) -> ToolResult:
        self.calls.append((tool, args or {}))
        if self.fail:
            return ToolResult(ok=False, data={"status": "error", "error": {"detail": "not found on Flow"}}, text="")
        # 上游 services/media_trash.py：成功时 status 为 trashed / restored
        return ToolResult(ok=True, data={"status": "trashed" if tool == "gflow_media_trash" else "restored", "charged": "no"}, text="")


class NoReader:
    def snapshot(self, limit: int = 200):
        return []

    def close(self) -> None: ...


class FakeMedia:
    hidden: Any = ()

    def __init__(self) -> None:
        self.items = [
            {"id": "a1", "media_id": "M1", "project_id": "P1", "kind": "video"},
            {"id": "a2", "media_id": "M2", "project_id": None, "kind": "video"},
            {"id": "d_x", "media_id": "M1", "project_id": "P1", "kind": "video", "parent_id": "a1"},
        ]

    def list(self, limit: int = 200, kind: str | None = None, include_hidden: bool = False):
        if include_hidden:
            return list(self.items)
        return [i for i in self.items if i["id"] not in self.hidden and i.get("parent_id") not in self.hidden]


def make(fail: bool = False) -> tuple[TestClient, Studio]:
    s = Studio(engine=RecEngine(fail), policy=Policy(PolicyStore(":memory:")), reader=NoReader(),  # type: ignore[arg-type]
               media=FakeMedia(), start_engine=False)  # type: ignore[arg-type]
    return TestClient(create_app(s)), s


def test_upload_image_saves_under_studio_home(tmp_path):
    c, _ = make()
    r = c.post("/api/uploads", params={"name": "猫.PNG"}, content=b"\x89PNG fake")
    assert r.status_code == 200, r.text
    body = r.json()
    p = Path(body["path"])
    assert body["kind"] == "image" and p.read_bytes() == b"\x89PNG fake"
    assert p.parent.name == "uploads" and p.suffix == ".png"
    assert c.get(body["url"]).content == b"\x89PNG fake"


def test_upload_rejects_bad_type_and_empty():
    c, _ = make()
    assert c.post("/api/uploads", params={"name": "x.exe"}, content=b"MZ").status_code == 415
    assert c.post("/api/uploads", params={"name": "x.png"}, content=b"").status_code == 400


def test_upload_file_route_blocks_traversal():
    c, _ = make()
    assert c.get("/api/uploads/..%2Fstudio.db").status_code == 404
    assert c.get("/api/uploads/nope.png").status_code == 404


def test_upload_video_grabs_frame(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("没有 ffmpeg")
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:d=2", "-pix_fmt", "yuv420p", str(clip)], check=True)
    c, _ = make()
    r = c.post("/api/uploads", params={"name": "clip.mov", "frame": "last"}, content=clip.read_bytes())
    assert r.status_code == 200, r.text
    fr = r.json()["frame"]
    assert Path(fr["path"]).is_file() and c.get(fr["url"]).status_code == 200


def test_trash_calls_upstream_with_confirm_and_hides():
    c, s = make()
    r = c.post("/api/media/a1/trash")
    assert r.status_code == 200, r.text
    assert s.engine.calls == [("gflow_media_trash", {"media_id": "M1", "confirm": True, "project_id": "P1"})]
    ids = {m["id"] for m in s.media.list()}
    assert "a1" not in ids and "d_x" not in ids and "a2" in ids   # 派生的 720p 一起藏
    r = c.post("/api/media/a1/restore")
    assert r.status_code == 200
    assert s.engine.calls[-1] == ("gflow_media_restore", {"media_id": "M1", "project_id": "P1"})
    assert {m["id"] for m in s.media.list()} == {"a1", "a2", "d_x"}


def test_trash_refuses_derived_and_unknown():
    c, s = make()
    assert c.post("/api/media/d_x/trash").status_code == 404
    assert c.post("/api/media/zzz/trash").status_code == 404
    assert s.engine.calls == []


def test_trash_upstream_failure_keeps_visible():
    c, s = make(fail=True)
    r = c.post("/api/media/a2/trash")
    assert r.status_code == 502 and "not found" in r.json()["detail"]
    assert "a2" in {m["id"] for m in s.media.list()}


def test_hidden_set_persists(tmp_path):
    p = tmp_path / "h.json"
    h = HiddenSet(p)
    h.add("x")
    assert "x" in HiddenSet(p)
    h.discard("x")
    assert "x" not in HiddenSet(p)


def test_app_task_ids_survive_restart(tmp_path):
    from studio.api import IdSet
    p = tmp_path / "app_tasks.json"
    a = IdSet(p, limit=3)
    for x in ["t1", "t2", "t3", "t4"]:
        a.add(x)
    b = IdSet(p, limit=3)
    assert list(b) == ["t2", "t3", "t4"] and "t1" not in b


async def test_dispatched_job_is_remembered_as_app(monkeypatch):
    import asyncio

    import studio.api as api
    from studio.api import GenerateIn

    monkeypatch.setattr(api, "UNDO_WINDOW_S", 0.01)

    class QueueEngine(RecEngine):
        async def call(self, tool, args=None, **_):
            return ToolResult(ok=True, data={"status": "pending", "task_id": "q-123"}, text="")

    s = Studio(engine=QueueEngine(), policy=Policy(PolicyStore(":memory:")), reader=NoReader(),  # type: ignore[arg-type]
               media=FakeMedia(), start_engine=False)  # type: ignore[arg-type]
    job = s.submit(GenerateIn(kind="image", args={"prompt": "x"}, credits_est=0))
    for _ in range(200):
        if job.state in ("dispatched", "error"):
            break
        await asyncio.sleep(0.01)
    for t in list(s._bg):
        t.cancel()
    assert job.state == "dispatched"
    # 重启后（新的 Studio 实例）仍然知道这是工作台发起的
    s2 = Studio(engine=RecEngine(), policy=Policy(PolicyStore(":memory:")), reader=NoReader(),  # type: ignore[arg-type]
                media=FakeMedia(), start_engine=False)  # type: ignore[arg-type]
    assert "q-123" in s2._app_task_ids()


def test_rejects_foreign_host_and_cross_site_writes():
    c, s = make()
    # DNS 重绑定：外站域名解析到本机
    assert c.get("/api/state", headers={"host": "evil.example:8780"}).status_code == 403
    # 别的网站偷偷 POST
    assert c.post("/api/media/a1/trash", headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/media/a1/trash", headers={"origin": "null"}).status_code == 403
    assert c.post("/api/media/a1/trash", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert s.engine.calls == []
    # 本机页面、Mac 应用、CLI（不带 Origin）照常可用
    assert c.post("/api/media/a1/trash", headers={"origin": "http://127.0.0.1:8780"}).status_code == 200
    assert c.post("/api/media/a1/restore", headers={"origin": "tauri://localhost"}).status_code == 200
    assert c.post("/api/media/a1/trash").status_code == 200
    assert c.get("/api/state", headers={"host": "127.0.0.1:8780"}).status_code == 200
    assert c.get("/api/state", headers={"host": "localhost"}).status_code == 200
