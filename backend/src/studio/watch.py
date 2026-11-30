"""只读监听 gflow-cli 本地数据库（gflow.db），产出统一 TaskView 快照与 Event。"""

from __future__ import annotations

import asyncio
import json
import pathlib
import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, fields
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from studio.models import Event, Source, Stage, TaskView

PROMPT_PREVIEW_MAX_CHARS = 80
ERROR_DETAIL_MAX_CHARS = 200

_BUSY_TIMEOUT_MS = 5000
_SQLITE_IN_CHUNK_SIZE = 500
_VIDEO_TASK_TYPES = frozenset({"t2v", "i2v", "r2v"})
_NON_TASK_MODES = frozenset({"upload_image"})

_REDACTED_URL = "<redacted:url>"
_REDACTED_SECRET = "<redacted:secret>"
_REDACTED_TOKEN = "<redacted:token>"

# 脱敏规则对齐 gflow_cli/data/redaction.py，防止凭据与签名链接出现在预览或错误信息中。
_SENSITIVE_QUERY_MARKERS = (
    "signature=",
    "x-goog-signature=",
    "x-goog-credential=",
    "expires=",
    "x-amz-signature=",
    "x-amz-credential=",
    "access_token=",
    "api_key=",
    "apikey=",
)

_SECRET_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b([a-z][a-z0-9+.-]{0,31}://)[^\s/@:]+:[^\s/]*@", re.IGNORECASE),
        r"\1<redacted:secret>@",
    ),
    (
        re.compile(r"https?://lh\d\.googleusercontent\.com/asb/[^\s\"'\\,\]]+", re.IGNORECASE),
        _REDACTED_URL,
    ),
    (
        re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{20,64}(?::|%3[Aa])\d{13}(?!\d)"),
        _REDACTED_TOKEN,
    ),
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE), _REDACTED_SECRET),
    (re.compile(r"SAPISIDHASH\s+\S+", re.IGNORECASE), _REDACTED_SECRET),
    (
        re.compile(
            r"(?<![\w.])(?:__Secure-(?:next-auth\.session-token|[13]PSID[A-Z]*|[13]PAPISID)"
            r"|SAPISIDHASH|SAPISID|APISID|SSID|HSID|OSID|LSID|SIDCC|SID|NID|AEC)"
            r"\s*=\s*\S+",
            re.IGNORECASE,
        ),
        _REDACTED_SECRET,
    ),
    (re.compile(r"(?<![\w.])(at|f\.sid)=[^&\s]+"), r"\1=<redacted:secret>"),
    (re.compile(r"(?:0cAF|03AF)[A-Za-z0-9_-]{100,}"), _REDACTED_TOKEN),
)

_WHITESPACE_TOKEN = re.compile(r"\S+")
_TASK_VIEW_FIELDS = tuple(f.name for f in fields(TaskView))


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _drop_signed_query_token(match: re.Match[str]) -> str:
    token = match.group()
    lowered = token.lower()
    if any(marker in lowered for marker in _SENSITIVE_QUERY_MARKERS):
        return _REDACTED_URL if ("://" in token or "?" in token) else _REDACTED_SECRET
    return token


def _scrub_sensitive(text: str) -> str:
    for pattern, replacement in _SECRET_TEXT_PATTERNS:
        text = pattern.sub(replacement, text)
    return _WHITESPACE_TOKEN.sub(_drop_signed_query_token, text)


def _normalize_kind(raw: Any) -> str:
    if not isinstance(raw, str):
        return "unknown"
    cleaned = raw.strip().lower()
    return cleaned or "unknown"


def _make_prompt_preview(raw_prompt: Any) -> str | None:
    if not isinstance(raw_prompt, str):
        return None
    stripped = raw_prompt.strip()
    if not stripped:
        return None
    scrubbed = _scrub_sensitive(stripped)
    normalized = " ".join(scrubbed.split())
    if not normalized:
        return None
    return normalized[:PROMPT_PREVIEW_MAX_CHARS]


