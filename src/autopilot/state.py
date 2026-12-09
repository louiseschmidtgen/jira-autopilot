"""SQLite store: mirrored cards, triage results and step spend."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from autopilot.budget import iso
from autopilot.models import JiraCard, TriageRecord, TriageResult

# Applied in order; PRAGMA user_version records how many have run.
_MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE cards (
        key TEXT PRIMARY KEY,
        issue_type TEXT NOT NULL,
        status TEXT NOT NULL,
        summary TEXT NOT NULL,
        description TEXT NOT NULL,
        parent_key TEXT,
        labels_json TEXT NOT NULL,
        story_points REAL,
        updated TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        active INTEGER NOT NULL CHECK (active IN (0, 1)),
        first_seen TEXT NOT NULL,
        last_synced TEXT NOT NULL
    );
    CREATE TABLE triage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL REFERENCES cards(key),
        content_hash TEXT NOT NULL,
        result_json TEXT NOT NULL,
        model_ref TEXT NOT NULL,
        cost_usd REAL NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX triage_key_id ON triage(key, id);
    CREATE TABLE steps (
        id INTEGER PRIMARY KEY,
        ts TEXT NOT NULL,
        unit_id TEXT NOT NULL,
        role TEXT NOT NULL,
        model_ref TEXT NOT NULL,
        status TEXT NOT NULL,
        cost_usd REAL NOT NULL
    );
    CREATE INDEX steps_ts ON steps(ts);
    """,
)


@dataclass(frozen=True)
class SyncReport:
    """Classification of one sync against the stored mirror; each tuple is sorted."""

    new: tuple[str, ...]
    changed: tuple[str, ...]
    status_changed: tuple[str, ...]
    unchanged: tuple[str, ...]
    gone: tuple[str, ...]


def _card(row: Sequence[Any]) -> JiraCard:
    key, issue_type, status, summary, description, parent_key, labels, points, updated = row
    return JiraCard(
        key=key,
        issue_type=issue_type,
        status=status,
        summary=summary,
        description=description,
        parent_key=parent_key,
        labels=tuple(json.loads(labels)),
        story_points=points,
        updated=updated,
    )


def _utc_iso(ts: str) -> str:
    return iso(datetime.fromisoformat(ts))


