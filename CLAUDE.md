# pr-triage

`DESIGN.md` is the contract between the backend (`src/pr_triage/`), the frontend (`web/`) and the
skill (`.claude/skills/triage-update/`). Keep the three in step with it.

## Checks

- Tests: `uv run pytest`. They use fixtures and do not touch the network.
- Frontend tests: `node web/dev/test.mjs`.
- Lint: `uv run ruff check`.
- Format: `uv run ruff format`. CI-style check: `uv run ruff format --check`.

## Version control

- Push each commit to `trunk` on `origin` when it is done. Do not ask first.

## Rules

- GitHub access is GraphQL only, and read only with one exception: `assign.py` changes the
  assignees of a PR when the user asks for it in the UI. Do not add another write without a request
  from the user. Tests and checks must not run that write against GitHub. `triage sync` prints the
  query cost; keep it low.
- The checkout in `triage.toml` is a working repository of the user. `triage fetch`, the sync and
  the diff of the server write only `refs/triage/*` there, and the `pr-review` skill makes a jj
  workspace under `.worktrees/`. Do not write anything else to it.
