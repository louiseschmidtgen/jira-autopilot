"""Typed configuration schema and loader."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    field_validator,
    model_validator,
)

FinitePositiveFloat = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LoopLimits(_Model):
    """Round caps for bounded agent loops."""

    dev_review_max_rounds: PositiveInt = 3
    pr_feedback_rounds_per_batch: PositiveInt = 2
    pr_feedback_batches_per_pr: PositiveInt = 4
    spike_synth_critic_rounds: PositiveInt = 2
    checklist_item_attempts: PositiveInt = 2
    card_lifetime_rounds: PositiveInt = 12
    card_g5_extensions: PositiveInt = 2


class Budgets(_Model):
    """Spend caps in USD."""

    per_step: FinitePositiveFloat = 2.0
    per_card_lifetime: FinitePositiveFloat = 12.0
    global_daily: FinitePositiveFloat = 50.0
    global_monthly: FinitePositiveFloat = 400.0

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not (
            self.per_step <= self.per_card_lifetime <= self.global_daily <= self.global_monthly
        ):
            raise ValueError(
                "budgets must satisfy per_step <= per_card_lifetime <= global_daily"
                " <= global_monthly"
            )
        return self


class Concurrency(_Model):
    """Parallelism caps."""

    active_cards: PositiveInt = 3
    live_worktrees: PositiveInt = 8
    build_slots: PositiveInt = 2

    @model_validator(mode="after")
    def _worktrees_cover_cards(self) -> Self:
        if self.live_worktrees < self.active_cards:
            raise ValueError("live_worktrees must be >= active_cards")
        return self


class StepLimits(_Model):
    """Per-step runtime limits."""

    wall_time_minutes: PositiveInt = 45
    omp_task_max_concurrency: PositiveInt = 2
    omp_task_max_runtime_ms: PositiveInt = 1_800_000
    omp_task_soft_request_budget: PositiveInt = 120
    omp_task_max_recursion_depth: PositiveInt = 1


class DiffLimits(_Model):
    """Maximum diff size per change."""

    max_changed_lines: PositiveInt = 600
    max_files: PositiveInt = 20


class GithubPolling(_Model):
    """GitHub polling cadence and rate cap."""

    pending_ci_interval_s: PositiveInt = 120
    idle_interval_s: PositiveInt = 1800
    max_requests_per_hour: PositiveInt = 500


class Gates(_Model):
    """Human approval gate settings."""

    expiry_days: PositiveInt = 7


class JiraSettings(_Model):
    """Read-only Jira access. Credentials come from the named environment variables."""

    site: str = Field(default="https://example.atlassian.net", pattern=r"^https://[^/\s]+$")
    jql: str = Field(default="assignee = currentUser() AND resolution = Unresolved", min_length=1)
    email_env: str = Field(default="AUTOPILOT_JIRA_EMAIL", pattern=r"^[A-Z_][A-Z0-9_]*$")
    token_env: str = Field(default="AUTOPILOT_JIRA_TOKEN", pattern=r"^[A-Z_][A-Z0-9_]*$")
    page_size: int = Field(default=100, ge=1, le=100)
    timeout_s: PositiveInt = 30


class ModelRoute(_Model):
    """A provider/model pair with its model family."""

    provider: Literal["github-copilot", "openrouter"]
    model: str = Field(min_length=1, pattern=r"^[^/]+$")
    family: str = Field(min_length=1)

    @property
    def ref(self) -> str:
        """Provider-qualified model reference."""
        return f"{self.provider}/{self.model}"


class Models(_Model):
    """Model routing per role."""

    developer: ModelRoute = ModelRoute(
        provider="github-copilot", model="claude-sonnet-5.5", family="claude"
    )
    triage: ModelRoute = ModelRoute(
        provider="github-copilot", model="claude-sonnet-5.5", family="claude"
    )
    reviewer: ModelRoute = ModelRoute(provider="github-copilot", model="gpt-6.2-sol", family="gpt")
    escalation: ModelRoute = ModelRoute(
        provider="github-copilot", model="claude-opus-5.5", family="claude"
    )

    @model_validator(mode="after")
    def _routing_rules(self) -> Self:
        if self.reviewer.family == self.developer.family:
            raise ValueError("reviewer.family must differ from developer.family")
        for role in ("developer", "triage", "reviewer"):
            if getattr(self, role).provider == "openrouter":
                raise ValueError(f"{role} may not use provider openrouter")
        return self


class AutopilotConfig(_Model):
    """Root configuration."""

    loops: LoopLimits = LoopLimits()
    budgets: Budgets = Budgets()
    concurrency: Concurrency = Concurrency()
    step: StepLimits = StepLimits()
    diff: DiffLimits = DiffLimits()
    github_polling: GithubPolling = GithubPolling()
    gates: Gates = Gates()
    models: Models = Models()
    jira: JiraSettings = JiraSettings()
    state_dir: Path = Field(default=Path("~/.local/state/autopilot"), validate_default=True)

    @field_validator("state_dir")
    @classmethod
    def _expand(cls, value: Path) -> Path:
        return value.expanduser()

    @property
    def db_path(self) -> Path:
        """SQLite state database."""
        return self.state_dir / "autopilot.db"

    @property
    def repos_path(self) -> Path:
        """Local repository catalog (never committed)."""
        return self.state_dir / "repos.yaml"


def load_config(path: Path | None) -> AutopilotConfig:
    """Load config from YAML; missing path or empty file yields defaults."""
    if path is None or not path.exists():
        return AutopilotConfig()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return AutopilotConfig()
    if not isinstance(data, dict):
        raise ValueError(f"{path}: top level must be a mapping")
    return AutopilotConfig.model_validate(data)


def json_schema() -> dict[str, object]:
    """JSON schema of the root config."""
    return AutopilotConfig.model_json_schema()
