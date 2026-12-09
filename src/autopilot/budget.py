"""Global spend caps checked before every model step."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from autopilot.config import Budgets

if TYPE_CHECKING:
    from autopilot.state import Store


class BudgetExceeded(Exception):
    """A step would push spend past a global cap."""


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"naive datetime not allowed: {dt.isoformat()}")
    return dt.astimezone(UTC)


def iso(dt: datetime) -> str:
    """Fixed-width UTC ISO-8601 string; lexicographic order equals chronological order."""
    return _utc(dt).isoformat(timespec="microseconds")


def check_step_allowed(store: Store, budgets: Budgets, now: datetime) -> None:
    """Raise BudgetExceeded unless one more step fits the UTC daily and monthly caps."""
    day_start = _utc(now).replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    if month_start.month == 12:
        month_end = month_start.replace(year=month_start.year + 1, month=1)
    else:
        month_end = month_start.replace(month=month_start.month + 1)
    windows = (
        ("daily", day_start, day_start + timedelta(days=1), budgets.global_daily),
        ("monthly", month_start, month_end, budgets.global_monthly),
    )
    for name, start, end, cap in windows:
        spent = store.spend_between(iso(start), iso(end))
        if spent + budgets.per_step > cap:
            raise BudgetExceeded(
                f"{name} cap exceeded: spent ${spent:.2f} + per-step ${budgets.per_step:.2f}"
                f" > ${cap:.2f}"
            )
