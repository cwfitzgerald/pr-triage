"""The triage pass: one `claude -p` process for each PR, on an input document that the app builds.

The document holds the facts, the body, the conversation and the diff of one PR, cut to fixed
limits. The output goes through `assess.validate` and into `assessments`. See DESIGN.md,
"Assessments".
"""

import hashlib
import json
import re
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from concurrent import futures
from pathlib import Path

from . import assess, checkout, codex, context, db, facts
from .config import Config, Repo
from .github import Client

PROMPT = (Path(__file__).parent / "triage_prompt.md").read_text().strip()
MODEL = "claude-sonnet-5-5"
EFFORT = "medium"

# Limits of the input, in characters.
BODY_LIMIT = 6000
HUMAN_LIMIT = 2000
BOT_LIMIT = 300
OPEN_THREAD_LIMIT = 1000
CONVERSATION_LIMIT = 30000
DIFF_BUDGET = 60000
# The paths of `diff.omitted` and of `merge.conflict_files` in the document. A count gives all.
PATH_LIMIT = 50
# The length of the schema errors in the reason of a failure.
ERRORS_LIMIT = 300
# The PRs of one GraphQL read of the conversations.
READ_BATCH = 10
# CLI errors in a row that stop the run, such as for a usage limit or a lost login.
MAX_CLI_ERRORS = 3

DIFF_ARGS = ["--no-color", "--no-ext-diff", "--no-textconv", "--submodule=short", "-M"]
DIFF_ARGS += ["--function-context", "--src-prefix=a/", "--dst-prefix=b/"]
CLASS_ORDER = {"source": 0, "test": 1, "generated": 2}
# A path in C-style quotes, as git writes a path with a quote, a backslash or a control character.
QUOTED = r'"(?:[^"\\]|\\.)*"'
# The escapes of the C-style quotes, other than `\ooo`. Other characters stand for themselves.
ESCAPES = {
    b"a": b"\a",
    b"b": b"\b",
    b"t": b"\t",
    b"n": b"\n",
    b"v": b"\v",
    b"f": b"\f",
    b"r": b"\r",
}


def cut_conversation(conv: dict) -> dict:
    """Apply the limits of the pass to the output of `context.conversation()`.

    Over `CONVERSATION_LIMIT`, drop the oldest timeline items, then the oldest comments of open
    threads, and count them in `omitted`.
    """
    for item in conv["timeline"]:
        item["body"] = context.clip(
            item["body"], BOT_LIMIT if item["role"] == "bot" else HUMAN_LIMIT
        )
    threads = []
    for t in conv["threads"]:
        if t["resolved"] or t["outdated"]:
            comments = t["comments"]
            threads.append(
                {
                    "path": t["path"],
                    "resolved": t["resolved"],
                    "outdated": t["outdated"],
                    "comment_count": len(comments) + t["more_comments"],
                    "last_author": comments[-1]["author"] if comments else None,
                }
            )
        else:
            for c in t["comments"]:
                c["body"] = context.clip(c["body"], OPEN_THREAD_LIMIT)
            threads.append(t)
    conv["threads"] = threads
    omitted = conv["omitted"]
    while len(json.dumps(conv, ensure_ascii=False)) > CONVERSATION_LIMIT and conv["timeline"]:
        conv["timeline"].pop(0)
        omitted["dropped_timeline_items"] = omitted.get("dropped_timeline_items", 0) + 1
    while len(json.dumps(conv, ensure_ascii=False)) > CONVERSATION_LIMIT:
        open_threads = [t for t in threads if t.get("comments")]
        if not open_threads:
            break
        min(open_threads, key=lambda t: t["comments"][0]["at"])["comments"].pop(0)
        omitted["dropped_thread_comments"] = omitted.get("dropped_thread_comments", 0) + 1
    return conv


def unquote(text: str) -> str:
    """Return a path of a diff header with the C-style quotes of git removed, if it has them."""
    if not re.fullmatch(QUOTED, text):
        return text

    def escape(m: re.Match) -> bytes:
        e = m[1]
        return bytes([int(e, 8)]) if len(e) == 3 else ESCAPES.get(e, e)

    return re.sub(rb"\\([0-3][0-7]{2}|.)", escape, text[1:-1].encode()).decode(errors="replace")


