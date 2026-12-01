"""媒体库测试：在临时 GFLOW_CLI_HOME 用 gflow 的 DataStore + DataRepository 建真库，验证只读、过滤与缩略图。"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.models import (
    AssetKind,
    AssetRecord,
    LocalFileRecord,
    OperationAssetRole,
    OperationKind,
    OperationRecord,
    OperationStatus,
)
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore

from studio.media import MediaLibrary


@pytest.fixture
def gflow_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "gflow-home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    reset_settings()
    db_path = get_settings().resolved_db_path()
    yield db_path
    reset_settings()


@pytest.fixture
def gflow_store(gflow_db_path: Path) -> Iterator[DataStore]:
    store = DataStore.open(gflow_db_path)
    DataRepository(store).upsert_profile("default", gflow_db_path.parent / "profiles" / "default")
    try:
        yield store
    finally:
        store.close()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _video_asset(
    asset_id: str,
    media_id: str,
    *,
    created_at: str,
    model: str | None = "omni_1_2_flash",
    duration_seconds: float | None = 4.0,
) -> AssetRecord:
    return AssetRecord(
        id=asset_id,
        profile_name="default",
        flow_project_id="proj-1",
        flow_media_id=media_id,
        flow_workflow_id=None,
        flow_media_generation_id=None,
        kind=AssetKind.VIDEO,
        status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
        model=model,
        aspect_ratio="16:9",
        width=None,
        height=None,
        duration_seconds=duration_seconds,
        seed=None,
        metadata_json={},
        created_at=created_at,
    )


def _image_asset(asset_id: str, media_id: str, *, created_at: str, model: str | None = "narwhal") -> AssetRecord:
    return AssetRecord(
        id=asset_id,
        profile_name="default",
        flow_project_id="proj-1",
        flow_media_id=media_id,
        flow_workflow_id=None,
        flow_media_generation_id=None,
        kind=AssetKind.IMAGE,
        status="ready",
        model=model,
        aspect_ratio="9:16",
        width=512,
        height=512,
        duration_seconds=None,
        seed=None,
        metadata_json={},
        created_at=created_at,
    )


def test_list_order_kind_filter_prompt_redaction_and_cloud_exclusion(
    gflow_db_path: Path, gflow_store: DataStore, tmp_path: Path
) -> None:
    repo = DataRepository(gflow_store)
    files_dir = tmp_path / "files"
    files_dir.mkdir()

    vid_file = files_dir / "clip.mp4"
    vid_file.write_bytes(b"fake-mp4-bytes")
    img_file = files_dir / "pic.png"
    img_file.write_bytes(b"fake-png-bytes")
    missing_file = files_dir / "deleted.mp4"

    # 1) 视频（较新，含超长 prompt + Bearer 凭据脱敏）
    repo.upsert_asset(_video_asset("a-vid", "m-vid", created_at="2026-11-30T03:00:00.000Z", duration_seconds=6.0))
    repo.insert_operation(
        OperationRecord(
            id="op-vid",
            profile_name="default",
            flow_project_id="proj-1",
            command="video t2v",
            mode=OperationKind.T2V,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt="Bearer secret_tok_123 " + ("a" * 100),
            prompt_hash="h1",
            prompt_redacted=False,
            model="omni_1_2_flash",
            aspect_ratio="16:9",
            error_type=None,
            error_detail=None,
            started_at="2026-11-30T02:59:00.000Z",
        )
    )
    repo.link_operation_asset("op-vid", "a-vid", OperationAssetRole.OUTPUT, 0)
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-vid",
            profile_name="default",
            asset_id="a-vid",
            path=vid_file.resolve(),
            media_type="video/mp4",
            bytes=vid_file.stat().st_size,
            sha256=_sha256(vid_file),
            created_at="2026-11-30T03:00:01.000Z",
        )
    )

    # 2) 图片（较旧，prompt 已脱敏）
    repo.upsert_asset(_image_asset("a-img", "m-img", created_at="2026-11-30T02:00:00.000Z"))
    repo.insert_operation(
        OperationRecord(
            id="op-img",
            profile_name="default",
            flow_project_id="proj-1",
            command="image t2i",
            mode=OperationKind.T2I,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt="should stay hidden",
            prompt_hash="h2",
            prompt_redacted=True,
            model="narwhal",
            aspect_ratio="9:16",
            error_type=None,
            error_detail=None,
            started_at="2026-11-30T01:59:00.000Z",
        )
    )
    repo.link_operation_asset("op-img", "a-img", OperationAssetRole.OUTPUT, 0)
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-img",
            profile_name="default",
            asset_id="a-img",
            path=img_file.resolve(),
            media_type="image/png",
            bytes=img_file.stat().st_size,
            sha256=_sha256(img_file),
            created_at="2026-11-30T02:00:01.000Z",
        )
    )

    # 3) 有本地记录但磁盘文件已删除 → 仍出现在 list 里，但 exists=False
    repo.upsert_asset(_video_asset("a-missing", "m-missing", created_at="2026-11-30T01:00:00.000Z", duration_seconds=None))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-missing",
            profile_name="default",
            asset_id="a-missing",
            path=missing_file.resolve(),
            media_type="video/mp4",
            bytes=10,
            sha256="deadbeef",
            created_at="2026-11-30T01:00:01.000Z",
        )
    )

    # 4) 没有任何 local_files 的作品 → 不返回
    repo.upsert_asset(_video_asset("a-no-file", "m-no-file", created_at="2026-11-30T04:00:00.000Z"))

    # 5) 仅云端存储（storage_provider="gcs"）的作品 → 不是本地文件，不返回
    repo.upsert_asset(_video_asset("a-cloud", "m-cloud", created_at="2026-11-30T05:00:00.000Z"))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-cloud",
            profile_name="default",
            asset_id="a-cloud",
            path=None,
            media_type="video/mp4",
            bytes=None,
            sha256=None,
            storage_provider="gcs",
            cloud_uri="gs://bucket/clip.mp4",
            created_at="2026-11-30T05:00:01.000Z",
        )
    )

    with MediaLibrary(gflow_db_path, tmp_path / "thumbs") as lib:
        items = lib.list()
        assert [it["id"] for it in items] == ["a-vid", "a-img", "a-missing"]

        vid = items[0]
        assert vid["media_id"] == "m-vid"
        assert vid["kind"] == "video"
        assert vid["path"] == str(vid_file.resolve())
        assert vid["exists"] is True
        assert vid["model"] == "omni_1_2_flash"
        assert vid["duration_s"] == 6.0
        assert vid["operation_id"] == "op-vid"
        assert vid["command"] == "video t2v"
        assert vid["prompt_preview"] is not None
        assert len(vid["prompt_preview"]) == 80
        assert "secret_tok_123" not in vid["prompt_preview"]

        img = items[1]
        assert img["kind"] == "image"
        assert img["exists"] is True
        assert img["prompt_preview"] is None
        assert img["duration_s"] is None
        assert img["operation_id"] == "op-img"
        assert img["command"] == "image t2i"

        missing = items[2]
        assert missing["exists"] is False
        assert missing["duration_s"] is None
        assert missing["operation_id"] is None
        assert missing["command"] is None

        # 种类过滤与 limit
        assert [it["id"] for it in lib.list(kind="video")] == ["a-vid", "a-missing"]
        assert [it["id"] for it in lib.list(kind="image")] == ["a-img"]
        assert [it["id"] for it in lib.list(limit=1)] == ["a-vid"]


def test_superseded_files_are_not_returned(
    gflow_db_path: Path, gflow_store: DataStore, tmp_path: Path
) -> None:
    repo = DataRepository(gflow_store)
    d = tmp_path / "media"
    d.mkdir()
    old_f = d / "old.mp4"
    new_f = d / "new.mp4"
    only_old_f = d / "only_old.mp4"
    for f in (old_f, new_f, only_old_f):
        f.write_bytes(b"x")

    # 资产 A：先有 old_f，再由新文件取代（supersede_existing=True）
    repo.upsert_asset(_video_asset("a-replaced", "m-replaced", created_at="2026-11-30T02:00:00.000Z"))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-old",
            profile_name="default",
            asset_id="a-replaced",
            path=old_f.resolve(),
            media_type="video/mp4",
            bytes=1,
            sha256=_sha256(old_f),
            created_at="2026-11-30T02:00:01.000Z",
        )
    )
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-new",
            profile_name="default",
            asset_id="a-replaced",
            path=new_f.resolve(),
            media_type="video/mp4",
            bytes=1,
            sha256=_sha256(new_f),
            created_at="2026-11-30T02:05:00.000Z",
        ),
        supersede_existing=True,
    )

    # 资产 B：唯一文件已被标记 superseded_at → 不再出现在列表，也不给 file_path
    repo.upsert_asset(_video_asset("a-stale-only", "m-stale-only", created_at="2026-11-30T03:00:00.000Z"))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-stale",
            profile_name="default",
            asset_id="a-stale-only",
            path=only_old_f.resolve(),
            media_type="video/mp4",
            bytes=1,
            sha256=_sha256(only_old_f),
            created_at="2026-11-30T03:00:01.000Z",
            superseded_at="2026-11-30T03:10:00.000Z",
        )
    )

    with MediaLibrary(gflow_db_path, tmp_path / "thumbs") as lib:
        items = lib.list()
        assert len(items) == 1
        assert items[0]["id"] == "a-replaced"
        assert items[0]["path"] == str(new_f.resolve())
        assert lib.file_path("a-replaced") == new_f.resolve()
        assert lib.file_path("a-stale-only") is None


def test_file_path_rejects_unregistered_missing_and_traversal(
    gflow_db_path: Path, gflow_store: DataStore, tmp_path: Path
) -> None:
    repo = DataRepository(gflow_store)
    secret = tmp_path / "secret.txt"
    secret.write_text("not-registered")
    good = tmp_path / "good.mp4"
    good.write_bytes(b"ok")
    gone = tmp_path / "gone.mp4"

    repo.upsert_asset(_video_asset("a-good", "m-good", created_at="2026-11-30T02:00:00.000Z"))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-good",
            profile_name="default",
            asset_id="a-good",
            path=good.resolve(),
            media_type="video/mp4",
            bytes=2,
            sha256=_sha256(good),
        )
    )

    repo.upsert_asset(_video_asset("a-gone", "m-gone", created_at="2026-11-30T02:01:00.000Z"))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-gone",
            profile_name="default",
            asset_id="a-gone",
            path=gone.resolve(),
            media_type="video/mp4",
            bytes=2,
            sha256="abc",
        )
    )

    # 即使数据库里被写入相对路径穿越，也要拒绝
    repo.upsert_asset(_video_asset("a-rel", "m-rel", created_at="2026-11-30T02:02:00.000Z"))
    gflow_store.conn.execute(
        "INSERT INTO local_files(id, profile_name, asset_id, path, created_at) VALUES (?, ?, ?, ?, ?)",
        ("lf-rel", "default", "a-rel", "../secret.txt", "2026-11-30T02:02:01.000Z"),
    )
    gflow_store.conn.commit()

    with MediaLibrary(gflow_db_path, tmp_path / "thumbs") as lib:
        assert lib.file_path("a-good") == good.resolve()
        assert lib.file_path("a-gone") is None
        assert lib.file_path("a-rel") is None
        assert lib.file_path(str(secret)) is None
        assert lib.file_path("../../../etc/passwd") is None
        assert lib.file_path("..") is None
        assert lib.file_path("a-good/../../etc/passwd") is None
        assert lib.file_path("nonexistent") is None


def test_readonly_and_missing_db_recovery(gflow_db_path: Path, tmp_path: Path) -> None:
    assert not gflow_db_path.exists()
    with MediaLibrary(gflow_db_path, tmp_path / "thumbs") as lib:
        assert lib.list() == []
        assert lib.file_path("any") is None

        # 之后数据库创建，同一个实例能自动读到
        vid = tmp_path / "later.mp4"
        vid.write_bytes(b"v")
        with DataStore.open(gflow_db_path) as store:
            repo = DataRepository(store)
            repo.upsert_profile("default", gflow_db_path.parent / "profiles" / "default")
            repo.upsert_asset(_video_asset("a-later", "m-later", created_at="2026-11-30T02:00:00.000Z"))
            repo.upsert_local_file(
                LocalFileRecord(
                    id="lf-later",
                    profile_name="default",
                    asset_id="a-later",
                    path=vid.resolve(),
                    media_type="video/mp4",
                    bytes=1,
                    sha256=_sha256(vid),
                )
            )

        before_hash = _sha256(gflow_db_path)
        assert [it["id"] for it in lib.list()] == ["a-later"]
        assert lib.conn is not None
        with pytest.raises(sqlite3.OperationalError):
            lib.conn.execute("DELETE FROM assets")
        assert _sha256(gflow_db_path) == before_hash


async def test_thumb_generates_and_caches_video_and_image(
    gflow_db_path: Path, gflow_store: DataStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ffmpeg_bin = shutil.which("ffmpeg")
    assert ffmpeg_bin is not None, "本机应安装 ffmpeg 以执行缩略图测试"

    vid_path = tmp_path / "red.mp4"
    img_path = tmp_path / "blue.png"
    subprocess.run(
        [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180:d=2", str(vid_path)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    subprocess.run(
        [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x180", "-frames:v", "1", str(img_path)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    repo = DataRepository(gflow_store)
    repo.upsert_asset(_video_asset("a-vid", "m-vid", created_at="2026-11-30T02:00:00.000Z"))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-v",
            profile_name="default",
            asset_id="a-vid",
            path=vid_path.resolve(),
            media_type="video/mp4",
            bytes=vid_path.stat().st_size,
            sha256=_sha256(vid_path),
        )
    )
    repo.upsert_asset(_image_asset("a-img", "m-img", created_at="2026-11-30T02:01:00.000Z"))
    repo.upsert_local_file(
        LocalFileRecord(
            id="lf-i",
            profile_name="default",
            asset_id="a-img",
            path=img_path.resolve(),
            media_type="image/png",
            bytes=img_path.stat().st_size,
            sha256=_sha256(img_path),
        )
    )

    thumbs_dir = tmp_path / "thumbs"
    with MediaLibrary(gflow_db_path, thumbs_dir) as lib:
        t_vid = await lib.thumb("a-vid", width=240)
        assert t_vid == (thumbs_dir / "a-vid_240.jpg").resolve()
        assert t_vid.is_file() and t_vid.read_bytes().startswith(b"\xff\xd8\xff")

        t_img = await lib.thumb("a-img", width=160)
        assert t_img == (thumbs_dir / "a-img_160.jpg").resolve()
        assert t_img.is_file() and t_img.read_bytes().startswith(b"\xff\xd8\xff")

        # 命中缓存时不再需要 ffmpeg
        import studio.media as media_mod
        monkeypatch.setattr(media_mod, "ffmpeg_exe", lambda: None)
        assert await lib.thumb("a-vid", width=240) == t_vid

        # 未命中缓存且没有 ffmpeg → 返回 None
        assert await lib.thumb("a-vid", width=120) is None
        # 非法 asset_id / 路径穿越 → 返回 None
        assert await lib.thumb("../a-vid", width=240) is None


def test_upscaled_versions_are_listed_next_to_parent(tmp_path, monkeypatch):
    """gflow 不登记超分结果；按「<原媒体ID>_<清晰度>」在下载目录里找到并挂到原片后面。"""
    import shutil
    import subprocess

    from studio.media import MediaLibrary

    if not shutil.which("ffmpeg"):
        import pytest
        pytest.skip("没有 ffmpeg")
    out_dir = tmp_path / "downloads"
    (out_dir / "videos" / "2026-11-30").mkdir(parents=True)
    mid = "2cb23f5f-b30d-4354-adc7-81fb922d3248"
    up = out_dir / "videos" / "2026-11-30" / f"{mid}_720p.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=1", str(up)], check=True)
    (out_dir / f"{mid}_999p.mp4").write_bytes(b"x")          # 不认识的清晰度不算
    (out_dir / "other_720p.mp4").write_bytes(b"x")            # 不是 UUID 前缀不算

    lib = MediaLibrary(tmp_path / "missing.db", tmp_path / "thumbs", out_dir=out_dir)
    parent = {"id": "asset-1", "media_id": mid, "kind": "video", "path": "/x.mp4", "exists": True,
              "created_at": "2026-11-30T13:00:00.000Z", "prompt_preview": "fox", "model": "omni", "duration_s": 4.0,
              "operation_id": "op", "command": "video t2v"}
    items = lib._with_derived([parent], None)
    assert [i["id"] for i in items][0] == "asset-1"
    assert len(items) == 2
    d = items[1]
    assert d["id"].startswith("d_") and d["parent_id"] == "asset-1" and d["variant"] == "720p"
    assert d["prompt_preview"] == "fox" and d["kind"] == "video"
    assert lib.file_path(d["id"]) == up.resolve()
    assert lib.file_path("d_" + "0" * 20) is None
    assert lib._with_derived([parent], "image") == [parent]


def test_ffmpeg_falls_back_to_bundled(monkeypatch: pytest.MonkeyPatch) -> None:
    """本机没装 ffmpeg（Windows 用户的常态）时，用 imageio-ffmpeg 自带的那一份。"""
    import studio.platform as plat

    plat.ffmpeg_exe.cache_clear()
    monkeypatch.setattr(plat.shutil, "which", lambda _name: None)
    try:
        exe = plat.ffmpeg_exe()
        assert exe and Path(exe).is_file()
        out = subprocess.run([exe, "-version"], capture_output=True, check=True)
        assert out.stdout.startswith(b"ffmpeg version")
    finally:
        plat.ffmpeg_exe.cache_clear()
