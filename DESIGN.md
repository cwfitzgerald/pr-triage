# pr-triage

A local database of the open pull requests of one or more GitHub repositories, with a table UI.
GitHub supplies the facts. An LLM supplies the judgments. The user supplies notes and overrides.

The purpose is faster triage: find the PRs that one short action lands, find the PRs that wait too
long, and give the maintainer a head start on each review.

## Non-goals

- The tool writes to GitHub only when the user starts the write in the UI: the change of the
  assignees of a PR (`assign.py`), and the review of the user (`review.py`): pending or standalone inline
  comments and replies, deletion of pending comments, the submit or the discard of the review, the queue command comment
  after an approval, a comment on the PR, the reactions of the user, and the edit of a text of the
  PR (the title, the description, a comment, a review or an inline comment); and the state of a
  PR (`review.py`): the close, with an optional comment first, and the change between draft and
  ready for review. All other GitHub access is read only.
- Sync and fetch write Git objects and refs under `refs/triage/*`. AI reviews use a separate
  workspace under `.worktrees/triage-pr-<number>` in the configured checkout.
- The tool is for one user. Several machines of the user, which can run at the same time, share
  the data of the user through the store (see "Store"). The server binds `127.0.0.1` and has no authentication.
  A proxy on the same machine, such as `tailscale serve`, can make it reachable from other devices.
- The frontend has no build step. Libraries are vendored files under `web/vendor/`.

## Parts

| Part | Location | Function |
| --- | --- | --- |
| Config | `triage.toml` | Repositories, the user login, maintainers, path rules. |
| Database | `var/triage.db` (SQLite) | PR facts, assessments, user state, saved views, AI reviews, drafts. |
| Last pass | `var/last-assess.json` | The report of the last triage pass of the server. |
| Review builds | `var/review/<owner>-<name>/target` | The cargo target directory of the AI review. |
| Sync | `src/pr_triage/sync.py` | Reads GitHub with batched GraphQL and writes PR facts. No LLM. |
| CLI | `uv run triage <command>` | Interface for the user and for the `pr-review` skill. |
| Triage pass | `src/pr_triage/triage_pass.py`, `guidance/` | Runs one `claude -p` process for each PR and stores the assessments. |
| Server | `src/pr_triage/server.py` | JSON API and static files. |
| Store | `src/pr_triage/store.py`, `triage.local.toml` | Sync of the data of the user with a bucket that the machines share. |
| Frontend | `web/` | The table UI. |
| Review skill | `.claude/skills/pr-review/` | Procedure for an adversarial review of one PR in a Claude Code session. |

Three sources write to the database, and each owns its tables:

- **Sync** owns `prs`, `conflicts` and `diff_ids`. It replaces the facts of a PR at each sync, and
  at each refresh of the PR.
- **The triage pass** owns `assessments`. Each assessment adds a row; history is kept.
- **The user** owns `user_state`, `views` and `drafts`, through the UI.

## Config

```toml
me = "cwfitzgerald"
closed_retention_days = 60      # the default
model_processes = 2             # model processes that run at the same time in one process of the app

[[repo]]
slug = "gfx-rs/wgpu"
checkout = "../wgpu"            # local clone, used to fetch PR heads for review
remote = "upstream"             # remote of the checkout that points at the slug
guidance = "gfx-rs-wgpu.md"     # file in guidance/, which the triage pass reads
extra_maintainers = ["andyleiserson", "Vecvec"]   # maintainers that GitHub reports as CONTRIBUTOR
bots = ["renovate", "mergify"]
queue_label = "queue: queued"   # optional; the label that the merge queue sets on a queued PR
queue_command = "@mergifyio queue"   # optional; the comment that queues a PR, offered after an approval
trivial_conflict_paths = ["CHANGELOG.md"]   # optional; conflicts in these files are trivial
test_paths = ["tests/**", "**/tests/**", "cts_runner/**"]
generated_paths = ["naga/tests/out/**", "**/Cargo.lock", "**/*.snap"]

[[repo.area]]                   # first match wins, per file; see "Lines of code" for the areas of a PR
name = "naga"
paths = ["naga/**"]
```

## GitHub facts

One paged GraphQL query reads all open PRs of a repository: metadata, labels, assignees, review
requests, changed files, reviews, comments, the check rollup of the head commit, and the timeline
items that the wait rules need. Reviews come from the `reviews` connection, because the timeline
leaves out reviews that only reply to a thread. A PR with more nested items than one page holds
gets follow-up pages, batched as aliases. GitHub computes `mergeable` lazily, so sync asks once
more, 3 s later, for the PRs where it is unknown; a refresh of one PR does not ask again. PRs that are in the database as open but absent from the
result are read by node ID in one query and marked merged or closed. Closed PRs are deleted
`closed_retention_days` after they close. All data of a PR goes with it: assessments, user state,
conflicts, AI reviews and drafts. Data of a PR that is not in the database goes too; nothing
expires by its age alone. `triage sync` prints the GraphQL cost.

A sync has two phases. First it reads GitHub and writes the facts of each PR. Then it runs the git
steps in the checkout ("Conflicts" and "Diff ids") and writes their results. Until the git steps
end, a PR whose head or base changed has no known conflicted files, and its staleness uses the
previous head (see "Diff ids").

A **full sync** reads all fields of each open PR, as above, and the permissions. A **quick sync**
reads the light fields of each open PR, 100 to a page: the head, the base, `mergeable`,
`updatedAt`, `reviewDecision` and the author association. It reads the check rollup of each PR
by node ID, 50 to a query, up to 4 queries at a time, because GitHub is slow to give it in a page.
All other reads run one query at a time, because parallel heavy reads can hit the secondary rate
limit of GitHub.
It reads all fields only of the PRs that are new, or whose `updatedAt`, head, base branch,
`reviewDecision` or author association differs from the stored facts. For the other PRs it changes
only `mergeable` and `ci`; their other facts change only with `updatedAt`. It reads closed PRs as a
full sync does. The quick sync does not keep these facts right; a full sync does:

- the permissions of the collaborators, and the facts that come from them (`author_permission`,
  `author_is_maintainer`, `counts` of an approval, the reviewer test of the wait rules);
- `first_timer`: GitHub does not change the association when the author opens a pull request in
  another repository;
- the name and the color of a label that the repository renames or changes;
- the facts that come from `triage.toml` (such as `areas`, `loc`, bots and the queue label) after
  a change of the config, and the facts that a new version of the tool adds or changes.

A **refresh** reads one PR again: one query by node ID with the fields of the full read, plus the
follow-up pages, the second read of `mergeable` and the count of PRs of a first-time contributor,
if it needs them. It uses the stored permissions. It stores the facts as a sync does (a PR that
is not open gets its state and close time, as in the step for closed PRs), and then runs the git
steps for the PR. A refresh runs only while no sync runs; a sync waits for the refreshes that run.

GitHub reads use GraphQL, with one exception: the server reads the rate limits of REST and GraphQL
with the REST request `GET /rate_limit`, which costs nothing. It keeps the result, and reads again
after each sync and when a client asks for a result that is older than one minute. One read runs at
a time, with one client, and after the end of the sync, so a slow read does not keep a sync busy.

The client tries a query again when GitHub answers 502, 503 or 504. It does not try a mutation
again, because GitHub can have done it.

The token comes from `GH_TOKEN`, then `GITHUB_TOKEN`, then `gh auth token` (with a timeout of
10 seconds).

### Lines of code

Each changed file is in one class: `generated` if a `generated_paths` rule matches, else `test` if
a `test_paths` rule matches, else `source`. The `loc` object holds additions and deletions for each
class. The UI has one column for each class; the column of generated lines is hidden by default.

The `areas` of a PR are the areas with at least 10% of the changed lines in areas, largest share
first; equal shares keep the config order. Only source files count. If the PR has no source files,
test files count; if it has none of those either, all files count. A PR with no counted file in an
area has no areas.

### Wait

Once per sync, sync reads the permission of each collaborator
(`repository.collaborators(affiliation: ALL)`; GitHub gives it only to a token with push access).
If GitHub refuses, sync keeps the stored permissions, prints a line, and does not fail.

- A **reviewer** is a user with the `triage` permission or more. For a user with no known
  permission: the author association `MEMBER`, `OWNER` or `COLLABORATOR`, or `extra_maintainers`.
- A **maintainer** is a user with the `write`, `maintain` or `admin` permission. For a user with no
  known permission: the author association `MEMBER` or `OWNER`, or `extra_maintainers`.

A **review contact** is a review, a comment or an inline comment by a reviewer who is not the PR
author. Bot comments, commands, assignments, labels and merges of the base branch are not contact.
A **command** is a comment that starts with `@mergifyio`, or a comment whose text is the
`queue_command` of the repository.