def _path(head: str) -> str | None:
    """Return the new path from the header lines of one file of `git diff`, or None."""
    for line, prefix in ((r"\+\+\+ ", "b/"), ("rename to ", ""), ("--- ", "a/")):
        if m := re.search(f"^{line}(.*)$", head, re.MULTILINE):
            # Git ends the path with a tab if it holds a space.
            path = unquote(m[1].removesuffix("\t"))
            if path.startswith(prefix):
                return path.removeprefix(prefix)
    # With no quotes and no rename, the two paths are the same, also if they hold " b/".
    if m := re.match(r"diff --git a/(.*) b/\1$", head, re.MULTILINE):
        return m[1]
    if m := re.match(rf"diff --git (?:{QUOTED}|a/.*?) ({QUOTED}|b/.*)$", head, re.MULTILINE):
        path = unquote(m[1])
        if path.startswith("b/"):
            return path.removeprefix("b/")
    return None


def split_diff(text: str) -> list[dict]:
    """Split the output of `git diff` into files: `{path, patch, why, add, del}`.

    `why` is `binary`, `unparsed` for headers with no path (then `path` is the first line), or
    None.
    """
    files = []
    for patch in re.split(r"^(?=diff --git )", text, flags=re.MULTILINE):
        if not patch.startswith("diff --git "):
            continue
        head, _, hunks = patch.partition("\n@@")
        path, why = _path(head), None
        if path is None:
            path, why = patch.partition("\n")[0][:300], "unparsed"
        elif re.search(r"^Binary files .* differ$", head, re.MULTILINE):
            why = "binary"
        add = delete = 0
        for line in hunks.splitlines():
            add += line.startswith("+")
            delete += line.startswith("-")
        files.append({"path": path, "patch": patch, "why": why, "add": add, "del": delete})
    return files


