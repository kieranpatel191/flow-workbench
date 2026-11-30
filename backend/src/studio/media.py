"""媒体库：只读访问 gflow.db 的本地作品记录，并提供安全文件定位与 ffmpeg 缩略图缓存。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
from datetime import UTC, datetime
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import structlog

from studio.watch import _make_prompt_preview

log = structlog.get_logger(__name__)

_BUSY_TIMEOUT_MS = 5000
_THUMB_TIMEOUT_S = 30.0
_MAX_THUMB_WIDTH = 4096


_DERIVED_RE = re.compile(r"^(?P<mid>[0-9a-fA-F-]{8,64})_(?P<scale>270p|360p|720p|1080p|2k|4k)\.(?P<ext>mp4|mov|webm|gif|png|jpe?g|webp)$", re.IGNORECASE)
_DERIVED_MAX_DEPTH = 3


def _gflow_output_dir() -> Path | None:
    try:
        from gflow_cli.config import get_settings

        return Path(get_settings().output_dir)
    except Exception:  # noqa: BLE001 - 读不到就不扫超分文件
        return None


def _scan_derived(root: Path | None) -> dict[str, list[tuple[str, str, Path]]]:
    """在下载目录里找超分版本：返回 {原媒体ID: [(清晰度, 种类, 路径)]}。只看三层以内。"""
    found: dict[str, list[tuple[str, str, Path]]] = {}
    if root is None or not root.is_dir():
        return found
    base_depth = len(root.resolve().parts)
    for dirpath, dirnames, filenames in os.walk(root):
        if len(Path(dirpath).resolve().parts) - base_depth >= _DERIVED_MAX_DEPTH:
            dirnames[:] = []
        for name in filenames:
            m = _DERIVED_RE.match(name)
            if not m:
                continue
            ext = m["ext"].lower()
            kind = "video" if ext in ("mp4", "mov", "webm") else "image"
            found.setdefault(m["mid"].lower(), []).append((m["scale"].lower(), kind, Path(dirpath) / name))
    return found


def _is_safe_asset_id(asset_id: Any) -> bool:
    if not isinstance(asset_id, str) or not asset_id:
        return False
    if asset_id in (".", "..") or ".." in asset_id:
        return False
    if "\x00" in asset_id or "/" in asset_id or "\\" in asset_id:
        return False
    return True


def _safe_existing_file(raw_path: Any) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        return None
    p = Path(raw_path)
    if not p.is_absolute() or ".." in p.parts:
        return None
    try:
        resolved = p.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved if resolved.is_file() else None


class MediaLibrary:
    """只读访问 gflow.db 的作品表，严格过滤被取代（superseded）与云端文件。"""

    def __init__(self, db_path: Path, thumbs_dir: Path, out_dir: Path | None = None) -> None:
        self._db_path = Path(db_path)
        self._thumbs_dir = Path(thumbs_dir)
        # gflow 的下载目录：超分出来的文件不登记进数据库，只按「<原媒体ID>_<清晰度>.<扩展名>」存在这里
        self._out_dir = Path(out_dir) if out_dir is not None else _gflow_output_dir()
        self._derived: dict[str, tuple[str, Path]] = {}
        self._conn: sqlite3.Connection | None = None
        self._file_id: tuple[int, int] | None = None
        self._lock = threading.Lock()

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
            check_same_thread=False,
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
            self._close_unlocked()
            return None
        cur_file_id = (st.st_dev, st.st_ino)
        if self._conn is not None and self._file_id != cur_file_id:
            self._close_unlocked()
        if self._conn is None:
            return self._open(cur_file_id)
        return self._conn

    def _close_unlocked(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
                self._file_id = None

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def __enter__(self) -> MediaLibrary:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @staticmethod
    def _schema_flags(conn: sqlite3.Connection) -> tuple[set[str], bool, bool]:
        tables = {
            str(row["name"])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "local_files" not in tables:
            return tables, False, False
        lf_cols = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(local_files)").fetchall()
        }
        return tables, ("superseded_at" in lf_cols), ("storage_provider" in lf_cols)

    hidden: Any = ()   # 由 Studio 注入：收进废纸篓的作品 ID

    def list(self, limit: int = 200, kind: str | None = None, include_hidden: bool = False) -> list[dict[str, Any]]:
        items = self._list(limit, kind)
        return items if include_hidden else [i for i in items if i["id"] not in self.hidden and i.get("parent_id") not in self.hidden]

    def _list(self, limit: int = 200, kind: str | None = None) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        norm_kind = kind.strip().lower() if isinstance(kind, str) and kind.strip() else None

        with self._lock:
            conn = self._ensure_open()
            if conn is None:
                return []

            conn.execute("BEGIN")
            try:
                tables, has_superseded, has_storage = self._schema_flags(conn)
                if "assets" not in tables or "local_files" not in tables:
                    return []

                has_ops = "operations" in tables and "operation_assets" in tables
                superseded_clause = "AND superseded_at IS NULL" if has_superseded else ""
                storage_clause = "AND storage_provider IS NULL" if has_storage else ""
                where_clause = "WHERE a.kind = ?" if norm_kind is not None else ""
                params: list[Any] = [norm_kind, limit] if norm_kind is not None else [limit]

                if has_ops:
                    sql = f"""
                        WITH active_files AS (
                            SELECT
                                asset_id,
                                path,
                                ROW_NUMBER() OVER (
                                    PARTITION BY asset_id
                                    ORDER BY created_at DESC, id DESC
                                ) AS rn
                            FROM local_files
                            WHERE path IS NOT NULL AND path != ''
                              {superseded_clause}
                              {storage_clause}
                        ),
                        latest_ops AS (
                            SELECT
                                oa.asset_id,
                                o.id AS operation_id,
                                o.command AS command,
                                o.prompt AS prompt,
                                o.prompt_redacted AS prompt_redacted,
                                o.model AS op_model,
                                o.flow_project_id AS project_id,
                                ROW_NUMBER() OVER (
                                    PARTITION BY oa.asset_id
                                    ORDER BY o.started_at DESC, o.id DESC
                                ) AS rn
                            FROM operation_assets oa
                            JOIN operations o ON o.id = oa.operation_id
                            WHERE oa.role = 'output'
                        )
                        SELECT
                            a.id,
                            a.flow_media_id,
                            a.kind,
                            af.path,
                            a.created_at,
                            a.model,
                            a.duration_seconds,
                            lo.operation_id,
                            lo.command,
                            lo.prompt,
                            lo.prompt_redacted,
                            lo.op_model,
                            lo.project_id
                        FROM assets a
                        JOIN active_files af ON af.asset_id = a.id AND af.rn = 1
                        LEFT JOIN latest_ops lo ON lo.asset_id = a.id AND lo.rn = 1
                        {where_clause}
                        ORDER BY a.created_at DESC, a.id DESC
                        LIMIT ?
                    """
                else:
                    sql = f"""
                        WITH active_files AS (
                            SELECT
                                asset_id,
                                path,
                                ROW_NUMBER() OVER (
                                    PARTITION BY asset_id
                                    ORDER BY created_at DESC, id DESC
                                ) AS rn
                            FROM local_files
                            WHERE path IS NOT NULL AND path != ''
                              {superseded_clause}
                              {storage_clause}
                        )
                        SELECT
                            a.id,
                            a.flow_media_id,
                            a.kind,
                            af.path,
                            a.created_at,
                            a.model,
                            a.duration_seconds,
                            NULL AS operation_id,
                            NULL AS command,
                            NULL AS prompt,
                            0 AS prompt_redacted,
                            NULL AS op_model,
                            NULL AS project_id
                        FROM assets a
                        JOIN active_files af ON af.asset_id = a.id AND af.rn = 1
                        {where_clause}
                        ORDER BY a.created_at DESC, a.id DESC
                        LIMIT ?
                    """

                rows = conn.execute(sql, params).fetchall()
                titles: dict[str, str] = {}
                if "projects" in tables:
                    titles = {str(r["flow_project_id"]): str(r["title"]) for r in conn.execute(
                        "SELECT flow_project_id, title FROM projects WHERE title IS NOT NULL AND title != ''").fetchall()}
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")

        items: list[dict[str, Any]] = []
        for row in rows:
            # 只列生成的作品：图生视频等自动上传的参考图（command="image upload"）不进媒体库
            if isinstance(row["command"], str) and row["command"].strip() == "image upload":
                continue
            raw_path = row["path"]
            path_str = str(raw_path) if isinstance(raw_path, str) and raw_path else None
            exists = _safe_existing_file(path_str) is not None if path_str is not None else False
            item_kind = str(row["kind"]).strip().lower()
            raw_model = row["model"] if (isinstance(row["model"], str) and row["model"].strip()) else row["op_model"]
            model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
            prompt_redacted = bool(row["prompt_redacted"])
            prompt_preview = None if prompt_redacted else _make_prompt_preview(row["prompt"])
            duration_s = (
                float(row["duration_seconds"])
                if item_kind == "video" and row["duration_seconds"] is not None
                else None
            )
            items.append(
                {
                    "id": str(row["id"]),
                    "media_id": str(row["flow_media_id"]),
                    "kind": item_kind,
                    "path": path_str,
                    "exists": exists,
                    "created_at": str(row["created_at"]),
                    "prompt_preview": prompt_preview,
                    "model": model,
                    "duration_s": duration_s,
                    "operation_id": str(row["operation_id"]) if row["operation_id"] is not None else None,
                    "command": str(row["command"]) if row["command"] is not None else None,
                    "project_id": str(row["project_id"]) if row["project_id"] else None,
                    "project_title": titles.get(str(row["project_id"])) if row["project_id"] else None,
                }
            )
        return self._with_derived(items, kind)

    def _with_derived(self, items: list[dict[str, Any]], kind: str | None) -> list[dict[str, Any]]:
        """把下载目录里的超分版本挂到原片后面：id 以 d_ 开头，带 parent_id 和 variant（清晰度）。"""
        found = _scan_derived(self._out_dir)
        derived_map: dict[str, tuple[str, Path]] = {}
        out: list[dict[str, Any]] = []
        for it in items:
            out.append(it)
            for scale, dkind, path in sorted(found.get(str(it.get("media_id") or "").lower(), []), key=lambda x: x[0]):
                if kind is not None and dkind != kind:
                    continue
                did = "d_" + hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:20]
                derived_map[did] = (dkind, path.resolve())
                try:
                    mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                except OSError:
                    continue
                out.append({**it, "id": did, "kind": dkind, "path": str(path), "exists": True, "created_at": mtime,
                            "operation_id": None, "command": "upscale", "parent_id": it["id"], "variant": scale})
        self._derived = derived_map
        return out

    def _lookup_asset_file(self, asset_id: str) -> tuple[str, Path] | None:
        if not _is_safe_asset_id(asset_id):
            return None
        if asset_id.startswith("d_"):
            # 只认最近一次扫描到的超分文件；服务刚重启时先扫一遍
            if asset_id not in self._derived:
                self.list()
            hit = self._derived.get(asset_id)
            return hit if hit is not None and hit[1].is_file() else None
        with self._lock:
            conn = self._ensure_open()
            if conn is None:
                return None

            conn.execute("BEGIN")
            try:
                tables, has_superseded, has_storage = self._schema_flags(conn)
                if "assets" not in tables or "local_files" not in tables:
                    return None
                superseded_clause = "AND lf.superseded_at IS NULL" if has_superseded else ""
                storage_clause = "AND lf.storage_provider IS NULL" if has_storage else ""
                row = conn.execute(
                    f"""
                    SELECT a.kind, lf.path
                    FROM local_files lf
                    JOIN assets a ON a.id = lf.asset_id
                    WHERE lf.asset_id = ?
                      AND lf.path IS NOT NULL AND lf.path != ''
                      {superseded_clause}
                      {storage_clause}
                    ORDER BY lf.created_at DESC, lf.id DESC
                    LIMIT 1
                    """,
                    (asset_id,),
                ).fetchone()
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")

        if row is None:
            return None
        resolved = _safe_existing_file(row["path"])
        if resolved is None:
            return None
        return str(row["kind"]).strip().lower(), resolved

    def file_path(self, asset_id: str) -> Path | None:
        found = self._lookup_asset_file(asset_id)
        return found[1] if found is not None else None

    async def _run_ffmpeg(self, cmd: list[str]) -> bool:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            log.warning("media.thumb_exec_failed", error=str(exc))
            return False
        try:
            _, err = await asyncio.wait_for(proc.communicate(), _THUMB_TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            log.warning("media.thumb_timeout", cmd=cmd[:4])
            return False
        if proc.returncode != 0:
            log.warning("media.thumb_ffmpeg_failed", code=proc.returncode, stderr=err.decode(errors="replace")[:200])
            return False
        return True

    async def thumb(self, asset_id: str, width: int = 480) -> Path | None:
        if not _is_safe_asset_id(asset_id):
            return None
        if not isinstance(width, int) or isinstance(width, bool) or not 1 <= width <= _MAX_THUMB_WIDTH:
            return None

        found = self._lookup_asset_file(asset_id)
        if found is None:
            return None
        kind, src_path = found

        thumbs_root = self._thumbs_dir.resolve()
        thumb_path = (thumbs_root / f"{asset_id}_{width}.jpg").resolve()
        if thumb_path.parent != thumbs_root:
            return None

        try:
            if thumb_path.is_file():
                t_stat = thumb_path.stat()
                s_stat = src_path.stat()
                if t_stat.st_size > 0 and t_stat.st_mtime >= s_stat.st_mtime:
                    return thumb_path
        except OSError:
            pass

        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin is None:
            return None

        self._thumbs_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = thumbs_root / f".{asset_id}_{width}_{uuid.uuid4().hex[:8]}.tmp.jpg"
        vf = f"scale={width}:-2"

        if kind == "video":
            attempts = [
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", "00:00:01", "-i", str(src_path),
                    "-frames:v", "1", "-vf", vf, "-q:v", "3", str(tmp_path),
                ],
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", "0", "-i", str(src_path),
                    "-frames:v", "1", "-vf", vf, "-q:v", "3", str(tmp_path),
                ],
            ]
        else:
            attempts = [
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(src_path),
                    "-frames:v", "1", "-vf", vf, "-q:v", "3", str(tmp_path),
                ]
            ]

        try:
            for cmd in attempts:
                tmp_path.unlink(missing_ok=True)
                ok = await self._run_ffmpeg(cmd)
                if ok and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                    os.replace(tmp_path, thumb_path)
                    return thumb_path
            return None
        finally:
            tmp_path.unlink(missing_ok=True)
