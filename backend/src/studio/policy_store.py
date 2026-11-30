"""Policy 的 SQLite 持久层。

这里不包含节奏或预算判断，Policy 只通过本模块读写数据。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class PolicyStore:
    """保存工作台策略设置、提交记录、拒绝记录和积分账本。"""

    def __init__(self, path: Path | str):
        self.path = path
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
            database = str(path)
        else:
            database = path
        self._conn = sqlite3.connect(database, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,
                task_id TEXT NOT NULL,
                at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rejections (
                id INTEGER PRIMARY KEY,
                at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cooldown (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                until REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ledger (
                id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,
                task_id TEXT NOT NULL,
                credits INTEGER NOT NULL,
                at REAL NOT NULL
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "PolicyStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def get_setting(self, key: str) -> Any | None:
        row = self._conn.execute("SELECT json FROM settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else json.loads(row["json"])

    def set_setting(self, key: str, value: Any) -> None:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        with self._conn:
            self._conn.execute(
                "INSERT INTO settings(key, json) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET json = excluded.json",
                (key, encoded),
            )

    def add_submission(self, source: str, task_id: str, at: float) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO submissions(source, task_id, at) VALUES(?, ?, ?)",
                (source, task_id, at),
            )

    def submission_times(self, since: float, until: float | None = None) -> list[float]:
        if until is None:
            rows = self._conn.execute(
                "SELECT at FROM submissions WHERE at > ? ORDER BY at ASC", (since,)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT at FROM submissions WHERE at > ? AND at <= ? ORDER BY at ASC",
                (since, until),
            ).fetchall()
        return [float(row["at"]) for row in rows]

    def add_rejection(self, at: float) -> None:
        with self._conn:
            self._conn.execute("INSERT INTO rejections(at) VALUES(?)", (at,))

    def rejection_times(self, since: float | None = None, until: float | None = None) -> list[float]:
        clauses: list[str] = []
        values: list[float] = []
        if since is not None:
            clauses.append("at >= ?")
            values.append(since)
        if until is not None:
            clauses.append("at < ?")
            values.append(until)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self._conn.execute(f"SELECT at FROM rejections{where} ORDER BY at ASC", values).fetchall()
        return [float(row["at"]) for row in rows]

    def get_cooldown(self) -> float:
        row = self._conn.execute("SELECT until FROM cooldown WHERE id = 1").fetchone()
        return 0.0 if row is None else float(row["until"])

    def set_cooldown(self, until: float) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO cooldown(id, until) VALUES(1, ?) "
                "ON CONFLICT(id) DO UPDATE SET until = excluded.until",
                (until,),
            )

    def ledger_sum(self, since: float, until: float) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(SUM(credits), 0) AS total FROM ledger WHERE at >= ? AND at < ?",
            (since, until),
        ).fetchone()
        return int(row["total"])

    def ledger_task_ids(self, source: str) -> list[str]:
        rows = self._conn.execute("SELECT task_id FROM ledger WHERE source = ? ORDER BY at", (source,)).fetchall()
        return [str(r[0]) for r in rows]

    def add_ledger(self, source: str, task_id: str, credits: int, at: float) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO ledger(source, task_id, credits, at) VALUES(?, ?, ?, ?)",
                (source, task_id, credits, at),
            )
