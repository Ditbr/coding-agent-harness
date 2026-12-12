"""Shared request reservations and spending in integer microdollars."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from threading import Lock
from typing import Literal, cast

_MICROS = 1_000_000


class BudgetLimitError(RuntimeError):
    def __init__(self, scope: Literal["daily", "monthly"]) -> None:
        self.scope = scope
        super().__init__(f"The {scope} LLM budget would be exceeded")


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
        db = sqlite3.connect(self._path, isolation_level=None, timeout=15, check_same_thread=False)
        try:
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
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reservations (
                    request_id TEXT PRIMARY KEY NOT NULL,
                    day_key TEXT NOT NULL,
                    month_key TEXT NOT NULL,
                    reserved_micro_usd INTEGER NOT NULL,
                    settled_micro_usd INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'released')),
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS reservations_month ON reservations(month_key);
            """)
        except BaseException:
            db.close()
            raise
        return db

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if self._memory is not None:
            with self._lock:
                yield self._memory
        else:
            with closing(self._open()) as db:
                yield db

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
    def _totals(db: sqlite3.Connection, day: str, month: str) -> tuple[int, int, int, int]:
        return cast(tuple[int, int, int, int], db.execute("""
            SELECT
                COALESCE(SUM(settled_micro_usd) FILTER (WHERE day_key = ? AND status = 'settled'), 0),
                COALESCE(SUM(settled_micro_usd) FILTER (WHERE status = 'settled'), 0),
                COALESCE(SUM(reserved_micro_usd) FILTER (WHERE day_key = ? AND status = 'reserved'), 0),
                COALESCE(SUM(reserved_micro_usd) FILTER (WHERE status = 'reserved'), 0)
            FROM reservations WHERE month_key = ?
        """, (day, day, month)).fetchone())

    def reserve(
        self, request_id: str, estimated_usd: float, *,
        daily_limit_usd: float | None, monthly_limit_usd: float | None,
    ) -> None:
        amount = micro_usd(estimated_usd)
        daily = micro_usd(daily_limit_usd) if daily_limit_usd is not None else None
        monthly = micro_usd(monthly_limit_usd) if monthly_limit_usd is not None else None
        with self._transaction() as db:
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
    ) -> dict[str, float | None]:
        day_spent = month_spent = day_reserved = month_reserved = 0
        if self._memory is not None or Path(self._path).exists():
            with self._connection() as db:
                day, month, _ = self._today()
                day_spent, month_spent, day_reserved, month_reserved = self._totals(db, day, month)
        return {
            "daily_spent_usd": day_spent / _MICROS, "monthly_spent_usd": month_spent / _MICROS,
            "daily_reserved_usd": day_reserved / _MICROS, "monthly_reserved_usd": month_reserved / _MICROS,
            "daily_limit_usd": daily_limit_usd, "monthly_limit_usd": monthly_limit_usd,
        }
