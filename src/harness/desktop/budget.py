"""Shared request reservations and spending in integer microdollars."""

from __future__ import annotations

import sqlite3
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from threading import Lock
from typing import Literal

_MICROS = 1_000_000
_VERSION = 1
RECONCILIATION_MARKER = "budget.sqlite.reconciliation-required"


class BudgetLimitError(RuntimeError):
    def __init__(self, scope: Literal["daily", "monthly"]) -> None:
        self.scope = scope
        super().__init__(f"The {scope} LLM budget would be exceeded")


class BudgetReconciliationError(RuntimeError):
    def __init__(self, count: int = 1) -> None:
        self.count = max(1, count)
        super().__init__("Budget ledger requires reconciliation")


def micro_usd(amount: float) -> int:
    if type(amount) not in (int, float) or not 0 <= amount <= 2**63 / _MICROS:
        raise ValueError("Cost must be a finite nonnegative USD amount")
    micros = int((Decimal(str(amount)) * _MICROS).to_integral_value(rounding=ROUND_CEILING))
    if micros > 2**63 - 1:
        raise ValueError("Cost is too large for the budget ledger")
    return micros


class BudgetLedger:
    def __init__(
        self, path: Path | str = ":memory:", *, now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._path = str(path)
        self._now = now
        self._lock = Lock()
        self._memory = self._open() if self._path == ":memory:" else None

    def _open(self) -> sqlite3.Connection:
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            self._exists()
        db = sqlite3.connect(self._path, isolation_level=None, timeout=15, check_same_thread=False)
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, _VERSION):
                raise BudgetReconciliationError
            if self._path != ":memory:" and db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                deadline = time.monotonic() + 15
                while True:
                    try:
                        if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                            raise RuntimeError("The budget ledger requires SQLite WAL support")
                        break
                    except sqlite3.OperationalError as exc:
                        # SQLite can return BUSY immediately while another process enters WAL.
                        if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                            raise
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.01)
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                self._initialize_schema(db)
        except BaseException:
            db.close()
            raise
        return db

    @staticmethod
    def _initialize_schema(db: sqlite3.Connection) -> None:
        with db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, _VERSION):
                raise BudgetReconciliationError
            if version == _VERSION:
                return
            if (db.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' LIMIT 1").fetchone()
                    and not db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'reservations'").fetchone()):
                raise BudgetReconciliationError
            db.execute("""
                CREATE TABLE IF NOT EXISTS reservations (
                    request_id TEXT PRIMARY KEY NOT NULL,
                    day_key TEXT NOT NULL,
                    month_key TEXT NOT NULL,
                    reserved_micro_usd INTEGER NOT NULL,
                    settled_micro_usd INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'released')),
                    created_at TEXT NOT NULL
                )
            """)
            BudgetLedger._validate(db)
            db.execute("CREATE INDEX IF NOT EXISTS reservations_month ON reservations(month_key)")
            db.execute(f"PRAGMA user_version = {_VERSION}")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        try:
            if self._memory is not None:
                with self._lock:
                    yield self._memory
            else:
                with closing(self._open()) as db:
                    yield db
        except sqlite3.DatabaseError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (
                sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_SCHEMA, sqlite3.SQLITE_ERROR,
            ):
                raise BudgetReconciliationError from exc
            raise

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _today(self) -> tuple[str, str, str]:
        now = self._now().astimezone(UTC)
        day = now.date().isoformat()
        return day, day[:7], now.isoformat()

    @staticmethod
    def _validate(db: sqlite3.Connection) -> None:
        if db.execute("PRAGMA user_version").fetchone()[0] not in (0, _VERSION):
            raise BudgetReconciliationError
        invalid, duplicates = db.execute("""
            SELECT COALESCE(SUM(CASE WHEN
                typeof(request_id) != 'text' OR typeof(day_key) != 'text'
                OR date(day_key, '+0 days') IS NOT day_key OR substr(day_key, 1, 7) IS NOT month_key
                OR typeof(created_at) != 'text' OR julianday(created_at) IS NULL
                OR typeof(reserved_micro_usd) != 'integer' OR reserved_micro_usd < 0
                OR typeof(settled_micro_usd) != 'integer' OR settled_micro_usd < 0
                OR status IS NULL OR status NOT IN ('reserved', 'settled', 'released')
                OR (status != 'settled' AND settled_micro_usd != 0)
                THEN 1 ELSE 0 END), 0), COUNT(*) - COUNT(DISTINCT request_id)
            FROM reservations
        """).fetchone()
        if invalid or duplicates:
            raise BudgetReconciliationError(max(invalid, duplicates))
        if db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
            raise BudgetReconciliationError

    def _marked(self) -> bool:
        if self._path == ":memory:":
            return False
        try:
            Path(self._path).with_name(RECONCILIATION_MARKER).lstat()
        except FileNotFoundError:
            return False
        return True

    def _exists(self) -> bool:
        try:
            info = Path(self._path).lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BudgetReconciliationError
        return True

    @staticmethod
    def _unsettled(db: sqlite3.Connection) -> int:
        return int(db.execute("SELECT COUNT(*) FROM reservations WHERE status = 'reserved'").fetchone()[0])

    @staticmethod
    def _totals(db: sqlite3.Connection, day: str, month: str) -> tuple[int, int, int, int]:
        # Accumulate as Python integers so a large but valid ledger cannot overflow SQLite SUM.
        rows = db.execute("""
            SELECT
                day_key, status, reserved_micro_usd, settled_micro_usd
            FROM reservations WHERE month_key = ? AND status != 'released'
        """, (month,))
        day_spent = month_spent = day_reserved = month_reserved = 0
        for row_day, status, reserved, spent in rows:
            if status == 'reserved':
                month_reserved += reserved
                day_reserved += reserved if row_day == day else 0
            else:
                month_spent += spent
                day_spent += spent if row_day == day else 0
        return day_spent, month_spent, day_reserved, month_reserved

    def reserve(
        self, request_id: str, estimated_usd: float, *,
        daily_limit_usd: float | None, monthly_limit_usd: float | None,
    ) -> None:
        amount = micro_usd(estimated_usd)
        daily = micro_usd(daily_limit_usd) if daily_limit_usd is not None else None
        monthly = micro_usd(monthly_limit_usd) if monthly_limit_usd is not None else None
        if self._marked() and not self._exists():
            raise BudgetReconciliationError
        with self._transaction() as db:
            self._validate(db)
            if self._marked():
                raise BudgetReconciliationError(self._unsettled(db))
            day, month, created = self._today()
            if daily is not None or monthly is not None:
                day_spent, month_spent, day_reserved, month_reserved = self._totals(db, day, month)
                if daily is not None and day_spent + day_reserved + amount > daily:
                    raise BudgetLimitError("daily")
                if monthly is not None and month_spent + month_reserved + amount > monthly:
                    raise BudgetLimitError("monthly")
            db.execute("""
                INSERT INTO reservations (request_id, day_key, month_key, reserved_micro_usd, status, created_at)
                VALUES (?, ?, ?, ?, 'reserved', ?)
            """, (request_id, day, month, amount, created))

    def settle(self, request_id: str, actual_usd: float) -> None:
        with self._transaction() as db:
            db.execute("""
                UPDATE reservations SET status = 'settled', settled_micro_usd = ?
                WHERE request_id = ? AND status = 'reserved'
            """, (micro_usd(actual_usd), request_id))

    def release(self, request_id: str) -> None:
        with self._transaction() as db:
            db.execute("UPDATE reservations SET status = 'released' WHERE request_id = ? AND status = 'reserved'",
                       (request_id,))

    def summary(
        self, *, daily_limit_usd: float | None, monthly_limit_usd: float | None,
    ) -> dict[str, float | int | bool | None]:
        day_spent = month_spent = day_reserved = month_reserved = 0
        count = 0
        try:
            marked = self._marked()
            if self._memory is not None or self._exists():
                with self._connection() as db, db:
                    db.execute("BEGIN")
                    self._validate(db)
                    day, month, _ = self._today()
                    day_spent, month_spent, day_reserved, month_reserved = self._totals(db, day, month)
                    if marked:
                        count = max(1, self._unsettled(db))
            elif marked:
                count = 1
        except BudgetReconciliationError as exc:
            count = exc.count
        return {
            "daily_spent_usd": day_spent / _MICROS, "monthly_spent_usd": month_spent / _MICROS,
            "daily_reserved_usd": day_reserved / _MICROS, "monthly_reserved_usd": month_reserved / _MICROS,
            "daily_limit_usd": daily_limit_usd, "monthly_limit_usd": monthly_limit_usd,
            **({"reconciliation_required": True, "unreconciled_count": count} if count else {}),
        }
