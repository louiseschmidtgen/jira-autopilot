"""FakeRunner replay, transcript validation and recorder round-trip."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from autopilot.runner import (
    FakeRunner,
    ModelMismatchError,
    Role,
    StepRequest,
    StepResult,
    TranscriptExhaustedError,
    TranscriptFormatError,
    TranscriptMismatchError,
    TranscriptMissingError,
    TranscriptRecorder,
    TranscriptUnconsumedError,
    prompt_sha256,
)

FIXTURE = Path(__file__).parent / "fixtures" / "transcripts" / "dev_review_converge.jsonl"
DEV_MODEL = "github-copilot/claude-sonnet-5.5"
REVIEW_MODEL = "github-copilot/gpt-6.2-sol"
HEADER = {"format": "autopilot-transcript", "version": 1}


def _req(role: Role, round_: int, prompt: str = "do the step") -> StepRequest:
    model = DEV_MODEL if role == "developer" else REVIEW_MODEL
    return StepRequest(
        unit_id="demo-unit",
        role=role,
        round=round_,
        prompt=prompt,
        model_ref=model,
        max_cost_usd=1.0,
        max_time_s=600,
    )


CONVERGE_STEPS = [
    _req("developer", 1),
    _req("reviewer", 1),
    _req("developer", 2),
    _req("reviewer", 2),
]


def _replay(runner: FakeRunner) -> list[StepResult]:
    return [runner.run_step(req) for req in CONVERGE_STEPS]


def _write_transcript(path: Path, lines: list[dict[str, object]]) -> Path:
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def _entry(prompt_hash: str | None = None) -> dict[str, object]:
    entry: dict[str, object] = {"unit_id": "demo-unit", "role": "developer", "round": 1}
    if prompt_hash is not None:
        entry["prompt_sha256"] = prompt_hash
    entry["result"] = {
        "status": "ok",
        "text": "done",
        "structured": None,
        "cost_usd": 0.1,
        "model_ref": DEV_MODEL,
        "duration_s": 1.0,
    }
    return entry


def test_replay_is_deterministic_and_converges() -> None:
    first = FakeRunner.from_jsonl(FIXTURE)
    second = FakeRunner.from_jsonl(FIXTURE)

    results = _replay(first)

    assert results == _replay(second)
    assert [r.model_ref for r in results] == [DEV_MODEL, REVIEW_MODEL, DEV_MODEL, REVIEW_MODEL]
    assert results[1].structured is not None
    assert results[1].structured["verdict"] == "changes"
    assert results[3].structured == {"verdict": "approve", "findings": []}
    assert first.calls == CONVERGE_STEPS
    first.assert_all_consumed()


def test_missing_key_names_step_not_prompt() -> None:
    runner = FakeRunner.from_jsonl(FIXTURE)
    prompt = "distinctive prompt body that must stay out of errors"

    with pytest.raises(TranscriptMissingError) as exc_info:
        runner.run_step(_req("developer", 3, prompt))

    message = str(exc_info.value)
    assert "demo-unit" in message
    assert "round=3" in message
    assert prompt not in message


def test_second_request_for_same_key_is_exhausted() -> None:
    runner = FakeRunner.from_jsonl(FIXTURE)
    runner.run_step(_req("developer", 1))

    with pytest.raises(TranscriptExhaustedError):
        runner.run_step(_req("developer", 1))


def test_prompt_hash_mismatch(tmp_path: Path) -> None:
    path = _write_transcript(
        tmp_path / "t.jsonl", [HEADER, _entry(prompt_sha256("expected prompt"))]
    )
    runner = FakeRunner.from_jsonl(path)

    with pytest.raises(TranscriptMismatchError):
        runner.run_step(_req("developer", 1, "other prompt"))

    assert runner.run_step(_req("developer", 1, "expected prompt")).text == "done"


def test_model_mismatch_raises() -> None:
    runner = FakeRunner.from_jsonl(FIXTURE)
    swapped = dataclasses.replace(_req("developer", 1), model_ref=REVIEW_MODEL)

    with pytest.raises(ModelMismatchError):
        runner.run_step(swapped)

    _replay(runner)
    runner.assert_all_consumed()


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param([], id="empty"),
        pytest.param([_entry()], id="no-header"),
        pytest.param([{"format": "other", "version": 1}, _entry()], id="wrong-format"),
        pytest.param([{"format": "autopilot-transcript", "version": 2}], id="wrong-version"),
    ],
)
def test_bad_header_rejected(tmp_path: Path, lines: list[dict[str, object]]) -> None:
    path = _write_transcript(tmp_path / "t.jsonl", lines)

    with pytest.raises(TranscriptFormatError):
        FakeRunner.from_jsonl(path)


def test_recorder_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "recorded.jsonl"
    recorder = TranscriptRecorder(FakeRunner.from_jsonl(FIXTURE), path)
    recorded = [recorder.run_step(req) for req in CONVERGE_STEPS]

    replay = FakeRunner.from_jsonl(path)

    assert _replay(replay) == recorded
    replay.assert_all_consumed()
    with pytest.raises(TranscriptMismatchError):
        FakeRunner.from_jsonl(path).run_step(_req("developer", 1, "changed prompt"))


def test_recorder_appends_to_existing_transcript(tmp_path: Path) -> None:
    path = tmp_path / "recorded.jsonl"
    TranscriptRecorder(FakeRunner.from_jsonl(FIXTURE), path).run_step(CONVERGE_STEPS[0])
    TranscriptRecorder(FakeRunner.from_jsonl(FIXTURE), path).run_step(CONVERGE_STEPS[0])

    replay = FakeRunner.from_jsonl(path)
    replay.run_step(CONVERGE_STEPS[0])
    replay.run_step(CONVERGE_STEPS[0])
    with pytest.raises(TranscriptExhaustedError):
        replay.run_step(CONVERGE_STEPS[0])


def test_recorder_appends_after_missing_trailing_newline(tmp_path: Path) -> None:
    path = tmp_path / "recorded.jsonl"
    path.write_text(json.dumps(HEADER) + "\n" + json.dumps(_entry()), encoding="utf-8")
    TranscriptRecorder(FakeRunner.from_jsonl(FIXTURE), path).run_step(CONVERGE_STEPS[0])

    replay = FakeRunner.from_jsonl(path)
    replay.run_step(CONVERGE_STEPS[0])
    replay.run_step(CONVERGE_STEPS[0])
    replay.assert_all_consumed()


def test_assert_all_consumed_reports_leftovers() -> None:
    runner = FakeRunner.from_jsonl(FIXTURE)
    runner.run_step(CONVERGE_STEPS[0])

    with pytest.raises(TranscriptUnconsumedError, match="3 transcript entries"):
        runner.assert_all_consumed()
