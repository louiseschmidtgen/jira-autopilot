"""Command-line entry point."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import yaml

from autopilot.budget import BudgetExceeded, iso
from autopilot.config import AutopilotConfig, json_schema, load_config
from autopilot.digest import build_rows, render_digest, render_status
from autopilot.guards import public_content
from autopilot.jira_read import JiraReader, RestJiraReader, SnapshotJiraReader
from autopilot.models import JiraCard, TriageRecord
from autopilot.resolve import RepoCatalog, ResolvedUnit, resolve
from autopilot.runner.omp_print import OmpPrintRunner
from autopilot.state import Store, SyncReport
from autopilot.triage import TriageError, triage_card

PROMPTS_DIR = Path(__file__).parent / "agents"
LAST_SYNC = "last_sync.json"


def default_config_path() -> Path | None:
    """Explicit file wins; else $XDG_CONFIG_HOME/autopilot/config.yaml, else ./config."""
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser()
    for candidate in (xdg / "autopilot" / "config.yaml", Path("config/autopilot.yaml")):
        if candidate.exists():
            return candidate
    return None


def _load(args: argparse.Namespace) -> AutopilotConfig:
    path: Path | None = args.config or default_config_path()
    return load_config(path)


def _now() -> datetime:
    return datetime.now(UTC)


def _current_triages(store: Store, cards: Sequence[JiraCard]) -> dict[str, TriageRecord]:
    """Latest triage per card, only when it was computed from the card's current content."""
    out: dict[str, TriageRecord] = {}
    for card in cards:
        record = store.latest_triage(card.key)
        if record is not None and record.content_hash == card.content_hash:
            out[card.key] = record
    return out


def _units(
    cards: Sequence[JiraCard], triages: dict[str, TriageRecord], catalog: RepoCatalog
) -> dict[str, list[ResolvedUnit]]:
    return {
        card.key: resolve(card, triages[card.key].result, catalog)
        for card in cards
        if card.key in triages
    }


def _sync(args: argparse.Namespace) -> int:
    cfg = _load(args)
    reader: JiraReader = (
        SnapshotJiraReader(args.snapshot) if args.snapshot else RestJiraReader(cfg.jira)
    )
    cards = reader.search()
    with Store.open(cfg.db_path) as store:
        report = store.upsert_cards(cards, iso(_now()))
    (cfg.state_dir / LAST_SYNC).write_text(json.dumps(asdict(report)), encoding="utf-8")
    print(
        f"synced {len(cards)} cards: {len(report.new)} new, {len(report.changed)} changed,"
        f" {len(report.status_changed)} status changed, {len(report.gone)} gone"
    )
    return 0


def _triage(args: argparse.Namespace) -> int:
    cfg = _load(args)
    scratch = cfg.state_dir / "scratch"
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    runner = OmpPrintRunner({"triager": PROMPTS_DIR / "triager.md"}, cwd=scratch)
    failed = 0
    with Store.open(cfg.db_path) as store:
        pending = store.cards_needing_triage()
        if args.key:
            wanted = set(args.key)
            pending = [card for card in pending if card.key in wanted]
        pending = pending[: args.limit] if args.limit else pending
        for card in pending:
            parent = store.get_card(card.parent_key) if card.parent_key else None
            try:
                record = triage_card(
                    card, parent=parent, runner=runner, store=store, cfg=cfg, now=_now()
                )
            except BudgetExceeded as exc:
                print(f"stopped: {exc}", file=sys.stderr)
                return 2
            except TriageError as exc:
                failed += 1
                print(f"{card.key}: triage failed: {exc}", file=sys.stderr)
                continue
            result = record.result
            print(
                f"{card.key}: {result.card_class} {result.autonomy}"
                f"{' needs-context' if result.needs_context else ''} ${record.cost_usd:.3f}"
            )
    print(f"triaged {len(pending) - failed} of {len(pending)} cards")
    return 1 if failed else 0


def _status(args: argparse.Namespace) -> int:
    cfg = _load(args)
    with Store.open(cfg.db_path) as store:
        cards = store.active_cards()
        triages = _current_triages(store, cards)
    rows = build_rows(cards, triages, _units(cards, triages, RepoCatalog.load(cfg.repos_path)))
    print(render_status(rows))
    return 0


def _digest(args: argparse.Namespace) -> int:
    cfg = _load(args)
    now = _now()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    with Store.open(cfg.db_path) as store:
        cards = store.active_cards()
        epics = [card for card in store.active_cards(include_epics=True) if card.is_epic]
        triages = _current_triages(store, cards)
        spend_today = store.spend_between(iso(day), iso(now))
        spend_month = store.spend_between(iso(month), iso(now))
    last_sync = cfg.state_dir / LAST_SYNC
    sync = (
        SyncReport(**{k: tuple(v) for k, v in json.loads(last_sync.read_text()).items()})
        if last_sync.exists()
        else None
    )
    text = render_digest(
        cards=cards,
        epics=epics,
        triages=triages,
        units=_units(cards, triages, RepoCatalog.load(cfg.repos_path)),
        sync=sync,
        spend_today=spend_today,
        spend_month=spend_month,
        budgets=cfg.budgets,
        generated_at=iso(now),
    )
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(args.out)
    else:
        print(text)
    return 0


def _config_show(args: argparse.Namespace) -> int:
    cfg = _load(args)
    yaml.safe_dump(cfg.model_dump(mode="json"), sys.stdout, sort_keys=False)
    return 0


def _config_schema(_: argparse.Namespace) -> int:
    json.dump(json_schema(), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list[:1] == ["check-public"]:
        return public_content.main(args_list[1:])

    parser = argparse.ArgumentParser(prog="autopilot")
    sub = parser.add_subparsers(dest="command", required=True)

    # Dispatched above so options such as --commit-msg reach the guard; listed for --help.
    sub.add_parser(
        "check-public", add_help=False, help="scan files for data that must not be public"
    )

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=None, help="config file")

    sync = sub.add_parser("sync", parents=[common], help="mirror Jira cards (read-only)")
    sync.add_argument("--snapshot", type=Path, help="read a JSON export instead of the API")
    sync.set_defaults(func=_sync)

    triage = sub.add_parser("triage", parents=[common], help="classify cards with an LLM")
    triage.add_argument("--limit", type=int, default=0, help="max cards this run (0 = all)")
    triage.add_argument("--key", action="append", help="only these card keys (repeatable)")
    triage.set_defaults(func=_triage)

    status = sub.add_parser("status", parents=[common], help="print the card status table")
    status.set_defaults(func=_status)

    digest = sub.add_parser("digest", parents=[common], help="print or write the digest")
    digest.add_argument("--out", type=Path, help="write markdown here instead of stdout")
    digest.set_defaults(func=_digest)

    config = sub.add_parser("config", help="inspect configuration")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    show = config_sub.add_parser("show", parents=[common], help="print the effective configuration")
    show.set_defaults(func=_config_show)
    schema = config_sub.add_parser("schema", help="print the configuration JSON schema")
    schema.set_defaults(func=_config_schema)

    args = parser.parse_args(args_list)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
