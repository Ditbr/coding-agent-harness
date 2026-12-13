from __future__ import annotations

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from threading import Barrier

from harness.desktop.history import ROLLBACK_UNAVAILABLE, DesktopHistoryStore, workspace_key


def snapshot(job_id, timestamp, status="finished", summary=""):
    return {
        "job_id": job_id, "created_at": datetime.fromtimestamp(timestamp, UTC).isoformat(),
        "status": status, "summary": summary, "rollback_available": True, "rollback_status": "available",
    }


def test_workspace_history_retention_recovery_and_event_deduplication(tmp_path):
    settings = tmp_path / "settings.json"
    first = workspace_key(tmp_path / "first")
    second = workspace_key(tmp_path / "second")
    assert first == hashlib.sha256(str((tmp_path / "first").resolve()).encode()).hexdigest()
    store = DesktopHistoryStore(settings, limit=2)
    try:
        stale = snapshot("stale", 1, "running")
        store.upsert_job(first, stale)
        store.upsert_job(second, snapshot("other", 2, "running"))
        store.upsert_job(first, snapshot("old", 3))
        store.append_event(first, "old", 1, "start", {"old": True})
        store.upsert_job(first, snapshot("done", 4))
        store.upsert_job(first, snapshot("cancelling", 5, "cancelling", "Keep this summary"))
        store.upsert_job(first, snapshot("newest", 6))
        for seq, name in ((2, "second"), (1, "first"), (2, "ignored duplicate")):
            store.append_event(first, "newest", seq, name, {"name": name})
        store.append_event(second, "newest", 3, "foreign", {"name": "foreign"})
        store.upsert_job(second, snapshot("newest", 8, "running"))
        assert store.load_events(first, "newest") == [(1, {"name": "first"}), (2, {"name": "second"})]
        assert store.load_events(first, "newest", after=1) == [(2, {"name": "second"})]
        assert store.load_events(second, "newest") == []
        assert store.load_events(first, "old") == []
        assert store.persisted_count(first) == 4
    finally:
        store.close()

    with closing(sqlite3.connect(settings.parent / "history.sqlite")) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT status FROM jobs WHERE id = 'stale'").fetchone() == ("running",)

    store = DesktopHistoryStore(settings, limit=2)
    try:
        newest, cancelled = store.recover_workspace(first, limit=2)
        assert newest["job_id"] == "newest" and newest["status"] == "finished"
        assert cancelled["job_id"] == "cancelling" and cancelled["status"] == "interrupted"
        assert cancelled["summary"] == "Keep this summary"
        for job in (newest, cancelled):
            assert job["persisted"] is True and job["rollback_available"] is False
            assert job["rollback_status"] == "unavailable" and job["rollback_reason"] == ROLLBACK_UNAVAILABLE
        assert store.recover_workspace(first, limit=2) == [newest, cancelled]
        assert store.persisted_count(first) == 2
        assert store.clear_workspace(first, exclude_job_ids=("cancelling",)) == 1
        assert store.load_events(first, "newest") == []
        assert store.recover_workspace(first) == [cancelled]
        recovered, = store.recover_workspace(second)
        assert recovered["job_id"] == "other" and recovered["status"] == "interrupted"
        assert recovered["summary"] == "Interrupted when the app exited."
    finally:
        store.close()


def test_version_zero_database_is_backed_up_before_migration(tmp_path):
    settings = tmp_path / "settings.json"
    path = settings.parent / "history.sqlite"
    store = DesktopHistoryStore(settings)
    store.upsert_job("workspace", snapshot("old", 1))
    store.close()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 0")

    store = DesktopHistoryStore(settings)
    try:
        assert not store.degraded
        assert store.recover_workspace("workspace")[0]["job_id"] == "old"
        with closing(sqlite3.connect(path.with_suffix(".sqlite.bak"))) as backup:
            assert backup.execute("PRAGMA user_version").fetchone() == (0,)
            assert backup.execute("SELECT id FROM jobs").fetchall() == [("old",)]
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (1,)
    finally:
        store.close()


def test_shared_database_supports_concurrent_first_opens(tmp_path):
    settings = tmp_path / "settings.json"
    barrier = Barrier(4)

    def open_and_write(index):
        barrier.wait(timeout=5)
        store = DesktopHistoryStore(settings)
        try:
            assert not store.degraded
            key = f"workspace-{index}"
            store.upsert_job(key, snapshot(f"job-{index}", index))
            assert store.persisted_count(key) == 1
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(open_and_write, range(4)))
    with closing(sqlite3.connect(settings.with_name("history.sqlite"))) as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone() == (4,)


def test_failed_migration_keeps_old_schema_and_backup(tmp_path):
    settings = tmp_path / "settings.json"
    path = settings.parent / "history.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE jobs (workspace_key TEXT, created_at REAL)")
    store = DesktopHistoryStore(settings)
    try:
        assert store.degraded
        for source in (path, path.with_suffix(".sqlite.bak")):
            with closing(sqlite3.connect(source)) as db:
                assert db.execute("PRAGMA user_version").fetchone() == (0,)
                assert db.execute("SELECT name FROM sqlite_master").fetchall() == [("jobs",)]
    finally:
        store.close()


def test_unwritable_store_reads_existing_history_without_modifying_it(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    store = DesktopHistoryStore(settings)
    store.upsert_job("workspace", snapshot("old", 1, "running"))
    store.close()

    connect = sqlite3.connect

    def read_only(path, *args, **kwargs):
        if not str(path).endswith("?mode=ro"):
            raise sqlite3.OperationalError(f"Unable to write to synthetic path {tmp_path}")
        return connect(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", read_only)
        store = DesktopHistoryStore(settings)
    try:
        assert store.degraded and str(tmp_path) not in store.degraded_reason
        assert store.recover_workspace("workspace")[0]["status"] == "interrupted"
        assert store.clear_workspace("workspace") == 0
        store.upsert_job("workspace", snapshot("ignored", 2))
        with closing(connect(settings.parent / "history.sqlite")) as db:
            assert db.execute("SELECT id, status FROM jobs").fetchall() == [("old", "running")]
    finally:
        store.close()


def test_newer_version_database_is_left_intact(tmp_path):
    path = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 2")
    original = path.read_bytes()
    store = DesktopHistoryStore(tmp_path / "settings.json")
    try:
        assert store.degraded
        store.upsert_job("workspace", snapshot("ignored", 1))
        assert path.read_bytes() == original
        assert not path.with_suffix(".sqlite.bak").exists()
    finally:
        store.close()
