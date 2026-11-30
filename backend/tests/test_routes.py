"""HTTP 路由测试：设置、核价、余额、媒体库。用 TestClient + 假引擎/内存策略/假 Quoter。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.models import AssetKind, AssetRecord, LocalFileRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore

from studio.api import Studio, create_app
from studio.engine import ToolResult
from studio.policy import Policy
from studio.policy_store import PolicyStore


class FakeEngine:
    running = True

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def version(self) -> str:
        return "0.109.0"

    async def call(self, tool: str, args: dict[str, Any] | None = None, **_: Any) -> ToolResult:
        return ToolResult(ok=True, data={"task_id": "t1"}, text="")


class FakeReader:
    def snapshot(self, limit: int = 200):
        return []

    def close(self) -> None: ...


class FakeQuoter:
    def __init__(self) -> None:
        self.quote_calls: list[tuple[str, dict[str, Any]]] = []
        self.balance_calls: list[bool] = []

    async def quote(self, kind: str, args: dict[str, Any]) -> dict[str, Any]:
        self.quote_calls.append((kind, args))
        if kind == "image":
            return {"credits": 0, "source": "free"}
        return {"credits": 4, "source": "flow", "at": "2026-11-30T00:00:00.000Z"}

    async def balance(self, *, refresh: bool = False) -> dict[str, Any]:
        self.balance_calls.append(refresh)
        return {
            "credits": 25050,
            "at": "2026-11-30T00:00:00.000Z",
            "source": "flow" if refresh else "cache",
        }


@pytest.fixture
def env_and_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    gflow_home = tmp_path / "gflow-home"
    gflow_home.mkdir()
    studio_home = tmp_path / "studio-home"
    studio_home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(gflow_home))
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    monkeypatch.setenv("FLOW_STUDIO_HOME", str(studio_home))
    reset_settings()

    pol = Policy(PolicyStore(":memory:"))
    fake_quoter = FakeQuoter()
    s = Studio(
        engine=cast(Any, FakeEngine()),
        policy=pol,
        reader=cast(Any, FakeReader()),
        quoter=cast(Any, fake_quoter),
        start_engine=False,
    )
    app = create_app(s)
    with TestClient(app) as client:
        yield client, s, fake_quoter, get_settings().resolved_db_path()
    reset_settings()


def test_settings_get_and_put_pace_and_422(env_and_client) -> None:
    client, studio, _, _ = env_and_client

    r0 = client.get("/api/settings")
    assert r0.status_code == 200
    body = r0.json()
    assert body["pace"]["tier"] == "std"
    assert body["budget"]["plan"] == "ultra"
    assert body["suggestion"]["tier"] == "std"

    # 合法更新节奏
    pace = body["pace"]
    pace["tier"] = "safe"
    pace["cooldown_min"] = 45
    r_ok = client.put("/api/settings/pace", json=pace)
    assert r_ok.status_code == 200
    assert r_ok.json()["pace"]["tier"] == "safe"
    assert r_ok.json()["pace"]["cooldown_min"] == 45
    assert any(
        ev.type == "engine.status" and ev.data.get("settings_changed") is True
        for ev in studio.hub.recent
    )

    # 超出 10 分钟 13 次上限 → 422 + 中文原因
    bad_pace = r_ok.json()["pace"]
    bad_pace["tiers"]["fast"]["max_per_10min"] = 14
    r_bad = client.put("/api/settings/pace", json=bad_pace)
    assert r_bad.status_code == 422
    assert isinstance(r_bad.json()["detail"], str) and "13" in r_bad.json()["detail"]

    # 未知档位 → 422 + 中文原因
    bad_tier = r_ok.json()["pace"]
    bad_tier["tier"] = "turbo"
    r_bad2 = client.put("/api/settings/pace", json=bad_tier)
    assert r_bad2.status_code == 422
    assert "turbo" in r_bad2.json()["detail"]

    # 冷却时长越界 → 422 + 中文原因
    bad_cd = r_ok.json()["pace"]
    bad_cd["cooldown_min"] = 5
    r_bad3 = client.put("/api/settings/pace", json=bad_cd)
    assert r_bad3.status_code == 422
    assert "冷却时长" in r_bad3.json()["detail"]


def test_settings_put_budget_and_post_plan_and_422(env_and_client) -> None:
    client, studio, _, _ = env_and_client

    budget = client.get("/api/settings").json()["budget"]
    budget["daily_cap"] = 500
    budget["over_daily"] = "block"
    r_ok = client.put("/api/settings/budget", json=budget)
    assert r_ok.status_code == 200
    assert r_ok.json()["budget"]["daily_cap"] == 500
    assert r_ok.json()["budget"]["over_daily"] == "block"
    assert any(
        ev.type == "engine.status" and ev.data.get("settings_changed") is True
        for ev in studio.hub.recent
    )

    # 负数预算 → 422 + 中文原因
    bad_budget = r_ok.json()["budget"]
    bad_budget["daily_cap"] = -10
    r_neg = client.put("/api/settings/budget", json=bad_budget)
    assert r_neg.status_code == 422
    assert "负数" in r_neg.json()["detail"]

    # 切换会员档位
    studio.hub.recent.clear()
    r_plan = client.post("/api/settings/plan", json={"plan": "pro"})
    assert r_plan.status_code == 200
    assert r_plan.json()["budget"]["plan"] == "pro"
    assert r_plan.json()["budget"]["monthly_cap"] == 1000
    assert r_plan.json()["budget"]["daily_cap"] == 30
    assert any(
        ev.type == "engine.status" and ev.data.get("settings_changed") is True
        for ev in studio.hub.recent
    )

    r_ultra20 = client.post("/api/settings/plan", json={"plan": "ultra20"})
    assert r_ultra20.status_code == 200
    assert r_ultra20.json()["budget"]["daily_cap"] == 830

    # 未知会员档位 → 422 + 中文原因
    r_bad_plan = client.post("/api/settings/plan", json={"plan": "free"})
    assert r_bad_plan.status_code == 422
    assert "未知的会员档位" in r_bad_plan.json()["detail"]


def test_quote_and_credits_routes(env_and_client) -> None:
    client, _, fake_quoter, _ = env_and_client

    r_vid = client.post(
        "/api/quote",
        json={"kind": "video", "args": {"mode": "t2v", "prompt": "cat", "model": "omni-1.2-flash"}},
    )
    assert r_vid.status_code == 200
    assert r_vid.json()["credits"] == 4
    assert r_vid.json()["source"] == "flow"
    assert fake_quoter.quote_calls[0][0] == "video"

    r_img = client.post("/api/quote", json={"kind": "image", "args": {"prompt": "dog"}})
    assert r_img.status_code == 200
    assert r_img.json() == {"credits": 0, "source": "free"}

    r_bal = client.get("/api/credits")
    assert r_bal.status_code == 200
    assert r_bal.json()["credits"] == 25050 and r_bal.json()["source"] == "cache"

    r_bal_ref = client.get("/api/credits?refresh=true")
    assert r_bal_ref.status_code == 200
    assert r_bal_ref.json()["source"] == "flow"
    assert fake_quoter.balance_calls == [False, True]


def test_media_routes_404_and_200(env_and_client, tmp_path: Path) -> None:
    client, _, _, db_path = env_and_client

    # 空库时列表为空（含空查询参数），file 与 thumb 均返回 404，路径穿越同样 404
    assert client.get("/api/media").status_code == 200
    assert client.get("/api/media").json() == []
    assert client.get("/api/media?limit=&kind=").status_code == 200
    assert client.get("/api/media?limit=&kind=").json() == []
    assert client.get("/api/media/not-found/file").status_code == 404
    assert client.get("/api/media/%2e%2e/file").status_code == 404
    assert client.get("/api/media/not-found/thumb?w=480").status_code == 404
    assert client.get("/api/media/%2e%2e/thumb?w=480").status_code == 404

    # 写入一个真实测试视频到临时 gflow.db
    ffmpeg_bin = shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
    clip = tmp_path / "sample.mp4"
    subprocess.run(
        [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180:d=2", str(clip)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", db_path.parent / "profiles" / "default")
        repo.upsert_asset(
            AssetRecord(
                id="a-route-1",
                profile_name="default",
                flow_project_id="proj-1",
                flow_media_id="m-route-1",
                flow_workflow_id=None,
                flow_media_generation_id=None,
                kind=AssetKind.VIDEO,
                status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                model="omni_1_2_flash",
                aspect_ratio="16:9",
                width=None,
                height=None,
                duration_seconds=2.0,
                seed=None,
                metadata_json={},
            )
        )
        repo.upsert_local_file(
            LocalFileRecord(
                id="lf-route-1",
                profile_name="default",
                asset_id="a-route-1",
                path=clip.resolve(),
                media_type="video/mp4",
                bytes=clip.stat().st_size,
                sha256="0" * 64,
            )
        )

    r_list = client.get("/api/media?limit=10&kind=video")
    assert r_list.status_code == 200
    items = r_list.json()
    assert len(items) == 1 and items[0]["id"] == "a-route-1" and items[0]["exists"] is True

    r_file = client.get("/api/media/a-route-1/file")
    assert r_file.status_code == 200
    assert r_file.content == clip.read_bytes()

    r_thumb = client.get("/api/media/a-route-1/thumb?w=240")
    assert r_thumb.status_code == 200
    assert r_thumb.headers["content-type"].startswith("image/jpeg")
    assert r_thumb.content.startswith(b"\xff\xd8\xff")
