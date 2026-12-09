"""OmpPrintRunner against a fake omp executable; no real model calls."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from autopilot.runner import ModelMismatchError, StepRequest, omp_print
from autopilot.runner.omp_print import OmpPrintRunner, parse_events, scrub_env

MODEL = "github-copilot/claude-sonnet-5.5"
PROMPT = "classify card DEMO-12 please"
SESSION = json.dumps({"type": "session", "id": "s1"})
LEAKY_VARS = (
    "SSH_AUTH_SOCK",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "AUTOPILOT_JIRA_TOKEN",
    "JIRA_API_TOKEN",
    "ATLASSIAN_EMAIL",
)


def _assistant(
    *parts: str,
    cost: float,
    model: str = "claude-sonnet-5.5",
    stop: str = "stop",
    thinking: str | None = None,
) -> str:
    content: list[dict[str, str]] = [{"type": "text", "text": part} for part in parts]
    if thinking is not None:
        content.append({"type": "thinking", "thinking": thinking})
    message = {
        "role": "assistant",
        "provider": "github-copilot",
        "model": model,
        "usage": {"input": 10, "output": 5, "cost": {"total": cost}},
        "stopReason": stop,
        "content": content,
    }
    return json.dumps({"type": "message_end", "message": message})


def _req(max_time_s: int = 60) -> StepRequest:
    return StepRequest(
        unit_id="DEMO-12",
        role="triager",
        round=1,
        prompt=PROMPT,
        model_ref=MODEL,
        max_cost_usd=1.5,
        max_time_s=max_time_s,
    )


def _fake_omp(
    tmp_path: Path,
    lines: list[str],
    *,
    exit_code: int = 0,
    stderr: str = "",
    sleep_s: float = 0.0,
) -> tuple[Path, Path]:
    """Write an executable that records argv/stdin/env names and prints canned events."""
    record = tmp_path / "record.json"
    script = tmp_path / "omp"
    stdout = "".join(line + "\n" for line in lines)
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, time\n"
        "data = {'argv': sys.argv[1:], 'stdin': sys.stdin.read(),\n"
        "        'env': {k: v for k, v in os.environ.items() if k == 'GIT_TERMINAL_PROMPT'},\n"
        "        'env_names': sorted(os.environ)}\n"
        f"open({str(record)!r}, 'w').write(json.dumps(data))\n"
        f"time.sleep({sleep_s})\n"
        f"sys.stdout.write({stdout!r})\n"
        f"sys.stderr.write({stderr!r})\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, record


def _runner(tmp_path: Path, script: Path) -> OmpPrintRunner:
    prompt_file = tmp_path / "triager.md"
    prompt_file.write_text("You classify cards.", encoding="utf-8")
    return OmpPrintRunner(
        {"triager": prompt_file},
        cwd=tmp_path,
        omp_bin=str(script),
        base_env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)} | dict.fromkeys(LEAKY_VARS, "x"),
    )


def test_parse_events_uses_last_assistant_message_and_sums_cost() -> None:
    user = json.dumps({"type": "message_end", "message": {"role": "user", "content": []}})
    lines = [
        SESSION,
        user,
        _assistant("first", cost=0.01),
        json.dumps({"type": "tool_execution_end"}),
        "",
        _assistant("Hello ", "world", cost=0.02, thinking="private reasoning"),
    ]
    text, cost, model_ref, stop = parse_events(lines)
    assert text == "Hello world"
    assert cost == pytest.approx(0.03)
    assert model_ref == MODEL
    assert stop == "stop"


def test_scrub_env_drops_credentials_and_keeps_basics() -> None:
    basics = {"PATH": "/usr/bin", "HOME": "/home/demo"}
    env = basics | {"GIT_TERMINAL_PROMPT": "1"} | dict.fromkeys(LEAKY_VARS, "x")
    assert scrub_env(env) == basics | {"GIT_TERMINAL_PROMPT": "0"}


def test_run_step_ok_passes_prompt_on_stdin(tmp_path: Path) -> None:
    script, record = _fake_omp(tmp_path, [SESSION, _assistant("OK", cost=0.0101)])
    res = _runner(tmp_path, script).run_step(_req())

    assert (res.status, res.text, res.model_ref) == ("ok", "OK", MODEL)
    assert res.cost_usd == pytest.approx(0.0101)
    seen = json.loads(record.read_text(encoding="utf-8"))
    argv = seen["argv"]
    assert seen["stdin"] == PROMPT
    assert all(PROMPT not in arg for arg in argv)
    assert "--no-tools" in argv
    assert argv[argv.index("--model") + 1] == MODEL
    assert argv[argv.index("--system-prompt") + 1] == str(tmp_path / "triager.md")
    assert not set(LEAKY_VARS) & set(seen["env_names"])
    assert seen["env"] == {"GIT_TERMINAL_PROMPT": "0"}


def test_run_step_exit_3_is_cost_cap(tmp_path: Path) -> None:
    script, _ = _fake_omp(tmp_path, [SESSION, _assistant("partial", cost=1.6)], exit_code=3)
    res = _runner(tmp_path, script).run_step(_req())
    assert res.status == "cost_cap"
    assert res.cost_usd == pytest.approx(1.6)


def test_run_step_other_exit_is_error_with_stderr_tail(tmp_path: Path) -> None:
    script, _ = _fake_omp(tmp_path, [SESSION], exit_code=1, stderr="x" * 600 + "boom")
    res = _runner(tmp_path, script).run_step(_req())
    assert res.status == "error"
    assert len(res.text) == 500
    assert res.text.endswith("boom")
    assert res.model_ref == MODEL


def test_run_step_error_stop_reason_is_error(tmp_path: Path) -> None:
    script, _ = _fake_omp(tmp_path, [SESSION, _assistant(cost=0.0, stop="error")])
    assert _runner(tmp_path, script).run_step(_req()).status == "error"


def test_run_step_model_mismatch_raises(tmp_path: Path) -> None:
    script, _ = _fake_omp(tmp_path, [SESSION, _assistant("OK", cost=0.01, model="gpt-6.2-sol")])
    with pytest.raises(ModelMismatchError):
        _runner(tmp_path, script).run_step(_req())


def test_run_step_missing_role_prompt_does_not_spawn(tmp_path: Path) -> None:
    script, record = _fake_omp(tmp_path, [SESSION])
    runner = OmpPrintRunner({}, cwd=tmp_path, omp_bin=str(script), base_env={})
    with pytest.raises(KeyError):
        runner.run_step(_req())
    assert not record.exists()


def test_run_step_timeout_kills_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(omp_print, "KILL_GRACE_S", 0)
    script, _ = _fake_omp(tmp_path, [SESSION, _assistant("late", cost=0.5)], sleep_s=30)
    res = _runner(tmp_path, script).run_step(_req(max_time_s=1))
    assert res.status == "timeout"
    assert res.duration_s < 15
