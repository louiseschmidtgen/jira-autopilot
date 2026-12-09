"""Map triaged cards to repository work units using the local repo catalog."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from autopilot.models import JiraCard, TriageResult

DEFAULT_BASE_BRANCH = "main"
_SLUG_MAX = 40
_NON_ALNUM = re.compile(r"[^a-z0-9]+")

RepoName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
Arg = Annotated[str, StringConstraints(min_length=1)]
Argv = Annotated[list[Arg], Field(min_length=1)]


class RepoEntry(BaseModel):
    """Per-repository settings: base branch, check commands, reviewers, protected paths."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_branch: str = Field(default=DEFAULT_BASE_BRANCH, min_length=1)
    checks: dict[Literal["lint", "unit", "integration"], Argv] = Field(default_factory=dict)
    reviewers: list[str] = Field(default_factory=list)
    protected_paths: list[str] = Field(default_factory=list)


class _CatalogFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    repos: dict[RepoName, RepoEntry] = Field(default_factory=dict)


@dataclass(frozen=True)
class RepoCatalog:
    """Known repositories keyed by 'owner/name'."""

    repos: Mapping[str, RepoEntry] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> RepoCatalog:
        """Load `{repos: {owner/name: {...}}}`; a missing or empty file is an empty catalog."""
        if not path.exists():
            return cls()
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ValueError(f"{path}: invalid YAML: {exc}") from exc
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{path}: top level must be a mapping with a 'repos' key")
        try:
            parsed = _CatalogFile.model_validate(data)
        except ValidationError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        return cls(parsed.repos)

    def get(self, repo: str) -> RepoEntry | None:
        """Entry for `repo`, or None when it is not catalogued."""
        return self.repos.get(repo)


@dataclass(frozen=True)
class ResolvedUnit:
    """One repository change a card needs, with the branch it will use."""

    repo: str
    base_branch: str
    branch: str
    known: bool
    rationale: str


def branch_name(key: str, summary: str) -> str:
    """Branch `<key>/<slug>` where the slug is an ASCII, lowercase, dash-joined summary."""
    folded = unicodedata.normalize("NFKD", summary).encode("ascii", "ignore").decode("ascii")
    slug = _NON_ALNUM.sub("-", folded.lower()).strip("-")[:_SLUG_MAX].rstrip("-")
    return f"{key}/{slug or 'work'}"


def resolve(card: JiraCard, triage: TriageResult, catalog: RepoCatalog) -> list[ResolvedUnit]:
    """One unit per proposed repository, first proposal winning on duplicates."""
    branch = branch_name(card.key, card.summary)
    units: dict[str, ResolvedUnit] = {}
    for proposal in triage.work_units:
        if proposal.repo in units:
            continue
        entry = catalog.get(proposal.repo)
        base = proposal.base_branch or (entry.base_branch if entry else DEFAULT_BASE_BRANCH)
        units[proposal.repo] = ResolvedUnit(
            repo=proposal.repo,
            base_branch=base,
            branch=branch,
            known=entry is not None,
            rationale=proposal.rationale,
        )
    return list(units.values())
