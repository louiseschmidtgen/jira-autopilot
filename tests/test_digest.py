from dataclasses import dataclass

from autopilot.config import Budgets
from autopilot.digest import StatusRow, build_rows, render_digest, render_status
from autopilot.models import Contract, JiraCard, ProposedUnit, TriageRecord, TriageResult
from autopilot.resolve import ResolvedUnit

try:
    from autopilot.state import SyncReport
except ImportError:

    @dataclass(frozen=True)
    class SyncReport:  # type: ignore[no-redef]
        new: tuple[str, ...]
        changed: tuple[str, ...]
        status_changed: tuple[str, ...]
        unchanged: tuple[str, ...]
        gone: tuple[str, ...]


LONG_DESCRIPTION = "Detailed description of the requested change. " * 10
LONG_SUMMARY = "Investigate intermittent failures in the nightly upgrade job across all clouds"


def _card(
    key: str,
    summary: str,
    *,
    issue_type: str = "Task",
    description: str = LONG_DESCRIPTION,
    parent_key: str | None = None,
) -> JiraCard:
    return JiraCard(
        key=key,
        issue_type=issue_type,
        status="To Do",
        summary=summary,
        description=description,
        parent_key=parent_key,
        labels=(),
        story_points=None,
        updated="2026-01-01T00:00:00Z",
    )


def _record(card: JiraCard, result: TriageResult) -> TriageRecord:
    return TriageRecord(
        key=card.key,
        content_hash=card.content_hash,
        result=result,
        model_ref="github-copilot/test-model",
        cost_usd=0.1,
        created_at="2026-01-01T00:00:00Z",
    )


def _unit(card: JiraCard, repo: str, *, known: bool) -> ResolvedUnit:
    return ResolvedUnit(
        repo=repo, base_branch="main", branch=f"{card.key}/x", known=known, rationale="r"
    )


UNTRIAGED = _card("DEMO-1", "Untriaged task", parent_key="DEMO-10")
CODE = _card("DEMO-2", "Add retry to sync", issue_type="Story")
SPIKE = _card("DEMO-3", LONG_SUMMARY, description="See https://example.com/x", parent_key="DEMO-10")
CARDS = [UNTRIAGED, CODE, SPIKE]
EPICS = [
    _card("DEMO-10", "Platform upgrade", issue_type="Epic"),
    _card("DEMO-11", "Empty epic", issue_type="Epic"),
]
TRIAGES = {
    CODE.key: _record(
        CODE,
        TriageResult(
            card_class="code",
            autonomy="L1",
            work_units=[
                ProposedUnit(repo="example-org/service", rationale="code"),
                ProposedUnit(repo="example-org/new", rationale="client"),
            ],
            needs_context=False,
            contract=Contract(goal="Not a spec gate candidate", acceptance=["done"]),
            rationale="clear",
        ),
    ),
    SPIKE.key: _record(
        SPIKE,
        TriageResult(
            card_class="spike",
            autonomy="L0",
            needs_context=True,
            missing_sources=["job logs", "design notes"],
            contract=Contract(goal="Find the flaky step", acceptance=["root cause named"]),
            rationale="thin",
        ),
    ),
}
UNITS = {
    CODE.key: [
        _unit(CODE, "example-org/service", known=True),
        _unit(CODE, "example-org/new", known=False),
    ],
    SPIKE.key: [_unit(SPIKE, "example-org/new", known=False)],
}


def _digest(sync: SyncReport | None) -> str:
    return render_digest(
        cards=CARDS,
        epics=EPICS,
        triages=TRIAGES,
        units=UNITS,
        sync=sync,
        spend_today=12.5,
        spend_month=30.0,
        budgets=Budgets(),
        generated_at="2026-01-02T08:00:00Z",
    )


def _section(text: str, title: str) -> str:
    return text.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]


def test_build_rows() -> None:
    rows = build_rows(CARDS, TRIAGES, UNITS)
    assert rows[0] == StatusRow(
        key="DEMO-1",
        issue_type="Task",
        status="To Do",
        card_class=None,
        autonomy=None,
        needs_context=None,
        units=(),
        summary="Untriaged task",
    )
    assert rows[1].card_class == "code"
    assert rows[1].autonomy == "L1"
    assert rows[1].needs_context is False
    assert rows[1].units == ("example-org/service", "example-org/new?")
    assert rows[2].needs_context is True
    assert rows[2].units == ("example-org/new?",)


def test_render_status() -> None:
    lines = render_status(build_rows(CARDS, TRIAGES, UNITS)).splitlines()
    assert lines[0].split() == ["KEY", "TYPE", "STATUS", "CLASS", "AUTO", "CTX", "UNITS", "SUMMARY"]
    assert len(lines) == 4
    summary_column = lines[0].index("SUMMARY")
    assert all(line[summary_column - 2 : summary_column] == "  " for line in lines)
    assert lines[1].split() == [
        "DEMO-1",
        "Task",
        "To",
        "Do",
        "-",
        "-",
        "-",
        "-",
        "Untriaged",
        "task",
    ]
    assert "example-org/service,example-org/new?" in lines[2]
    assert " no " in lines[2]
    spike_summary = lines[3][summary_column:]
    assert len(spike_summary) == 60
    assert spike_summary.endswith("...")
    assert LONG_SUMMARY.startswith(spike_summary[:-3])
    assert all(line == line.rstrip() for line in lines)


def test_render_digest_sections() -> None:
    sync = SyncReport(
        new=("DEMO-3",),
        changed=("DEMO-2",),
        status_changed=("DEMO-1",),
        unchanged=(),
        gone=("DEMO-9",),
    )
    text = _digest(sync)
    assert "Generated: 2026-01-02T08:00:00Z" in text

    summary = _section(text, "Summary")
    assert "- Active cards: 3" in summary
    assert "- Epics: 2" in summary
    assert "- Triaged: 2" in summary
    assert "- Untriaged: 1" in summary
    assert "- By class: code: 1, spike: 1" in summary

    changes = _section(text, "Sync changes")
    assert "- New: DEMO-3" in changes
    assert "- Changed: DEMO-2" in changes
    assert "- Status changed: DEMO-1" in changes
    assert "- Gone: DEMO-9" in changes

    assert _section(text, "Needs context").strip() == "- DEMO-3: job logs, design notes"
    assert _section(text, "Spec gate candidates").strip() == "- DEMO-3: Find the flaky step"

    unknown = _section(text, "Unknown repos")
    assert "- example-org/new: DEMO-2, DEMO-3" in unknown
    assert "example-org/service" not in unknown

    epics = _section(text, "Epics")
    assert "- DEMO-10 Platform upgrade (2 active cards)" in epics
    assert "- DEMO-11 Empty epic (0 active cards)" in epics


def test_render_digest_omits_sync_when_none() -> None:
    text = _digest(None)
    assert "## Sync changes" not in text
    assert "## Spend" in text


def test_render_digest_spend_percentages() -> None:
    spend = _section(_digest(None), "Spend")
    assert "- Today: $12.50 of $50.00 (25.0%)" in spend
    assert "- Month: $30.00 of $400.00 (7.5%)" in spend


def test_render_digest_empty_backlog() -> None:
    text = render_digest(
        cards=[],
        epics=[],
        triages={},
        units={},
        sync=None,
        spend_today=0.0,
        spend_month=0.0,
        budgets=Budgets(),
        generated_at="2026-01-02T08:00:00Z",
    )
    assert "- By class: none" in text
    for title in ("Needs context", "Spec gate candidates", "Unknown repos", "Epics"):
        assert _section(text, title).strip() == "None."
