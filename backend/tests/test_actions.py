"""详情里的真实操作：延长、超分、抓帧。不联网、不扣点。"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import studio.api as api
from studio.api import GenerateIn, Studio
from studio.engine import ToolResult
from studio.frames import FrameError, Frames
from studio.policy import Policy
from studio.policy_store import PolicyStore
from studio.quote import _build_video_cmd


def test_extend_quote_cmd_is_zero_cap():
    cmd, err = _build_video_cmd({"mode": "extend", "source": "abc-uuid", "prompt": "she turns", "duration": 6, "max_credits": 99})
    assert err is None
    assert cmd[2:5] == ["extend", "abc-uuid", "she turns"]
    assert cmd[cmd.index("--max-credits") + 1] == "0" and cmd.count("--max-credits") == 1
    assert "99" not in cmd and cmd[cmd.index("--duration") + 1] == "6"
    # 跳过确认只允许和零上限一起出现
    assert "--yes" in cmd and cmd[cmd.index("--max-credits") + 1] == "0"


def test_extend_quote_needs_source():
    cmd, err = _build_video_cmd({"mode": "extend", "prompt": "x"})
    assert cmd is None and "延长" in err


@pytest.fixture
def clip(tmp_path) -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("没有 ffmpeg")
    out = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:d=2", "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


async def test_grab_last_and_timed_frame(tmp_path, clip):
    f = Frames(tmp_path / "frames")
    last = await f.grab(clip, "asset1", "last")
    mid = await f.grab(clip, "asset1", "1.2")
    assert last.is_file() and mid.is_file() and last != mid
    assert f.path_for(last.name) == last.resolve()
    assert f.path_for("../x.png") is None and f.path_for("nope.png") is None
    with pytest.raises(FrameError):
        await f.grab(clip, "asset1", "abc")


class SyncEngine:
    running = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self): ...
    async def stop(self): ...
    async def call(self, tool, args=None, **_):
        self.calls.append((tool, args or {}))
        await asyncio.sleep(0.01)
        if tool == "gflow_upscale_video":
            return ToolResult(ok=True, data={"status": "ok", "path": "/tmp/up.mp4"}, text="")
        return ToolResult(ok=True, data={"status": "pending", "task_id": "t-ext"}, text="")


class NoReader:
    def snapshot(self, limit=200):
        return []

    def close(self): ...


@pytest.fixture
async def studio(monkeypatch):
    monkeypatch.setattr(api, "UNDO_WINDOW_S", 0.02)
    s = Studio(engine=SyncEngine(), policy=Policy(PolicyStore(":memory:")), reader=NoReader(), start_engine=False)  # type: ignore[arg-type]
    yield s
    for t in list(s._bg):
        t.cancel()


async def _wait(s, job, states, timeout=2.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end and job.state not in states:
        await asyncio.sleep(0.01)
    return job.state


async def test_extend_goes_through_queue_with_wait_false(studio):
    job = studio.submit(GenerateIn(kind="extend", args={"source": "m1", "prompt": "next"}, credits_est=6))
    assert await _wait(studio, job, {"dispatched"}) == "dispatched"
    tool, args = studio.engine.calls[0]
    assert tool == "gflow_extend_video" and args["wait"] is False and job.task_id == "t-ext"


async def test_upscale_is_sync_and_reports_done(studio):
    q = studio.hub.subscribe()
    job = studio.submit(GenerateIn(kind="upscale", args={"media_id": "m1", "scale": "1080p"}, credits_est=0))
    assert await _wait(studio, job, {"dispatched"}) == "dispatched"
    for _ in range(100):
        if studio.engine.calls:
            break
        await asyncio.sleep(0.01)
    tool, args = studio.engine.calls[0]
    assert tool == "gflow_upscale_video" and "wait" not in args
    stages = []
    for _ in range(20):
        ev = await asyncio.wait_for(q.get(), 1)
        if ev.type == "task.stage":
            stages.append(ev.data["to"])
            if ev.data["to"] in ("done", "failed"):
                break
    assert stages == ["generating", "done"]
    assert studio.policy.today_spent() == 0


async def test_paid_upscale_is_recorded(studio):
    job = studio.submit(GenerateIn(kind="upscale", args={"media_id": "m1", "scale": "4k"}, credits_est=50))
    await _wait(studio, job, {"dispatched"})
    for _ in range(100):
        if studio.policy.today_spent():
            break
        await asyncio.sleep(0.01)
    assert studio.policy.today_spent() == 50
