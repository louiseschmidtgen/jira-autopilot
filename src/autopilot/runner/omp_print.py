"""Runner that executes each step as one tool-less `omp -p --mode json` process."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

from autopilot.runner.base import StepRequest, StepResult, StepStatus, check_model

KILL_GRACE_S = 30
COST_CAP_EXIT = 3
STDERR_TAIL_CHARS = 500
SCRUBBED_VARS = frozenset(
    {
        "SSH_AUTH_SOCK",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
    }
)
SCRUBBED_PREFIXES = ("AUTOPILOT_", "JIRA_", "ATLASSIAN_")
_FAILED_STOPS = frozenset({"error", "aborted"})


def scrub_env(env: Mapping[str, str]) -> dict[str, str]:
    """Child environment without forge/tracker credentials or agent forwarding."""
    child = {
        name: value
        for name, value in env.items()
        if name not in SCRUBBED_VARS and not name.startswith(SCRUBBED_PREFIXES)
    }
    child["GIT_TERMINAL_PROMPT"] = "0"
    return child


def _assistant_message(line: str) -> dict[str, object] | None:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(event, dict) or event.get("type") != "message_end":
        return None
    message = event.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    return message


def _cost(message: Mapping[str, object]) -> float:
    usage = message.get("usage")
    cost = usage.get("cost") if isinstance(usage, dict) else None
    total = cost.get("total") if isinstance(cost, dict) else None
    if isinstance(total, bool) or not isinstance(total, int | float):
        return 0.0
    return float(total)


def _text(message: Mapping[str, object]) -> str:
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    parts = (part for part in content if isinstance(part, dict) and part.get("type") == "text")
    return "".join(part["text"] for part in parts if isinstance(part.get("text"), str))


def parse_events(lines: Iterable[str]) -> tuple[str, float, str | None, str | None]:
    """Reduce an omp JSON event stream to (text, cost_usd, model_ref, stop_reason).

    Text, model and stop reason come from the last assistant message; cost sums all of them.
    """
    text, cost, model_ref, stop_reason = "", 0.0, None, None
    for line in lines:
        message = _assistant_message(line)
        if message is None:
            continue
        cost += _cost(message)
        text = _text(message)
        provider, model = message.get("provider"), message.get("model")
        named = isinstance(provider, str) and isinstance(model, str)
        model_ref = f"{provider}/{model}" if named else None
        reason = message.get("stopReason")
        stop_reason = reason if isinstance(reason, str) else None
    return text, cost, model_ref, stop_reason


class OmpPrintRunner:
    """Runs one non-interactive omp process per step; the prompt travels on stdin."""

    def __init__(
        self,
        system_prompts: Mapping[str, Path],
        *,
        cwd: Path,
        omp_bin: str = "omp",
        base_env: Mapping[str, str] | None = None,
    ) -> None:
        self._system_prompts = dict(system_prompts)
        self._cwd = cwd
        self._omp_bin = omp_bin
        self._base_env = base_env

    def _argv(self, req: StepRequest) -> list[str]:
        system_prompt = self._system_prompts[req.role]
        return [
            self._omp_bin,
            "-p",
            "--mode",
            "json",
            "--no-tools",
            "--no-session",
            "--no-context-files",
            "--no-skills",
            "--no-rules",
            "--no-title",
            "--model",
            req.model_ref,
            "--max-cost",
            str(req.max_cost_usd),
            "--max-time",
            str(req.max_time_s),
            "--system-prompt",
            str(system_prompt),
        ]

    def run_step(self, req: StepRequest) -> StepResult:
        argv = self._argv(req)
        env = scrub_env(os.environ if self._base_env is None else self._base_env)
        start = time.monotonic()
        proc = subprocess.Popen(  # noqa: S603
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self._cwd,
            env=env,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
        timed_out = False
        try:
            stdout, stderr = proc.communicate(req.prompt, timeout=req.max_time_s + KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            stdout, stderr = proc.communicate()
        duration = time.monotonic() - start

        text, cost, model_ref, stop_reason = parse_events(stdout.splitlines())
        status: StepStatus
        if timed_out:
            status = "timeout"
        elif proc.returncode == COST_CAP_EXIT:
            status = "cost_cap"
        elif proc.returncode != 0:
            status = "error"
            text = stderr[-STDERR_TAIL_CHARS:]
        elif model_ref is None or stop_reason in _FAILED_STOPS:
            status = "error"
        else:
            status = "ok"

        result = StepResult(
            status=status,
            text=text,
            structured=None,
            cost_usd=cost,
            model_ref=model_ref or req.model_ref,
            duration_s=duration,
        )
        if status == "ok":
            check_model(req, result)
        return result
