from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from autopilot.budget import BudgetExceeded, check_step_allowed, iso
from autopilot.config import Budgets
from autopilot.state import Store

BUDGETS = Budgets(per_step=2.0, per_card_lifetime=10.0, global_daily=10.0, global_monthly=30.0)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store.open(tmp_path / "autopilot.db") as opened:
        yield opened


def spend(store: Store, when: datetime, cost: float) -> None:
    store.record_step(
        ts=iso(when), unit_id="u", role="developer", model_ref="m", status="ok", cost_usd=cost
    )


def test_iso_is_fixed_width_utc() -> None:
    local = datetime(2026, 12, 9, 1, 0, tzinfo=timezone(timedelta(hours=2)))
    assert iso(local) == "2026-12-08T23:00:00.000000+00:00"


def test_allowed_up_to_exact_caps(store: Store) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    spend(store, now - timedelta(hours=1), 8.0)
    spend(store, datetime(2026, 12, 2, tzinfo=UTC), 20.0)
    check_step_allowed(store, BUDGETS, now)


def test_daily_cap_exceeded(store: Store) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    spend(store, datetime(2026, 12, 9, tzinfo=UTC), 8.5)
    with pytest.raises(BudgetExceeded, match=r"daily cap .*\$8\.50"):
        check_step_allowed(store, BUDGETS, now)


def test_monthly_cap_exceeded_while_daily_fine(store: Store) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    for day in (1, 2, 3):
        spend(store, datetime(2026, 12, day, 9, 0, tzinfo=UTC), 9.5)
    with pytest.raises(BudgetExceeded, match=r"monthly cap .*\$28\.50"):
        check_step_allowed(store, BUDGETS, now)


def test_previous_month_spend_not_counted(store: Store) -> None:
    now = datetime(2027, 1, 1, 0, 30, tzinfo=UTC)
    last_moment = datetime(2027, 1, 1, tzinfo=UTC) - timedelta(microseconds=1)
    spend(store, last_moment, 9.0)
    spend(store, datetime(2026, 12, 15, tzinfo=UTC), 20.0)
    check_step_allowed(store, BUDGETS, now)

    spend(store, datetime(2027, 1, 1, tzinfo=UTC), 8.5)
    with pytest.raises(BudgetExceeded, match="daily"):
        check_step_allowed(store, BUDGETS, now)


def test_naive_datetime_rejected(store: Store) -> None:
    with pytest.raises(ValueError, match="naive"):
        check_step_allowed(store, BUDGETS, datetime(2026, 12, 9, 12, 0))
    with pytest.raises(ValueError, match="naive"):
        iso(datetime(2026, 12, 9))
