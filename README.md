# pr-triage

A local database of the open pull requests of GitHub repositories, with a table UI.
See `DESIGN.md` for the data model, the commands and the HTTP API.

## Run

You need [uv](https://docs.astral.sh/uv/) and a GitHub token. The token comes from `GH_TOKEN`,
then `GITHUB_TOKEN`, then `gh auth token`.

```sh
uv run triage sync            # read all repositories in triage.toml from GitHub
uv run triage serve           # start the UI at http://127.0.0.1:8765
```

`triage.toml` holds the repositories and the path rules. The database is `var/triage.db`.
`uv run triage --help` lists the commands.

## Use from other devices

The server accepts only local connections. To use it from your other devices, put
[Tailscale Serve](https://tailscale.com/kb/1312/serve) in front of it. It gives the UI an HTTPS
address on your tailnet only:

```sh
tailscale serve --bg 8765
uv run triage serve --allow-host <machine>.<tailnet>.ts.net
```

Tailscale Serve sends the host name of the browser to the server, so the server must accept that
name. `tailscale serve status` shows the name. Do not use `tailscale funnel`: the server has no
authentication.

## Sync between machines

Your notes, snoozes, views, assessments, AI reviews and drafts can go to a private DigitalOcean
Space, so that each of your machines shows them. The machines can run at the same time, for
example a server that runs all the time and a work machine. GitHub facts stay on each machine:
each one runs its own sync.

1. Make the Space `cwfitzgerald-pr-triage-database` in `nyc3`, as `triage.local.toml.tpl` names
   it. Turn on its versioning with a full-access key, then delete that key.
2. Make a key with read, write and delete access to this bucket only. Put its two parts in
   1Password, as `triage.local.toml.tpl` names them.
3. With the 1Password CLI signed in:

   ```sh
   op inject -i triage.local.toml.tpl -o triage.local.toml
   chmod 600 triage.local.toml
   uv run triage store           # merge with the store and put the local data
   ```

The server then merges with the store and puts your changes at its start, before and after each
sync, and each minute. A local value that loses to a newer one from another machine goes to
`var/store-lost.jsonl`. Without `triage.local.toml`, nothing goes to the store.

## Triage pass

`uv run triage assess`, or **Assess** in the UI, asks Claude for a short assessment of each open
PR that is new or changed since its last assessment: who must act, whether the change is trivial
or a serious fix, and what blocks it. It runs one `claude -p` process for each PR, with no tools,
on your Claude plan. `uv run triage assess --dry-run` shows the inputs and runs no model.

## Review a PR with AI

Open **Diff** and select **Start AI review…**. Choose a model and a thinking level. The first
review defaults to GPT-6 Astra at Medium; later reviews start with your last choice. While a
run is active, the AI panel shows its elapsed time. A review covers the full PR
even when you have selected a single commit.

**Astra** and **Sol** use the signed-in Codex CLI. **Opus** and **Fable** use the signed-in
Claude CLI. Each PR gets a workspace under `.worktrees/triage-pr-<number>` in the
configured checkout. The app creates a colocated jj workspace if the checkout uses jj
and a detached Git worktree otherwise. Reviews and follow-ups reuse that directory.
Before each review the app resets that directory to the PR head and removes untracked
files. Each CLI runs in its auto mode, as in an
interactive session: Claude with `--permission-mode auto` and no sandbox, Codex with
`--approve-for-me`. The review builds and runs tests when it needs to, GPU tests included, and
can use the network. Builds go to `var/review/<owner>-<name>/target`, which all PRs of a
repository share. The review prompt includes the stored GitHub conversation and the CI state
of the head. It also includes the `AGENTS.md` (or else `CLAUDE.md`) of the base branch, so a
PR cannot change its own review rules. Claude also gets your own `~/.claude/CLAUDE.md`; Codex
loads `~/.codex/AGENTS.md` itself.

A failed or stopped review shows a line at the top of the AI panel with **Start again**.
Select **AI review** in the PR table to return to the conversation. Use the history menu
to switch between reviews and standalone chat. **New AI review…** starts a separate review.
Follow-ups and queued replies resume the selected review’s CLI session with its model and
thinking level. Standalone questions share a session for the same PR revision.

**Delete…** asks for confirmation and removes the selected review, its replies and drafts
from the app. GitHub and the CLI session files stay unchanged.

Each CLI stores its own session history on the server. Stopping a reply can leave the
question in that session, so the next follow-up tells the model to ignore it. For reviews
created before session storage, the first follow-up starts a session with the saved findings
and replies. Reviews without a recorded model use Astra at Medium.

Open a numbered finding in the diff or read the private threads in **Discussion**.
Select **Reply…** on a finding or a GitHub comment, **+** on a line of code, or **Ask AI…**
on a line that has no **+**. Drag **+** to select several lines. Comments go to your GitHub
review by default. Choose **Queue for AI** to collect replies for the selected conversation.
A reply to an AI thread or a finding, and **Ask AI…**, start with the AI queue.
You can also select findings with the checkboxes. Add instructions for the whole queue
and click **Send** or press Cmd/Ctrl+Enter. Enter starts a new line.
A sent message leaves the composer. If the turn fails or you stop it, select
**Restore to composer** to put its message and queue back.

The model answers in each thread. Click **Responded to #3** in the chat to open that
answer. General feedback appears at the top of the AI panel and in the **AI review** (or
**AI chat**) card of **Discussion**, which starts closed.

Select **Send and draft comments** to send the queue and request private drafts. Select
**Check drafts** to read and edit them. You control how each comment reaches GitHub.
**Discard** on a draft and the removal of a queued reply with text ask for confirmation.

- **Add to review** saves an inline comment in your pending GitHub review. **Add to review
  summary** appends a general comment to the local review summary. Select **Review** to check
  and submit them.
- **Post comment…** opens a preview. Select **Post comment** to publish that comment.
  If you change the text, check the new preview before posting.

Expand **Activity** to inspect the prompt, commands and output. Drag the left edge of the
review panel to resize it. Double-click the edge to reset its width. The app stores the
transcript in SQLite. The CLIs get no `GH_*`, `GITHUB_*` or cargo registry variables from
the app, and the prompt tells the review not to write to GitHub. The auto mode of each CLI
decides which commands run. Code of the PR, such as build scripts and tests, runs as you.

## License

MIT, Apache-2.0 or Zlib, at your option. See `LICENSE.MIT`, `LICENSE.APACHE` and `LICENSE.ZLIB`.
The files in `web/vendor/` have their own licenses; see `web/vendor/README.md`.
