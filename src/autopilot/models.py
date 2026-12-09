"""Shared domain types: mirrored cards and triage results."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

THIN_DESCRIPTION_CHARS = 200
_URL = re.compile(r"https?://\S+")


@dataclass(frozen=True)
class JiraCard:
    """A Jira issue mirrored read-only. `description` is plain text."""

    key: str
    issue_type: str
    status: str
    summary: str
    description: str
    parent_key: str | None
    labels: tuple[str, ...]
    story_points: float | None
    updated: str

    @property
    def is_epic(self) -> bool:
        return self.issue_type.casefold() == "epic"

    @property
    def is_thin(self) -> bool:
        """True when the description has little text beyond links."""
        text = _URL.sub("", self.description)
        return len(" ".join(text.split())) < THIN_DESCRIPTION_CHARS

    @property
    def content_hash(self) -> str:
        """Hash of the fields that should trigger re-triage. Status is tracked separately."""
        payload = json.dumps(
            [self.issue_type, self.summary, self.description, self.parent_key, list(self.labels)],
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


CardClass = Literal["code", "pr-feedback", "spike", "chore", "human"]
Autonomy = Literal["L0", "L1"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProposedUnit(_Strict):
    """One repository the card's work lands in."""

    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    base_branch: str | None = None
    rationale: str = Field(min_length=1)


class Contract(_Strict):
    """Acceptance contract drafted for a thin card; frozen at the spec gate."""

    goal: str = Field(min_length=1)
    acceptance: list[str] = Field(min_length=1)
    out_of_scope: list[str] = Field(default_factory=list)


class TriageResult(_Strict):
    """Structured output of the one-shot triage step."""

    card_class: CardClass
    autonomy: Autonomy
    work_units: list[ProposedUnit] = Field(default_factory=list)
    needs_context: bool
    missing_sources: list[str] = Field(default_factory=list)
    contract: Contract | None = None
    rationale: str = Field(min_length=1)


@dataclass(frozen=True)
class TriageRecord:
    """A stored triage outcome, keyed to the card content it was computed from."""

    key: str
    content_hash: str
    result: TriageResult
    model_ref: str
    cost_usd: float
    created_at: str
