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

- Phase 0: package skeleton, CI, public-content guard, configuration schema and an offline
  `FakeRunner` that replays recorded step transcripts.
- Phase 1 (observer): read-only Jira mirror in SQLite, one-shot tool-less LLM triage per card,
  card-to-repository work units, status table and markdown digest. Nothing is written to Jira
  or GitHub.

## Usage

Configuration is read from `--config`, else `$XDG_CONFIG_HOME/autopilot/config.yaml`, else
`config/autopilot.yaml`. Set `jira.site` and export the variables named by `jira.email_env` and
`jira.token_env` (a read-only Jira API token). Put a repository catalog at
`<state_dir>/repos.yaml` (see `config/repos.example.yaml`).

```sh
autopilot sync                      # mirror cards (or: --snapshot export.json)
autopilot triage [--limit N]        # classify cards whose content changed; spend is capped
autopilot status                    # one row per active card
autopilot digest --out digest.md    # summary, needs-context, spec candidates, epics, spend
```

Triage runs `omp` with no tools, no session, no context files and a scrubbed environment; card
text is passed as delimited untrusted data.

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
