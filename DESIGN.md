# pr-triage

A local database of the open pull requests of one or more GitHub repositories, with a table UI.
GitHub supplies the facts. An LLM supplies the judgments. The user supplies notes and overrides.

The purpose is faster triage: find the PRs that one short action lands, find the PRs that wait too
long, and give the maintainer a head start on each review.

## Non-goals

- The tool makes one write to GitHub: the change of the assignees of a PR, which the user starts in
  the UI. All other GitHub access is read only.
- In the local checkout of a repository, the tool writes only refs under `refs/triage/*` and git
  objects. It does not change other refs, the index or the working tree.
- The tool is for one user on one machine. The server binds `127.0.0.1` and has no authentication.
- The frontend has no build step. Libraries are vendored files under `web/vendor/`.

## Parts

| Part | Location | Function |
| --- | --- | --- |
| Config | `triage.toml` | Repositories, the user login, maintainers, path rules. |
| Database | `var/triage.db` (SQLite) | PR facts, assessments, user state, saved views. |
| Sync | `src/pr_triage/sync.py` | Reads GitHub with batched GraphQL and writes PR facts. No LLM. |
| CLI | `uv run triage <command>` | Interface for the user and for the LLM skill. |
| Server | `src/pr_triage/server.py` | JSON API and static files. |
| Frontend | `web/` | The table UI. |
| Skill | `.claude/skills/triage-update/` | Procedure and guidance for the LLM pass. |

Three sources write to the database, and each owns its tables:

- **Sync** owns `prs`, `conflicts` and `diff_ids`. It replaces the facts of a PR at each sync.
- **The skill** owns `assessments`, through `triage submit` only. Each submit adds a row; history is kept.
- **The user** owns `user_state` and `views`, through the UI.

## Config