def _extract_queue_error(raw_error_json: Any) -> dict[str, Any] | None:
    if not isinstance(raw_error_json, str) or not raw_error_json.strip():
        return None
    try:
        parsed = json.loads(raw_error_json)
    except (ValueError, TypeError):
        return {
            "type": "unknown",
            "detail": _scrub_sensitive(raw_error_json)[:ERROR_DETAIL_MAX_CHARS],
        }
    if not isinstance(parsed, dict) or not parsed:
        return None
    raw_type = parsed.get("type") or parsed.get("class") or parsed.get("title") or "unknown"
    raw_detail = parsed.get("detail")
    if raw_detail is None:
        raw_detail = parsed.get("message")
    err_type = _scrub_sensitive(str(raw_type))
    detail: str | None = None
    if raw_detail is not None:
        detail_str = _scrub_sensitive(str(raw_detail)).strip()
        if detail_str:
            detail = detail_str[:ERROR_DETAIL_MAX_CHARS]
    out: dict[str, Any] = {"type": err_type, "detail": detail}
    if isinstance(parsed.get("charged"), str):
        out["charged"] = parsed["charged"]   # gflow 自己判断的「扣没扣点」：no / yes / maybe
    return out


def _extract_operation_error(error_type: Any, error_detail: Any) -> dict[str, Any] | None:
    has_type = isinstance(error_type, str) and bool(error_type.strip())
    has_detail = isinstance(error_detail, str) and bool(error_detail.strip())
    if not has_type and not has_detail:
        return None
    err_type = _scrub_sensitive(error_type.strip()) if has_type else "unknown"
    detail = _scrub_sensitive(error_detail.strip())[:ERROR_DETAIL_MAX_CHARS] if has_detail else None
    return {"type": err_type, "detail": detail}


def _safe_json_dict(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _safe_str_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str) and item]


def _sort_key_iso(ts: str) -> tuple[float, str]:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return (dt.timestamp(), ts)
    except ValueError:
        return (float("-inf"), ts)


def _task_to_dict(task: TaskView) -> dict[str, Any]:
    data = asdict(task)
    data["media_ids"] = list(task.media_ids)
    return data


def map_stage(
    raw_status: str,
    *,
    checkpoint: dict[str, Any] | None = None,
    from_operations: bool = False,
) -> Stage:
    """将 gflow 队列行或操作行的原始状态与检查点映射为统一 Stage。

    纯函数：队列终态（completed/failed/cancelled/indeterminate/abandoned）优先于检查点阶段，
    因为视频完成或失败时 checkpoint.phase 仍停留在 remote_started。
    """
    status = raw_status.strip().lower()
    if from_operations:
        if status == "started":
            return "generating"
        if status == "succeeded":
            return "done"
        if status == "failed":
            return "failed"
        return "unknown"

    if status == "pending":
        return "queued"
    if status == "completed":
        return "done"
    if status == "failed":
        return "failed"
    if status == "cancelled":
        return "cancelled"
    if status in ("indeterminate", "abandoned"):
        return "unknown"
    if status == "processing":
        phase_raw = checkpoint.get("phase") if isinstance(checkpoint, dict) else None
        phase = phase_raw.strip().lower() if isinstance(phase_raw, str) else ""
        if not phase or phase in ("claimed", "submit_refused"):
            return "preparing"
        if phase == "submit_attempted":
            return "submitted"
        if phase in ("remote_started", "completed"):
            return "generating"
        if isinstance(checkpoint, dict) and checkpoint.get("may_have_spent") is True:
            return "generating"
        return "preparing"
    return "unknown"


