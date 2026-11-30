from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.models import (
    AssetKind,
    AssetRecord,
    OperationAssetRole,
    OperationKind,
    OperationRecord,
    OperationStatus,
)
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.worker.queue import QueueRepository, make_checkpoint_document

from studio.models import TaskView
from studio.watch import GflowDbReader, Watcher, diff, map_stage


@pytest.fixture
def gflow_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """用临时目录作 GFLOW_CLI_HOME，由 gflow_cli.config 解析数据库路径。"""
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
    """用 gflow_cli 自己的 DataStore.open() 建库并跑完整迁移。"""
    store = DataStore.open(gflow_db_path)
    DataRepository(store).upsert_profile("default", gflow_db_path.parent / "profiles" / "default")
    try:
        yield store
    finally:
        store.close()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_task(**overrides: Any) -> TaskView:
    base: dict[str, Any] = {
        "id": "task-1",
        "source": "mcp",
        "kind": "t2v",
        "stage": "queued",
        "raw_status": "pending",
        "created_at": "2026-11-30T01:00:00.000Z",
        "updated_at": "2026-11-30T01:00:00.000Z",
        "profile": "default",
        "model": "veo-3.1-fast",
        "prompt_preview": "a cat running on the beach",
        "may_have_spent": None,
        "media_ids": (),
        "error": None,
    }
    base.update(overrides)
    return TaskView(**base)


# ---------------------------------------------------------------------------
# 1. 纯函数阶段映射（覆盖映射表每一行）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_status", "checkpoint", "from_operations", "expected"),
    [
        # queue rows
        ("pending", None, False, "queued"),
        ("processing", None, False, "preparing"),
        ("processing", {}, False, "preparing"),
        ("processing", {"phase": "claimed", "may_have_spent": False}, False, "preparing"),
        ("processing", {"phase": "submit_refused", "may_have_spent": False}, False, "preparing"),
        ("processing", {"phase": "submit_attempted", "may_have_spent": True}, False, "submitted"),
        ("processing", {"phase": "remote_started", "may_have_spent": True}, False, "generating"),
        ("processing", {"phase": "completed", "may_have_spent": True}, False, "generating"),
        ("completed", {"phase": "completed", "may_have_spent": True}, False, "done"),
        # 视频完成时 checkpoint.phase 仍为 remote_started，终态 status 必须优先
        ("completed", {"phase": "remote_started", "may_have_spent": True}, False, "done"),
        ("failed", None, False, "failed"),
        ("failed", {"phase": "remote_started", "may_have_spent": True}, False, "failed"),
        ("cancelled", {"phase": "claimed", "may_have_spent": False}, False, "cancelled"),
        ("indeterminate", {"phase": "submit_attempted", "may_have_spent": True}, False, "unknown"),
        ("abandoned", {"phase": "remote_started", "may_have_spent": True}, False, "unknown"),
        # operations rows
        ("started", None, True, "generating"),
        ("succeeded", None, True, "done"),
        ("failed", None, True, "failed"),
    ],
)
def test_map_stage_all_rows(
    raw_status: str,
    checkpoint: dict[str, Any] | None,
    from_operations: bool,
    expected: str,
) -> None:
    assert map_stage(raw_status, checkpoint=checkpoint, from_operations=from_operations) == expected


# ---------------------------------------------------------------------------
# 2. 端到端行映射（队列各阶段 + operations 各阶段 + 脱敏/截断/排序）
# ---------------------------------------------------------------------------


