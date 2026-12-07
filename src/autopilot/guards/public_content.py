"""Detect tracker keys, internal hosts, private documents, emails and secrets in text.

Patterns are assembled from escaped fragments so this file never matches itself.
There is deliberately no allowlist: a bypass would defeat the guard.
"""

import argparse
import os
import re
import subprocess
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

JIRA_PROJECT_KEYS: Final = ("KU",)

_SKIP_DIRS: Final = frozenset(
    {".git", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
)
_SCISSORS: Final = "# ------------------------ >8 ------------------------"
_HOST_START: Final = r"(?<![\w.-])"
_HOST_END: Final = r"(?![\w-])"

RULES: Final[Mapping[str, re.Pattern[str]]] = {
    "jira_key": re.compile(
        r"\b(?:" + "|".join(re.escape(key) for key in JIRA_PROJECT_KEYS) + r")-\d+\b"
    ),
    "internal_host": re.compile(
        _HOST_START
        + r"(?:"
        + r"(?:[a-z0-9-]+\.)*warthogs\.atlassian\.net"
        + r"|(?!www\.canonical\.com"
        + _HOST_END
        + r")(?:[a-z0-9-]+\.)+canonical\.com"
        + r"|(?:[a-z0-9-]+\.)+internal"
        + r")"
        + _HOST_END,
        re.IGNORECASE,
    ),
    "google_doc": re.compile(r"docs\.google\.com", re.IGNORECASE),
    "email": re.compile(
        r"(?<![\w.%+-])"
        r"(?!noreply@github\.com(?![\w.-]))"
        r"(?![\w.%+-]+@users\.noreply\.github\.com(?![\w.-]))"
        r"[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])"
    ),
    "token": re.compile(
        r"\bgh[pousr]_[A-Za-z0-9]{36,}"
        r"|\bgithub_pat_\w{22,}"
        r"|\bsk-[A-Za-z0-9]{20,}"
        r"|\bAKIA[0-9A-Z]{16}"
        r"|-{5}BEGIN [A-Z ]*PRIVATE KEY-{5}"
    ),
}


@dataclass(frozen=True)
class Finding:
    """One rule match; `excerpt` names the rule and column, never the matched text."""

    path: str
    line: int
    rule: str
    excerpt: str


def scan_text(text: str, path: str) -> list[Finding]:
    """Return findings for every rule match in `text`, ordered by line and column."""
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        hits = sorted(
            (match.start() + 1, rule)
            for rule, pattern in RULES.items()
            for match in pattern.finditer(line)
        )
        findings.extend(
            Finding(path, number, rule, f"{rule} at column {column}") for column, rule in hits
        )
    return findings


def _iter_files(paths: Iterable[Path]) -> Iterator[Path]:
    for path in paths:
        if _SKIP_DIRS.intersection(path.parts):
            continue
        if path.is_dir():
            for root, dirs, files in path.walk():
                dirs[:] = sorted(name for name in dirs if name not in _SKIP_DIRS)
                yield from (root / name for name in sorted(files))
        elif path.is_file():
            yield path


def scan_paths(paths: Iterable[Path]) -> list[Finding]:
    """Scan files and directory trees, skipping binaries, VCS metadata, venvs and caches."""
    findings: list[Finding] = []
    for path in _iter_files(paths):
        data = path.read_bytes()
        if b"\0" in data:
            continue
        findings.extend(scan_text(data.decode("utf-8", errors="replace"), str(path)))
    return findings


def tracked_files(repo: Path) -> list[Path]:
    """Return the files git tracks under `repo`, relative to `repo`."""
    listing = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
    ).stdout
    return [repo / os.fsdecode(name) for name in listing.split(b"\0") if name]


def _commit_message(text: str) -> str:
    """Blank git comment lines and drop the verbose diff, keeping line numbers stable."""
    lines: list[str] = []
    for line in text.splitlines():
        if line == _SCISSORS:
            break
        lines.append("" if line.startswith("#") else line)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Print `path:line: rule` per finding; return 1 if anything was found, else 0."""
    parser = argparse.ArgumentParser(
        prog="python -m autopilot.guards.public_content",
        description="Fail when files or a commit message contain non-public content.",
    )
    parser.add_argument(
        "paths", nargs="*", type=Path, help="files or directories (default: tracked files)"
    )
    parser.add_argument("--commit-msg", type=Path, metavar="FILE", help="commit message to scan")
    args = parser.parse_args(argv)

    findings: list[Finding] = []
    if args.commit_msg is not None:
        message = args.commit_msg.read_text(encoding="utf-8", errors="replace")
        findings.extend(scan_text(_commit_message(message), str(args.commit_msg)))
    if args.paths:
        findings.extend(scan_paths(args.paths))
    elif args.commit_msg is None:
        findings.extend(scan_paths(tracked_files(Path())))

    for finding in findings:
        print(f"{finding.path}:{finding.line}: {finding.rule}")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
