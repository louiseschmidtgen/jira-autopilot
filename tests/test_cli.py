"""CLI dispatch tests; sensitive samples are assembled at runtime."""

from pathlib import Path

import pytest

from autopilot.cli import main
from autopilot.guards.public_content import JIRA_PROJECT_KEYS

ISSUE_KEY = JIRA_PROJECT_KEYS[0] + "-" + "1234"


def test_check_public_forwards_commit_msg(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("Add guard\n\nRefs " + ISSUE_KEY + "\n")
    assert main(["check-public", "--commit-msg", str(message)]) == 1
    assert capsys.readouterr().out == f"{message}:3: jira_key\n"

    message.write_text("Add guard\n")
    assert main(["check-public", "--commit-msg", str(message)]) == 0


def test_check_public_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean = tmp_path / "clean.md"
    clean.write_text("nothing to see\n")
    assert main(["check-public", str(clean)]) == 0
    assert capsys.readouterr().out == ""


def test_config_show(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["config", "show"]) == 0
    assert "budgets:" in capsys.readouterr().out
