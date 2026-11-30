"""Colab 放大调度：用模拟的 colab 命令，不联网、不花算力。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from studio.colab import ColabAuthError, ColabError, ColabUpscaler


class FakeColab:
    def __init__(self, fail_exec: bool = False, unauthorized: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.fail_exec, self.unauthorized = fail_exec, unauthorized
        self.cu = 100.0

    async def __call__(self, *args: str, timeout: float = 0):
        argv = list(args[1:])
        self.calls.append(argv)
        if self.unauthorized:
            return 0, "To authorize colab-cli, visit this URL", ""
        cmd = argv[0]
        if cmd == "usage":
            out = f"Balance: {self.cu:.2f} compute units"
            self.cu -= 0.5
            return 0, out, ""
        if cmd == "exec":
            if self.fail_exec:
                return 1, "", "CUDA out of memory"
            return 0, "PROGRESS 96/96\n" + json.dumps({"ok": True, "width": 1920, "height": 1080, "duration": 4.0, "has_audio": True, "seconds": 41.2, "model": "realesr-general-x4v3"}), ""
        if cmd == "download":
            Path(argv[-1]).write_bytes(b"mp4")
        return 0, "", ""


@pytest.fixture
def src(tmp_path) -> Path:
    p = tmp_path / "in.mp4"
    p.write_bytes(b"x")
    return p


async def test_full_run_and_always_stops(tmp_path, src):
    fake = FakeColab()
    stages = []
    res = await ColabUpscaler(run=fake, binary="colab").upscale(src, tmp_path / "out" / "m_1080p.mp4", on_stage=lambda s, d: stages.append(s))
    order = [c[0] for c in fake.calls]
    assert order == ["usage", "new", "upload", "upload", "exec", "download", "stop", "usage"]
    assert fake.calls[1][fake.calls[1].index("--gpu") + 1] == "L4"
    assert (res.width, res.height) == (1920, 1080) and res.cu_used == 0.5
    assert stages[0] == "preparing" and "generating" in stages and stages[-1] == "finishing"


async def test_stops_even_when_exec_fails(tmp_path, src):
    fake = FakeColab(fail_exec=True)
    with pytest.raises(ColabError):
        await ColabUpscaler(run=fake, binary="colab").upscale(src, tmp_path / "o.mp4")
    assert ["stop" == c[0] for c in fake.calls].count(True) == 1
    assert fake.calls[-1][0] == "stop"


async def test_unauthorized_is_clear(tmp_path, src):
    with pytest.raises(ColabAuthError, match="colab usage"):
        await ColabUpscaler(run=FakeColab(unauthorized=True), binary="colab").upscale(src, tmp_path / "o.mp4")


async def test_missing_source(tmp_path):
    with pytest.raises(ColabError):
        await ColabUpscaler(run=FakeColab(), binary="colab").upscale(tmp_path / "nope.mp4", tmp_path / "o.mp4")


async def test_studio_runs_colab_job_without_flow_gates(tmp_path, monkeypatch):
    """Colab 任务不过积分与节奏闸，阶段经事件推出，成片落到下载目录的 colab 子目录。"""
    import asyncio

    import studio.api as api
    from studio.api import GenerateIn, Studio
    from studio.policy import BudgetSettings, Policy
    from studio.policy_store import PolicyStore

    class Media:
        _out_dir = tmp_path / "dl"

        def file_path(self, asset_id):
            p = tmp_path / "in.mp4"
            p.write_bytes(b"x")
            return p

        def close(self): ...

    class Reader:
        def snapshot(self, limit=200):
            return []

        def close(self): ...

    monkeypatch.setattr(api, "UNDO_WINDOW_S", 0.02)
    pol = Policy(PolicyStore(":memory:"))
    pol.set_budget(BudgetSettings(daily_cap=0, over_daily="block"))   # 积分闸全关也不影响 Colab
    s = Studio(engine=object(), policy=pol, reader=Reader(), start_engine=False, media=Media())  # type: ignore[arg-type]
    s.colab = ColabUpscaler(run=FakeColab(), binary="colab")
    q = s.hub.subscribe()
    s.submit(GenerateIn(kind="colab", args={"asset_id": "a1", "media_id": "m1", "height": 1080}))
    stages = []
    for _ in range(40):
        ev = await asyncio.wait_for(q.get(), 2)
        if ev.type == "task.stage":
            stages.append(ev.data["to"])
            if ev.data["to"] in ("done", "failed"):
                break
    assert stages[0] == "preparing" and stages[-1] == "done"
    assert (tmp_path / "dl" / "colab" / "m1_1080p.mp4").is_file()
    assert pol.today_spent() == 0


async def test_new_retries_on_transient_failure(tmp_path, src):
    class Flaky(FakeColab):
        def __init__(self):
            super().__init__()
            self.new_calls = 0

        async def __call__(self, *args, timeout=0):
            if args[1] == "new":
                self.new_calls += 1
                self.calls.append(list(args[1:]))
                if self.new_calls == 1:
                    return 1, "", "ColabRequestError: Failed to issue request POST .../assign: Service Unavailable"
                return 0, "", ""
            return await super().__call__(*args, timeout=timeout)

    fake = Flaky()
    stages = []
    res = await ColabUpscaler(run=fake, binary="colab", retry_waits=(0,)).upscale(src, tmp_path / "o.mp4", on_stage=lambda s, d: stages.append(d.get("step")))
    assert fake.new_calls == 2 and res.height == 1080
    assert any("再试" in (s or "") for s in stages)


async def test_new_does_not_retry_on_real_errors(tmp_path, src):
    class Denied(FakeColab):
        async def __call__(self, *args, timeout=0):
            if args[1] == "new":
                self.calls.append(list(args[1:]))
                return 1, "", "PermissionDenied: L4 needs Colab Pro"
            return await super().__call__(*args, timeout=timeout)

    fake = Denied()
    with pytest.raises(ColabError, match="Colab Pro"):
        await ColabUpscaler(run=fake, binary="colab", retry_waits=(0,)).upscale(src, tmp_path / "o.mp4")
    assert [c[0] for c in fake.calls].count("new") == 1
