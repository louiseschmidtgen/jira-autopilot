# jira-autopilot

Bounded agent loops over a personal work backlog: developer ⇄ reviewer, PR feedback, spike and
checklist patterns, with human approval gates and hard iteration and budget limits.

## Principles

- **Code runs the loop, models run the steps.** A deterministic conductor owns state, round
  counts, budgets and stop conditions; no model can extend its own loop.
- **Agents propose, the conductor executes.** Agent sessions hold no credentials. Pushes, draft
  PRs and tracker updates are proposals that execute only after an approval bound to the exact
  payload (commit SHA, base SHA, full text).
- **Hard limits.** Per-pattern round caps, per-card lifetime caps, per-step / per-card / daily /
  monthly cost caps, and a kill switch.
- **Nothing private in this repo.** Work items, run ledgers, approvals and local configuration
  live under `~/.local/state/autopilot/`. A public-content guard runs in CI and as git hooks.

## Status

Phase 0: package skeleton, CI, public-content guard, configuration schema and an offline
`FakeRunner` that replays recorded step transcripts.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
ln -s ../../scripts/pre-commit .git/hooks/pre-commit
ln -s ../../scripts/commit-msg .git/hooks/commit-msg

.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest
.venv/bin/autopilot check-public
.venv/bin/autopilot config show
```

Copy `config/autopilot.example.yaml` to `config/autopilot.yaml` (gitignored) to change defaults.
