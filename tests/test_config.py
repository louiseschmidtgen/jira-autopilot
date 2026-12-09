from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from autopilot.config import (
    AutopilotConfig,
    Budgets,
    Concurrency,
    DiffLimits,
    Gates,
    GithubPolling,
    LoopLimits,
    StepLimits,
    json_schema,
    load_config,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "autopilot.example.yaml"


def test_defaults() -> None:
    cfg = AutopilotConfig()
    assert cfg.loops == LoopLimits(
        dev_review_max_rounds=3,
        pr_feedback_rounds_per_batch=2,
        pr_feedback_batches_per_pr=4,
        spike_synth_critic_rounds=2,
        checklist_item_attempts=2,
        card_lifetime_rounds=12,
        card_g5_extensions=2,
    )
    assert cfg.budgets == Budgets(
        per_step=2.0, per_card_lifetime=12.0, global_daily=50.0, global_monthly=400.0
    )
    assert cfg.concurrency == Concurrency(active_cards=3, live_worktrees=8, build_slots=2)
    assert cfg.step == StepLimits(
        wall_time_minutes=45,
        omp_task_max_concurrency=2,
        omp_task_max_runtime_ms=1_800_000,
        omp_task_soft_request_budget=120,
        omp_task_max_recursion_depth=1,
    )
    assert cfg.diff == DiffLimits(max_changed_lines=600, max_files=20)
    assert cfg.github_polling == GithubPolling(
        pending_ci_interval_s=120, idle_interval_s=1800, max_requests_per_hour=500
    )
    assert cfg.gates == Gates(expiry_days=7)
    m = cfg.models
    assert (m.developer.ref, m.triage.ref, m.reviewer.ref, m.escalation.ref) == (
        "github-copilot/claude-sonnet-5.5",
        "github-copilot/claude-sonnet-5.5",
        "github-copilot/gpt-6.2-sol",
        "github-copilot/claude-opus-5.5",
    )
    assert cfg.state_dir == Path.home() / ".local/state/autopilot"


def test_example_matches_defaults() -> None:
    assert load_config(EXAMPLE) == AutopilotConfig()


def test_json_schema_has_root_fields() -> None:
    props = json_schema()["properties"]
    assert isinstance(props, dict)
    assert "models" in props


def _route(provider: str, model: str, family: str) -> dict[str, str]:
    return {"provider": provider, "model": model, "family": family}


@pytest.mark.parametrize(
    "data",
    [
        {"unknown": 1},
        {"loops": {"bogus": 1}},
        {"models": {"developer": _route("anthropic", "claude-sonnet-5.5", "claude")}},
        {"models": {"developer": _route("openrouter", "claude-sonnet-5.5", "claude")}},
        {"models": {"reviewer": _route("github-copilot", "claude-opus-5.5", "claude")}},
        {"models": {"escalation": _route("openrouter", "vendor/model", "claude")}},
        {"budgets": {"per_step": 20.0}},
        {"concurrency": {"active_cards": 9}},
        {"loops": {"dev_review_max_rounds": 0}},
        {"budgets": {"per_step": -1.0}},
    ],
)
def test_invalid_rejected(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AutopilotConfig.model_validate(data)


def test_escalation_may_use_openrouter() -> None:
    data = {"models": {"escalation": _route("openrouter", "claude-opus-5.5", "claude")}}
    assert AutopilotConfig.model_validate(data).models.escalation.provider == "openrouter"


def test_missing_and_empty_file_give_defaults(tmp_path: Path) -> None:
    assert load_config(None) == AutopilotConfig()
    assert load_config(tmp_path / "absent.yaml") == AutopilotConfig()
    empty = tmp_path / "empty.yaml"
    empty.write_text("")
    assert load_config(empty) == AutopilotConfig()


def test_non_mapping_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "list.yaml"
    bad.write_text("- 1\n- 2\n")
    with pytest.raises(ValueError, match="mapping"):
        load_config(bad)


@pytest.mark.parametrize("value", [".inf", "-.inf", ".nan"])
def test_non_finite_budget_rejected_from_yaml(tmp_path: Path, value: str) -> None:
    path = tmp_path / "cfg.yaml"
    path.write_text(f"budgets:\n  global_monthly: {value}\n")
    with pytest.raises(ValidationError):
        load_config(path)


@pytest.mark.parametrize("value", [float("inf"), float("nan")])
def test_non_finite_budget_rejected(value: float) -> None:
    with pytest.raises(ValidationError):
        Budgets(global_monthly=value)
