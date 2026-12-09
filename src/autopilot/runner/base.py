"""Runner interface: one agent step in, one result out."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, TypeGuard, get_args

Role = Literal[
    "triager",
    "spec-writer",
    "developer",
    "reviewer",
    "security-reviewer",
    "researcher",
    "synthesizer",
    "critic",
    "circle-breaker",
]
ROLES: tuple[Role, ...] = get_args(Role)

StepStatus = Literal["ok", "error", "cost_cap", "timeout", "aborted"]
STEP_STATUSES: tuple[StepStatus, ...] = get_args(StepStatus)


def is_role(value: str) -> TypeGuard[Role]:
    return value in ROLES


def is_step_status(value: str) -> TypeGuard[StepStatus]:
    return value in STEP_STATUSES


StepKey = tuple[str, Role, int]


@dataclass(frozen=True)
class StepRequest:
    """One bounded agent step for a work unit."""

    unit_id: str
    role: Role
    round: int
    prompt: str
    model_ref: str
    max_cost_usd: float
    max_time_s: int

    @property
    def key(self) -> StepKey:
        """Identity of the step within a run: (unit_id, role, round)."""
        return (self.unit_id, self.role, self.round)


@dataclass(frozen=True)
class StepResult:
    """Outcome of a step; `model_ref` is the model actually used."""

    status: StepStatus
    text: str
    structured: Mapping[str, object] | None
    cost_usd: float
    model_ref: str
    duration_s: float


class Runner(Protocol):
    """Executes a single agent step."""

    def run_step(self, req: StepRequest) -> StepResult: ...


class ModelMismatchError(RuntimeError):
    """A runner answered with a different model than requested."""


def format_key(key: StepKey) -> str:
    """Human-readable step key for error messages."""
    unit_id, role, round_ = key
    return f"unit={unit_id} role={role} round={round_}"


def check_model(req: StepRequest, res: StepResult) -> None:
    """Reject silent model fallback."""
    if res.model_ref != req.model_ref:
        raise ModelMismatchError(
            f"step {format_key(req.key)}: requested model {req.model_ref!r}, "
            f"runner used {res.model_ref!r}"
        )
