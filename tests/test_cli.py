"""CLI dispatch tests; sensitive samples are assembled at runtime."""

import json
from pathlib import Path

import pytest

from autopilot import cli
from autopilot.cli import main
from autopilot.guards.public_content import JIRA_PROJECT_KEYS
from autopilot.runner import FakeRunner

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


FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path: Path) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    (state / "repos.yaml").write_text("repos:\n  example-org/service: {}\n")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"state_dir: {state}\n")
    return cfg


def _triage_transcript(tmp_path: Path) -> Path:
    result = {
        "card_class": "code",
        "autonomy": "L1",
        "work_units": [{"repo": "example-org/service", "rationale": "Code lives there."}],
        "needs_context": False,
        "contract": {"goal": "Do the thing.", "acceptance": ["The thing is done"]},
        "rationale": "A single-repository change.",
    }
    entry = {
        "unit_id": "DEMO-11",
        "role": "triager",
        "round": 1,
        "result": {
            "status": "ok",
            "text": json.dumps(result),
            "structured": None,
            "cost_usd": 0.2,
            "model_ref": "github-copilot/claude-sonnet-5.5",
            "duration_s": 1.0,
        },
    }
    path = tmp_path / "triage.jsonl"
    header = {"format": "autopilot-transcript", "version": 1}
    path.write_text(json.dumps(header) + "\n" + json.dumps(entry) + "\n")
    return path


def test_sync_triage_status_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _config(tmp_path)
    runner = FakeRunner.from_jsonl(_triage_transcript(tmp_path))
    monkeypatch.setattr(cli, "OmpPrintRunner", lambda *_a, **_k: runner)

    snapshot = str(FIXTURES / "jira/snapshot.json")
    assert main(["sync", "--config", str(cfg), "--snapshot", snapshot]) == 0
    assert capsys.readouterr().out.startswith("synced 2 cards: 2 new")

    assert main(["triage", "--config", str(cfg)]) == 0
    assert "DEMO-11: code L1" in capsys.readouterr().out
    runner.assert_all_consumed()

    # Nothing left to triage on a second run: no model calls.
    assert main(["triage", "--config", str(cfg)]) == 0
    assert "triaged 0 of 0 cards" in capsys.readouterr().out

    assert main(["status", "--config", str(cfg)]) == 0
    status = capsys.readouterr().out
    assert "DEMO-11" in status
    assert "example-org/service" in status
    assert "example-org/service?" not in status
    assert "DEMO-10" not in status  # epics are containers, not rows

    out = tmp_path / "digest.md"
    assert main(["digest", "--config", str(cfg), "--out", str(out)]) == 0
    digest = out.read_text()
    assert "DEMO-10" in digest  # epic section
    assert "$0.20" in digest


def test_sync_reports_status_change(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = _config(tmp_path)
    snapshot = json.loads((FIXTURES / "jira/snapshot.json").read_text())
    path = tmp_path / "snap.json"
    path.write_text(json.dumps(snapshot))
    assert main(["sync", "--config", str(cfg), "--snapshot", str(path)]) == 0
    snapshot["issues"][1]["fields"]["status"]["name"] = "Done"
    path.write_text(json.dumps(snapshot))
    capsys.readouterr()
    assert main(["sync", "--config", str(cfg), "--snapshot", str(path)]) == 0
    assert "0 new, 0 changed, 1 status changed, 0 gone" in capsys.readouterr().out
