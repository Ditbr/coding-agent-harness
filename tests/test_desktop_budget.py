from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest

from harness.desktop.budget import BudgetLedger, BudgetLimitError


def test_microdollars_settle_and_release_idempotently():
    ledger = BudgetLedger()
    limits = {"daily_limit_usd": .000002, "monthly_limit_usd": .001}
    ledger.reserve("abandoned", .0000001, **limits)
    ledger.reserve("billed", .000001, **limits)
    with pytest.raises(BudgetLimitError) as blocked:
        ledger.reserve("blocked", .00000001, **limits)
    assert blocked.value.scope == "daily"
    ledger.release("abandoned")
    ledger.release("abandoned")
    ledger.settle("abandoned", .1)
    ledger.settle("billed", .0000011)
    ledger.settle("billed", .1)
    ledger.release("billed")
    assert ledger.summary(**limits) == {
        "daily_spent_usd": .000002, "monthly_spent_usd": .000002,
        "daily_reserved_usd": 0, "monthly_reserved_usd": 0, **limits,
    }


def test_budget_races_across_independent_connections(tmp_path):
    path = tmp_path / "budget.sqlite"
    start = Barrier(8)
    limits = {"daily_limit_usd": None, "monthly_limit_usd": .2}

    def reserve(index):
        ledger = BudgetLedger(path)
        start.wait(timeout=5)
        try:
            ledger.reserve(str(index), .2, **limits)
        except BudgetLimitError as exc:
            assert exc.scope == "monthly"
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as workers:
        assert sum(workers.map(reserve, range(8))) == 1
    reopened = BudgetLedger(path)
    assert reopened.summary(**limits)["monthly_reserved_usd"] == .2
    with pytest.raises(BudgetLimitError):
        reopened.reserve("after-restart", .000001, **limits)


def test_utc_periods_and_late_settlement(tmp_path):
    instant = datetime(2026, 12, 30, 23, 59, tzinfo=UTC)
    ledger = BudgetLedger(tmp_path / "budget.sqlite", now=lambda: instant)
    limits = {"daily_limit_usd": .2, "monthly_limit_usd": .3}
    ledger.reserve("first", .2, **limits)
    instant = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
    assert ledger.summary(**limits)["daily_reserved_usd"] == 0
    with pytest.raises(BudgetLimitError) as blocked:
        ledger.reserve("blocked", .15, **limits)
    assert blocked.value.scope == "monthly"
    ledger.reserve("second", .1, **limits)
    ledger.settle("first", .15)
    assert ledger.summary(**limits)["daily_spent_usd"] == 0
    assert ledger.summary(**limits)["monthly_spent_usd"] == .15
    instant = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    ledger.settle("second", .08)
    assert ledger.summary(**limits)["monthly_spent_usd"] == 0
    ledger.reserve("new-month", .2, **limits)
    assert ledger.summary(**limits)["daily_reserved_usd"] == .2