def build_diff(repo: Repo, base: str, head: str) -> dict:
    """Return the diff of the PR from the merge base, as whole files in `DIFF_BUDGET`.

    Source files come first, then test and generated files. A file that does not fit, a binary
    file and a file with headers that do not parse go to `omitted`.
    """
    if None in checkout.resolve(repo.checkout, [base, head]).values():
        return {"complete": False, "error": "the checkout lacks the synced commits"}
    try:
        out = checkout.run_git(
            repo.checkout,
            *["-c", "core.quotePath=false", "diff", *DIFF_ARGS, f"{base}...{head}"],
            lazy_fetch=True,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        return {"complete": False, "error": e.stderr.decode(errors="replace").strip()[-300:]}
    files = split_diff(out.stdout.decode(errors="replace"))
    for f in files:
        f["class"] = facts.file_class(repo, f["path"])
    files.sort(key=lambda f: (CLASS_ORDER[f["class"]], f["path"]))
    kept, omitted, used = [], [], 0
    for f in files:
        counts = {"path": f["path"], "class": f["class"], "add": f["add"], "del": f["del"]}
        if f["why"]:
            omitted.append(counts | {"why": f["why"]})
        elif used + len(f["patch"]) <= DIFF_BUDGET:
            used += len(f["patch"])
            kept.append({"path": f["path"], "class": f["class"], "patch": f["patch"]})
        else:
            omitted.append(counts | {"why": "budget"})
    return {"complete": not omitted, "files": kept, "omitted": omitted}


def document(repo: Repo, read: dict, diff: dict) -> dict:
    """Return the input document of one PR from its `context.build()` item and its diff."""
    row = read["facts"]
    conflicts = row.get("conflict_files", [])
    actor = {"login": row["author"], "__typename": "Bot" if row["author_is_bot"] else "User"}
    kind = row["mech_waiting"]
    pr = {
        "number": row["number"],
        "title": row["title"],
        "author": row["author"],
        "author_role": context.who(repo, actor, (row["author_association"] or "").upper())["role"],
        "draft": row["is_draft"],
        "base_ref": row["base_ref"],
        "created_at": row["created_at"],
        "labels": row["labels"],
        "areas": row["areas"],
        "loc": row["loc"],
        "ci": {"state": row["ci"]["state"], "failed": [c["name"] for c in read["failed_checks"]]},
        "merge": {
            "mergeable": row["mergeable"],
            "conflict_kind": row.get("conflict_kind"),
            "conflict_files": conflicts[:PATH_LIMIT],
            "conflict_file_count": len(conflicts),
        },
        "review_decision": row["review_decision"],
        "approvals": [{"login": a["login"], "counts": a["counts"]} for a in row["approvals"]],
        "changes_requested": row["changes_requested"],
        "review_requests": row["review_requests"],
        "assignees": row["assignees"],
        "events_wait": {
            "kind": kind,
            "rule": row["wait_rule"],
            "since": ((row.get("wait_starts") or {}).get(kind) or {}).get("since"),
        },
    }
    if "omitted" in diff:
        omitted = diff["omitted"]
        diff = diff | {"omitted": omitted[:PATH_LIMIT], "omitted_count": len(omitted)}
    return {
        "pr": pr,
        "body": context.clip(read["body"], BODY_LIMIT),
        "conversation": cut_conversation(read["conversation"]),
        "diff": diff,
    }


def fixed_prompt(cfg: Config, repo: Repo) -> str:
    """Return the prompt and the guidance file of the repository."""
    if not repo.guidance:
        return PROMPT
    guidance = (cfg.root / "guidance" / repo.guidance).read_text().strip()
    return f"{PROMPT}\n\n## Repository guidance\n\n{guidance}"


def system_prompt(fixed: str, note: str) -> str:
    """Return `fixed`, and the note of the maintainer about the PR if it has one."""
    if not note.strip():
        return fixed
    return f"{fixed}\n\n## Note from the maintainer about this PR. Follow it.\n\n{note.strip()}"


def flags(value: dict) -> list[str]:
    """The flags of an assessment that the report and the Flags column show."""
    out = [k for k in ("trivial", "serious_fix", "injection") if value[k]["verdict"]]
    if value["close"]["kind"] != "none":
        out.append(f"{value['close']['kind']} by #{value['close']['by']}")
    return out


class _Tracker:
    """The state of each candidate of a run, which `progress` follows.

    An item is `{repo, number, state, started_at, finished_at, reason}`. `state` is `queued`,
    `running`, `done`, `failed`, or `skipped` if the PR changed since sync. Model processes start
    in other threads, so a lock guards it.
    """

    def __init__(self, report: dict, progress: Callable[[dict], None], keys: list[tuple]):
        self.report = report
        self.progress = progress
        self.phase = None
        self.items = {
            (slug, n): {
                "repo": slug,
                "number": n,
                "state": "queued",
                "started_at": None,
                "finished_at": None,
                "reason": None,
            }
            for slug, n in keys
        }
        self.lock = threading.Lock()

    def step(self, phase: str) -> None:
        """Start a phase: `fetch`, `read` or `assess`."""
        with self.lock:
            self.phase = phase
            self._emit()

    def start(self, key: tuple) -> None:
        with self.lock:
            self.items[key] |= {"state": "running", "started_at": db.now(), "finished_at": None}
            self._emit()

    def finish(self, key: tuple, reason: str | None = None) -> None:
        """Mark the item done, or failed with `reason`."""
        with self.lock:
            state = "done" if reason is None else "failed"
            self.items[key] |= {"state": state, "finished_at": db.now(), "reason": reason}
            if reason is not None:
                self.report["failed"].append({"repo": key[0], "number": key[1], "reason": reason})
            self._emit()

    def skip(self, key: tuple) -> None:
        """Mark the item skipped: it changed since sync."""
        with self.lock:
            self.items[key] |= {"state": "skipped", "finished_at": db.now()}
            self.report["skipped"].append({"repo": key[0], "number": key[1]})
            self._emit()

    def _emit(self) -> None:
        items = [dict(i) for i in self.items.values()]
        self.progress(
            {
                "phase": self.phase,
                "done": sum(i["state"] not in ("queued", "running") for i in items),
                "total": len(items),
                "failed": sum(i["state"] == "failed" for i in items),
                "skipped": sum(i["state"] == "skipped" for i in items),
                "usage": dict(self.report["usage"]),
                "cost_usd": self.report["cost_usd"],
                "items": items,
            }
        )


def _prepare(cfg, conn, client, repo, rows, report, tracker, cancel) -> list[dict]:
    """Fetch the PR heads, read the conversations and build the documents of `rows`."""
    fetch_error = None
    tracker.step("fetch")
    if repo.checkout is None:
        fetch_error = "no checkout in triage.toml"
    elif not cancel.is_set():
        try:
            checkout.fetch(repo, {r["number"]: r["base_ref"] for r in rows})
        except subprocess.CalledProcessError as e:
            fetch_error = "git fetch failed: " + e.stderr.strip()[-300:]
    fixed = fixed_prompt(cfg, repo)
    out = []
    tracker.step("read")
    for i in range(0, len(rows), READ_BATCH):
        if cancel.is_set():
            report["stopped"] = "cancelled"
            break
        batch = rows[i : i + READ_BATCH]
        try:
            reads = context.build(client, conn, repo, [r["number"] for r in batch], strict=False)
        except Exception as e:  # noqa: BLE001 - a failed read fails the PRs of the batch.
            reads = [{"error": f"GitHub read failed: {e}"}] * len(batch)
        for row, read in zip(batch, reads, strict=True):
            if read.get("error") == context.CHANGED:
                tracker.skip((repo.slug, row["number"]))
                continue
            if "error" in read:
                tracker.finish((repo.slug, row["number"]), read["error"])
                continue
            if fetch_error:
                diff = {"complete": False, "error": fetch_error}
            else:
                diff = build_diff(repo, row["base_sha"], row["head_sha"])
            out.append(
                {
                    "repo": repo,
                    "row": row,
                    "read_at": read["read_at"],
                    "doc": document(repo, read, diff),
                    # With all omitted files: the document holds the first `PATH_LIMIT`.
                    "diff": diff,
                    "fixed": fixed,
                    "system": system_prompt(fixed, row["user"]["note"]),
                }
            )
    return out


def run(
    cfg: Config,
    conn: sqlite3.Connection,
    client: Client,
    selection: dict,
    cancel: threading.Event,
    progress: Callable[[dict], None] = lambda status: None,
    model: str = MODEL,
    dry_run: bool = False,
) -> dict:
    """Assess the candidates of `selection` and return the report of the run.

    `selection` is `{slug, numbers, stale, all, exclude}`. `numbers` selects only those open PRs of
    the repository `slug`, `stale` selects the kinds of staleness, and `exclude` lists the
    `{slug, number}` of PRs to leave out. `progress` gets the status of the run
    (see `_Tracker`) at each change. `cancel` stops the run; the PRs whose process stops are not
    stored.
    """
    report = {
        "assessed": 0,
        "failed": [],
        "skipped": [],
        "retried": 0,
        "cut": 0,
        "usage": {},
        "cost_usd": 0.0,
        "flags": [],
        "stopped": None,
        "started_at": db.now(),
        "finished_at": None,
    }
    numbers = set(selection.get("numbers") or ())
    stale = set(selection.get("stale") or db.STALE) | ({"fresh"} if selection.get("all") else set())
    exclude = {(e["slug"], e["number"]) for e in selection.get("exclude") or ()}
    selected = []
    for repo in cfg.select(selection.get("slug")):
        rows = db.candidates(conn, repo.slug, numbers, stale)
        selected.append((repo, [r for r in rows if (repo.slug, r["number"]) not in exclude]))
    keys = [(repo.slug, r["number"]) for repo, rows in selected for r in rows]
    tracker = _Tracker(report, progress, keys)
    items = []
    for repo, rows in selected:
        if rows:
            items += _prepare(cfg, conn, client, repo, rows, report, tracker, cancel)
    if dry_run:
        report["documents"] = [
            {
                "repo": it["repo"].slug,
                "number": it["row"]["number"],
                "chars": len(json.dumps(it["doc"], ensure_ascii=False)),
                "diff_complete": it["diff"]["complete"],
                "omitted": it["diff"].get("omitted", []),
                "error": it["diff"].get("error"),
            }
            for it in items
        ]
        return report
    known = {
        slug: {n for (n,) in conn.execute("SELECT number FROM prs WHERE repo = ?", (slug,))}
        for slug in {it["repo"].slug for it in items}
    }
    halt = threading.Event()
    cli_errors = 0
    tracker.step("assess")
    with futures.ThreadPoolExecutor(cfg.model_processes) as pool:

        def submit(it, attempt):
            key = (it["repo"].slug, it["row"]["number"])
            args = (it["system"], it["doc"], assess.SCHEMA, model, EFFORT, halt)
            future = pool.submit(codex.assess, *args, lambda: tracker.start(key))
            return future, (it, key, attempt)

        pending = dict(submit(it, 1) for it in items)
        try:
            while pending:
                try:
                    finished, _ = futures.wait(pending, 0.5, futures.FIRST_COMPLETED)
                except KeyboardInterrupt:
                    cancel.set()
                    continue
                if cancel.is_set() and not halt.is_set():
                    report["stopped"] = "cancelled"
                    halt.set()
                # In the order of submission, so that "in a row" has a meaning.
                for future in [f for f in pending if f in finished]:
                    it, key, attempt = pending.pop(future)
                    row = it["row"]
                    try:
                        raw, usage, model_used, cost, duration = future.result()
                    except codex.Cancelled:
                        continue
                    except FileNotFoundError:
                        if not halt.is_set():
                            report["stopped"] = "claude is not installed or not on PATH"
                            halt.set()
                        continue
                    except codex.CodexError as e:
                        if halt.is_set():
                            continue
                        tracker.finish(key, f"CLI error: {e}")
                        # A task error is of this PR only: the CLI works.
                        cli_errors = 0 if isinstance(e, codex.TaskError) else cli_errors + 1
                        if cli_errors >= MAX_CLI_ERRORS:
                            report["stopped"] = f"{MAX_CLI_ERRORS} CLI errors in a row"
                            halt.set()
                        continue
                    cli_errors = 0
                    for k, v in usage.items():
                        report["usage"][k] = report["usage"].get(k, 0) + v
                    report["cost_usd"] += cost or 0
                    value, errors, cuts = assess.validate(raw, it["doc"], row, known[row["repo"]])
                    if value is None:
                        if attempt == 1 and not halt.is_set():
                            report["retried"] += 1
                            pending.update([submit(it, 2)])
                        else:
                            reason = "; ".join(errors[:3])[:ERRORS_LIMIT]
                            tracker.finish(key, f"invalid output: {reason}")
                        continue
                    diff = it["diff"]
                    meta = {
                        "prompt": hashlib.sha256(it["fixed"].encode()).hexdigest()[:12],
                        "diff_complete": diff["complete"],
                        "diff_error": diff.get("error"),
                        "omitted": diff.get("omitted", []),
                        "retried": attempt > 1,
                        "cuts": cuts,
                        "usage": usage,
                        "cost_usd": cost,
                        "duration_ms": duration,
                    }
                    data = value | {"base_ref": row["base_ref"], "model": model_used, "meta": meta}
                    assess.store(
                        conn, row["repo"], row["number"], it["read_at"], row["head_sha"], data
                    )
                    conn.commit()
                    report["assessed"] += 1
                    report["cut"] += bool(cuts)
                    if found := flags(value):
                        report["flags"].append(
                            {"repo": row["repo"], "number": row["number"], "flags": found}
                        )
                    tracker.finish(key)
        except BaseException:
            # Stop the running processes before the pool waits for them.
            halt.set()
            raise
    report["finished_at"] = db.now()
    return report
