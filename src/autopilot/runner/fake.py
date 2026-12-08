"""Deterministic transcript replay and recording for offline runs."""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from autopilot.runner.base import (
    Role,
    Runner,
    StepKey,
    StepRequest,
    StepResult,
    check_model,
    format_key,
    is_role,
    is_step_status,
)

TRANSCRIPT_FORMAT = "autopilot-transcript"
TRANSCRIPT_VERSION = 1


class TranscriptError(Exception):
    """Base class for transcript replay/recording errors."""


class TranscriptFormatError(TranscriptError):
    """Transcript file is malformed or has the wrong header."""


class TranscriptMismatchError(TranscriptError):
    """Requested prompt differs from the recorded prompt hash."""


class TranscriptMissingError(TranscriptError):
    """No transcript entry exists for the requested step."""


class TranscriptExhaustedError(TranscriptError):
    """All entries for the requested step were already consumed."""


class TranscriptUnconsumedError(TranscriptError):
    """Replay finished with transcript entries left over."""


@dataclass(frozen=True)
class TranscriptEntry:
    """One recorded step."""

    unit_id: str
    role: Role
    round: int
    prompt_sha256: str | None
    result: StepResult

    @property
    def key(self) -> StepKey:
        return (self.unit_id, self.role, self.round)


def prompt_sha256(prompt: str) -> str:
    """Hex SHA-256 of a prompt, as stored in transcripts."""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _field[T](obj: Mapping[str, object], name: str, kind: type[T], where: str) -> T:
    value = obj.get(name)
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise TranscriptFormatError(f"{where}: field {name!r} must be {kind.__name__}")
    return value


def _number(obj: Mapping[str, object], name: str, where: str) -> float:
    value = obj.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TranscriptFormatError(f"{where}: field {name!r} must be a number")
    return float(value)


def _parse_result(raw: Mapping[str, object], where: str) -> StepResult:
    status = _field(raw, "status", str, where)
    if not is_step_status(status):
        raise TranscriptFormatError(f"{where}: unknown status {status!r}")
    structured = raw.get("structured")
    if structured is not None and not isinstance(structured, dict):
        raise TranscriptFormatError(f"{where}: field 'structured' must be an object or null")
    return StepResult(
        status=status,
        text=_field(raw, "text", str, where),
        structured=structured,
        cost_usd=_number(raw, "cost_usd", where),
        model_ref=_field(raw, "model_ref", str, where),
        duration_s=_number(raw, "duration_s", where),
    )


def _parse_entry(data: Mapping[str, object], where: str) -> TranscriptEntry:
    role = _field(data, "role", str, where)
    if not is_role(role):
        raise TranscriptFormatError(f"{where}: unknown role {role!r}")
    digest = data.get("prompt_sha256")
    if digest is not None and not isinstance(digest, str):
        raise TranscriptFormatError(f"{where}: field 'prompt_sha256' must be a string")
    raw = data.get("result")
    if not isinstance(raw, dict):
        raise TranscriptFormatError(f"{where}: field 'result' must be an object")
    return TranscriptEntry(
        unit_id=_field(data, "unit_id", str, where),
        role=role,
        round=_field(data, "round", int, where),
        prompt_sha256=digest,
        result=_parse_result(raw, where),
    )


def _check_header(data: Mapping[str, object], where: str) -> None:
    if data.get("format") != TRANSCRIPT_FORMAT:
        raise TranscriptFormatError(f"{where}: expected header format {TRANSCRIPT_FORMAT!r}")
    version = data.get("version")
    if isinstance(version, bool) or version != TRANSCRIPT_VERSION:
        raise TranscriptFormatError(
            f"{where}: unsupported transcript version {version!r}, expected {TRANSCRIPT_VERSION}"
        )


def load_transcript(path: Path) -> list[TranscriptEntry]:
    """Parse a JSONL transcript; the first non-blank line must be the header."""
    entries: list[TranscriptEntry] = []
    header_seen = False
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            where = f"{path}:{lineno}"
            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                raise TranscriptFormatError(f"{where}: invalid JSON: {exc.msg}") from exc
            if not isinstance(data, dict):
                raise TranscriptFormatError(f"{where}: line must be a JSON object")
            if header_seen:
                entries.append(_parse_entry(data, where))
            else:
                _check_header(data, where)
                header_seen = True
    if not header_seen:
        raise TranscriptFormatError(f"{path}: missing transcript header")
    return entries


def _entry_json(entry: TranscriptEntry) -> dict[str, object]:
    res = entry.result
    data: dict[str, object] = {
        "unit_id": entry.unit_id,
        "role": entry.role,
        "round": entry.round,
    }
    if entry.prompt_sha256 is not None:
        data["prompt_sha256"] = entry.prompt_sha256
    data["result"] = {
        "status": res.status,
        "text": res.text,
        "structured": None if res.structured is None else dict(res.structured),
        "cost_usd": res.cost_usd,
        "model_ref": res.model_ref,
        "duration_s": res.duration_s,
    }
    return data


class FakeRunner:
    """Replays recorded step results keyed by (unit_id, role, round)."""

    def __init__(self, entries: Iterable[TranscriptEntry]) -> None:
        self._pending: dict[StepKey, deque[TranscriptEntry]] = {}
        for entry in entries:
            self._pending.setdefault(entry.key, deque()).append(entry)
        self.calls: list[StepRequest] = []

    @classmethod
    def from_jsonl(cls, path: Path) -> Self:
        return cls(load_transcript(path))

    def run_step(self, req: StepRequest) -> StepResult:
        self.calls.append(req)
        queue = self._pending.get(req.key)
        if queue is None:
            raise TranscriptMissingError(f"no transcript entry for step {format_key(req.key)}")
        if not queue:
            raise TranscriptExhaustedError(
                f"transcript entries for step {format_key(req.key)} already consumed"
            )
        entry = queue[0]
        if entry.prompt_sha256 is not None and entry.prompt_sha256 != prompt_sha256(req.prompt):
            raise TranscriptMismatchError(
                f"prompt for step {format_key(req.key)} does not match the recorded sha256"
            )
        check_model(req, entry.result)
        queue.popleft()
        return entry.result

    def assert_all_consumed(self) -> None:
        left = [format_key(key) for key, queue in self._pending.items() for _ in queue]
        if left:
            raise TranscriptUnconsumedError(
                f"{len(left)} transcript entries not consumed: {'; '.join(left)}"
            )


class TranscriptRecorder:
    """Wraps a runner and appends each completed step to a JSONL transcript."""

    def __init__(self, inner: Runner, path: Path) -> None:
        self._inner = inner
        self.path = path
        if path.exists() and path.stat().st_size > 0:
            load_transcript(path)
            with path.open("rb+") as fh:
                fh.seek(-1, 2)
                if fh.read(1) != b"\n":
                    fh.write(b"\n")
        else:
            header = {"format": TRANSCRIPT_FORMAT, "version": TRANSCRIPT_VERSION}
            path.write_text(json.dumps(header) + "\n", encoding="utf-8")

    def run_step(self, req: StepRequest) -> StepResult:
        res = self._inner.run_step(req)
        entry = TranscriptEntry(
            unit_id=req.unit_id,
            role=req.role,
            round=req.round,
            prompt_sha256=prompt_sha256(req.prompt),
            result=res,
        )
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_entry_json(entry)) + "\n")
        return res
