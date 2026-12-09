import sqlite3
import stat
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from autopilot.models import Contract, JiraCard, ProposedUnit, TriageRecord, TriageResult
from autopilot.state import Store, SyncReport

SYNC_1 = "2026-12-01T09:00:00.000000+00:00"
SYNC_2 = "2026-12-02T09:00:00.000000+00:00"


def make_card(key: str, *, issue_type: str = "Task", status: str = "To Do") -> JiraCard:
    return JiraCard(
        key=key,
        issue_type=issue_type,
        status=status,
        summary=f"Summary of {key}",
        description="Plain text description.",
        parent_key="DEMO-1" if issue_type != "Epic" else None,
        labels=("backend", "ci"),
        story_points=3.0,
        updated="2026-12-01T08:00:00.000+0000",
    )


def make_record(card: JiraCard, *, rationale: str = "Code change in one repo.") -> TriageRecord:
    result = TriageResult(
        card_class="code",
        autonomy="L1",
        work_units=[ProposedUnit(repo="example/service", base_branch="main", rationale="r")],
        needs_context=False,
        contract=Contract(goal="Ship it", acceptance=["tests pass"]),
        rationale=rationale,
    )
    return TriageRecord(
        key=card.key,
        content_hash=card.content_hash,
        result=result,
        model_ref="github-copilot/claude-sonnet-5.5",
        cost_usd=0.25,
        created_at="2026-12-01T09:05:00.000000+00:00",
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store.open(tmp_path / "state" / "autopilot.db") as opened:
        yield opened


def test_schema_created_and_reopen_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "autopilot.db"
    with Store.open(path) as first:
        first.upsert_cards([make_card("DEMO-2")], SYNC_1)
    with Store.open(path) as second:
        assert second.get_card("DEMO-2") == make_card("DEMO-2")
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    assert {"cards", "triage", "steps", "steps_ts"} <= tables


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "autopilot.db"
    Store.open(path).close()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(RuntimeError, match="newer"):
        Store.open(path)


def test_database_and_directory_are_private(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "state" / "autopilot.db"
    with Store.open(path) as store:
        store.upsert_cards([make_card("DEMO-2")], SYNC_1)
        wal = path.with_name(path.name + "-wal")
        assert wal.exists()
        assert stat.S_IMODE(wal.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_upsert_classifies_new_changed_status_and_unchanged(store: Store) -> None:
    first = store.upsert_cards([make_card("DEMO-3"), make_card("DEMO-2")], SYNC_1)
    assert first == SyncReport(
        new=("DEMO-2", "DEMO-3"), changed=(), status_changed=(), unchanged=(), gone=()
    )

    second = store.upsert_cards(
        [
            replace(make_card("DEMO-2"), status="In Progress"),
            replace(make_card("DEMO-3"), summary="Reworded"),
            make_card("DEMO-4"),
        ],
        SYNC_2,
    )
    assert second == SyncReport(
        new=("DEMO-4",),
        changed=("DEMO-3",),
        status_changed=("DEMO-2",),
        unchanged=(),
        gone=(),
    )
    stored = store.get_card("DEMO-2")
    assert stored is not None
    assert stored.status == "In Progress"


def test_upsert_card_can_be_changed_and_status_changed(store: Store) -> None:
    store.upsert_cards([make_card("DEMO-2")], SYNC_1)
    report = store.upsert_cards(
        [replace(make_card("DEMO-2"), status="Done", labels=("backend",))], SYNC_2
    )
    assert report.changed == ("DEMO-2",)
    assert report.status_changed == ("DEMO-2",)
    assert report.unchanged == ()


def test_unchanged_ignores_updated_timestamp(store: Store) -> None:
    store.upsert_cards([make_card("DEMO-2")], SYNC_1)
    report = store.upsert_cards([replace(make_card("DEMO-2"), updated="later")], SYNC_2)
    assert report.unchanged == ("DEMO-2",)


def test_gone_cards_deactivate_once_and_reappear_without_counting_as_new(store: Store) -> None:
    store.upsert_cards([make_card("DEMO-2"), make_card("DEMO-3")], SYNC_1)

    report = store.upsert_cards([make_card("DEMO-2")], SYNC_2)
    assert report.gone == ("DEMO-3",)
    assert [card.key for card in store.active_cards()] == ["DEMO-2"]
    assert store.get_card("DEMO-3") == make_card("DEMO-3")

    assert store.upsert_cards([make_card("DEMO-2")], SYNC_2).gone == ()

    back = store.upsert_cards([make_card("DEMO-2"), make_card("DEMO-3")], SYNC_2)
    assert back.new == ()
    assert back.unchanged == ("DEMO-2", "DEMO-3")
    assert [card.key for card in store.active_cards()] == ["DEMO-2", "DEMO-3"]

    store.upsert_cards([make_card("DEMO-2")], SYNC_2)
    edited = store.upsert_cards(
        [make_card("DEMO-2"), replace(make_card("DEMO-3"), description="New scope.")], SYNC_2
    )
    assert edited.new == ()
    assert edited.changed == ("DEMO-3",)


def test_duplicate_keys_rejected_without_partial_write(store: Store) -> None:
    with pytest.raises(ValueError, match="duplicate"):
        store.upsert_cards([make_card("DEMO-2"), make_card("DEMO-2")], SYNC_1)
    assert store.get_card("DEMO-2") is None


def test_active_cards_excludes_epics_by_default(store: Store) -> None:
    store.upsert_cards(
        [make_card("DEMO-3"), make_card("DEMO-1", issue_type="Epic"), make_card("DEMO-2")],
        SYNC_1,
    )
    assert [card.key for card in store.active_cards()] == ["DEMO-2", "DEMO-3"]
    assert [card.key for card in store.active_cards(include_epics=True)] == [
        "DEMO-1",
        "DEMO-2",
        "DEMO-3",
    ]


def test_cards_needing_triage_tracks_content_hash(store: Store) -> None:
    card = make_card("DEMO-2")
    store.upsert_cards([card, make_card("DEMO-1", issue_type="Epic")], SYNC_1)
    assert store.cards_needing_triage() == [card]

    store.save_triage(make_record(card))
    assert store.cards_needing_triage() == []

    store.upsert_cards([replace(card, status="In Review")], SYNC_2)
    assert store.cards_needing_triage() == []

    edited = replace(card, summary="Scope widened")
    store.upsert_cards([edited], SYNC_2)
    assert store.cards_needing_triage() == [edited]

    store.save_triage(make_record(edited))
    fresh = make_card("DEMO-3")
    store.upsert_cards([edited, fresh], SYNC_2)
    assert store.cards_needing_triage() == [fresh]

    store.upsert_cards([edited], SYNC_2)
    assert store.cards_needing_triage() == []


def test_latest_triage_round_trip(store: Store) -> None:
    card = make_card("DEMO-2")
    store.upsert_cards([card], SYNC_1)
    assert store.latest_triage("DEMO-2") is None

    store.save_triage(make_record(card, rationale="first"))
    latest = make_record(card, rationale="second")
    store.save_triage(latest)
    assert store.latest_triage("DEMO-2") == latest


def test_save_triage_requires_known_card(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        store.save_triage(make_record(make_card("DEMO-9")))


def test_spend_between_is_start_inclusive_end_exclusive(store: Store) -> None:
    steps = {
        "2026-12-08T23:59:59.999999+00:00": 1.0,
        "2026-12-09T00:00:00+00:00": 2.0,
        "2026-12-09T23:59:59+00:00": 4.0,
        "2026-12-10T00:00:00+00:00": 8.0,
        "2026-12-09T01:00:00+02:00": 16.0,
    }
    for ts, cost in steps.items():
        store.record_step(
            ts=ts, unit_id="u", role="triage", model_ref="m", status="ok", cost_usd=cost
        )
    assert store.spend_between("2026-12-09T00:00:00+00:00", "2026-12-10T00:00:00+00:00") == 6.0
    assert store.spend_between("2026-12-11T00:00:00+00:00", "2026-12-12T00:00:00+00:00") == 0.0


def test_naive_step_timestamp_rejected(store: Store) -> None:
    with pytest.raises(ValueError, match="naive"):
        store.record_step(
            ts="2026-12-09T00:00:00",
            unit_id="u",
            role="r",
            model_ref="m",
            status="ok",
            cost_usd=1.0,
        )