```toml
me = "cwfitzgerald"
closed_retention_days = 30

[[repo]]
slug = "gfx-rs/wgpu"
checkout = "../wgpu"            # local clone, used to fetch PR heads for review
remote = "upstream"             # remote of the checkout that points at the slug
guidance = "gfx-rs-wgpu.md"     # file in the skill's repos/ directory
extra_maintainers = ["andyleiserson", "Vecvec"]   # maintainers that GitHub reports as CONTRIBUTOR
bots = ["renovate", "mergify"]
queue_label = "queue: queued"   # optional; the label that the merge queue sets on a queued PR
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
more for the PRs where it is unknown. PRs that are in the database as open but absent from the
result are read by node ID in one query and marked merged or closed. Closed PRs are deleted, with
their assessments and user state, `closed_retention_days` after they close. `triage sync` prints
the GraphQL cost.

GitHub reads use GraphQL, with one exception: the server reads the rate limits of REST and GraphQL
with the REST request `GET /rate_limit`, which costs nothing. It keeps the result, and reads again
after each sync and when a client asks for a result that is older than one minute.

The token comes from `GH_TOKEN`, then `GITHUB_TOKEN`, then `gh auth token`.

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
author. Bot comments, `@mergifyio` commands, assignments, labels and merges of the base branch are
not contact.

- A draft has no wait.
- No review contact: the wait starts at the last `ready_for_review` event, else when the PR opened.
- The author acted after the last review contact: the wait starts at the first such action. An
  action is a force push, a commit that is not a merge, a comment or a review by the PR author, or
  a `ready_for_review` event by anyone. The author of a commit is its commit author login.
  `@mergifyio` commands are not actions. Pending reviews are ignored.
- Otherwise: the wait starts at the last review contact.

Sync stores `wait_since` and `wait_rule` (`opened`, `ready`, `author_acted`, `contact`). Sync also
stores `mech_waiting` (`maintainer`, `author`, `none`), the state from GitHub events alone: `none` for a
draft, `author` for `contact`, else `maintainer`. An approved ready PR is `maintainer`, because it
needs the queue command.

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
- `last_conversation_at`: the last review or comment that is not from a bot. `@mergifyio`
  commands do not count.
- `last_push_at`: the last force push or commit that is not a merge.
- `conflict_kind` and `conflict_files`: see "Conflicts".
- `approvals`: the latest approval of each user. `counts` is true for a maintainer.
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
An empty diff has no id. Two heads with the same id add and remove the same lines in the same
files. The id does not show where in a file a line is, so an added line that moves in its file
keeps the id.

After the conflict step, sync computes the id of the head of each open PR and of the head of its
current assessment, if the table `diff_ids` does not have it. The one `git fetch` of the conflict
step also fetches each PR whose head or base commit the checkout lacks. GitHub has only the
current head of a PR, so an assessment head that the checkout lacks gets no id. Sync deletes the ids
of heads that no PR and no assessment names. A failure of git gives no id, and the next sync tries
again. A repository with no checkout has no ids.

## Assessments

An assessment is the judgment of the LLM on one PR at one time. `triage submit FILE...` reads JSON
files, each an array of assessments, and validates each against the schema. A file with an invalid
assessment is rejected as a whole, with a message for each error. `triage schema` prints the JSON Schema.

```json
{
  "repo": "gfx-rs/wgpu",
  "number": 11205,
  "head_sha": "0123abcd...",
  "depth": "deep",
  "classification": "ready",
  "waiting_on": {"kind": "maintainer", "who": ["cwfitzgerald"], "why": "Needs a member approval."},
  "impact": "medium",
  "serious_fix": false,
  "review_effort": "small",
  "next_action": "Approve and queue.",
  "summary": "Two to four sentences on what the PR does and why.",
  "discussion": "Markdown. Free form.",
  "findings": [
    {"severity": "medium", "path": "wgpu-hal/src/gles/queue.rs", "line": 412, "text": "...", "basis": "code"}
  ],
  "related": [{"number": 11051, "relation": "competes", "note": "Both add layer tracking."}],
  "model": "opus"
}
```

| Field | Values |
| --- | --- |
| `depth` | `reviewed` (adversarial review of one PR, which can build and run code), `deep` (code review with findings), `light` (diff and conversation read, no line findings), `status` (state only) |
| `classification` | `ready`, `mechanical`, `minor_work`, `major_work`, `needs_decision`, `close`, `status_only` |
| `waiting_on.kind` | `maintainer`, `author`, `ci`, `external`, `nobody` |
| `waiting_on.who` | GitHub logins. Required for `maintainer` if a person is known. |
| `impact` | `high`, `medium`, `low`, or null |
| `review_effort` | `small`, `medium`, `large`, or null |
| `findings[].severity` | `high`, `medium`, `low` |
| `findings[].basis` | `code` (reasoned from code), `ci` (seen in a CI log), `conversation` |
| `related[].relation` | `duplicates`, `competes`, `depends_on`, `blocks`, `related` |
| `model` | `opus`, `sonnet`, `haiku`, `other`; optional |

Required: `repo`, `number`, `head_sha`, `depth`, `classification`, `waiting_on`, `next_action`,
`summary`; `summary` and `next_action` are not empty. If `serious_fix` is true, `impact` is `high`.
`head_sha` must be the head that the assessment read; submit rejects an unknown PR.
`read_at` is optional: the `read_at` of the context that the assessment read. Submit stores it as
`assessed_at`, so that activity between the read and the submit makes the assessment stale; with
no `read_at`, `assessed_at` is the time of the submit.
Submit stores an assessment that is not of the code of the stored head (see "Staleness"), with a
warning; that assessment is `code`-stale at once.

The display names of the classes are:

- `ready`: Ready
- `mechanical`: Mechanical
- `minor_work`: Light
- `major_work`: Heavy
- `needs_decision`: Decide
- `close`: Close
- `status_only`: Unreviewed

The frontend owns all display labels.

### Staleness

The current assessment of a PR is the newest one. `stale` is one of:

- `new`: no assessment.
- `code`: the head changed after the assessment, and the diff ids of the two heads are not both
  known and equal (see "Diff ids").
- `conversation`: not `code`, and `last_conversation_at` is after the assessment. Commits and
  pushes are not conversation.
- `fresh`: none of the above.

An assessment with `imported` set came from a one-time import of an older triage file and has no
`head_sha`. For it, `code` is true if `last_push_at` is after the assessment time, so a merge of the
base branch does not make it stale.

### Tier

`triage worklist` gives the depth that each stale open PR needs. It skips PRs in the merge queue.

- `status`: drafts and bot PRs.
- `deep`: ready PRs with `mech_waiting = maintainer`, and PRs for which the user requested a deep pass.
- `light`: other ready PRs.

A PR with `stale = conversation` and a current `reviewed` or `deep` assessment keeps its findings;
the worklist marks it `conversation_only` so the skill updates the status fields and does not
review the code again.

### Review

The triage pass reads many PRs and does not run code. For one PR that needs more, the expanded row
has "Copy review prompt". The prompt names `.claude/skills/pr-review/SKILL.md` by absolute path and
the PR, for a Claude Code session that the user starts. That session reviews the PR as an adversary,
can build and run its code in a workspace of its own, and submits an assessment with depth
`reviewed`. A later triage pass keeps it while the code does not change.

## User state

One row for each PR: `note`, `pinned`, `override_classification`, `override_waiting_on` (same shape
as `waiting_on`), `snoozed_until` (date), `snooze_until_change` (bool), `deep_requested` (bool).
A PR is snoozed until the end of the `snoozed_until` date in local time. Sync clears a snooze when
that date has passed on the local clock, as the UI computes it, or when `snooze_until_change` is set and the head or `last_human_activity_at` differs from
its value when the snooze was set. `triage submit` clears `deep_requested` when it stores a `deep` assessment.
The effective classification and waiting-on are the override if set, else the assessment. The row
keeps both, so the UI can show that the LLM disagrees with an override.

## CLI

| Command | Function |
| --- | --- |
| `triage serve [--port N]` | Start the server and print the URL. |
| `triage sync [SLUG]` | Sync one repository or all. |
| `triage worklist [SLUG] [--all]` | JSON list of PRs to assess: number, title, author, areas, tier, stale reason, `conversation_only`, LOC, head SHA. `--all` includes fresh PRs. |
| `triage context SLUG N...` | JSON for each PR: facts, body, conversation (reviews, comments, inline threads; each item has a role: `maintainer`, `reviewer`, `bot` or `other`), failed checks, user note, current assessment, and `read_at`, the time of the read. One batched query. A PR that GitHub no longer has gets an `error` field instead of the GitHub parts. |
| `triage fetch SLUG N...` | Fetch the PR heads and their base branches into the checkout as `refs/triage/pr-N` and `refs/triage/base-<branch>`, in one `git fetch` that writes no other ref. Prints the diff command for each PR. |
| `triage submit FILE...` | Validate and store assessments. |
| `triage schema` | Print the assessment JSON Schema. |

## HTTP API

All bodies are JSON. `{slug}` is `owner/name`. Requests with a host name other than `127.0.0.1` or
`localhost` get 400. A POST, PATCH or PUT body with a Content-Type other than `application/json` gets
415; invalid JSON gets 400. API errors have the body `{error}`.

- `GET /api/meta` → `{me, root, repos: [Repo], sync, warm, rate_limits}`.
  - A `Repo` is `{slug, last_sync_at, syncing, last_error, last_run, permissions}`. `last_error`
    is the error of the last sync, or null. `last_run` is `{seconds, cost}` of the last sync since
    the server started (`cost` is the GraphQL cost), or null. `permissions` is `{login: level}` for
    the collaborators of the repository.
  - `sync` is the current step of the sync, `{repo, step, done, total, started_at}`, or null.
    `step` is a short text for the user. `done` and `total` count the items of the step, or are
    null if the step has no count. `started_at` is the start of the sync.
  - `warm` is the progress of the panel fill, `{done, total}` in PRs, or null if no fill runs.
    `total` is null until the fill knows it.
  - `rate_limits` is `{core, graphql}`, each `{limit, remaining, used, reset}` (`reset` in epoch
    seconds); or `{error}` if the last read failed; or null before the first read.
- `GET /api/rows` → `{rows: [Row]}`: all stored PRs of all repositories. The client sorts, groups, filters and searches.
- `GET /api/history/{slug}/{number}` → `{assessments: [Assessment]}`, newest first.
- `PATCH /api/user-state/{slug}/{number}` with the changed fields of the user state → the new `Row`.
  Null clears an override or `snoozed_until`. `snoozed_until` is `YYYY-MM-DD`.
- `POST /api/sync` with `{slug?}` → starts a sync in the background; without `slug`, of all
  repositories. One sync runs at a time; a second request gets 409. `GET /api/meta` reports progress.
- `GET /api/views` → `{views: [{name, state}]}`; `PUT /api/views/{name}` with `{state}`; `DELETE /api/views/{name}`. `{name}` is URL-encoded. `state` is opaque to the server.
- `GET /api/layout` → `{layout}`, the global column layout, or null; `PUT /api/layout` with
  `{layout}` → `{layout}`. `layout` is an object that is opaque to the server.
- `GET /api/diff/{slug}/{number}` → `{head, merge_base, files: [File]}`: the diff from the merge base
  of the base branch and the PR head to the PR head, read from the checkout. The server fetches into
  `refs/triage/*` first if the checkout does not have the head. A `File` is
  `{path, old_path, status, class, binary, hunks, new_lines}`; `status` is `added`, `deleted`,
  `modified` or `renamed`, `class` is `source`, `test` or `generated`, and `new_lines` is the line
  count of the new file (null if the diff has no text of it). A hunk is `{header, lines}`, and a
  line is `[kind, old line, new line, text]` with the kind ` `, `+`, `-` or `\`. `text` is a string,
  or `[[class, text]]` tokens with a syntax class from Pygments: `c` comment, `k` keyword, `s`
  string, `n` number or constant, `f` function, `t` type, or empty. A repository without a checkout
  gets 409.
- `GET /api/discussion/{slug}/{number}` →
  `{read_at, author, role, avatar, created_at, html, items, older}`, read from GitHub. `html` is the
  description as GitHub renders it. `items` are in time order, each with `kind`, `at`, `author`,
  `role` and `avatar`: a `comment` or a `review` (with `state`) has `html` and `url`; a `thread`
  (inline review comments) has `path`, `line`, `side` (`LEFT` or `RIGHT`), `resolved`, `outdated`,
  `hunk` and `comments`; an `event` (a commit, a force push, a label, and so on) has `text`. `older`
  counts the items of each connection after the newest 100, which are not read.
- The server stores the two responses above in the table `panel_cache`, as gzip JSON with a stamp:
  the head commit, the base branch and the path classes for the diff, `updated_at` for the discussion. A request
  gets the stored response if its stamp agrees with the row of the PR; `?fresh=1` builds it again.
  So the discussion is as old as the last sync, like the table, until the user reads it again.
  `triage serve` fills the store for the open PRs in the background at its start and after each
  sync. The first fill reads one discussion for each open PR, at a GraphQL cost of 1 each.
- `POST /api/assignee/{slug}/{number}` with `{login, assigned}` → the new row. It assigns the user to
  the PR on GitHub, or removes the user, and stores the assignees that GitHub returns. It gives 422
  if GitHub has no such user, or if GitHub does not assign the user (GitHub drops, with no error, a
  user that it cannot assign to the PR).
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
  "head_sha": "...", "base_ref": "trunk", "last_push_at": "...",
  "labels": ["area: naga"], "label_colors": {"area: naga": "0e8a16"}, "areas": ["naga", "vulkan"],
  "assignees": ["cwfitzgerald"], "review_requests": ["cwfitzgerald"],
  "approvals": [{"login": "x", "counts": true}], "changes_requested": ["y"], "review_decision": "REVIEW_REQUIRED",
  "loc": {"source": {"add": 10, "del": 2}, "test": {"add": 30, "del": 0}, "generated": {"add": 400, "del": 12}},
  "files_changed": 7,
  "mergeable": "conflicting", "conflict_kind": "trivial", "conflict_files": ["CHANGELOG.md"],
  "ci": {"state": "red", "failed": 2},
  "agent_disclosure": "assisted",
  "wait_since": "...", "wait_rule": "author_acted", "mech_waiting": "maintainer",
  "stale": "fresh",
  "assessment": { "...the current Assessment, plus": "", "assessed_at": "...", "imported": false },
  "user": {"note": "", "pinned": false, "override_classification": null, "override_waiting_on": null,
           "snoozed_until": null, "snooze_until_change": false, "deep_requested": false}
}
```

Times are ISO 8601 in UTC. `mergeable` is `mergeable`, `conflicting` or `unknown`. `assessment` is
null for a PR with none. An Assessment in a Row or in the history holds all submitted fields, with
`head_sha` (null if imported), `assessed_at` and `imported`.

## Frontend

A full-page table with no outer padding. The header row and the toolbar stay in place when the
page scrolls. The table has a minimum width; on a narrow screen it scrolls to the right.

- **Columns.** Pin, number, title, author, author type, LOC, test LOC, generated LOC, waiting on, wait (days),
  assignees, assigned, work left (the class), assessment depth, impact, review cost (the review effort), next action,
  areas, CI, merge, approvals, agent disclosure, stale, opened, updated, state, labels, repo, closed.
  Each column has a width; a filler column takes the free width, and a wider table scrolls to the
  right. A dropdown shows and hides columns. Impact shows `Critical` for a PR with `serious_fix`.
  Assessment depth is a meter of four bars: one for `status`, two for `light`, three for `deep`,
  four for `reviewed`, none with no assessment. Its color is the staleness, as in the stale column:
  the text color when fresh, orange when `code`, gray when `conversation`. The hover text names
  the depth, the model, the age and the staleness.
- **Sticky columns.** Pin, number and title stay at the left when the table scrolls sideways, while
  they lead the shown columns and the window is at least 900 px wide.
- **Compact forms.** Below a width that is set for each column, a chip column shows a short form
  (one or two letters for most) and a people column shows pictures only. Two people or more always show
  as pictures.
- **Hover.** A cut cell or header shows in full on hover, over the cells to its right. The next
  action shows as a wrapped card.
- **Side panel.** Two buttons at the right of the title cell open a panel at the right for that
  PR, at the discussion or at the diff. The table keeps the rest of the width and still scrolls to
  its last column. The panel edge drags to change the width. Escape closes it. The panel reads both
  tabs when it opens; the tabs of the PR before stay in view until the new ones are ready. The
  header has the assignees, a link to GitHub and a button that reads both tabs again.
  - **Discussion.** The description, comments, reviews and inline threads as cards, oldest first.
    Resolved and outdated threads and bot comments start closed. Minimized comments do not show. A
    checkbox adds the other timeline events.
  - **Diff.** A tree of the changed files, and each file as a diff with syntax colors. Three
    filters (source, generated, test) select file classes; with none selected, all files show.
    `Split` shows the old and the new file side by side, and `Wrap` wraps long lines; the browser
    keeps the two options. The rows between two hunks are hidden behind a row with buttons that show
    20 of them or all. The rows of a file are in chunks of 100, and only the chunks near the view
    have elements. An inline thread shows as a button with the picture of its first author at the
    right of its line, and opens as a box over the code. A thread on a line that the diff does not
    show, or that is outdated, has its button in the head of the file.
- **Assignee picker.** The assignees in a table row and in the panel header are a button. It opens
  a box with a text search. The box lists the assigned people, then the people with triage
  permission or more, and then the typed text as a login, so that any user can be assigned. A click
  on a person only marks the change. A second click on the assignees, or Enter in the empty search
  field, closes the box and makes the marked changes on GitHub. Enter with text in the field marks
  the first person in the list. The row shows the new assignees at once; if GitHub refuses a
  change, the row goes back to the assignees that the server has and the toolbar shows the error.
  Escape, or a click outside the box, closes it with no change.
- **Sort.** Click a header; shift-click adds a second key.
- **Group.** By any column with discrete values. Group headers show a count and can collapse.
- **Search and filter.** A text search over number, title, author, labels, summary and next action.
  A PR URL, `owner/repo#N` or `#N` matches only that PR, and finds it through filters and toggles.
  Filters for each discrete column. Toggles for drafts, bots, the PRs of the user, merge queue,
  snoozed and closed PRs; the last three are off by default.
- **Views.** A named view holds sort, group, filters, search and visible columns. The column
  layout (order and widths) is global and is not part of a view; the server stores it. A column that
  the stored layout does not have goes after the column before it in the column list. The current state
  is also in the URL. Built-in views: All, Waiting on me, Quick wins, Serious fixes, Long waits,
  Waiting on author, Unowned, Drafts, Mine, Needs assessment, Recently closed. Quick wins holds
  PRs of other authors with class `ready` or `mechanical` that wait on a maintainer, with a review
  effort below `large` and no code change after the assessment.
- **Row.** The number and the title link to the PR on GitHub in a new tab. A click on the rest of
  the row opens the expanded area: summary, discussion (markdown), findings, related PRs, facts
  that have no column, the assessment history, and the user controls (note, overrides, snooze, pin,
  request deep pass).
- **Sync.** A button starts a sync. While the sync runs, the button is a progress bar: it shows the
  step, and a fill for the done part of the step, or a moving fill if the step has no count. A click
  during a sync does nothing. While the panel fill runs, a thin line at the bottom of the button
  shows its progress. Next to the button are the age of the oldest last sync and the repositories
  whose last sync failed. Hover or keyboard focus on the button shows a card with the last sync of
  each repository (time, duration, GraphQL cost, error), the current step, the panel fill and the
  rate limits. The card updates while it is open.

Text from GitHub and from the LLM is untrusted. The frontend escapes it, and sanitizes rendered markdown.