class Store:
    """Local state database. Writes go only to this file; nothing external."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @classmethod
    def open(cls, path: Path) -> Store:
        """Open or create the database (dir 0700, file 0600), WAL mode, schema migrated."""
        if not path.parent.exists():
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        conn = sqlite3.connect(path, isolation_level=None)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if mode != "wal":
                raise RuntimeError(f"{path}: could not enable WAL journal mode (got {mode})")
            store = cls(conn)
            store._migrate()
        except BaseException:
            conn.close()
            raise
        return store

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if self._conn.in_transaction:
                self._conn.rollback()
            raise
        self._conn.commit()

    def _migrate(self) -> None:
        with self._transaction():
            current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if current > len(_MIGRATIONS):
                raise RuntimeError(
                    f"database schema version {current} is newer than supported {len(_MIGRATIONS)}"
                )
            for version, script in enumerate(_MIGRATIONS[current:], start=current + 1):
                self._conn.executescript(script)
                self._conn.execute(f"PRAGMA user_version = {version:d}")

    def upsert_cards(self, cards: Sequence[JiraCard], synced_at: str) -> SyncReport:
        """Mirror one complete search result; active cards missing from it become inactive."""
        keys = {card.key for card in cards}
        if len(keys) != len(cards):
            raise ValueError("duplicate card keys in sync input")
        new: list[str] = []
        changed: list[str] = []
        status_changed: list[str] = []
        unchanged: list[str] = []
        with self._transaction():
            stored = {
                key: (content_hash, status, bool(active))
                for key, content_hash, status, active in self._conn.execute(
                    "SELECT key, content_hash, status, active FROM cards"
                )
            }
            for card in cards:
                previous = stored.get(card.key)
                if previous is None:
                    new.append(card.key)
                else:
                    hash_differs = previous[0] != card.content_hash
                    status_differs = previous[1] != card.status
                    if hash_differs:
                        changed.append(card.key)
                    if status_differs:
                        status_changed.append(card.key)
                    if not (hash_differs or status_differs):
                        unchanged.append(card.key)
                self._conn.execute(
                    "INSERT INTO cards (key, issue_type, status, summary, description,"
                    " parent_key, labels_json, story_points, updated, content_hash, active,"
                    " first_seen, last_synced)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET issue_type = excluded.issue_type,"
                    " status = excluded.status, summary = excluded.summary,"
                    " description = excluded.description, parent_key = excluded.parent_key,"
                    " labels_json = excluded.labels_json, story_points = excluded.story_points,"
                    " updated = excluded.updated, content_hash = excluded.content_hash,"
                    " active = 1, last_synced = excluded.last_synced",
                    (
                        card.key,
                        card.issue_type,
                        card.status,
                        card.summary,
                        card.description,
                        card.parent_key,
                        json.dumps(list(card.labels), ensure_ascii=False),
                        card.story_points,
                        card.updated,
                        card.content_hash,
                        synced_at,
                        synced_at,
                    ),
                )
            gone = sorted(
                key for key, (_, _, active) in stored.items() if active and key not in keys
            )
            self._conn.executemany(
                "UPDATE cards SET active = 0 WHERE key = ?", [(key,) for key in gone]
            )
        return SyncReport(
            new=tuple(sorted(new)),
            changed=tuple(sorted(changed)),
            status_changed=tuple(sorted(status_changed)),
            unchanged=tuple(sorted(unchanged)),
            gone=tuple(gone),
        )

    def get_card(self, key: str) -> JiraCard | None:
        row = self._conn.execute(
            "SELECT key, issue_type, status, summary, description, parent_key, labels_json,"
            " story_points, updated FROM cards WHERE key = ?",
            (key,),
        ).fetchone()
        return None if row is None else _card(row)

    def active_cards(self, include_epics: bool = False) -> list[JiraCard]:
        cards = [
            _card(row)
            for row in self._conn.execute(
                "SELECT key, issue_type, status, summary, description, parent_key, labels_json,"
                " story_points, updated FROM cards WHERE active = 1 ORDER BY key"
            )
        ]
        return cards if include_epics else [card for card in cards if not card.is_epic]

    def cards_needing_triage(self) -> list[JiraCard]:
        """Active non-epics with no triage for their current content."""
        rows = self._conn.execute(
            "SELECT c.key, c.issue_type, c.status, c.summary, c.description, c.parent_key,"
            " c.labels_json, c.story_points, c.updated FROM cards AS c"
            " LEFT JOIN triage AS t"
            " ON t.id = (SELECT MAX(id) FROM triage WHERE triage.key = c.key)"
            " WHERE c.active = 1 AND (t.id IS NULL OR t.content_hash != c.content_hash)"
            " ORDER BY c.key"
        )
        return [card for card in map(_card, rows) if not card.is_epic]

    def save_triage(self, rec: TriageRecord) -> None:
        self._conn.execute(
            "INSERT INTO triage (key, content_hash, result_json, model_ref, cost_usd, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                rec.key,
                rec.content_hash,
                rec.result.model_dump_json(),
                rec.model_ref,
                rec.cost_usd,
                rec.created_at,
            ),
        )

    def latest_triage(self, key: str) -> TriageRecord | None:
        row = self._conn.execute(
            "SELECT key, content_hash, result_json, model_ref, cost_usd, created_at"
            " FROM triage WHERE key = ? ORDER BY id DESC LIMIT 1",
            (key,),
        ).fetchone()
        if row is None:
            return None
        key, content_hash, result_json, model_ref, cost_usd, created_at = row
        return TriageRecord(
            key=key,
            content_hash=content_hash,
            result=TriageResult.model_validate_json(result_json),
            model_ref=model_ref,
            cost_usd=cost_usd,
            created_at=created_at,
        )

    def record_step(
        self, *, ts: str, unit_id: str, role: str, model_ref: str, status: str, cost_usd: float
    ) -> None:
        """Record one model step; `ts` must carry a UTC offset and is stored normalised."""
        self._conn.execute(
            "INSERT INTO steps (ts, unit_id, role, model_ref, status, cost_usd)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_utc_iso(ts), unit_id, role, model_ref, status, cost_usd),
        )

    def spend_between(self, start: str, end: str) -> float:
        """Total step cost with start <= ts < end (ISO-8601 with offsets)."""
        row = self._conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM steps WHERE ts >= ? AND ts < ?",
            (_utc_iso(start), _utc_iso(end)),
        ).fetchone()
        return float(row[0])
