"""Plain-text status table and markdown digest of the mirrored backlog."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from autopilot.config import Budgets
from autopilot.models import JiraCard, TriageRecord
from autopilot.resolve import ResolvedUnit

if TYPE_CHECKING:
    from autopilot.state import SyncReport

SUMMARY_WIDTH = 60
_HEADERS = ("KEY", "TYPE", "STATUS", "CLASS", "AUTO", "CTX", "UNITS", "SUMMARY")


@dataclass(frozen=True)
class StatusRow:
    """One card in the status table; triage fields are None when untriaged."""

    key: str
    issue_type: str
    status: str
    card_class: str | None
    autonomy: str | None
    needs_context: bool | None
    units: tuple[str, ...]
    summary: str


def _format_unit(unit: ResolvedUnit) -> str:
    return unit.repo if unit.known else f"{unit.repo}?"


def build_rows(
    cards: Sequence[JiraCard],
    triages: Mapping[str, TriageRecord],
    units: Mapping[str, Sequence[ResolvedUnit]],
) -> list[StatusRow]:
    """Rows in card order; unknown repositories carry a '?' suffix."""
    rows: list[StatusRow] = []
    for card in cards:
        record = triages.get(card.key)
        result = record.result if record else None
        rows.append(
            StatusRow(
                key=card.key,
                issue_type=card.issue_type,
                status=card.status,
                card_class=result.card_class if result else None,
                autonomy=result.autonomy if result else None,
                needs_context=result.needs_context if result else None,
                units=tuple(_format_unit(u) for u in units.get(card.key, ())),
                summary=card.summary,
            )
        )
    return rows


def _truncate(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def _cells(row: StatusRow) -> tuple[str, ...]:
    ctx = "-" if row.needs_context is None else ("yes" if row.needs_context else "no")
    return (
        row.key,
        row.issue_type,
        row.status,
        row.card_class or "-",
        row.autonomy or "-",
        ctx,
        ",".join(row.units) or "-",
        _truncate(row.summary, SUMMARY_WIDTH),
    )


def render_status(rows: Sequence[StatusRow]) -> str:
    """Fixed-width table, one line per row; '-' marks fields not yet triaged."""
    table = [_HEADERS, *(_cells(row) for row in rows)]
    widths = [max(len(line[i]) for line in table) for i in range(len(_HEADERS) - 1)]
    lines = [
        "  ".join(
            [*(cell.ljust(width) for cell, width in zip(line[:-1], widths, strict=True)), line[-1]]
        )
        for line in table
    ]
    return "\n".join(lines) + "\n"


def _keys(keys: Sequence[str]) -> str:
    return ", ".join(keys) if keys else "none"


def _percent(spent: float, cap: float) -> str:
    return f"${spent:.2f} of ${cap:.2f} ({spent / cap * 100:.1f}%)"


def render_digest(
    *,
    cards: Sequence[JiraCard],
    epics: Sequence[JiraCard],
    triages: Mapping[str, TriageRecord],
    units: Mapping[str, Sequence[ResolvedUnit]],
    sync: SyncReport | None,
    spend_today: float,
    spend_month: float,
    budgets: Budgets,
    generated_at: str,
) -> str:
    """Markdown digest of active cards, triage outcomes, sync changes and spend."""
    triaged = [(card, triages[card.key].result) for card in cards if card.key in triages]
    classes = Counter(result.card_class for _, result in triaged)
    out = [
        "# Autopilot digest",
        "",
        f"Generated: {generated_at}",
        "",
        "## Summary",
        "",
        f"- Active cards: {len(cards)}",
        f"- Epics: {len(epics)}",
        f"- Triaged: {len(triaged)}",
        f"- Untriaged: {len(cards) - len(triaged)}",
        "- By class: "
        + (", ".join(f"{name}: {classes[name]}" for name in sorted(classes)) or "none"),
    ]

    if sync is not None:
        out += [
            "",
            "## Sync changes",
            "",
            f"- New: {_keys(sync.new)}",
            f"- Changed: {_keys(sync.changed)}",
            f"- Status changed: {_keys(sync.status_changed)}",
            f"- Gone: {_keys(sync.gone)}",
            f"- Unchanged: {len(sync.unchanged)}",
        ]

    needs_context = [
        f"- {card.key}: {', '.join(result.missing_sources) or 'no sources named'}"
        for card, result in triaged
        if result.needs_context
    ]
    out += ["", "## Needs context", "", *(needs_context or ["None."])]

    spec_gate = [
        f"- {card.key}: {result.contract.goal}"
        for card, result in triaged
        if card.is_thin and result.contract is not None
    ]
    out += ["", "## Spec gate candidates", "", *(spec_gate or ["None."])]

    unknown: dict[str, list[str]] = {}
    for card in cards:
        for unit in units.get(card.key, ()):
            if unit.known:
                continue
            keys = unknown.setdefault(unit.repo, [])
            if card.key not in keys:
                keys.append(card.key)
    unknown_lines = [f"- {repo}: {', '.join(keys)}" for repo, keys in sorted(unknown.items())]
    if unknown_lines:
        unknown_lines = ["Add these repositories to repos.yaml:", "", *unknown_lines]
    out += ["", "## Unknown repos", "", *(unknown_lines or ["None."])]

    children = Counter(card.parent_key for card in cards if card.parent_key)
    epic_lines = [
        f"- {epic.key} {epic.summary} ({children[epic.key]} active cards)" for epic in epics
    ]
    out += ["", "## Epics", "", *(epic_lines or ["None."])]

    out += [
        "",
        "## Spend",
        "",
        f"- Today: {_percent(spend_today, budgets.global_daily)}",
        f"- Month: {_percent(spend_month, budgets.global_monthly)}",
    ]
    return "\n".join(out) + "\n"
