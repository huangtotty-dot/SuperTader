# -*- coding: utf-8 -*-
"""SQLite 持久化运行协调：输入指纹幂等、租约恢复和有界重试。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import time
import uuid

from .contracts import InputRef, make_run_key


class RunCoordinator:
    def __init__(self, root: Path, db_path: Path | None = None):
        self.root = Path(root)
        self.db_path = Path(db_path) if db_path else self.root / "t_io" / "data_control" / "runs.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(self.db_path, timeout=5.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=5000")
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def _init_db(self):
        with self._connect() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS runs(
                run_key TEXT PRIMARY KEY, dataset_id TEXT NOT NULL,
                trade_date TEXT NOT NULL, status TEXT NOT NULL,
                run_id TEXT, lease_owner TEXT, lease_expires REAL,
                retry_at REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_runs_status_retry ON runs(status,retry_at)")

    def request(self, *, dataset_id: str, trade_date: str, params_hash: str,
                code_version: str, inputs=()) -> dict:
        inputs = tuple(inputs)
        run_key = make_run_key(dataset_id, trade_date, params_hash, code_version, inputs)
        now = self._now()
        with self._connect() as con:
            con.execute("""INSERT OR IGNORE INTO runs(
                run_key,dataset_id,trade_date,status,retry_at,created_at,updated_at)
                VALUES(?,?,?,'requested',0,?,?)""",
                        (run_key, dataset_id, trade_date, now, now))
        return self.get(run_key)

    def begin(self, run_key: str, owner: str, lease_seconds: float = 300.0,
              now_ts: float | None = None) -> dict | None:
        now_ts = time.time() if now_ts is None else float(now_ts)
        now = self._now()
        run_id = uuid.uuid4().hex
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM runs WHERE run_key=?", (run_key,)).fetchone()
            if row is None:
                raise KeyError(f"unknown_run_key:{run_key}")
            if row["status"] == "succeeded":
                con.rollback()
                return dict(row)
            if row["status"] == "running" and float(row["lease_expires"] or 0) > now_ts:
                con.rollback()
                return None
            if row["status"] in ("failed", "interrupted") and float(row["retry_at"] or 0) > now_ts:
                con.rollback()
                return None
            con.execute("""UPDATE runs SET status='running',run_id=?,lease_owner=?,
                lease_expires=?,retry_at=0,attempts=attempts+1,error=NULL,updated_at=?
                WHERE run_key=?""",
                        (run_id, owner, now_ts + max(1.0, float(lease_seconds)), now, run_key))
        return self.get(run_key)

    def heartbeat(self, run_id: str, owner: str, lease_seconds: float = 300.0,
                  now_ts: float | None = None) -> bool:
        now_ts = time.time() if now_ts is None else float(now_ts)
        with self._connect() as con:
            cur = con.execute("""UPDATE runs SET lease_expires=?,updated_at=?
                WHERE run_id=? AND lease_owner=? AND status='running'""",
                              (now_ts + max(1.0, float(lease_seconds)), self._now(), run_id, owner))
            return cur.rowcount == 1

    def finish(self, run_id: str, owner: str, success: bool,
               error: str | None = None, retry_delay: float = 1800.0,
               now_ts: float | None = None) -> dict:
        now_ts = time.time() if now_ts is None else float(now_ts)
        status = "succeeded" if success else "failed"
        with self._connect() as con:
            cur = con.execute("""UPDATE runs SET status=?,lease_expires=NULL,
                retry_at=?,error=?,updated_at=? WHERE run_id=? AND lease_owner=? AND status='running'""",
                              (status, 0 if success else now_ts + max(0.0, float(retry_delay)),
                               (error or "")[:2000] or None, self._now(), run_id, owner))
            if cur.rowcount != 1:
                raise RuntimeError(f"run_lease_lost:{run_id}")
            key = con.execute("SELECT run_key FROM runs WHERE run_id=?", (run_id,)).fetchone()[0]
        return self.get(key)

    def reconcile_expired(self, now_ts: float | None = None) -> list[dict]:
        now_ts = time.time() if now_ts is None else float(now_ts)
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            rows = con.execute("SELECT run_key FROM runs WHERE status='running' AND lease_expires<=?",
                               (now_ts,)).fetchall()
            keys = [r[0] for r in rows]
            con.execute("""UPDATE runs SET status='interrupted',run_id=NULL,lease_owner=NULL,
                lease_expires=NULL,retry_at=?,error='lease_expired',updated_at=?
                WHERE status='running' AND lease_expires<=?""",
                        (now_ts, self._now(), now_ts))
        return [self.get(k) for k in keys]

    def get(self, run_key: str) -> dict:
        with self._connect() as con:
            row = con.execute("SELECT * FROM runs WHERE run_key=?", (run_key,)).fetchone()
        if row is None:
            raise KeyError(f"unknown_run_key:{run_key}")
        return dict(row)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
