# pr-triage

`DESIGN.md` is the contract between the backend (`src/pr_triage/`), the triage pass prompt
(`src/pr_triage/triage_prompt.md`) and guidance (`guidance/`), and the frontend (`web/`). Keep them
in step with it.

## Checks

- Tests: `uv run pytest`. They use fixtures and do not touch the network or the store.
- Frontend tests: `node web/dev/test.mjs`.
- Lint: `uv run ruff check`.
- Format: `uv run ruff format`. CI-style check: `uv run ruff format --check`.

## Version control

- Push each commit to `trunk` on `origin` when it is done. Do not ask first.

## Rules

- GitHub access is GraphQL only; the one REST read is the rate limits. It is read only, with two
  exceptions that the user starts in the UI: `assign.py` changes the assignees of a PR, and
  `review.py` writes the review of the user (pending inline comments, the submitted review, and
  the queue command as a comment), comments on the PR, reactions, edits of the texts of the PR
  (title, description, comments, reviews, inline comments), the close of a PR, and the change of a
  PR between draft and ready for review. Do not add another write without a request from the user.
  Tests and checks must not run these writes against GitHub. `triage sync` prints the query cost;
  keep it low.
- The checkout in `triage.toml` is a working repository of the user. `triage fetch`, the sync and
  the diff of the server write only `refs/triage/*` and git objects there. The AI review of the
  server makes one workspace for each PR at `.worktrees/triage-pr-<n>`: a git worktree, or a
  colocated jj workspace if the checkout uses jj. Git keeps its admin directory in
  `.git/worktrees/`, and the server writes the marker `triage-head` there; jj records the
  workspace and its working-copy commit in the jj repo of the checkout. The `pr-review` skill
  makes a jj workspace under `.worktrees/`. Do not write anything else to it. The prompt of the
  AI review tells it not to edit its workspace; its builds go to `var/review/`. Before each review
  the server resets the workspace to the PR head and removes its untracked files.
- `triage.local.toml` holds the key of the store. Do not read, print or commit it. Tests and checks
  must not reach the store.