- A draft has no wait. Opening the PR or marking it ready starts a maintainer wait.
- The first reviewer contact starts an author wait. Further contacts do not reset it.
- The first author action after contact starts a new maintainer wait. An action is a force push,
  a non-merge commit, a comment or a review by the author. Commands and pending reviews do not count.
- Approval leaves the PR with maintainers for the queue command.

Sync saves the start and cause for each party in `wait_starts`. The table uses the start for the
party in **Waiting on**. If the assessment identifies a reviewer handoff, the maintainer wait
continues. Without a known start the table shows no duration. Comments can be ambiguous, so
the duration is an estimate. `mech_waiting`, `wait_since` and `wait_rule` describe the inference
from GitHub events alone.

### Other derived facts

- `ci`: `green`, `red`, `pending` or `none`, with the count of failed checks.
- `merge_queue`: true if the PR has the `queue_label` of the repository; false if the repository
  has no `queue_label`. PRs by the Mergify app are not stored.
- `agent_disclosure`: `authored` if the "created by an Agent" box of the PR template is checked;
  `assisted` if only the "description was automatically written" box is checked; `none` if the
  boxes are visible and not checked. Boxes in an HTML comment do not count. With no boxes, the
  "LLM Use?" section decides, without the italic `_..._` placeholder of the template: no text gives
  `unknown`, an answer such as "no" or "none" gives `none`, other text gives `assisted`.
- `last_human_activity_at`: the last commit, force push, review or comment that is not from a bot.
- `last_conversation_at`: the last review or comment that is not from a bot. Commands do not
  count.
- `last_push_at`: the last force push or commit that is not a merge.
- `conflict_kind` and `conflict_files`: see "Conflicts".
- `approvals`: the latest approval of each user as `{login, counts, commit}`. `counts` is true for
  a maintainer, and `commit` is the full commit id that the approval is of (null if GitHub does not
  have the commit).
- `author_is_maintainer`: the PR author is a maintainer.
- `author_association`: the GitHub author association of the PR author, in lower case
  (`member`, `owner`, `collaborator`, `contributor`, `first_time_contributor`, `first_timer`,
  `none`, `mannequin`). GitHub gives `first_time_contributor` also for the first pull request of
  an author on GitHub, so an author with `first_time_contributor` or `first_timer` and at most one
  pull request on GitHub is `first_timer`. GitHub is slow to count pull requests, so sync reads
  the count only for those authors, in a separate batched query.
- `author_avatar_url`: the GitHub avatar URL of the PR author, also for bots.
- `author_permission`: the permission of the PR author (`admin`, `maintain`, `write`, `triage`,
  `read`), or null if the author is not a collaborator.

### Conflicts

GitHub does not report which files conflict. After the GitHub reads, sync computes them in the
local checkout for each open PR with `mergeable = conflicting`. It fetches the PR heads and their
base branches in one `git fetch`, as `triage fetch` does, and runs
`git merge-tree --write-tree --name-only` with the current base commit and the PR head.
`--write-tree` adds git objects and writes no ref, no index and no working tree. Sync stores the
head and base commits of each result, and computes again only when one of them changes.

- `conflict_files`: the conflicted paths. Empty if the PR is mergeable, or if the files are not known.
- `conflict_kind`: `trivial` if every conflicted file matches `trivial_conflict_paths`, `code` if
  another file conflicts, null if the PR is mergeable or unknown, or if the files are not known
  (no checkout in the config, a failed fetch or merge, or a local merge without conflicts).

A failure of the git step does not fail the sync. Sync prints the count of PRs whose files are not
known. A failed fetch is also the `last_error` of the repository.

### Diff ids

A **diff id** identifies the change of a PR at one head, so that a rebase or a merge of the base
branch does not make an assessment stale. It is `git patch-id --verbatim` of
`git diff -U0 -M --full-index BASE...HEAD`: the diff from the merge base to the head, with no
context lines. The patch id ignores line numbers and hunk headers,
and keeps the file paths, the added and removed lines, whitespace, and mode changes. A rename
counts by its old and new paths. A binary file counts by its old and new blob ids.
Two heads with the same id add and remove the same lines in the same files. The id does not show
where in a file a line is. So an added line that moves in its file keeps the id, and the removal of
a line gives the same id as the removal of another, identical line of the same file.

An empty diff, or two commits with no merge base, gives the empty id. The empty id matches no
other id, also not another empty id.

After the conflict step, sync computes the id of the head of each open PR and of the head of its
current assessment. The cache key is the repository, base branch and head commit. Between the two phases of a sync, a
PR whose new head has no id keeps the head before it in its facts (`head_before`, not in the
Row), and the staleness uses that head, so that the stale value does not change twice.
The one `git fetch` of the conflict
step also fetches each PR whose head or base commit the checkout lacks. GitHub has only the
current head of a PR, so an assessment head that the checkout lacks gets no id. Sync deletes the ids
of heads that no PR and no assessment names. A commit that the checkout lacks gives no id, and the
next sync tries again. A failure of git with both commits in the checkout gives the empty id, and
the next sync does not try again. A repository with no checkout has no ids.

## Assessments

An assessment is the judgment of the LLM on one PR at one time. The triage pass makes it: one
`claude -p` process for each PR, with no tools, on an input document that the app builds. The app
validates the output and stores it. Each assessment is a row of `assessments`; a new one adds a
row, and the history is kept. `db.connect()` drops an `assessments` table that has the column
`imported`, so each open PR is `new`. Before the drop it copies the database to
`var/triage.db.bak-<UTC time>` with the SQLite backup API.

### Output

| Field | Content | Cap |
| --- | --- | --- |
| `waiting_on.need` | `review`, `rereview`, `decision`, `merge`, `changes`, `answer`, `external` or `none` | — |
| `waiting_on.kind` | Set by the app from `need`: `maintainer` for the first four, `author` for `changes` and `answer`, `external`, and `nobody` for `none` | — |
| `waiting_on.who` | The login that must act | 1 login |
| `waiting_on.why` | The facts that show the need | 300 characters |
| `findings[]` | `{path, line, text}`: problems in the diff that block the merge | 3 items; `text` 160 characters |
| `injection` | `{verdict, quote}`: a PR text holds instructions aimed at an AI model or agent | `quote` 160 characters |
| `trivial` | `{verdict, reason}`: a reviewer can confirm the change at a glance | `reason` 100 characters |
| `serious_fix` | `{verdict, reason}`: the PR fixes a problem of a kind that the guidance lists | `reason` 100 characters |
| `close` | `{kind, by, reason}`: `none`, or `superseded` or `duplicate` by PR `by` | `reason` 100 characters |
| `summary` | What the PR changes, one sentence | 140 characters |

`need` values: `review`: no maintainer did a full review of the current code. `rereview`: the
author acted on review feedback after the last review. `decision`: a design or policy question
that only a maintainer can settle. `merge`: approved, only the land or queue step is left.
`changes`: a reviewer asked for code changes that the author did not make. `answer`: a reviewer
asked a question that the author did not answer. `external`: another PR, an upstream release or
an outside party. `none`: nothing is open.

### Input

The system prompt is `src/pr_triage/triage_prompt.md`, then `## Repository guidance` and the
`guidance` file of the repository, then, if the PR has a note, `## Note from the maintainer about
this PR. Follow it.` and the note. The user message is one JSON document; the model sees nothing
else, no earlier assessment and no other PR:

- `pr`: facts from the row: number, title, author, `author_role` (`maintainer`, `reviewer`, `bot`
  or `other`), draft, base branch, creation time, labels, areas, LOC, CI state with at most 10
  failed check names, merge state (the first 50 `conflict_files`, and `conflict_file_count`),
  review decision, approvals (`login`, `counts`), change requests, review requests, assignees,
  and `events_wait` (`mech_waiting`, `wait_rule`, and the start of that party in `wait_starts`).
- `body`: the description with no HTML comments, at most 6,000 characters.
- `conversation`: the output of `triage context`, cut: a comment or review body at most 2,000
  characters, a bot comment at most 300, a comment of an open thread at most 1,000; a resolved or
  outdated thread is one line (`path`, `resolved`, `outdated`, `comment_count`, `last_author`). Over
  30,000 characters in all, the oldest timeline items go first, then the oldest comments of open
  threads; `omitted` counts them.
