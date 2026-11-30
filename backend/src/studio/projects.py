"""Flow 项目列表：只读 gflow.db。

作品数按 operations 里成功的生成计（status = succeeded，按 flow_project_id 归组）；
标题取 projects 表，没有标题的叫「未命名项目」。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote


class ProjectsReader:
    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection | None:
        if not self._db_path.is_file():
            return None
        conn = sqlite3.connect(f"file:{quote(self._db_path.resolve().as_posix(), safe='/:')}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def list(self) -> list[dict[str, Any]]:
        conn = self._connect()
        if conn is None:
            return []
        try:
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "operations" not in tables:
                return []
            counts = conn.execute(
                """
                SELECT flow_project_id AS pid, COUNT(*) AS n, MAX(COALESCE(completed_at, started_at)) AS last_at
                FROM operations
                WHERE flow_project_id IS NOT NULL AND flow_project_id != '' AND status = 'succeeded'
                GROUP BY flow_project_id
                """
            ).fetchall()
            titles: dict[str, str] = {}
            if "projects" in tables:
                titles = {str(r["flow_project_id"]): str(r["title"]) for r in conn.execute(
                    "SELECT flow_project_id, title FROM projects WHERE title IS NOT NULL AND title != ''")}
        finally:
            conn.close()
        out = [{"id": str(r["pid"]), "title": titles.get(str(r["pid"]), "未命名项目"), "count": int(r["n"]),
                "last_at": r["last_at"]} for r in counts]
        out.sort(key=lambda p: p["last_at"] or "", reverse=True)
        return out