class GflowDbReader:
    """只读访问 gflow-cli 的 SQLite 数据库，将队列任务与终端操作统一为 TaskView。"""

    def __init__(
        self,
        db_path: pathlib.Path,
        app_task_ids: Callable[[], set[str]] = lambda: set(),
    ) -> None:
        self._db_path = pathlib.Path(db_path)
        self._app_task_ids = app_task_ids
        self._conn: sqlite3.Connection | None = None
        self._file_id: tuple[int, int] | None = None
        if self._db_path.exists():
            self._open()

    @property
    def conn(self) -> sqlite3.Connection | None:
        return self._conn

    def _open(self, file_id: tuple[int, int] | None = None) -> sqlite3.Connection:
        if file_id is None:
            st = self._db_path.stat()
            file_id = (st.st_dev, st.st_ino)
        uri_path = quote(self._db_path.resolve().as_posix(), safe="/:")
        conn = sqlite3.connect(
            f"file:{uri_path}?mode=ro",
            uri=True,
            isolation_level=None,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        self._file_id = file_id
        return conn

    def _ensure_open(self) -> sqlite3.Connection | None:
        try:
            st = self._db_path.stat()
        except FileNotFoundError:
            self.close()
            return None
        cur_file_id = (st.st_dev, st.st_ino)
        if self._conn is not None and self._file_id != cur_file_id:
            self.close()
        if self._conn is None:
            return self._open(cur_file_id)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
                self._file_id = None

    def __enter__(self) -> GflowDbReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def snapshot(self, limit: int = 200) -> list[TaskView]:
        if limit <= 0:
            return []
        conn = self._ensure_open()
        if conn is None:
            return []

        app_ids = set(self._app_task_ids())
        conn.execute("BEGIN")
        try:
            tables = {
                str(row["name"])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            has_queue = "generation_queue" in tables
            has_ops = "operations" in tables
            has_op_assets = "operation_assets" in tables and "assets" in tables

            tasks: list[TaskView] = []
            linked_catalog_op_ids: set[str] = set()
            linked_flow_op_keys: set[tuple[str, str]] = set()
            linked_output_media_keys: set[tuple[str, str, str]] = set()

            if has_queue:
                queue_cols = {
                    str(row["name"])
                    for row in conn.execute("PRAGMA table_info(generation_queue)").fetchall()
                }
                has_checkpoint = "checkpoint_json" in queue_cols
                tasks.extend(self._read_queue_tasks(conn, app_ids, limit, has_checkpoint))
                if has_ops:
                    (
                        linked_catalog_op_ids,
                        linked_flow_op_keys,
                        linked_output_media_keys,
                    ) = self._collect_queue_links(conn, has_checkpoint)

            if has_ops:
                tasks.extend(
                    self._read_unlinked_operations(
                        conn,
                        limit=limit,
                        has_op_assets=has_op_assets,
                        linked_catalog_op_ids=linked_catalog_op_ids,
                        linked_flow_op_keys=linked_flow_op_keys,
                        linked_output_media_keys=linked_output_media_keys,
                    )
                )
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")

        tasks.sort(key=lambda t: (_sort_key_iso(t.updated_at), t.id), reverse=True)
        return tasks[:limit]

    def _read_queue_tasks(
        self,
        conn: sqlite3.Connection,
        app_ids: set[str],
        limit: int,
        has_checkpoint: bool,
    ) -> list[TaskView]:
        checkpoint_col = "checkpoint_json" if has_checkpoint else "NULL AS checkpoint_json"
        rows = conn.execute(
            f"""
            SELECT
                task_id,
                profile_name,
                task_type,
                payload_json,
                status,
                flow_media_id,
                error_json,
                {checkpoint_col},
                created_at,
                updated_at
            FROM generation_queue
            ORDER BY updated_at DESC, task_id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        results: list[TaskView] = []
        for row in rows:
            task_id = str(row["task_id"])
            profile = str(row["profile_name"]) if row["profile_name"] else "default"
            payload = _safe_json_dict(row["payload_json"]) or {}
            checkpoint = _safe_json_dict(row["checkpoint_json"])
            raw_status = str(row["status"])
            stage = map_stage(raw_status, checkpoint=checkpoint, from_operations=False)
            source: Source = "app" if task_id in app_ids else "mcp"
            kind = _normalize_kind(row["task_type"])
            raw_model = payload.get("model")
            model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
            prompt_preview = _make_prompt_preview(payload.get("prompt"))

            may_have_spent: bool | None = None
            if checkpoint is not None and isinstance(checkpoint.get("may_have_spent"), bool):
                may_have_spent = checkpoint["may_have_spent"]
            queue_error = _extract_queue_error(row["error_json"])
            # gflow 在错误里给出的「扣没扣点」比检查点更准（检查点只知道走到了哪一步）
            charged = queue_error.get("charged") if queue_error else None
            if charged == "no":
                may_have_spent = False
            elif charged == "yes":
                may_have_spent = True

            media_list: list[str] = []
            if checkpoint is not None:
                media_list.extend(_safe_str_list(checkpoint.get("media_ids")))
            flow_media_id = row["flow_media_id"]
            if isinstance(flow_media_id, str) and flow_media_id and flow_media_id not in media_list:
                media_list.append(flow_media_id)

            results.append(
                TaskView(
                    id=task_id,
                    source=source,
                    kind=kind,
                    stage=stage,
                    raw_status=raw_status,
                    created_at=str(row["created_at"]),
                    updated_at=str(row["updated_at"]),
                    profile=profile,
                    model=model,
                    prompt_preview=prompt_preview,
                    may_have_spent=may_have_spent,
                    media_ids=tuple(dict.fromkeys(media_list)),
                    error=queue_error,
                )
            )
        return results

    def _collect_queue_links(
        self,
        conn: sqlite3.Connection,
        has_checkpoint: bool,
    ) -> tuple[set[str], set[tuple[str, str]], set[tuple[str, str, str]]]:
        """收集全量队列行与 operations 表的关联键，用于严格去重。"""
        if has_checkpoint:
            sql = """
                SELECT
                    profile_name,
                    task_type,
                    flow_media_id,
                    CASE WHEN json_valid(payload_json)
                         THEN json_extract(payload_json, '$.mode') END AS payload_mode,
                    CASE WHEN json_valid(checkpoint_json)
                         THEN json_extract(checkpoint_json, '$.catalog_operation_id') END AS catalog_operation_id,
                    CASE WHEN json_valid(checkpoint_json)
                         THEN json_extract(checkpoint_json, '$.operation_id') END AS checkpoint_operation_id,
                    CASE WHEN json_valid(checkpoint_json)
                         THEN json_extract(checkpoint_json, '$.media_ids') END AS checkpoint_media_ids_json
                FROM generation_queue
            """
        else:
            sql = """
                SELECT
                    profile_name,
                    task_type,
                    flow_media_id,
                    CASE WHEN json_valid(payload_json)
                         THEN json_extract(payload_json, '$.mode') END AS payload_mode,
                    NULL AS catalog_operation_id,
                    NULL AS checkpoint_operation_id,
                    NULL AS checkpoint_media_ids_json
                FROM generation_queue
            """

        linked_catalog_op_ids: set[str] = set()
        linked_flow_op_keys: set[tuple[str, str]] = set()
        linked_output_media_keys: set[tuple[str, str, str]] = set()

        for row in conn.execute(sql):
            profile = str(row["profile_name"]) if row["profile_name"] else "default"
            task_kind = _normalize_kind(row["task_type"])

            catalog_op_id = row["catalog_operation_id"]
            if isinstance(catalog_op_id, str) and catalog_op_id:
                linked_catalog_op_ids.add(catalog_op_id)

            cp_op_id = row["checkpoint_operation_id"]
            if isinstance(cp_op_id, str) and cp_op_id:
                linked_flow_op_keys.add((profile, cp_op_id))

            media_ids = _safe_str_list(row["checkpoint_media_ids_json"])
            flow_media_id = row["flow_media_id"]
            if isinstance(flow_media_id, str) and flow_media_id:
                media_ids.append(flow_media_id)

            if media_ids:
                modes = {task_kind}
                payload_mode = row["payload_mode"]
                if isinstance(payload_mode, str) and payload_mode.strip():
                    modes.add(_normalize_kind(payload_mode))
                elif task_kind in _VIDEO_TASK_TYPES:
                    # worker/codec.py:396：视频 payload 缺省 mode 时默认走 t2v
                    modes.add("t2v")
                for mid in media_ids:
                    for mode in modes:
                        linked_output_media_keys.add((profile, mid, mode))

        return linked_catalog_op_ids, linked_flow_op_keys, linked_output_media_keys

    def _fetch_operation_output_media(
        self,
        conn: sqlite3.Connection,
        operation_ids: list[str],
    ) -> dict[str, tuple[str, ...]]:
        if not operation_ids:
            return {}
        media_by_op: dict[str, list[str]] = {}
        for i in range(0, len(operation_ids), _SQLITE_IN_CHUNK_SIZE):
            chunk = operation_ids[i : i + _SQLITE_IN_CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""
                SELECT oa.operation_id, a.flow_media_id
                FROM operation_assets oa
                JOIN assets a ON a.id = oa.asset_id
                WHERE oa.role = 'output'
                  AND oa.operation_id IN ({placeholders})
                ORDER BY oa.operation_id, oa.position ASC, a.created_at ASC, a.id ASC
                """,
                chunk,
            ).fetchall()
            for row in rows:
                mid = row["flow_media_id"]
                if isinstance(mid, str) and mid:
                    media_by_op.setdefault(str(row["operation_id"]), []).append(mid)
        return {op_id: tuple(dict.fromkeys(mids)) for op_id, mids in media_by_op.items()}

    def _read_unlinked_operations(
        self,
        conn: sqlite3.Connection,
        *,
        limit: int,
        has_op_assets: bool,
        linked_catalog_op_ids: set[str],
        linked_flow_op_keys: set[tuple[str, str]],
        linked_output_media_keys: set[tuple[str, str, str]],
    ) -> list[TaskView]:
        cursor = conn.execute(
            """
            SELECT
                id,
                profile_name,
                command,
                mode,
                prompt,
                prompt_redacted,
                model,
                status,
                started_at,
                completed_at,
                error_type,
                error_detail,
                flow_operation_id
            FROM operations
            ORDER BY COALESCE(completed_at, started_at) DESC, id DESC
            """
        )

        results: list[TaskView] = []
        batch_size = max(limit, 100)
        while len(results) < limit:
            batch = cursor.fetchmany(batch_size)
            if not batch:
                break
            op_ids = [str(row["id"]) for row in batch]
            media_by_op = (
                self._fetch_operation_output_media(conn, op_ids) if has_op_assets else {}
            )

            for row in batch:
                op_id = str(row["id"])
                profile = str(row["profile_name"]) if row["profile_name"] else "default"
                command = row["command"]
                mode = _normalize_kind(row["mode"])
                flow_op_id = row["flow_operation_id"]
                output_media_ids = media_by_op.get(op_id, ())

                # 去重规则 1：图片任务完成后写入 checkpoint.catalog_operation_id = operations.id
                if op_id in linked_catalog_op_ids:
                    continue
                # 去重规则 2：视频/编辑任务写入 checkpoint.operation_id = operations.flow_operation_id
                if isinstance(flow_op_id, str) and flow_op_id and (profile, flow_op_id) in linked_flow_op_keys:
                    continue
                # 去重规则 3：通过 operation_assets(role='output') -> assets.flow_media_id 与队列行关联
                if any((profile, mid, mode) in linked_output_media_keys for mid in output_media_ids):
                    continue
                # 去重规则 4：worker/daemon.py:723 镜像队列失败行时写 command="worker <task_type>"
                if isinstance(command, str) and command.startswith("worker "):
                    continue
                # 不是一次生成：图生图/图生视频自动上传参考图时写的记录（services/reference_uploads.py:151）
                if mode in _NON_TASK_MODES:
                    continue
                # 核价（--max-credits 0）在提交前被拦下，没扣点，不是一次生成
                if str(row["error_type"] or "").endswith("credit-cap-exceeded"):
                    continue

                raw_status = str(row["status"])
                stage = map_stage(raw_status, from_operations=True)
                started_at = str(row["started_at"])
                completed_at = row["completed_at"]
                updated_at = str(completed_at) if isinstance(completed_at, str) and completed_at else started_at
                raw_model = row["model"]
                model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
                prompt_redacted = bool(row["prompt_redacted"])
                prompt_preview = None if prompt_redacted else _make_prompt_preview(row["prompt"])

                results.append(
                    TaskView(
                        id=f"op:{op_id}",
                        source="term",
                        kind=mode,
                        stage=stage,
                        raw_status=raw_status,
                        created_at=started_at,
                        updated_at=updated_at,
                        profile=profile,
                        model=model,
                        prompt_preview=prompt_preview,
                        may_have_spent=None,
                        media_ids=output_media_ids,
                        error=_extract_operation_error(row["error_type"], row["error_detail"]),
                    )
                )
                if len(results) >= limit:
                    break
        return results


def diff(prev: dict[str, TaskView], cur: dict[str, TaskView], now_iso: str) -> list[Event]:
    """对比前后两次 TaskView 快照，产出 created / stage / updated / removed 事件。"""
    events: list[Event] = []
    for task_id, cur_task in cur.items():
        prev_task = prev.get(task_id)
        if prev_task is None:
            events.append(
                Event(
                    type="task.created",
                    at=now_iso,
                    task_id=task_id,
                    data={"task": _task_to_dict(cur_task)},
                )
            )
            continue
        if prev_task == cur_task:
            continue
        if prev_task.stage != cur_task.stage:
            events.append(
                Event(
                    type="task.stage",
                    at=now_iso,
                    task_id=task_id,
                    data={
                        "from": prev_task.stage,
                        "to": cur_task.stage,
                        "task": _task_to_dict(cur_task),
                    },
                )
            )
            continue
        changed = [
            name for name in _TASK_VIEW_FIELDS if getattr(prev_task, name) != getattr(cur_task, name)
        ]
        events.append(
            Event(
                type="task.updated",
                at=now_iso,
                task_id=task_id,
                data={
                    "changed": changed,
                    "task": _task_to_dict(cur_task),
                },
            )
        )

    for task_id, prev_task in prev.items():
        if task_id not in cur:
            events.append(
                Event(
                    type="task.removed",
                    at=now_iso,
                    task_id=task_id,
                    data={"task": _task_to_dict(prev_task)},
                )
            )
    return events


class Watcher:
    """定时轮询 GflowDbReader 并以异步事件流输出任务变化。"""

    def __init__(self, reader: GflowDbReader, interval_s: float = 0.5) -> None:
        if interval_s <= 0:
            raise ValueError("interval_s must be positive")
        self._reader = reader
        self._interval_s = interval_s
        self._latest: list[TaskView] = []

    def latest(self) -> list[TaskView]:
        return list(self._latest)

    async def events(self) -> AsyncIterator[Event]:
        baseline = self._reader.snapshot()
        self._latest = baseline
        prev: dict[str, TaskView] = {task.id: task for task in baseline}
        while True:
            await asyncio.sleep(self._interval_s)
            current = self._reader.snapshot()
            self._latest = current
            cur: dict[str, TaskView] = {task.id: task for task in current}
            batch = diff(prev, cur, _utc_now_iso())
            prev = cur
            for event in batch:
                yield event
