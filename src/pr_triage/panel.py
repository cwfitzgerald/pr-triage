"""The stored responses of the side panel: the diff and the discussion of each PR.

A response is gzip JSON with a stamp of the PR state that it is for. The server fills the store
for the open PRs in the background, so that the panel opens with no wait.
"""

import gzip
import hashlib
import json
import sqlite3
import subprocess
import threading
import traceback

from . import db, diff, discussion, github
from .config import Config, Repo

VERSION = 5
"""Changes when the shape of a stored response changes."""

KINDS = ("diff", "discussion")

# Request threads share one connection, so one thread at a time uses the store.
LOCK = threading.Lock()


def stamp(kind: str, repo: Repo, row: dict) -> str:
    """Return the text that changes when the stored response of `row` is out of date."""
    if kind == "diff":
        paths = json.dumps([repo.generated_paths, repo.test_paths]).encode()
        paths = hashlib.sha1(paths).hexdigest()[:8]
        base = row["base_ref"]
        if repo.checkout and row.get("base_sha"):
            try:
                base = diff.merge_base(repo.checkout, row["base_sha"], row["head_sha"])
            except subprocess.CalledProcessError:
                # The checkout lacks a commit. git does not fetch it, and the cache miss lets
                # pr_range fetch it.
                base = row["base_sha"]
        return f"{VERSION} {row['head_sha']} {base} {paths}"
    return f"{VERSION} {row['updated_at']}"


def response(
    kind: str, client: github.Client, conn: sqlite3.Connection, repo: Repo, row: dict, fresh=False
) -> bytes | None:
    """Return the gzip JSON response of `kind` for the PR, or None if GitHub has no such PR.

    `fresh` builds the response again even if the store has it.
    """
    key = (kind, repo.slug, row["number"])
    want = stamp(kind, repo, row)
    if not fresh:
        with LOCK:
            found = conn.execute(
                "SELECT body FROM panel_cache"
                " WHERE kind = ? AND repo = ? AND number = ? AND stamp = ?",
                (*key, want),
            ).fetchone()
        if found:
            return found[0]
    if kind == "diff":
        out = diff.pr_diff(
            repo, row["number"], row["base_ref"], row["head_sha"], row.get("base_sha")
        )
    else:
        out = discussion.read(client, conn, repo, row["number"])
    if out is None:
        return None
    body = gzip.compress(json.dumps(out, separators=(",", ":")).encode(), 6)
    with LOCK, conn:
        conn.execute(
            "INSERT OR REPLACE INTO panel_cache VALUES (?, ?, ?, ?, ?)", (*key, want, body)
        )
    return body


def warm(config: Config, repos: list[Repo], progress=lambda done, total: None) -> None:
    """Store the responses that the open PRs of `repos` do not have yet. Errors are printed.

    Removes the responses of the PRs that are not open. `progress` gets the count of PRs done.
    """
    client = github.Client(github.token(config.root))
    conn = db.connect(config.db_path)
    todo = [(repo, [r for r in db.rows(conn, repo.slug) if r["state"] == "open"]) for repo in repos]
    total, done = sum(len(rows) for _, rows in todo), 0
    progress(done, total)
    for repo, rows in todo:
        with conn:
            conn.execute(
                "DELETE FROM panel_cache WHERE repo = ? AND number NOT IN"
                " (SELECT value FROM json_each(?))",
                (repo.slug, json.dumps([r["number"] for r in rows])),
            )
        for row in rows:
            for kind in KINDS:
                if kind == "diff" and repo.checkout is None:
                    continue
                try:
                    response(kind, client, conn, repo, row)
                except Exception:
                    print(f"panel cache: {kind} of {repo.slug}#{row['number']} failed")
                    traceback.print_exc()
            done += 1
            progress(done, total)
    conn.close()