def test_snapshot_maps_all_queue_and_operation_states(
    gflow_db_path: Path, gflow_store: DataStore
) -> None:
    qrepo = QueueRepository(gflow_store)
    drepo = DataRepository(gflow_store)

    # 1) pending -> queued（含超长 prompt 与凭据/签名链接脱敏）
    qrepo.enqueue_task(
        "q-pending",
        "default",
        "t2v",
        {
            "prompt": (
                "Bearer ya29.queue_secret "
                "https://storage.googleapis.com/bucket/a.png?X-Goog-Signature=deadbeef&Expires=999 "
                + ("q" * 100)
            ),
            "model": "veo-3.1-fast",
        },
    )

    # 2) processing, no checkpoint -> preparing
    qrepo.enqueue_task("q-proc-none", "default", "i2v", {"prompt": "proc no cp"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'processing' WHERE task_id = 'q-proc-none'"
    )

    # 3) processing, phase=claimed -> preparing
    qrepo.enqueue_task("q-proc-claimed", "default", "r2v", {"prompt": "proc claimed"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'processing' WHERE task_id = 'q-proc-claimed'"
    )
    qrepo.update_checkpoint(
        "q-proc-claimed", claimant="worker:1", phase="claimed", may_have_spent=False
    )

    # 4) processing, phase=submit_attempted -> submitted
    qrepo.enqueue_task("q-proc-submit", "default", "t2i", {"prompt": "proc submit"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'processing' WHERE task_id = 'q-proc-submit'"
    )
    qrepo.update_checkpoint(
        "q-proc-submit", claimant="worker:1", phase="submit_attempted", may_have_spent=True
    )

    # 5) processing, phase=remote_started -> generating
    qrepo.enqueue_task("q-proc-remote", "default", "i2i", {"prompt": "proc remote"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'processing' WHERE task_id = 'q-proc-remote'"
    )
    qrepo.update_checkpoint(
        "q-proc-remote",
        claimant="worker:1",
        phase="remote_started",
        may_have_spent=True,
        operation_id="flow-op-remote",
        media_ids=("media-remote-1",),
    )

    # 6) completed -> done
    qrepo.enqueue_task("q-done", "default", "extend", {"prompt": "extend clip"})
    qrepo.update_checkpoint(
        "q-done",
        claimant="worker:1",
        phase="completed",
        may_have_spent=True,
        media_ids=("media-done-1", "media-done-2"),
    )
    qrepo.update_task_status("q-done", status="completed", flow_media_id="media-done-1")

    # 7) failed -> failed（含超长 detail、凭据与签名链接脱敏、额外字段过滤）
    qrepo.enqueue_task("q-failed", "default", "edit", {"prompt": "edit clip"})
    qrepo.update_task_status(
        "q-failed",
        status="failed",
        error={
            "type": "https://gflow-cli.dev/errors/waf-rejection",
            "title": "WAF",
            "detail": (
                "HTTP 403 Bearer ya29.secret_token "
                "https://cdn.example.com/a.mp4?Signature=abc&Expires=999 "
                + ("x" * 260)
            ),
            "cookie": "SAPISID=should_never_leak",
        },
    )

    # 8) cancelled -> cancelled
    qrepo.enqueue_task("q-cancelled", "default", "t2v", {"prompt": "cancel me"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'cancelled' WHERE task_id = 'q-cancelled'"
    )

    # 9) indeterminate -> unknown
    qrepo.enqueue_task("q-indet", "default", "t2v", {"prompt": "indeterminate"})
    qrepo.update_checkpoint(
        "q-indet", claimant="worker:1", phase="submit_attempted", may_have_spent=True
    )
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'indeterminate' WHERE task_id = 'q-indet'"
    )

    # 10) abandoned -> unknown
    qrepo.enqueue_task("q-abandoned", "default", "t2v", {"prompt": "abandoned"})
    qrepo.update_checkpoint(
        "q-abandoned", claimant="worker:1", phase="remote_started", may_have_spent=True
    )
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'abandoned' WHERE task_id = 'q-abandoned'"
    )

    # 11-13) operations: started / succeeded / failed
    drepo.insert_operation(
        OperationRecord(
            id="op-started",
            profile_name="default",
            flow_project_id="proj-1",
            command="video t2v",
            mode=OperationKind.T2V,
            status=OperationStatus.STARTED,
            flow_operation_id="term-flow-1",
            flow_batch_id=None,
            prompt="p" * 120,
            prompt_hash="h1",
            prompt_redacted=False,
            model="veo-3.1-quality",
            aspect_ratio="16:9",
            error_type=None,
            error_detail=None,
            started_at="2026-11-30T02:00:00.000Z",
        )
    )
    drepo.insert_operation(
        OperationRecord(
            id="op-succeeded",
            profile_name="default",
            flow_project_id="proj-1",
            command="image t2i",
            mode=OperationKind.T2I,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt=None,
            prompt_hash="h2",
            prompt_redacted=True,
            model="narwhal",
            aspect_ratio="9:16",
            error_type=None,
            error_detail=None,
            started_at="2026-11-30T02:01:00.000Z",
            completed_at="2026-11-30T02:02:00.000Z",
        )
    )
    drepo.upsert_asset(
        AssetRecord.minimal_image(
            id="asset-op-ok",
            profile_name="default",
            flow_project_id="proj-1",
            flow_media_id="term-media-1",
        )
    )
    drepo.link_operation_asset("op-succeeded", "asset-op-ok", OperationAssetRole.OUTPUT, 0)

    drepo.insert_operation(
        OperationRecord(
            id="op-failed",
            profile_name="default",
            flow_project_id="proj-1",
            command="video i2v",
            mode=OperationKind.I2V,
            status=OperationStatus.FAILED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt="check https://lh3.googleusercontent.com/asb/secretcap123 and SAPISID=leakme",
            prompt_hash="h3",
            prompt_redacted=False,
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            error_type="content-policy",
            error_detail="Blocked: " + ("e" * 250),
            started_at="2026-11-30T02:03:00.000Z",
            completed_at="2026-11-30T02:04:00.000Z",
        )
    )

    with GflowDbReader(gflow_db_path) as reader:
        tasks = reader.snapshot()

    by_id = {t.id: t for t in tasks}

    assert by_id["q-pending"].stage == "queued"
    assert by_id["q-pending"].kind == "t2v"
    assert by_id["q-pending"].model == "veo-3.1-fast"
    assert by_id["q-pending"].may_have_spent is None
    assert by_id["q-pending"].prompt_preview is not None
    assert len(by_id["q-pending"].prompt_preview) == 80
    assert "ya29.queue_secret" not in by_id["q-pending"].prompt_preview
    assert "X-Goog-Signature=deadbeef" not in by_id["q-pending"].prompt_preview

    assert by_id["q-proc-none"].stage == "preparing"
    assert by_id["q-proc-none"].kind == "i2v"
    assert by_id["q-proc-claimed"].stage == "preparing"
    assert by_id["q-proc-claimed"].kind == "r2v"
    assert by_id["q-proc-claimed"].may_have_spent is False

    assert by_id["q-proc-submit"].stage == "submitted"
    assert by_id["q-proc-submit"].kind == "t2i"
    assert by_id["q-proc-submit"].may_have_spent is True

    assert by_id["q-proc-remote"].stage == "generating"
    assert by_id["q-proc-remote"].kind == "i2i"
    assert by_id["q-proc-remote"].media_ids == ("media-remote-1",)

    assert by_id["q-done"].stage == "done"
    assert by_id["q-done"].kind == "extend"
    assert by_id["q-done"].media_ids == ("media-done-1", "media-done-2")

    failed_q = by_id["q-failed"]
    assert failed_q.stage == "failed"
    assert failed_q.kind == "edit"
    assert failed_q.error is not None
    assert set(failed_q.error.keys()) == {"type", "detail"}
    assert failed_q.error["type"] == "https://gflow-cli.dev/errors/waf-rejection"
    assert len(failed_q.error["detail"]) <= 200
    assert "ya29.secret_token" not in failed_q.error["detail"]
    assert "Signature=abc" not in failed_q.error["detail"]
    assert "should_never_leak" not in json.dumps(failed_q.error)

    assert by_id["q-cancelled"].stage == "cancelled"
    assert by_id["q-indet"].stage == "unknown"
    assert by_id["q-abandoned"].stage == "unknown"

    op_started = by_id["op:op-started"]
    assert op_started.source == "term"
    assert op_started.stage == "generating"
    assert op_started.kind == "t2v"
    assert op_started.may_have_spent is None
    assert op_started.prompt_preview is not None
    assert len(op_started.prompt_preview) == 80

    op_ok = by_id["op:op-succeeded"]
    assert op_ok.source == "term"
    assert op_ok.stage == "done"
    assert op_ok.kind == "t2i"
    assert op_ok.prompt_preview is None
    assert op_ok.media_ids == ("term-media-1",)
    assert op_ok.updated_at == "2026-11-30T02:02:00.000Z"

    op_fail = by_id["op:op-failed"]
    assert op_fail.source == "term"
    assert op_fail.stage == "failed"
    assert op_fail.kind == "i2v"
    assert op_fail.prompt_preview is not None
    assert "secretcap123" not in op_fail.prompt_preview
    assert "leakme" not in op_fail.prompt_preview
    assert op_fail.error is not None
    assert op_fail.error["type"] == "content-policy"
    assert len(op_fail.error["detail"]) == 200

    # 确认按 updated_at 倒序排列
    updated_timestamps = [t.updated_at for t in tasks]
    assert updated_timestamps == sorted(updated_timestamps, reverse=True)


# ---------------------------------------------------------------------------
# 3. 队列与 operations 四种真实关联路径去重 + 终端任务保留
# ---------------------------------------------------------------------------


def test_dedup_queue_and_operations_all_link_paths(
    gflow_db_path: Path, gflow_store: DataStore
) -> None:
    qrepo = QueueRepository(gflow_store)
    drepo = DataRepository(gflow_store)

    # 路径 1：图片完成，通过 checkpoint.catalog_operation_id == operations.id 关联
    drepo.insert_operation(
        OperationRecord(
            id="op-img-linked",
            profile_name="default",
            flow_project_id="proj-1",
            command="image t2i",
            mode=OperationKind.T2I,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt="an apple",
            prompt_hash="h-img",
            prompt_redacted=False,
            model="narwhal",
            aspect_ratio="9:16",
            error_type=None,
            error_detail=None,
        )
    )
    qrepo.enqueue_task("q-img", "default", "t2i", {"prompt": "an apple"})
    qrepo.update_checkpoint(
        "q-img",
        claimant="mcp:default",
        phase="completed",
        may_have_spent=True,
        media_ids=("img-m1",),
        catalog_operation_id="op-img-linked",
    )
    qrepo.update_task_status("q-img", status="completed", flow_media_id="img-m1")

    # 路径 2：视频运行中，通过 checkpoint.operation_id == operations.flow_operation_id 关联
    drepo.insert_operation(
        OperationRecord(
            id="op-vid-flowid",
            profile_name="default",
            flow_project_id="proj-1",
            command="video t2v",
            mode=OperationKind.T2V,
            status=OperationStatus.STARTED,
            flow_operation_id="wf-video-123",
            flow_batch_id=None,
            prompt="a rocket",
            prompt_hash="h-vid",
            prompt_redacted=False,
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            error_type=None,
            error_detail=None,
        )
    )
    qrepo.enqueue_task("q-vid-flowid", "default", "t2v", {"prompt": "a rocket"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status = 'processing' WHERE task_id = 'q-vid-flowid'"
    )
    qrepo.update_checkpoint(
        "q-vid-flowid",
        claimant="mcp:default",
        phase="remote_started",
        may_have_spent=True,
        operation_id="wf-video-123",
        media_ids=("vid-m1",),
    )

    # 路径 3：无 catalog_operation_id 且 flow_operation_id 为 None，通过 operation_assets(output)->assets.flow_media_id 关联
    drepo.insert_operation(
        OperationRecord(
            id="op-vid-media-only",
            profile_name="default",
            flow_project_id="proj-1",
            command="video i2v",
            mode=OperationKind.I2V,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt="ocean waves",
            prompt_hash="h-wave",
            prompt_redacted=False,
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            error_type=None,
            error_detail=None,
        )
    )
    drepo.upsert_asset(
        AssetRecord(
            id="asset-vid-media-only",
            profile_name="default",
            flow_project_id="proj-1",
            flow_media_id="vid-m2",
            flow_workflow_id=None,
            flow_media_generation_id=None,
            kind=AssetKind.VIDEO,
            status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            width=None,
            height=None,
            duration_seconds=4.0,
            seed=None,
            metadata_json={},
        )
    )
    drepo.link_operation_asset(
        "op-vid-media-only", "asset-vid-media-only", OperationAssetRole.OUTPUT, 0
    )
    qrepo.enqueue_task("q-vid-media-only", "default", "i2v", {"prompt": "ocean waves"})
    qrepo.update_task_status("q-vid-media-only", status="completed", flow_media_id="vid-m2")

    # 路径 4：队列任务提交前失败，daemon.py:723 写入 command="worker t2v" 的失败镜像行
    drepo.insert_operation(
        OperationRecord(
            id="op-worker-fail",
            profile_name="default",
            flow_project_id=None,
            command="worker t2v",
            mode=OperationKind.T2V,
            status=OperationStatus.FAILED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt="failed early",
            prompt_hash="h-fail",
            prompt_redacted=False,
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            error_type="auth-expired",
            error_detail="session expired",
        )
    )
    qrepo.enqueue_task("q-early-fail", "default", "t2v", {"prompt": "failed early"})
    qrepo.update_task_status(
        "q-early-fail",
        status="failed",
        error={"type": "https://gflow-cli.dev/errors/auth-expired", "detail": "session expired"},
    )

    # 反向用例 A：终端原地编辑前创建的 t2v 必须保留，不能被队列 edit 同 media_id 误删
    drepo.insert_operation(
        OperationRecord(
            id="op-term-origin-t2v",
            profile_name="default",
            flow_project_id="proj-1",
            command="video t2v",
            mode=OperationKind.T2V,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id="wf-origin-t2v",
            flow_batch_id=None,
            prompt="terminal original clip",
            prompt_hash="h-orig",
            prompt_redacted=False,
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            error_type=None,
            error_detail=None,
        )
    )
    drepo.upsert_asset(
        AssetRecord(
            id="asset-inplace-clip",
            profile_name="default",
            flow_project_id="proj-1",
            flow_media_id="clip-inplace-1",
            flow_workflow_id="wf-origin-t2v",
            flow_media_generation_id=None,
            kind=AssetKind.VIDEO,
            status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            width=None,
            height=None,
            duration_seconds=4.0,
            seed=None,
            metadata_json={},
        )
    )
    drepo.link_operation_asset(
        "op-term-origin-t2v", "asset-inplace-clip", OperationAssetRole.OUTPUT, 0
    )
    # 队列 edit 原地编辑 clip-inplace-1，也写了 operations(mode=edit)
    drepo.insert_operation(
        OperationRecord(
            id="op-queue-inplace-edit",
            profile_name="default",
            flow_project_id="proj-1",
            command="video edit",
            mode=OperationKind.EDIT,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id="wf-edit-456",
            flow_batch_id=None,
            prompt="make it rainy",
            prompt_hash="h-edit",
            prompt_redacted=False,
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            error_type=None,
            error_detail=None,
        )
    )
    drepo.link_operation_asset(
        "op-queue-inplace-edit", "asset-inplace-clip", OperationAssetRole.OUTPUT, 0
    )
    qrepo.enqueue_task("q-edit-inplace", "default", "edit", {"prompt": "make it rainy"})
    qrepo.update_checkpoint(
        "q-edit-inplace",
        claimant="mcp:default",
        phase="remote_started",
        may_have_spent=True,
        operation_id="wf-edit-456",
        media_ids=("clip-inplace-1",),
    )
    qrepo.update_task_status("q-edit-inplace", status="completed", flow_media_id="clip-inplace-1")

    # 反向用例 B：完全独立的终端任务必须保留
    drepo.insert_operation(
        OperationRecord(
            id="op-term-standalone",
            profile_name="default",
            flow_project_id="proj-1",
            command="video t2v",
            mode=OperationKind.T2V,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id="wf-term-999",
            flow_batch_id=None,
            prompt="standalone terminal generation",
            prompt_hash="h-term",
            prompt_redacted=False,
            model="veo-3.1-fast",
            aspect_ratio="16:9",
            error_type=None,
            error_detail=None,
        )
    )

    with GflowDbReader(gflow_db_path) as reader:
        tasks = reader.snapshot()

    ids = {t.id for t in tasks}
    # 5 个队列任务 + 2 个独立终端任务 = 7 条，无任何重复
    assert ids == {
        "q-img",
        "q-vid-flowid",
        "q-vid-media-only",
        "q-early-fail",
        "q-edit-inplace",
        "op:op-term-origin-t2v",
        "op:op-term-standalone",
    }
    assert "op:op-img-linked" not in ids
    assert "op:op-vid-flowid" not in ids
    assert "op:op-vid-media-only" not in ids
    assert "op:op-worker-fail" not in ids
    assert "op:op-queue-inplace-edit" not in ids


# ---------------------------------------------------------------------------
# 4. app_task_ids 区分 app / mcp
# ---------------------------------------------------------------------------


def test_app_task_ids_distinguishes_app_and_mcp(
    gflow_db_path: Path, gflow_store: DataStore
) -> None:
    qrepo = QueueRepository(gflow_store)
    qrepo.enqueue_task("task-from-app", "default", "t2v", {"prompt": "from studio"})
    qrepo.enqueue_task("task-from-mcp", "default", "t2i", {"prompt": "from claude"})

    app_ids: set[str] = {"task-from-app"}
    with GflowDbReader(gflow_db_path, app_task_ids=lambda: app_ids) as reader:
        by_id = {t.id: t for t in reader.snapshot()}
        assert by_id["task-from-app"].source == "app"
        assert by_id["task-from-mcp"].source == "mcp"

        # 回调动态变化后下一次 snapshot 立即生效
        app_ids.add("task-from-mcp")
        by_id2 = {t.id: t for t in reader.snapshot()}
        assert by_id2["task-from-mcp"].source == "app"


# ---------------------------------------------------------------------------
# 5. diff 的四种事件
# ---------------------------------------------------------------------------


def test_diff_emits_all_four_event_types() -> None:
    now_iso = "2026-11-30T03:00:00.000Z"

    t_same = _make_task(id="same", stage="queued")
    t_stage_prev = _make_task(id="stage-chg", stage="preparing", raw_status="processing")
    t_stage_cur = _make_task(
        id="stage-chg",
        stage="generating",
        raw_status="processing",
        may_have_spent=True,
        media_ids=("m1",),
        updated_at="2026-11-30T03:00:00.000Z",
    )
    t_upd_prev = _make_task(id="field-chg", stage="generating", media_ids=())
    t_upd_cur = _make_task(
        id="field-chg",
        stage="generating",
        media_ids=("m2",),
        updated_at="2026-11-30T03:00:00.000Z",
    )
    t_gone = _make_task(id="gone", stage="done")
    t_new = _make_task(id="new-one", stage="queued")

    prev = {
        "same": t_same,
        "stage-chg": t_stage_prev,
        "field-chg": t_upd_prev,
        "gone": t_gone,
    }
    cur = {
        "same": t_same,
        "stage-chg": t_stage_cur,
        "field-chg": t_upd_cur,
        "new-one": t_new,
    }

    events = diff(prev, cur, now_iso)
    by_type_and_id = {(e.type, e.task_id): e for e in events}

    assert len(events) == 4
    assert ("task.created", "new-one") in by_type_and_id
    assert ("task.stage", "stage-chg") in by_type_and_id
    assert ("task.updated", "field-chg") in by_type_and_id
    assert ("task.removed", "gone") in by_type_and_id

    stage_ev = by_type_and_id[("task.stage", "stage-chg")]
    assert stage_ev.at == now_iso
    assert stage_ev.data["from"] == "preparing"
    assert stage_ev.data["to"] == "generating"

    upd_ev = by_type_and_id[("task.updated", "field-chg")]
    assert "media_ids" in upd_ev.data["changed"]

    # 确认所有事件 data 都可直接 JSON 序列化（供 SSE 推送）
    for ev in events:
        assert ev.at == now_iso
        json.dumps(ev.data)


# ---------------------------------------------------------------------------
# 6. 只读约束与数据库文件哈希不变
# ---------------------------------------------------------------------------


def test_reader_is_strictly_readonly_and_preserves_db_hash(gflow_db_path: Path) -> None:
    with DataStore.open(gflow_db_path) as store:
        DataRepository(store).upsert_profile(
            "default", gflow_db_path.parent / "profiles" / "default"
        )
        QueueRepository(store).enqueue_task("q-ro", "default", "t2v", {"prompt": "readonly check"})

    before_hash = _sha256(gflow_db_path)

    with GflowDbReader(gflow_db_path) as reader:
        tasks = reader.snapshot()
        assert len(tasks) == 1
        assert reader.conn is not None

        with pytest.raises(sqlite3.OperationalError):
            reader.conn.execute("DELETE FROM generation_queue")

        with pytest.raises(sqlite3.OperationalError):
            reader.conn.execute(
                "INSERT INTO profiles(name, first_seen_at) VALUES ('hack', '2026-11-30T00:00:00Z')"
            )

    after_hash = _sha256(gflow_db_path)
    assert after_hash == before_hash

    # WAL 活跃期间（写连接未关闭）执行 snapshot，db 与 -wal 文件哈希同样不变
    wal_path = Path(f"{gflow_db_path}-wal")
    with DataStore.open(gflow_db_path) as active_store:
        QueueRepository(active_store).enqueue_task(
            "q-ro-wal", "default", "t2i", {"prompt": "wal active"}
        )
        wal_db_before = _sha256(gflow_db_path)
        wal_file_before = _sha256(wal_path) if wal_path.exists() else None
        with GflowDbReader(gflow_db_path) as reader:
            assert {t.id for t in reader.snapshot()} == {"q-ro", "q-ro-wal"}
        assert _sha256(gflow_db_path) == wal_db_before
        if wal_file_before is not None:
            assert _sha256(wal_path) == wal_file_before


# ---------------------------------------------------------------------------
# 7. 数据库不存在时不报错、返回空，之后创建也能自动接上
# ---------------------------------------------------------------------------


def test_missing_db_returns_empty_and_recovers_when_created(gflow_db_path: Path) -> None:
    assert not gflow_db_path.exists()

    with GflowDbReader(gflow_db_path) as reader:
        assert reader.snapshot() == []

        # 数据库后续由 gflow 创建后，同一个 reader 能读出记录
        with DataStore.open(gflow_db_path) as store:
            DataRepository(store).upsert_profile(
                "default", gflow_db_path.parent / "profiles" / "default"
            )
            QueueRepository(store).enqueue_task("q-late", "default", "t2i", {"prompt": "born later"})

        tasks = reader.snapshot()
        assert [t.id for t in tasks] == ["q-late"]


# ---------------------------------------------------------------------------
# 8. Watcher：第一次建立基线不发 created，之后插入一行在一个周期内收到 task.created
# ---------------------------------------------------------------------------


async def test_watcher_baseline_silent_and_emits_created_within_one_cycle(
    gflow_db_path: Path, gflow_store: DataStore
) -> None:
    qrepo = QueueRepository(gflow_store)
    qrepo.enqueue_task("q-existing", "default", "t2v", {"prompt": "already here"})

    with GflowDbReader(gflow_db_path) as reader:
        watcher = Watcher(reader, interval_s=0.05)
        stream = watcher.events()

        # 启动首次轮询并等待超过一个周期，确认基线任务 q-existing 不会触发 created
        first_event_task = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.07)
        assert not first_event_task.done()
        assert [t.id for t in watcher.latest()] == ["q-existing"]

        # 插入新任务，应在一个周期（0.05s）内收到 task.created
        inserted_at = time.monotonic()
        qrepo.enqueue_task("q-new", "default", "t2i", {"prompt": "just arrived"})

        ev = await asyncio.wait_for(first_event_task, timeout=0.25)
        elapsed = time.monotonic() - inserted_at
        assert ev.type == "task.created"
        assert ev.task_id == "q-new"
        assert elapsed < 0.12
        assert {t.id for t in watcher.latest()} == {"q-existing", "q-new"}

        # 再推进该任务到 submitted，应收到 task.stage
        qrepo.update_checkpoint(
            "q-new", claimant="mcp:default", phase="submit_attempted", may_have_spent=True
        )
        gflow_store.conn.execute(
            "UPDATE generation_queue SET status = 'processing' WHERE task_id = 'q-new'"
        )
        stage_ev = await asyncio.wait_for(anext(stream), timeout=0.25)
        assert stage_ev.type == "task.stage"
        assert stage_ev.task_id == "q-new"
        assert stage_ev.data["from"] == "queued"
        assert stage_ev.data["to"] == "submitted"

        await stream.aclose()


def test_limit_still_deduplicates_older_queue_links(
    gflow_db_path: Path, gflow_store: DataStore
) -> None:
    """即使 limit 小于队列总数，较早队列行对应的 operations 仍应被去重，不能误报成 term。"""
    qrepo = QueueRepository(gflow_store)
    drepo = DataRepository(gflow_store)

    drepo.insert_operation(
        OperationRecord(
            id="op-old-img",
            profile_name="default",
            flow_project_id="proj-1",
            command="image t2i",
            mode=OperationKind.T2I,
            status=OperationStatus.SUCCEEDED,
            flow_operation_id=None,
            flow_batch_id=None,
            prompt="old image",
            prompt_hash="h-old",
            prompt_redacted=False,
            model="narwhal",
            aspect_ratio="9:16",
            error_type=None,
            error_detail=None,
            started_at="2026-11-30T01:00:00.000Z",
            completed_at="2026-11-30T04:00:00.000Z",  # completed_at 很新，但归属较老队列行
        )
    )
    qrepo.enqueue_task("q-old", "default", "t2i", {"prompt": "old image"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET status='completed', checkpoint_json=?, updated_at=? WHERE task_id='q-old'",
        (
            json.dumps(
                make_checkpoint_document(
                    claimant="mcp:default",
                    phase="completed",
                    may_have_spent=True,
                    project_id="proj-1",
                    media_ids=("m-old",),
                    catalog_operation_id="op-old-img",
                )
            ),
            "2026-11-30T01:00:01.000Z",
        ),
    )

    qrepo.enqueue_task("q-newest", "default", "t2v", {"prompt": "newest"})
    gflow_store.conn.execute(
        "UPDATE generation_queue SET updated_at='2026-11-30T05:00:00.000Z' WHERE task_id='q-newest'"
    )

    with GflowDbReader(gflow_db_path) as reader:
        tasks = reader.snapshot(limit=1)

    assert [t.id for t in tasks] == ["q-newest"]


def test_reference_upload_operations_are_not_tasks(
    gflow_db_path: Path, gflow_store: DataStore
) -> None:
    """自动上传参考图写的 operations 行（mode=upload_image）不是一次生成，不进任务流。"""
    drepo = DataRepository(gflow_store)
    for op_id, mode in (("op-upload", OperationKind.UPLOAD_IMAGE), ("op-gen", OperationKind.T2I)):
        drepo.insert_operation(
            OperationRecord(
                id=op_id, profile_name="default", flow_project_id="proj-1",
                command="image upload" if mode == OperationKind.UPLOAD_IMAGE else "image t2i",
                mode=mode, status=OperationStatus.SUCCEEDED, flow_operation_id=None,
                flow_batch_id=None, prompt=None, prompt_hash=None, prompt_redacted=False,
                model=None, aspect_ratio=None, error_type=None, error_detail=None,
                started_at="2026-11-30T03:00:00.000Z",
            )
        )
    with GflowDbReader(gflow_db_path) as reader:
        ids = {t.id for t in reader.snapshot()}
    assert "op:op-gen" in ids
    assert "op:op-upload" not in ids


def test_quote_refusals_are_not_tasks(gflow_db_path: Path, gflow_store: DataStore) -> None:
    """零扣点核价会留下一条 credit-cap-exceeded 的失败记录，它不是任务。"""
    drepo = DataRepository(gflow_store)
    drepo.insert_operation(
        OperationRecord(
            id="op-quote", profile_name="default", flow_project_id="proj-1", command="video t2v",
            mode=OperationKind.T2V, status=OperationStatus.FAILED, flow_operation_id=None,
            flow_batch_id=None, prompt="x", prompt_hash=None, prompt_redacted=False, model=None,
            aspect_ratio=None, error_type="credit-cap-exceeded",
            error_detail="Flow quoted 4 credits, exceeding the maximum of 0.",
            started_at="2026-11-30T03:00:00.000Z",
        )
    )
    with GflowDbReader(gflow_db_path) as reader:
        assert "op:op-quote" not in {t.id for t in reader.snapshot()}


def test_charged_no_overrides_checkpoint(gflow_db_path: Path, gflow_store: DataStore) -> None:
    """检查点说走到了提交（可能扣点），但 gflow 的错误明确说没扣点：以错误里的 charged 为准。"""
    qrepo = QueueRepository(gflow_store)
    qrepo.enqueue_task("q-up", "default", "i2v", {"prompt": "fox"})
    qrepo.update_checkpoint("q-up", claimant="worker:1", phase="submit_attempted", may_have_spent=True)
    qrepo.update_task_status("q-up", status="failed", error={
        "type": "https://gflow-cli.dev/errors/media-upload-rejected", "detail": "dialog opened", "charged": "no"})
    qrepo.enqueue_task("q-yes", "default", "t2v", {"prompt": "x"})
    qrepo.update_task_status("q-yes", status="failed", error={"type": "x", "detail": "y", "charged": "yes"})
    with GflowDbReader(gflow_db_path) as reader:
        tv = {t.id: t for t in reader.snapshot()}
    up = next(t for k, t in tv.items() if k.endswith("q-up"))
    yes = next(t for k, t in tv.items() if k.endswith("q-yes"))
    assert up.may_have_spent is False and up.error and up.error["charged"] == "no"
    assert yes.may_have_spent is True
