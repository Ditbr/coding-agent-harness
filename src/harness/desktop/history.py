"""Workspace-scoped snapshots and events for desktop Solve sessions."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import time
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

_VERSION = 1
_LIMIT = 50
_BUSY_TIMEOUT = 2
_ACTIVE = "status IN ('running', 'cancelling')"
ROLLBACK_UNAVAILABLE = "Rollback is only available in the session that ran the task."
HISTORY_FILES = ("history.sqlite", "history.sqlite-wal", "history.sqlite-shm", "history.sqlite.bak")


def workspace_key(repo: Path) -> str:
    return hashlib.sha256(str(repo.resolve()).encode("utf-8")).hexdigest()


class DesktopHistoryStore:
    def __init__(
        self, settings_path: Path | None = None, *, limit: int = _LIMIT, read_only: bool = False,
    ) -> None:
        self._path = settings_path.parent.absolute() / HISTORY_FILES[0] if settings_path is not None else None
        self._limit = limit
        self._lock = Lock()
        self._db: sqlite3.Connection | None = None
        self._read_only = read_only
        self.degraded = False
        self.degraded_reason = ""
        exists = False
        try:
            if self._path is not None:
                try:
                    info = self._path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise OSError("Expected a dedicated history file")
                    exists = True
            if read_only:
                if exists:
                    self._open_read_only()
                return
            if self._path is not None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                if not exists:
                    with suppress(FileExistsError):
                        os.close(os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            db = sqlite3.connect(self._path or ":memory:", timeout=_BUSY_TIMEOUT, check_same_thread=False)
            self._db = db
            if self._path is not None:
                self._enable_wal(db)
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = self._version(db)
                if version > _VERSION:
                    raise sqlite3.DatabaseError("Unsupported history schema")
                if version < _VERSION:
                    if exists and self._path is not None:
                        self._backup(self._path)
                    db.execute("""
                        CREATE TABLE IF NOT EXISTS jobs (
                            id TEXT PRIMARY KEY, workspace_key TEXT NOT NULL, status TEXT NOT NULL,
                            payload_json TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
                        )
                    """)
                    db.execute("""
                        CREATE TABLE IF NOT EXISTS job_events (
                            job_id TEXT NOT NULL, seq INTEGER NOT NULL, workspace_key TEXT NOT NULL,
                            event_name TEXT NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY (job_id, seq)
                        )
                    """)
                    db.execute("CREATE INDEX IF NOT EXISTS jobs_workspace ON jobs(workspace_key, created_at)")
                    db.execute(f"PRAGMA user_version = {_VERSION}")
                self._check_schema(db)
        except (sqlite3.Error, OSError) as exc:
            self._degrade(exc)
            self.close()
            if exists:
                with suppress(sqlite3.Error, OSError):
                    self._open_read_only()

    @staticmethod
    def _version(db: sqlite3.Connection) -> int:
        return int(db.execute("PRAGMA user_version").fetchone()[0])

    def _enable_wal(self, db: sqlite3.Connection) -> None:
        deadline = time.monotonic() + _BUSY_TIMEOUT
        while True:
            try:
                if self._version(db) > _VERSION:
                    raise sqlite3.DatabaseError("Unsupported history schema")
                if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                    raise sqlite3.OperationalError("History requires WAL")
                return
            except sqlite3.OperationalError as exc:
                # Concurrent first opens can return BUSY before SQLite's busy timeout.
                if (getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        or time.monotonic() >= deadline):
                    raise
                time.sleep(.01)

    @staticmethod
    def _check_schema(db: sqlite3.Connection) -> None:
        db.execute("SELECT id, workspace_key, status, payload_json, created_at, updated_at FROM jobs LIMIT 0")
        db.execute("SELECT job_id, seq, workspace_key, event_name, payload_json FROM job_events LIMIT 0")

    @staticmethod
    def _backup(path: Path) -> None:
        # The migration holds the writer lock. A second connection backs up the
        # last committed state, including pages that are still in the WAL.
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".history-", suffix=".bak")
        os.close(fd)
        temporary = Path(name)
        try:
            with (
                closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source,
                closing(sqlite3.connect(temporary)) as backup,
            ):
                source.backup(backup)
            temporary.replace(path.with_suffix(".sqlite.bak"))
        finally:
            temporary.unlink(missing_ok=True)

    def _open_read_only(self) -> None:
        assert self._path is not None
        db = sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True, timeout=_BUSY_TIMEOUT, check_same_thread=False)
        try:
            if self._version(db) != _VERSION:
                raise sqlite3.DatabaseError("Unsupported history schema")
            self._check_schema(db)
        except sqlite3.Error:
            db.close()
            raise
        self._db = db

    def _degrade(self, exc: sqlite3.Error | OSError) -> None:
        self.degraded = True
        # Error messages can contain paths or other private data.
        error_name = getattr(exc, "sqlite_errorname", None)
        self.degraded_reason = f"History storage is unavailable ({error_name or type(exc).__name__})."

    @contextmanager
    def _access(self, *, write: bool = False) -> Iterator[sqlite3.Connection | None]:
        with self._lock:
            db = self._db
            if db is None or (write and (self.degraded or self._read_only)):
                yield None
                return
            try:
                if write:
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        yield db
                else:
                    yield db
            except (sqlite3.Error, OSError) as exc:
                self._degrade(exc)

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                with suppress(sqlite3.Error):
                    self._db.close()
                self._db = None

    @staticmethod
    def _payload(raw: str) -> dict[str, Any]:
        try:
            value: object = json.loads(raw)
        except ValueError:
            raise sqlite3.DatabaseError("Invalid history payload") from None
        if not isinstance(value, dict):
            raise sqlite3.DatabaseError("Invalid history payload")
        return value

    def _restored(self, job_id: str, status: str, raw: str, created_at: float) -> dict[str, Any]:
        job = self._payload(raw)
        if status in ("running", "cancelling"):
            status = "interrupted"
            if not job.get("summary"):
                job["summary"] = "Interrupted when the app exited."
        job.setdefault("error_code", None)
        if not isinstance(job.get("created_at"), str):
            try:
                job["created_at"] = datetime.fromtimestamp(created_at, UTC).isoformat()
            except (ValueError, OverflowError, TypeError) as exc:
                raise sqlite3.DatabaseError("Invalid history timestamp") from exc
        job.update(job_id=job_id, status=status, rollback_available=False, rollback_status="unavailable",
                   rollback_reason=ROLLBACK_UNAVAILABLE, persisted=True)
        return job

    def _recent(self, db: sqlite3.Connection, key: str, limit: int) -> list[dict[str, Any]]:
        rows = db.execute("""
            SELECT id, status, payload_json, created_at FROM jobs WHERE workspace_key = ?
            ORDER BY created_at DESC, rowid DESC LIMIT ?
        """, (key, limit))
        return [self._restored(job_id, status, raw, created_at) for job_id, status, raw, created_at in rows]

    def recover_workspace(self, workspace_key: str, *, limit: int = _LIMIT) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        with self._access(write=True) as db:
            if db is not None:
                active = db.execute(f"""
                    SELECT id, status, payload_json, created_at FROM jobs WHERE workspace_key = ? AND {_ACTIVE}
                """, (workspace_key,)).fetchall()
                db.executemany("""
                    UPDATE jobs SET status = 'interrupted', payload_json = ?, updated_at = ?
                    WHERE workspace_key = ? AND id = ?
                """, ((json.dumps(self._restored(job_id, status, raw, created_at)), time.time(), workspace_key, job_id)
                      for job_id, status, raw, created_at in active))
                self._prune(db, workspace_key)
                jobs = self._recent(db, workspace_key, limit)
        if not (self._read_only or self.degraded):
            return jobs
        with self._access() as db:
            if db is not None:
                return self._recent(db, workspace_key, limit)
        return []

    @staticmethod
    def _upsert(db: sqlite3.Connection, key: str, snapshot: dict[str, Any]) -> None:
        created_at = snapshot["created_at"]
        if isinstance(created_at, str):
            created_at = datetime.fromisoformat(created_at).timestamp()
        db.execute("""
            INSERT INTO jobs(id, workspace_key, status, payload_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status = excluded.status, payload_json = excluded.payload_json, updated_at = excluded.updated_at
            WHERE jobs.workspace_key = excluded.workspace_key
        """, (snapshot["job_id"], key, snapshot["status"], json.dumps(snapshot), created_at, time.time()))

    @staticmethod
    def _delete(db: sqlite3.Connection, key: str, ids: Iterable[str]) -> int:
        rows = [(key, job_id) for job_id in ids]
        db.executemany("DELETE FROM job_events WHERE workspace_key = ? AND job_id = ?", rows)
        return db.executemany("DELETE FROM jobs WHERE workspace_key = ? AND id = ?", rows).rowcount

    def _prune(self, db: sqlite3.Connection, key: str) -> None:
        expired = db.execute(f"""
            SELECT id FROM jobs WHERE workspace_key = ? AND NOT ({_ACTIVE})
            ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?
        """, (key, self._limit)).fetchall()
        self._delete(db, key, (job_id for job_id, in expired))

    def upsert_job(self, workspace_key: str, snapshot: dict[str, Any]) -> None:
        with self._access(write=True) as db:
            if db is not None:
                self._upsert(db, workspace_key, snapshot)
                if snapshot["status"] not in ("running", "cancelling"):
                    self._prune(db, workspace_key)

    def append_event(
        self, workspace_key: str, job_id: str, seq: int, event_name: str, payload: dict[str, Any],
        *, snapshot: dict[str, Any] | None = None,
    ) -> None:
        with self._access(write=True) as db:
            if db is not None:
                inserted = db.execute("""
                    INSERT OR IGNORE INTO job_events(job_id, seq, workspace_key, event_name, payload_json)
                    SELECT id, ?, workspace_key, ?, ? FROM jobs WHERE workspace_key = ? AND id = ?
                """, (seq, event_name, json.dumps(payload), workspace_key, job_id)).rowcount
                if inserted and snapshot is not None:
                    self._upsert(db, workspace_key, snapshot)
                    if snapshot["status"] not in ("running", "cancelling"):
                        self._prune(db, workspace_key)

    def load_events(self, workspace_key: str, job_id: str, *, after: int = 0) -> list[tuple[int, dict[str, Any]]]:
        with self._access() as db:
            if db is not None:
                rows = db.execute("""
                    SELECT seq, payload_json FROM job_events WHERE workspace_key = ? AND job_id = ? AND seq > ?
                    ORDER BY seq
                """, (workspace_key, job_id, after))
                return [(seq, self._payload(raw)) for seq, raw in rows]
        return []

    def clear_workspace(self, workspace_key: str, *, exclude_job_ids: Iterable[str] = ()) -> int:
        excluded = set(exclude_job_ids)
        cleared = 0
        with self._access(write=True) as db:
            if db is not None:
                rows = db.execute(f"SELECT id FROM jobs WHERE workspace_key = ? AND NOT ({_ACTIVE})",
                                  (workspace_key,)).fetchall()
                cleared = self._delete(db, workspace_key, (job_id for job_id, in rows if job_id not in excluded))
        return cleared if not self.degraded else 0

    def persisted_count(self, workspace_key: str) -> int:
        if self._path is not None:
            with self._access() as db:
                if db is not None:
                    return int(db.execute("SELECT count(*) FROM jobs WHERE workspace_key = ?",
                                          (workspace_key,)).fetchone()[0])
        return 0
