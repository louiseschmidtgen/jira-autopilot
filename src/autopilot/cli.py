"""Command-line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import yaml

from autopilot.config import json_schema, load_config
from autopilot.guards import public_content


def _config_show(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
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

    config = sub.add_parser("config", help="inspect configuration")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    show = config_sub.add_parser("show", help="print the effective configuration")
    show.add_argument("--config", type=Path, default=None)
    show.set_defaults(func=_config_show)
    schema = config_sub.add_parser("schema", help="print the configuration JSON schema")
    schema.set_defaults(func=_config_schema)

    args = parser.parse_args(args_list)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