- `diff`: `git diff --no-color --no-ext-diff --no-textconv --submodule=short -M --function-context
  BASE...HEAD` in the checkout at the synced commits, split into files and classed (see "Lines of
  code"). Source files come first, then test and generated files, by path in each class. The app
  adds whole files while the patch text is at most 60,000 characters; a file that does not fit,
  a binary file and a file whose headers do not parse go to `omitted` with their line counts and
  the reason (`budget`, `binary` or `unparsed`), and later files that fit are still added. The
  document holds the first 50 entries of `omitted`, and `omitted_count`. Git puts a path with a
  quote, a backslash or a control character in C-style quotes; the app decodes them. `complete`
  is true only if `omitted` is empty. No checkout, a failed fetch or a failed diff gives
  `{"complete": false, "error"}`.

### Validation

1. The output must match the schema of the pass (types, enums, required keys, no other keys),
   after the app lowers the case of each enum value.
2. The app puts each text on one line with single spaces, changes each Unicode control character
   (category Cc) to a space, removes each format character (category Cf, such as bidi controls),
   and cuts it at its cap with `…`. A `summary` that is then
   empty makes the output invalid. It keeps the first 3 findings. `meta.cuts` names each cut.
3. The app sets `kind` from `need`.
4. Rules against the input: `trivial` becomes false if `diff.complete` is false or a finding
   exists. `trivial` and `serious_fix` become false if `injection` is true. `who` becomes the PR
   author if `kind` is `author`, and empty if `kind` is `nobody`; else it keeps only the first
   login that is a requested reviewer, an assignee or an author of the conversation. A finding
   `path` that is not a file of `diff.files` becomes null, with its `line`. `close` becomes `none`
   unless `by` is a stored PR of the repository, not this PR, and `#by` or its URL is in the body
   or in a timeline item of the PR author or a maintainer.

Invalid output gets one new run with the same input. A second invalid output, or a CLI error,
puts the PR on the failure list of the run, with no new assessment. The reason of invalid output
holds at most 300 characters of the schema errors.

### Run

A run starts only when the user starts it (`triage assess`, or `Assess` and `Assess again` in the
UI); a sync does not start one. The candidates are the open PRs that are not drafts, not in the
merge queue, and `new`, `code` or `conversation` stale. The user can choose a subset of these three
values, and leave out some PRs. If the user names PRs, the candidates are only the named open PRs,
also if they are fresh, drafts or queued.

1. One `git fetch` of the candidates of each repository, as `triage fetch` does.
2. The conversations, 10 PRs to one GraphQL query, one query at a time. A PR whose head, base
   branch or update time on GitHub differs from the sync goes on the skip list (`changed since
   sync; sync first`). A skipped PR is not a failure: a sync, then a new pass, assesses it.
3. The documents, then one process for each PR, at most `model_processes` at a time:

   ```
   claude --print --model claude-sonnet-5-5 --effort medium --output-format stream-json --verbose
     --json-schema SCHEMA --system-prompt SYSTEM --tools "" --strict-mcp-config --safe-mode
     --restricted --disable-slash-commands --no-session-persistence
     --permission-mode dontAsk --permission-prompts none
   ```

   The working directory is a new, empty temporary directory. The environment holds only `HOME`,
   `USER`, `LOGNAME`, `PATH`, `LANG`, `LC_ALL`, `TMPDIR` and `CLAUDE_CONFIG_DIR`. The app stops the
   process, and fails the PR, if the `init` event is missing or lists a tool other than
   `StructuredOutput` or an MCP server, if a call of another tool arrives, or after 5 minutes.
4. The app validates and stores each result as it arrives, with one commit for each PR. After 3
   CLI errors in a row the run stops, so that a usage limit or a lost login does not fail each
   candidate. A timeout, the output size limit, a result subtype other than `success` and a
   prompt that is too long fail only that PR: they do not count, and they end a series of CLI
   errors. Each other failure of the process is a CLI error, such as an exit code that is not 0, a
   missing or bad `init` event, or an error result such as a lost login. If `claude` is not on
   `PATH`, the run stops, and the PRs that remain do not go on the failure list.

The status of a run gives the phase (`fetch`, `read` or `assess`), and the state of each
candidate: `queued`, `running` (its process started, after the wait for a model slot), `done`,
`failed` with the reason, or `skipped`, each with its start and end times (a skipped PR has no
start).

The report gives the counts (assessed, failed, retried, with cut texts), the failures with reasons,
the skipped PRs, the summed token usage, the summed cost that the CLI reports (`total_cost_usd`, an
estimate with a subscription), the new flags (`trivial`, `serious_fix`, `injection`, `close`), the
reason of a stop, and the start and end times of the run.

### Storage

`assessments` has `id`, `uid` (32 random hex digits, the same on each machine), `repo`, `number`,
`assessed_at` (the time of the read of the conversation), `head_sha` and `data`. `data` holds the
validated output, `base_ref`, `model` (the model that the CLI reports) and `meta`: `{prompt,
diff_complete, diff_error, omitted, retried, cuts, usage, cost_usd, duration_ms}`. `cost_usd` and
`duration_ms` are the cost and the run time that the CLI reports for the process that gave the
output, or null. `diff_error` is the reason why the app has no diff, or null. `meta.prompt` is the
first 12 hex digits of the SHA-256 of the prompt and the guidance.

### Rules for model output

- The output of the pass is untrusted text from the PR author and the commenters.
- The frontend renders it as text only.
- No GitHub write takes its target or its text from an assessment. `close.by` is a link only.
- No assessment goes into a later model input: not into the next pass, not into the AI review,
  not into `triage context`.
- The note of the user goes to the model in the system prompt.
- PR text and code go from the app to Anthropic through `claude -p` on the plan of the user.
- The pass runs `claude -p` with no tools, no MCP servers, no settings files, an empty working
  directory, and an environment with no tokens. This rests on CLI flags and on managed settings,
  which the app does not control; the `init` check catches a tool or an MCP server that the CLI
  reports.
- At most `model_processes` model processes run at a time in one process of the app. A CLI run
  and the server have separate slots.

### Staleness

The current assessment of a PR is the newest one. `stale` is one of:

- `new`: no assessment.
- `code`: the base branch changed, or the head changed and the two diff ids are not both
  known and equal (see "Diff ids").
- `conversation`: not `code`, and `last_conversation_at` is after the assessment. Commits and
  pushes are not conversation.
- `fresh`: none of the above.

### Review

The triage pass reads many PRs and does not run code. For one PR that needs more, the side column
of the discussion tab has "Copy review prompt". The prompt names `.claude/skills/pr-review/SKILL.md` by absolute path and
the PR, for a Claude Code session that the user starts. That session reviews the PR as an adversary,
can build and run its code in a workspace of its own, and gives its report to the user in the
session. It writes no assessment, and it gets no assessment as input.

## User state

One row for each PR: `note`, `pinned`, `override_waiting_on` (same shape as `waiting_on`, with
`kind`, `who` and `why`), `snoozed_until` (date), `snooze_until_change` (bool), and `updated_at`,
the time of the last edit by the user. The clear of a snooze by sync does not set `updated_at`.
A PR is snoozed until the end of the `snoozed_until` date in local time. Sync clears a snooze when
that date has passed on the local clock, as the UI computes it, or when `snooze_until_change` is set and the head or `last_human_activity_at` differs from
its value when the snooze was set. Manual overrides take priority. On an open, non-draft PR, a direct
review request takes priority over the assessment for Waiting on me. Without an assessment,
assignment counts when the event history points to a maintainer.

## Store

The store is one private bucket of an S3 service (a DigitalOcean Space) that the machines of the
user share. It holds the data that the user or the models made, so that each machine shows it:
user state, saved views, assessments, AI turns with their Activity, and drafts. GitHub facts,
the layout, the prompt and the CLI session of a turn stay on each machine. The store has the trust
of the local database: there is no encryption, and the content is not checked as hostile input.

`triage.local.toml`, next to `triage.toml`, holds the `[store]` table: `endpoint`, `region`,
`bucket`, `access_key` and `secret_key`. Git ignores it, and it must have mode 0600. The committed
`triage.local.toml.tpl` names the two key fields in 1Password; `op inject` makes the file. With no
`[store]`, nothing goes to a store. The client has a connect timeout of 5 s, a read timeout of
10 s, one attempt, and checksums only where required, which Spaces needs.

Objects, each gzip JSON with sorted keys:

- `v1/pr/<owner>/<name>/<number>.json.gz`: the document of a PR with synced data:
  `{state, assessments, turns, drafts, deleted}`. `state` is the `user_state` row, or null.
  `assessments` and `turns` map each uid to the row without its local columns; the `review` of a
  turn is the uid of its review. `turns` has no running turn, and no `id`, `prompt`,
  `session_id` or `events`. `drafts` maps each key to `{at, data}`. `deleted` lists the uids of the deleted reviews.
- `v1/events/<owner>/<name>/<number>/<uid>.json.gz`: the `events` of one turn that is not running.
  It is put once, before the first document that names the turn.
- `v1/views.json.gz`: `{views: {name: {state, updated_at, deleted}}}`.

`v1/` names the shape of the synced records. A change of that shape changes the prefix to `v2/`, and
a machine reads only the prefix that it knows. Run `triage store` on each machine just before the
update of its tool.

A **cycle** lists the store, gets each document whose ETag differs from the one that
`store_objects` keeps, and merges it into the database in one transaction. Then it puts the events
object of each local turn that the store does not have, deletes the events objects that it put or
read of turns that are gone here, and puts each local document whose SHA-256 differs from the
stored one. A document that does not parse is reported and is not put.

Merge rules:

- Assessments and turns: the union by uid. A turn of a deleted review is not inserted, and the
  `deleted` list deletes the local turns of each review in it. An imported turn gets a new local
  `id`, an empty `prompt`, no `session_id` and the events of its events object. While a turn of
  the PR runs here, the turns of the document wait for the next cycle, and no cycle puts the
  document before that.
- User state, views and drafts: the higher `updated_at` (`at` for a draft) wins; if it is equal
  and the content differs, the store wins. A local value that loses with another content goes as
  one JSON line to `var/store-lost.jsonl`, also when the store had that value before. So the file
  also gets the old local values of a migration (`updated_at` is empty) and the snoozes that a
  sync cleared (the clear does not set `updated_at`). A view or a draft that is deleted stays as a tombstone.
- A PR document that this machine wrote or read, of a PR that is not in `prs`, is deleted: the
  retention of this machine deleted the PR. The events objects of its turns go too. A machine
  that still has the PR puts them again once, and deletes them at its own retention; a machine
  without the PR does not merge them.

In one process, cycles run one at a time. A turn that two processes import at the same time
goes in once. Cycles run in the server at its start, before and after each sync, each 60 s, and
at its stop; in the CLI before and after `triage sync`, after `triage assess`, and in `triage
store`. So a server that runs all the time gets the changes of the other machines within a
minute. A cycle that changes rows in the server changes `rows_version`. A failed cycle changes
nothing that it did not finish; the next cycle compares again.

Machines can run cycles at the same time. If another machine puts a document between the list of
a cycle and its put of the same document, the put replaces it. The next cycle of that machine
gets the replaced document, merges it, and puts its data again. So the data is not lost while
that machine keeps its database, but until its next cycle the store lacks it.

## CLI

| Command | Function |
| --- | --- |
| `triage serve [--port N] [--allow-host NAME]...` | Start the server and print the URL. `--allow-host` adds a host name that the server accepts (see "HTTP API"). |
| `triage sync [SLUG] [--quick]` | Full sync of one repository or all; `--quick`: quick sync. |
| `triage context SLUG N...` | JSON for each PR: facts, body, conversation (reviews, comments, inline threads; each item has a role: `maintainer`, `reviewer`, `bot` or `other`), failed checks, user note, and `read_at`, the time of the read. A change to the head, base branch or update time since sync stops the batch. A PR that GitHub no longer has gets an `error` field instead of the GitHub parts. |
| `triage assess [SLUG] [--pr N]... [--stale KIND]... [--all] [--dry-run] [--model ID]` | Run the triage pass on the candidates and print the report. `--pr` assesses only the named open PRs, also a fresh one, a draft or a queued one, and needs `SLUG` when the config has more than one repository; `--all` (not with `--pr`) adds each fresh open PR that is not a draft and not queued. `--stale KIND` (not with `--pr` or `--all`) takes only the PRs with these values of `stale`. `--dry-run` builds the documents, prints the size of each, `diff.complete` and the omitted files, and runs no model. `--model` defaults to `claude-sonnet-5-5`. Ctrl-C stops the run. |
| `triage store` | Run a cycle with the store and print the counts of merged documents, puts, deletes and lost local values. |
| `triage fetch SLUG N...` | Fetch the PR heads and their base branches into the checkout as `refs/triage/pr-N` and `refs/triage/bases/<escaped-branch>`, in one `git fetch` that writes no other ref. Verifies the stored commits and prints a diff command with both commit IDs. |

## HTTP API

All bodies are JSON. `{slug}` is `owner/name`. Requests with a host name other than `127.0.0.1`,
`localhost` or a `--allow-host` name get 400. This stops DNS rebinding. A POST, PATCH or PUT body
with a Content-Type other than `application/json` gets 415. Invalid JSON gets 400. API errors have the body `{error}`. The server checks the token
owner before each GitHub write request. A mismatch with `me` returns 422.

- `GET /api/meta` → `{me, root, repos: [Repo], sync, rows_version, warm, rate_limits,
  assess_settings, assess, last_assess, store}`.
  - A `Repo` is `{slug, last_sync_at, last_full_sync_at, syncing, last_error, last_run,
    permissions, queue_command}`. `last_full_sync_at` is the time of the last good full sync.
    `last_error` is the error of the last sync, or null. `last_run` is `{seconds, cost, full}` of
    the last sync since the server started (`cost` is the GraphQL cost, `full` is false for a quick
    sync), or null. `permissions` is
    `{login: level}` for the collaborators of the repository. `queue_command` is the config value,
    or null.
  - `sync` is the current step of the sync, `{repo, full, phase, step, done, total, started_at}`,
    or null. `phase` is `github` or `git` (see "GitHub facts"). `step` is a short text for the
    user. `done` and `total` count the items of the step, or are null if the step has no count.
    `started_at` is the start of the sync.
  - `rows_version` changes each time a sync or a cycle with the store writes rows. The client reads the rows again then.
  - `warm` is the progress of the panel fill, `{done, total}` in PRs, or null if no fill runs.
    `total` is null until the fill knows it.
  - `rate_limits` is `{core, graphql}`, each `{limit, remaining, used, reset}` (`reset` in epoch
    seconds); or `{error}` if the last read failed; or null before the first read.
  - `assess_settings` is `{model, effort, processes}`: the model and effort of a pass of the
    server, and `model_processes`.
  - `assess` is the status of the triage pass (see "Run"), or null if no pass runs: `{phase, done,
    total, failed, skipped, usage, cost_usd, items, started_at}`. `phase` is null until the pass
    starts its first phase. `total` is null until the pass knows it. `done` counts the items that
    are not `queued` or `running`. `items` holds one `{repo, number, state, started_at, finished_at,
    reason}` for each candidate.
  - `last_assess` is the report of the last pass of the server (see "Run"), or `{error,
    started_at}` if the pass failed, or null. The server writes it to `var/last-assess.json` at
    the end of each pass, and reads it at start. A CLI pass does not write it. The failure and
    skip lists are only there and in the CLI output.
  - `store` is `{at, error}`: the end of the last good cycle with the store or null, and the error
    of the last cycle or null. It is null if there is no store.
- `GET /api/rows` returns `{rows: [Row], assessment_id}`. With `?after=<assessment_id>`, the
  response omits the rows if the latest assessment ID is unchanged. The visible table checks
  every 15 seconds. Reload reads all local rows on demand.
- `GET /api/history/{slug}/{number}` → `{assessments: [Assessment]}`, newest first.
- `PATCH /api/user-state/{slug}/{number}` with the changed fields of the user state → the new `Row`.
  Null clears an override or `snoozed_until`. `snoozed_until` is `YYYY-MM-DD`.
- `POST /api/sync` with `{slug?, full?}` → starts a sync in the background; without `slug`, of all
  repositories. It is a quick sync, or a full sync with `full: true`; a repository with no full
  sync yet gets a full sync, because a quick sync does not read all facts. One sync runs at a time; a
  second request gets 409. `GET /api/meta` reports progress.
- `POST /api/assess` with `{slug?, numbers?, stale?, all?, exclude?}` → starts a triage pass in the
  background (see "Run"); `numbers` needs `slug`. `stale` holds one or more of `new`, `code` and
  `conversation`, and limits the candidates to them; it excludes `numbers` and `all`. `exclude`
  lists `{slug, number}` of PRs that the pass leaves out; it excludes `numbers`. One pass runs at a
  time in the server; a second request gets 409. A pass, a sync and a refresh can run at the same
  time, and a CLI pass runs beside a pass of the server.
  `DELETE /api/assess` stops the pass: the running processes stop, and their PRs are not stored.
  The rows of a pass come through `GET /api/rows?after=`; `rows_version` does not change.
- `POST /api/refresh/{slug}/{number}` with `{}` → `{row, error}`: refreshes the PR (see "GitHub
  facts"). `row` is the new `Row`; `error` is the error of the git fetch, or null. It gets 409
  while a sync runs, and 502 if the refresh fails.
- `GET /api/views` → `{views: [{name, state}]}`; `PUT /api/views/{name}` with `{state}`; `DELETE /api/views/{name}`. `{name}` is URL-encoded. `state` is opaque to the server. A delete
keeps the row as a tombstone that the list does not show; a PUT of the name clears it.
- `GET /api/drafts/{slug}/{number}` → `{drafts: {key: draft}}`: the drafts of the PR that are not
  deleted. `key` is the editor key, and `draft` is the object of the editor (`text`, and `target`,
  `event`, `disposition` or `notes` where used) with `at`, the time of the last write. A key that names an AI turn holds its `uid`. `PUT` with `{key, draft}` writes one
  draft; a null `draft` deletes it and keeps a tombstone row. The rows go with the PR (see "GitHub
  facts").
- `POST /api/drafts/import` with `{drafts: {"<slug>#<number>:<key>": draft}}` → `{imported}`:
  writes each draft of a stored PR that is newer than its row. A local turn ID in an `ai:<id>` or
  `agent:<id>` key becomes the uid of the turn, and the ID 0 of the chat of the current diff
  becomes the head of the PR; a draft of a turn that is gone is dropped.
- `GET /api/layout` → `{layout}`, the global column layout, or null; `PUT /api/layout` with
  `{layout}` → `{layout}`. `layout` is an object that is opaque to the server.
- `GET /api/diff/{slug}/{number}` → `{head, merge_base, commits, files: [File]}`: the diff from the
  merge base of the base branch and the PR head to the PR head, read from the checkout. The server
  fetches into `refs/triage/*` first if the checkout does not have the head. Only the fetches
  into `refs/triage/*` get commits: the other git calls set `GIT_NO_LAZY_FETCH` (git 2.44 or
  later), so a commit that a partial clone lacks is an error. In a partial clone, the diff, the
  conflict check, the diff ids, the project guidance and the review workspace can fetch the blobs
  of commits that the checkout has. In one process, at most four git processes run at the same
  time, and none starts automatic gc or maintenance. `commits` are the
  commits from the merge base to the head, oldest first (`git log --topo-order --reverse`), each
  `{sha, author, at, message}` with the author name and date. A `File` is
  `{path, old_path, status, class, binary, hunks, new_lines}`; `status` is `added`, `deleted`,
  `modified` or `renamed`, `class` is `source`, `test` or `generated`, and `new_lines` is the line
  count of the new file (null if the diff has no text of it). A hunk is `{header, lines}`, and a
  line is `[kind, old line, new line, text]` with the kind ` `, `+`, `-` or `\`. `text` is a string,
  or `[[class, text]]` tokens with a syntax class from Pygments: `c` comment, `k` keyword, `s`
  string, `n` number or constant, `f` function, `t` type, or empty. A repository without a checkout
  gets 409.
- `GET /api/commit/{slug}/{number}?sha=` → `{head, merge_base, commit, files: [File]}`: the diff of
  one commit of the PR against its first parent, with `head` and `merge_base` as `/api/diff` gives
  them. A `sha` that is not a full commit id gets 400, and a commit that is not in `commits` gets
  404; git sees no other value. The server computes it at each request. Each `File` also has
  `map`, the place of its lines in the PR diff, as `{LEFT, RIGHT}`: each is `[path, {line: line}]`
  or null. `RIGHT` holds each new line of a hunk that is the same up to the head (from
  `git diff -U0 -M COMMIT HEAD`), with its path and line at the head. `LEFT` holds each old line of
  a hunk that is the same at the merge base (from `git diff -U0 -M PARENT MERGE_BASE`), with its
  path and line there. A side is null if the file is deleted, or its file type changes, from the
  commit to the head (`RIGHT`) or from the parent to the merge base (`LEFT`). A repository without
  a checkout gets 409.
- `GET /api/discussion/{slug}/{number}` →
  `{id, read_at, author, role, avatar, created_at, html, body?, reactions, items, pending, older}`,
  read from GitHub. `id` is the node ID of the PR and `html` is the description as GitHub renders it.
  Each text that the user can edit (GitHub's `viewerCanUpdate`) also has `body`, its markdown: the
  description (then the user can also edit the title), a comment, a review and an inline comment.
  `reactions` are the reactions to a text, each `{content, count, mine, who}`: `content` is the
  GitHub name in lower case (`thumbs_up`, `eyes`, and so on), `mine` tells if the user reacted, and
  `who` holds up to 10 logins. For a comment of a thread `who` is empty, because the logins of each
  comment of each thread cost about 50 GraphQL points for one PR. `items` are in time order, each
  with `kind`, `at`, `author`, `role` and `avatar`:
  - A `comment` has `id`, `html`, `url` and `reactions`.
  - A `review` has `id`, `reactions`, `state` (`approved`, `changes_requested`, `commented`, `dismissed`, `pending`),
    `html`, `url` and `comments`, the count of its inline comments. A `commented` review with no
    body that starts no thread holds only replies, which the threads show, so it is not an item.
    A `pending` review is the pending review of the user; GitHub gives it only to its author.
  - A `thread` (inline review comments) has `id`, `review` (the review of its first comment),
    `path`, `line`, `side` (`LEFT` or `RIGHT`), `start_line` and `start_side` (null for one line),
    `resolved`, `outdated`, `can_reply`, `pending` (it has a pending comment), `hunk` and
    `comments`. A comment has `id`, `at`, the person, `html`, `url`, `reactions`, `pending` and
    `mine`.
  - An `event` (a commit, a force push, a label, and so on) has `text`.

  `pending` is the pending review of the user as `{id, comments, commit, snapshot}`, or null.
  The snapshot hashes comment IDs and text. It is null if the discussion lacks comments. `comments`
  counts all its comments, also those in threads that the response does not have, and `commit` is
  the full commit id that the pending review is of. `older` counts the items of each connection
  after the newest 100, which are not read.
- The server stores the two responses above in the table `panel_cache`, as gzip JSON with a stamp:
  the head commit, merge base and path classes for the diff, `updated_at` for the discussion. A request
  gets the stored response if its stamp agrees with the row of the PR; `?fresh=1` builds it again.
  So the discussion is as old as the last sync, like the table, until the user reads it again.
  `triage serve` fills the store for the open PRs in the background at its start and after each
  sync. The first fill reads one discussion for each open PR, at a GraphQL cost of about 3 each.
- `POST /api/assignee/{slug}/{number}` with `{login, assigned}` → the new row. It assigns the user to
  the PR on GitHub, or removes the user, and stores the assignees that GitHub returns. It gives 422
  if GitHub has no such user, or if GitHub does not assign the user (GitHub drops, with no error, a
  user that it cannot assign to the PR).
- `GET /api/agent/{slug}/{number}` returns the saved turns for a PR. Each turn has its local `id`
  and a `uid`, 32 random hex digits that are the same on each machine. The server cuts the text of
  each `tool` event to 64K characters and marks the cut. A `tool` event has only the first line of
  its text (the command), except in the turns that `?events=ID,...` names; the UI names the turns
  whose Activity is open. A POST to the same endpoint starts a review, asks a question, replies,
  requests drafts, cancels a run or deletes a review, and returns the turns as the GET does. The
  client sends the head, merge base and last turn ID. A follow-up uses the selected review ID.
  Each item in `threads` has an ID, source text, label and question. The model returns one
  private answer per ID with an optional draft. The summary contains general feedback. These
  actions do not write to GitHub. The first prompt of a CLI session includes `AGENTS.md`, or else
  `CLAUDE.md`, from the merge base, cut to 32K characters. It also includes the stored discussion
  (comments, reviews and inline threads, cut to the limits of `triage context`) and the `ci` fact,
  and makes no GitHub read for them. A text is markdown if the user can edit it, else HTML. The
  CLIs do not load the instruction files of the workspace. Claude gets the user's `CLAUDE.md`
  with `--append-system-prompt`; `--safe-mode` keeps the other customizations of the user and
  of the PR from loading. Each CLI runs in its auto mode: Claude with `--permission-mode auto` and
  no sandbox, Codex with `--approve-for-me`, whose auto reviewer decides each request to leave
  the workspace-write sandbox. That sandbox has network access, and it can also write the target
  directory and `~/.cargo`. The review builds and tests when it needs to, GPU tests included,
  and can use the network. `CARGO_TARGET_DIR` is `var/review/<owner>-<name>/target`. The CLIs get
  no `GH_*`, `GITHUB_*` or cargo registry variables. A review times out after 45 minutes. Before
  each review the server resets the workspace to the PR head and removes its untracked files. At most `model_processes` model processes
  run at the same time in one process of the app. A review that waits for a free slot shows
  `Waiting for a model slot`, and a cancel stops the wait.
- `POST /api/review/{slug}/{number}/{action}` → `{row, discussion, error}`: one write of the review
  of the user, then the stored row (with the verdict that the write stored) and the discussion
  read again from GitHub (and stored). With `?discussion=0` the server does not read the
  discussion, and `discussion` is null; the bulk bar asks so, to save the read of about 3 GraphQL
  points and 1 to 2 s for each PR. A failure after the write on GitHub (the store of the
  verdict, the read of the discussion) does not fail the request: `error` tells so, and
  `discussion` is null if its read failed. The `thread` and `reply` actions add comments
  to the pending review. The server creates the review if necessary. `head` is the commit that the UI showed: the head of the
  diff, or else the head of the row. `pending` is the pending review that the UI showed, as the
  discussion gives it, or null. Before submit or discard, the server compares the ID, count
  and snapshot with GitHub. It refuses incomplete or different snapshots. The actions and their bodies:
  - `thread` `{head, base, path, line, side, start_line?, start_side?, body}`: a new thread on the lines.
    `start_line` and `start_side` come together. If the head or base commit changed, the server refuses,
    because the lines can differ.
  - `reply` `{thread, body}`: a reply to a thread of this PR.
  - `inline` takes the same body as `thread` or `reply` and publishes one comment separately.
  - `edit` `{id, base, body}`: sets the markdown of `id`, the PR (its description), or a comment, a
    review or an inline comment of this PR, to `body`. `base` is the markdown that the edit started
    from; the server refuses if the text on GitHub is not `base` (line ends do not count), or if
    `id` is another node. GitHub refuses a text that the user cannot edit. GitHub has no
    compare-and-set, so a change on GitHub between the check and the write is lost.
  - `title` `{base, title}`: sets the title of the PR, with the same check of `base`. The stored row
    gets the new title.
  - `delete` `{comment}`: the delete of a pending comment of the user in this PR. The server refuses
    another comment.
  - `submit` `{event, body, head, pending, queue?}` with `event` `COMMENT`, `APPROVE` or
    `REQUEST_CHANGES`: submits the pending review, or makes a review of `head` at once if there is
    none. An empty body sends none. The server refuses if GitHub has another head, refuses an
    approval while the pending review is of another commit than the head, and refuses an approval
    if the latest review of the user is an approval of the head already. An approval or a change
    request goes into `approvals` (with `head` as its commit) or `changes_requested` of the stored
    row; `counts` follows the rule of sync. The other derived facts of the row, such as
    `review_decision` and the wait, change at the next sync. With `queue`, only for an approval in a
    repository with a `queue_command`, the server then does `queue`. If that fails, the response
    has `error`, and the approval stays.
  - `queue` `{head}`: adds the `queue_command` of the repository as a comment to the PR, if GitHub
    has the head `head` and the latest review of the user is an approval of that commit. The latest
    review is the one that sync takes for `approvals`: a review with a verdict wins over a later
    comment. A repository with no `queue_command` gets 400.
  - `discard` `{pending}`: deletes the pending review with its comments.
  - `comment` `{body}`: adds a comment to the PR. GitHub publishes it at once.
  - `react` `{subject, content, on}`: adds the reaction `content` (the GitHub name in upper case)
    of the user to `subject`, or removes it. `subject` is the node ID of the PR, or of a comment, a
    review or an inline comment of this PR; the server refuses another node.
  - `close` `{body}`, `draft` `{}`, `ready` `{}`: closes the PR, converts it to a draft, or marks
    it ready for review. The server reads the state of the PR first, and refuses a PR that is not
    open on GitHub, a draft of a draft and a ready of a ready PR. A `body` that is not blank goes to
    the PR as a comment before the close. If the comment gets no answer, the request gives 502
    with a text that says that the comment can be on GitHub. If the close fails after that
    comment, the response has `error` (`Commented, but not closed: ...`) and the row stays open.
    The write is done, so the UI does not keep the message, and a retry does not comment again
    (see "Bulk bar"). After the write, the stored row has the new state: a close stores `state`
    `closed` and `closed_at` (the close time that GitHub gives), as sync stores a PR that closed; a draft
    stores `is_draft` and no wait, as sync does; a ready stores `is_draft` only, and the wait
    changes at the next sync.

  A write that is not done gives 422 with its text: a refusal by a check of the server, a GraphQL
  error, an HTTP 4xx answer, or a failed connection. A write with no answer from GitHub (a
  timeout, an HTTP 5xx answer, another failure after the send) can be done: it gives 502 with a
  text that says so. A failed read before the write (the state of the PR, the node of a comment
  or a thread) gives 502 with `GitHub read failed: ...`.
- `GET /api/file/{slug}/{number}?commit=&path=` → `{lines}`: each line of the file at the commit, as
  a string or as tokens. A file that ends with a line end gives one more, empty line. The diff tab
  reads it to show lines that the diff hides.

### Row

```json
{
  "repo": "gfx-rs/wgpu", "number": 11205, "url": "https://github.com/gfx-rs/wgpu/pull/11205",
  "title": "...", "author": "someone", "author_is_bot": false, "author_is_maintainer": false,
  "author_association": "contributor", "author_permission": null,
  "author_avatar_url": "https://avatars.githubusercontent.com/u/1?v=4",
  "state": "open", "is_draft": false, "merge_queue": false,
  "created_at": "...", "updated_at": "...", "closed_at": null, "last_human_activity_at": "...",
  "last_conversation_at": "...",
  "head_sha": "...", "base_ref": "trunk", "base_sha": "...", "last_push_at": "...",
  "labels": ["area: naga"], "label_colors": {"area: naga": "0e8a16"}, "areas": ["naga", "vulkan"],
  "assignees": ["cwfitzgerald"], "review_requests": ["cwfitzgerald"],
  "approvals": [{"login": "x", "counts": true, "commit": "0a1b..."}], "changes_requested": ["y"], "review_decision": "REVIEW_REQUIRED",
  "loc": {"source": {"add": 10, "del": 2}, "test": {"add": 30, "del": 0}, "generated": {"add": 400, "del": 12}},
  "files_changed": 7,
  "mergeable": "conflicting", "conflict_kind": "trivial", "conflict_files": ["CHANGELOG.md"],
  "ci": {"state": "red", "failed": 2},
  "agent_disclosure": "assisted",
  "wait_since": "...", "wait_rule": "author_acted", "mech_waiting": "maintainer",
  "stale": "fresh",
  "assessment": { "...the current Assessment, plus": "", "assessed_at": "..." },
  "user": {"note": "", "pinned": false, "override_waiting_on": null,
           "snoozed_until": null, "snooze_until_change": false}
}
```

Times are ISO 8601 in UTC. `mergeable` is `mergeable`, `conflicting` or `unknown`. `assessment` is
null for a PR with none. An Assessment in a Row or in the history holds the fields of `data` (see "Storage"), with
`head_sha` and `assessed_at`.

## Frontend

A full-page table with no outer padding. The header row and the toolbar stay in place when the
page scrolls. The table has a minimum width; on a narrow screen it scrolls to the right.

- **Columns.** A checkbox column, which the user cannot hide, sort or move (see "Selection"), then
  pin, number, title, author, author type, LOC, test LOC, generated LOC, waiting on, wait (days),
  flags, assignees, assigned, areas, CI, merge, approvals, queue, agent disclosure, stale, opened,
  updated, state, labels, repo, closed. The default columns are pin, number, title, author, LOC,
  test LOC, waiting on, wait, flags, assignees, areas, CI and merge.
  Each column has a width; a filler column takes the free width, and a wider table scrolls to the
  right. A dropdown shows and hides columns.
  Waiting on shows the people of `who` (or the PR author for `author`, else the kind), then
  `· need`; its hover is `why`. An override has no `need`. Without an assessment, and on a draft,
  it shows `mech_waiting` in the weaker style.
  Flags shows chips: `Trivial` (green), `Serious` (red), `Injection?` (red), `Superseded by #N` or
  `Duplicate of #N` (a link that opens that PR in the review dialog if the table has it, else to
  GitHub), and `N findings`.
  The hover gives the reason, the quote or the finding texts. On a PR whose author is no
  maintainer and has no triage permission, `Trivial` and `Serious` take the weaker style, and the
  hover says that they are a claim of the model. The key of the column is the list of its flags.
  A draft shows no stale chip.
- **Sticky columns.** The checkbox column, and pin, number and title while they lead the shown
  columns, stay at the left when the table scrolls sideways, while the window is at least 900 px
  wide.
- **Compact forms.** Below a width that is set for each column, a chip column shows a short form
  (one or two letters for most) and a people column shows pictures only. Two people or more always show
  as pictures.
- **Hover.** A cut cell or header shows in full on hover, over the cells to its right.
- **Review dialog.** Two buttons at the right of the title cell open a dialog for that PR,
  at the discussion or at the diff. A third button refreshes the facts of the PR; it turns while
  the refresh runs, and the toolbar shows an error. The panel refreshes its PR when it opens, but
  not again within a minute of the last refresh of the PR; a refusal during a sync shows nothing.
  A row with a new head, base branch or state, from a refresh, a sync or a write, reads the diff
  tab again; a row with a new `updated_at` reads the discussion tab again.
  The dialog has a narrow margin over the blurred table. Maximize fills the window.
  Restore size brings back the margin. Escape closes the top layer, first an open box,
  then the dialog; in a field of the dialog, the first Escape leaves the field.
  Switching PRs clears both tabs while the new content loads.
  The arrows or `j` and `k` move through visible rows and keep the selected tab. The header has two lines that do not
  wrap down to the smallest panel width: the title (cut with an ellipsis), a button that edits the
  title if the discussion has `body` (the editor shows in place of the title, and Enter saves), a
  link to GitHub, a button that refreshes the PR and reads both tabs again, and the close button;
  then the tabs, the assignees (a narrow
  panel drops their label and cuts them) and the review buttons. Only the newest discussion shows: a
  read or a write that started before the one that shows is dropped. A new discussion keeps the open
  cards, the place of the reader in the discussion tab, and each open editor that no write holds,
  with its text, caret and focus. A box of the bulk bar does not close for the panel.
  - **Discussion.** The description, comments, reviews and inline threads as cards, oldest first,
    in one column that is centered in a wide panel.
    A side column at the right, which scrolls apart from the cards, has the triage of the PR; below
    a panel width of 900 px it goes above the cards, at most 40% of the height. It shows the summary,
    Waiting on as in the table with the wait in days and `why` in full, the true verdicts with their
    reasons, the injection quote and the close link, and the findings (`path:line`, then the text);
    the user controls (note, waiting override, snooze, pin, `Copy review prompt`, and `Assess again`,
    which runs the pass on this PR); facts (requests, approvals, change requests, review decision,
    CI, merge state and conflict files, lines by class and files, labels, opened, wait start,
    closed, stale, `Assessed` with date, model, run time and cost, the files of the diff that the
    model did not read, with the list on hover, and the assessed head if it is not the head); and
    the history, one line for each assessment (date, model, waiting on, flags) that opens to the
    summary and the findings. A loaded history stays until the row gets a new assessment. The
    column is rebuilt when the row changes; it keeps unsaved text, its scroll and the focus. A read
    of the discussion does not touch it and leaves it usable. The note saves when it loses the
    focus; other unsaved text goes when the panel shows another PR. A save shows `saved` in the
    column, and if the PR leaves the table, a notice offers to undo it.
    After the description, one card, closed at first (`AI review · Review #N · K findings`, or
    `AI chat`), holds the private AI threads of the selected AI conversation that are not on a
    GitHub comment; the AI threads of a GitHub comment show below that comment.
    A review shows its verdict and the count of its inline comments. The threads that a review
    started show below it, indented; a reply stays in its thread. A thread whose review is not in
    the list keeps its place in time. The head of each text shows
    its reactions at the left of the time, with the logins on hover; a click on one adds the
    reaction of the user or removes it, and a button opens a box with all reactions. The list ends
    with a field for a comment on the PR, which GitHub publishes at once. Resolved and outdated threads
    and bot comments start closed. Minimized comments do not show. A checkbox shows the inline
    threads (on by default), and a checkbox adds the other timeline events; the browser keeps
    both. Next to them, `Last change X ago, as of Y ago` gives the age of `updated_at` and of the
    newest check that it is current: the read of the discussion, the last sync of the repository,
    or a refresh of the PR in this page. A thread has a reply field. A pending comment, and the
    pending review, have a `pending` mark; the user can delete a pending comment of the user. Each text with `body` has an edit
    button in its head, at the left of the reactions (it shows on hover and on focus), with a name
    that tells which text it edits. It opens an editor with the markdown in place of the text, with
    a row for each line, from 4 to 20; a draft of an edit keeps the markdown that it
    started from, and if GitHub has another text when the draft opens again, its note says so. A
    draft of a new thread shows below the pending review, indented, or at the end if there is no
    pending review, as a card with a `draft` mark, its place and its text, `Continue`, which opens it in
    the diff (on a merged or closed PR it says that the PR takes no new comments), and `Delete
    draft`; a draft of a reply shows in the open reply field of its thread with the same mark and
    the same `Delete draft`; a draft of an edit opens again in its editor with the same mark and
    `Delete draft`. Each delete of a draft asks first.
  - **Diff.** A tree of the changed files, and each file as a diff with syntax colors. Three
    filters (source, generated, test) select file classes; with none selected, all files show.
    `Split` shows the old and the new file side by side, and `Wrap` wraps long lines; the browser
    keeps the two options. The rows between two hunks are hidden behind a row with buttons that show
    20 of them or all. The rows of a file are in chunks of 100, and only the chunks near the view
    have elements. An inline thread shows as a button with the picture of its first author at the
    right of its line, and opens as a box over the code. A thread on a line that the diff does not
    show, or that is outdated, has its button in the head of the file. A thread with a pending
    comment has a dashed orange ring.
  - **Commits.** A bar above the diff picks `All commits` (the PR diff, the default) or one commit,
    with a select that shows the number, subject, short id, author and age of each commit, and
    previous and next buttons. The pick stays while the panel shows the PR, also when the panel
    reads the PR again, and goes back to all commits for another PR. A commit shows the diff of
    `/api/commit`, read once for each commit and head while the panel is open, with its full
    message above the files; the current diff stays, dimmed and inert, until the new one is
    ready, and the new one starts at the top. A review comment on a line of a commit goes on the PR diff at the
    head: a new line, or a context line, on side `RIGHT` that is the same up to the head goes on
    its line at the head; an old line on side `LEFT` that is the same at the merge base goes on
    its line there. That line must be a line of a hunk of the PR diff, and a range takes the
    rules of the PR diff for its two ends. The selected lines must also hold each line of the
    range on the PR diff (of its side, if its two ends are on one side): if a later commit adds
    or changes a line between the ends, the editor does not open and the toolbar tells why. A merge commit shows the changes of the merged branch against its first parent; a
    line of the base branch that is a context line of the PR diff takes a comment there. The line number of a line with no place in the PR diff
    is dim, has no add button and tells why on hover. A thread shows on the line of the commit that has its
    place; a thread with no such line does not show in the commit. A draft keeps its PR diff target,
    so it shows in each diff that has its lines; `Continue` on a draft that the commit does not
    show opens the diff of all commits.
  - **New review comments.** Each line of a hunk of an open PR shows an add button on hover and on
    keyboard focus; lines that the user expanded between hunks have none. The button takes a press
    only from the line number side, so that a text selection can start in the code. A click opens an
    editor for that line in a box over the code, below the line, or above it if the room below is
    too small; the code does not move. The box stays inside the diff view and leaves the thread
    buttons free where the view is wide enough. A drag from the button, or a click and then a
    shift-click, selects lines of one column and one hunk; the selected lines are marked while the
    editor is open. In the unified view a removed line is on side `LEFT` and other lines are on
    `RIGHT`; in the split view the column gives the side. A range that ends on a removed line starts
    on `LEFT`, so it cannot start on an added line. On `RIGHT` lines, `Suggest` puts a GitHub
    suggestion with the selected lines into the text, in a fence longer than each backtick run in
    them. This editor and the reply fields of the discussion have a destination. The default is
    the review of the user: a pending comment, or the review summary for a reply to a PR comment.
    The AI queue is the default in a reply editor of an AI thread or a finding, in the editor of
    `Ask AI…`, and for a source that is in the AI queue. `Ask AI…` shows on hover only on a line
    with no add button. Cmd/Ctrl+Enter queues the reply for AI, adds it to the pending review or
    opens a preview, depending on the destination. The box follows its lines when the
    view scrolls or its size changes. It closes after the comment is sent, at Cancel and Escape (the
    focus goes back to the add button), when its tab hides or the PR changes, and when the rows
    change (a split, a wrap or an expand). A new thread changes only the rows of its lines.
  - **Editors and drafts.** The text of each editor that is not sent is a draft; the server keeps
    it until it is sent or empty, or until the PR is deleted (see "Drafts" in the HTTP API). The AI
    queue and the message of each AI review or chat are a draft too, with the key
    `agent:<review uid, or head and merge base>`, until they are sent or removed. The verdict of
    the Review box stays also with an empty text. The panel reads the drafts of the PR once, before
    its tabs and after the writes of the PR that wait; if the read fails, no change of a draft is
    saved. A change goes to the server 500 ms after the last edit of its key, and at
    `pagehide`. Two tabs see the drafts of each other when the PR opens again. At its start, the
    app sends the drafts that an earlier version kept in `localStorage` to the server once, then
    removes them. A draft of a new thread keeps its head, merge base, lines and sides. If the revision differs
    or is unknown, the text stays available to copy or delete. On a match, each line has its add
    button marked, in both views and on both sides of a line, and a click on one of them, or
    `Continue`, opens that draft at its lines. While a write runs, the controls of its box are
    disabled, and a second send does nothing. If GitHub refuses the write, the error shows below the
    text, the text stays and the focus goes back to it; an error after the box closed shows in the
    toolbar. A response with `error` is a write that is done: the box closes and the toolbar shows
    the error.
  - **Close.** The header of an open PR has `Close PR`, weaker than the review buttons, if the
    user can close the PR: the PR author, or a user with the triage permission or more. It opens a
    box as the Approve box does, with an optional message, which goes to the PR as a comment before
    the close, and `Close PR` in the red style of a destructive action, as in the bulk Close box.
    If the close fails after the comment, the box closes and the toolbar shows the error.
  - **Review.** The header of an open PR has `Review`, with the count of pending comments, and
    `Approve`, which a PR of the user does not have. Both are disabled until the panel has a
    discussion and while a read after a write runs. Each opens a box inside the panel where the
    room allows; a second click closes it. The Review box has the body, the verdict (Comment,
    Approve or Request changes; on a PR of the user only a comment), and `Discard pending
    comments`. The Approve box names the commit that it approves, and has an optional message,
    `Approve` and, for a repository with a `queue_command`, `Approve and queue for merge`. Both
    boxes say how many pending comments the review publishes, and how many other drafts of the PR
    are not sent and are not part of it. In each box the primary button is at the right end, with
    Cancel at its left, and other actions are at the left. After an approval by the user of the
    head of the row, the header shows `Approved ✓`, and its box only queues the PR for merge, with
    the focus on `Queue for merge` (or the button is disabled with no `queue_command`); an
    approval of an older commit gets the normal Approve box, which says so. If the pending review
    is of an older commit than the head of the PR, the count is red, and both boxes say so with
    `Submit as comment` and `Discard`, after which the box shows the new state: the Review box
    disables Approve (a kept Approve verdict becomes Comment), and the Approve box disables its
    approve buttons. The Review box also disables Approve after an approval of the head by the
    user. A box sends the head of the diff (else of the row) and the pending review that it showed
    when it opened. A new discussion from a read closes an open box, and the
    toolbar says so, with the error that the box showed: the user opens it again to see the new
    state. After a refusal of a submit or a discard, the panel reads the discussion again. After a
    submit or a queue with an unknown result (502), or with `error` in the response, the box
    closes, the toolbar shows the text, and the panel reads the discussion from GitHub. After
    each write, the panel shows the discussion that the server returns, and the row shows a new
    approval.
- **Assignee picker.** The assignees in a table row and in the panel header are a button. It opens
  a box with a text search. The box lists the assigned people, then the people with triage
  permission or more, and then the typed text as a login, so that any user can be assigned. A click
  on a person marks the change. Apply, a second click on the assignees or Enter in an empty
  search field sends the changes. Cancel discards them. Enter with text in the field marks
  the first person in the list. The row shows the new assignees at once; if GitHub refuses a
  change, the row goes back to the assignees that the server has and the toolbar shows the error.
  Escape, or a click outside the box, closes it with no change; after Escape the focus goes back to
  the assignees button.
- **Selection.** The checkbox of a row selects it, and a shift-click selects the range from the
  last row that the user toggled; the rows of the range take the new state of the clicked row. The
  checkbox in the header selects all rows that the table shows, or clears the selection if all are
  selected. Escape clears the selection, unless the focus is in the review dialog or a bulk action
  runs. The selection holds
  over a render and a sync; a row that the table does not show (a filter, a collapsed group) leaves
  it. Selected rows have a pale yellow background.
- **Bulk bar.** While rows are selected, a bar of one width floats over the bottom of the table,
  and the table has room below its last row for it: the count,
  `Clear`, and the actions Assign, Unassign, Draft, Ready, Close, Pin and Unpin. Assign opens the
  assignee picker with nobody marked, and adds the marked people to each selected PR. Unassign
  opens it with the assignees of the selected PRs marked, and removes the people that the user
  unmarks. The picker lists the people of the repository of the first selected row. Draft and Ready open a box that confirms, and Close opens the box of the panel. Each box
  names the count of PRs that it changes. A row that an action does not apply to (Draft on a
  draft, Close without the permission, Pin on a pinned row) is skipped before any write; the
  button title and the box count the skipped rows by reason, and a button that applies to no row is
  disabled. An action sends the writes of single PRs, one after the other, with no retry, and
  shows its progress (`Closing 3/7`) and `Stop`, which stops before the next write; the controls
  do not move during the run, and Escape does not clear the selection. At the end the
  toolbar counts the result, the rows that failed stay selected, and the bar lists them with the
  error of each, above the actions, in a list that scrolls; a row leaves the list when it leaves the
  selection. The other rows that the action tried leave the selection. A close counts as failed
  if the row is still open after it. A selected row whose close failed after the send of its
  comment, or with no answer, can have the message: a second bulk Close sends no message to it,
  and its box says so.
- **Sort.** Click a header; shift-click adds a second key.
- **Group.** By any column with discrete values. Group headers show a count and can collapse.
- **Search and filter.** A text search over number, title, author, labels, summary, notes and findings.
  A PR URL, `owner/repo#N` or `#N` matches only that PR, and finds it through filters and toggles.
  Filters for each discrete column. Toggles for drafts, bots, the PRs of the user, merge queue,
  snoozed and closed PRs; the last three are off by default.
- **Views.** A named view holds sort, group, filters, search and visible columns. The column
  layout (order and widths) is global and is not part of a view; the server stores it. A column that
  the stored layout does not have goes after the column before it in the column list. The current state
  is also in the URL. Built-in views: All, Waiting on me, Quick wins, Ready to queue, Serious fixes,
  Close candidates, Long waits, Waiting on author, Unowned, Drafts, Mine, Needs assessment, Recently
  closed. Quick wins holds PRs of other authors, not drafts, with the `Trivial` flag, that wait on
  the user or a maintainer, with no code change after the assessment, CI that is not red and no
  conflict other than a trivial one, longest wait first. Serious fixes has the `Serious` flag, and Close candidates the
  `Superseded` or `Duplicate` flag. Needs assessment holds the stale PRs that are not drafts. Ready to queue shows open,
  non-draft PRs with a configured queue command, green CI, no conflicts, GitHub approval and
  your approval of the current head. It excludes queued and snoozed PRs.
- **Row.** The number, and a GitHub icon at the right of the title cell, link to the PR on GitHub in
  a new tab. A click on the title or on the rest of the row, or Enter on a focused row, opens the
  review dialog at the discussion.
- **Assess.** Next to Sync, `Assess N` shows the N candidates of the triage pass. A click opens
  the Assess card below it; a click outside the card, Escape or a second click closes it. While a
  pass runs, the button shows `Assessing D/T` with a fill and `Stop`, and the table loads each new
  assessment. After a pass, a text counts the failed and skipped PRs, and its hover lists each
  with the reason. A pass also runs during a sync.
- **Assess card.** With no pass, it shows the model, the effort and `model_processes`; the age of
  the oldest last sync, or never; if it is over one hour or never, a warning that a pass skips the
  PRs that changed since sync; a toggle with a count for each of `new`, `code` and `conversation`;
  the candidates of the chosen kinds, each with a checkbox and its kind; `All` and `None`, which
  tick or untick them; `Start N`, which starts a pass on the ticked ones (a PR stays unticked until
  the page reloads; a candidate that the card does not show yet is not left out); and the last
  report (see "Run"): start, run time, counts, stop, tokens, cost, failures, skipped PRs and new
  flags. While a pass runs, it shows the phase, the done count, the elapsed time, an estimate of the
  time left (the elapsed time for each finished PR times the PRs left), the tokens, the cost,
  `Stop`, and each PR with its state: running ones first, then failed, skipped, queued and done. A
  click on a PR opens it in the review dialog. The card updates while it is open. In the table, the
  `#` cell of a PR that the pass has queued or running has a mark. `Assess again` in the side
  column of the discussion starts a pass at once, with no card.
- **Sync.** A split button: `Sync` starts a quick sync, and `Full` a full sync. While the GitHub
  reads run, `Sync` is a progress bar: it shows the step, and a fill for the done part of the step,
  or a moving fill if the step has no count. The table then shows the new facts. While the git steps
  and then the panel fill run, the button shows `Sync` with a thin line at its bottom for their
  progress. A click during a sync does nothing. Next to the button are the age of the oldest last
  sync, the repositories whose last sync failed, and `store failed` if the last cycle with the
  store failed. Hover or keyboard focus on the button shows a
  card with the last sync of each repository (time, quick or full, duration, GraphQL cost; after a
  failure, the error of the last run and the time of the last good sync), the time of its last
  full sync, the current step and
  phase, the panel fill, the time and the error of the last cycle with the store, and the rate
  limits. The card updates while it is open. The poll skips a
  tick while a read runs, and stops when no sync or fill runs and the card is closed, also after a
  failed read.

Text from GitHub and from the LLM is untrusted. The frontend escapes it, and sanitizes rendered markdown.
Each text field of an assessment renders as plain text (a text node or a `title`), never as
markdown. Markdown keeps only text formats, code, lists, tables, links, headings and quotes, with
no classes or ids. HTML from GitHub keeps all tags but style, form and button, so its images stay. Neither
keeps inline styles or data attributes.
