"""Sync of the user data with the store, a bucket of an S3 service (see DESIGN.md, Store).

The store holds one gzip JSON document for each PR with user data, one for the saved views, and
one events object for each AI turn that is not running. A cycle merges each changed document into
the local database, then puts each local document that differs from the stored one.
"""

import functools
import gzip
import hashlib
import json
import re
import sqlite3
from contextlib import AbstractContextManager, closing, nullcontext
from pathlib import Path

from . import db
from .config import Config, Store

# A change of the shape of a synced record changes the prefix (see DESIGN.md, Store).
PREFIX = "v1/"
VIEWS = PREFIX + "views.json.gz"
PR_KEY = re.compile(re.escape(PREFIX) + r"pr/([^/]+/[^/]+)/(\d+)\.json\.gz")
EVENTS = PREFIX + "events/"
# The ETag of a stored document that is not merged: it did not parse, or a running review held
# back its turns. The next cycle gets it again, and no cycle puts it before that.
UNMERGED = "unmerged"

# The errors of a stored object that does not parse or has another shape.
SHAPE_ERRORS = (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError)
# The columns of a turn that stay on one machine. `review_id` goes as the uid of the review.
LOCAL_TURN = ("id", "uid", "repo", "number", "review_id", "session_id", "prompt", "events")


@functools.cache
def client(store: Store):
    """Return an S3 client of the store. Requests fail in seconds with no network."""
    import boto3
    from botocore.config import Config as BotoConfig

    return boto3.client(
        "s3",
        endpoint_url=store.endpoint,
        region_name=store.region,
        aws_access_key_id=store.access_key,
        aws_secret_access_key=store.secret_key,
        config=BotoConfig(
            connect_timeout=5,
            read_timeout=10,
            retries={"max_attempts": 1},
            # Spaces does not support the default checksums of newer boto3 versions.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def pr_key(repo: str, number: int) -> str:
    return f"{PREFIX}pr/{repo}/{number}.json.gz"


def events_key(repo: str, number: int, uid: str) -> str:
    return f"{EVENTS}{repo}/{number}/{uid}.json.gz"


def encode(value) -> tuple[bytes, str]:
    """Return the gzip object of a JSON value and the SHA-256 of its canonical JSON."""
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return gzip.compress(text, mtime=0), hashlib.sha256(text).hexdigest()


def record(row: sqlite3.Row | None, skip=("repo", "number")) -> dict | None:
    return row and {k: v for k, v in dict(row).items() if k not in skip}


def put_row(conn: sqlite3.Connection, verb: str, table: str, values: dict) -> int:
    """Write a row with the columns of `values` that the table has. Return the count of rows."""
    known = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    cols = [c for c in values if c in known]
    return conn.execute(
        f"{verb} INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [values[c] for c in cols],
    ).rowcount


def wins(remote: dict, local: dict | None, at: str) -> bool:
    """True if the stored value replaces the local value: it is newer, or equal and different."""
    return local is None or remote[at] > local[at] or (remote[at] == local[at] and remote != local)


def pr_document(conn: sqlite3.Connection, repo: str, number: int) -> dict | None:
    """Return the document of a PR, or None if the PR has no synced data."""
    args = (repo, number)
    where = "WHERE repo = ? AND number = ?"
    state = conn.execute(f"SELECT * FROM user_state {where}", args).fetchone()
    assessments = {
        r["uid"]: record(r, ("id", "uid", "repo", "number"))
        for r in conn.execute(f"SELECT * FROM assessments {where}", args)
    }
    cols = [r[1] for r in conn.execute("PRAGMA table_info(agent_turns)")]
    cols = ", ".join(f"t.{c}" for c in cols if c not in LOCAL_TURN)
    turns = {
        r["uid"]: record(r, ("uid",))
        for r in conn.execute(
            f"SELECT t.uid, {cols}, (SELECT uid FROM agent_turns WHERE id = t.review_id) AS review"
            " FROM agent_turns AS t WHERE repo = ? AND number = ? AND status != 'running'",
            args,
        )
    }
    drafts = {
        r["key"]: {"at": r["at"], "data": r["data"]}
        for r in conn.execute(f"SELECT * FROM drafts {where}", args)
    }
    deleted = sorted(r[0] for r in conn.execute(f"SELECT uid FROM deleted_reviews {where}", args))
    if not (state or assessments or turns or drafts or deleted):
        return None
    return {
        "state": record(state),
        "assessments": assessments,
        "turns": turns,
        "drafts": drafts,
        "deleted": deleted,
    }


def views_document(conn: sqlite3.Connection) -> dict | None:
    views = {r["name"]: record(r, ("name",)) for r in conn.execute("SELECT * FROM views")}
    return {"views": views} if views else None


class Cycle:
    """One run of the sync with the store (see DESIGN.md, Store). `lock` guards the insert of AI
    turns; in the server it is `Reviews.lock`."""

    def __init__(self, conn, s3, bucket: str, lost: Path, lock: AbstractContextManager):
        self.conn, self.s3, self.bucket, self.lost_path, self.lock = conn, s3, bucket, lost, lock
        self.report = {"merged": 0, "put": 0, "deleted": 0, "lost": 0, "errors": [], "changed": 0}
        self.objects = {r["key"]: r for r in conn.execute("SELECT * FROM store_objects")}
        # The lines for `var/store-lost.jsonl` of the merge that runs. They go after its commit.
        self.lost: list[dict] = []

    def save(self, key: str, etag: str, digest: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO store_objects VALUES (?, ?, ?)", (key, etag, digest)
            )
        self.objects[key] = {"key": key, "etag": etag, "digest": digest}

    def delete(self, key: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=key)
        with self.conn:
            self.conn.execute("DELETE FROM store_objects WHERE key = ?", (key,))
        self.objects.pop(key, None)
        self.report["deleted"] += 1

    def get(self, key: str):
        """Return the body and the ETag of an object, or None if the store has no such object."""
        try:
            out = self.s3.get_object(Bucket=self.bucket, Key=key)
        except self.s3.exceptions.NoSuchKey:
            return None
        return out["Body"].read(), out["ETag"]

    def keep_lost(self) -> None:
        """Append the local values that the last merge replaced to `var/store-lost.jsonl`."""
        with self.lost_path.open("a") as f:
            for line in self.lost:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        self.report["lost"] += len(self.lost)
        self.lost.clear()

    def merge_value(self, table: str, where: dict, remote: dict, at: str) -> None:
        """Merge one value of user state, a view or a draft: the newer edit wins."""
        cond = " AND ".join(f"{k} = ?" for k in where)
        found = self.conn.execute(f"SELECT * FROM {table} WHERE {cond}", list(where.values()))
        local = record(found.fetchone(), tuple(where))
        if not wins(remote, local, at):
            return
        if local is not None and {**local, at: None} != {**remote, at: None}:
            self.lost.append(
                {"at": db.now(), "table": table, "key": list(where.values()), "row": local}
            )
        put_row(self.conn, "INSERT OR REPLACE", table, where | remote)

    def merge_pr(self, repo: str, number: int, doc: dict) -> bool:
        """Merge a PR document. Return False if a running review here held back its turns."""
        conn, args = self.conn, (repo, number)
        where = {"repo": repo, "number": number}
        local = {r[0] for r in conn.execute("SELECT uid FROM agent_turns")}
        gone = set(doc["deleted"]) | {
            r[0]
            for r in conn.execute(
                "SELECT uid FROM deleted_reviews WHERE repo = ? AND number = ?", args
            )
        }
        new = {
            uid: turn
            for uid, turn in doc["turns"].items()
            if uid not in local and uid not in gone and turn["review"] not in gone
        }
        # The events are read before the transaction, which holds the database.
        events = {}
        for uid in new:
            got = self.get(events_key(repo, number, uid))
            if got is None:
                self.report["errors"].append(f"no events object for turn {uid} of {repo}#{number}")
            events[uid] = (gzip.decompress(got[0]).decode(), got[1]) if got else ("[]", "")
        added = []
        with self.lock, conn:
            # The check of a running review and the inserts are in one write transaction.
            conn.execute("BEGIN IMMEDIATE")
            if doc["state"]:
                self.merge_value("user_state", where, doc["state"], "updated_at")
            for uid, rec in doc["assessments"].items():
                put_row(conn, "INSERT OR IGNORE", "assessments", rec | where | {"uid": uid})
            for key, rec in doc["drafts"].items():
                self.merge_value("drafts", where | {"key": key}, rec, "at")
            running = conn.execute(
                "SELECT 1 FROM agent_turns WHERE repo = ? AND number = ? AND status = 'running'",
                args,
            ).fetchone()
            if running:
                return False
            conn.executemany(
                "INSERT OR IGNORE INTO deleted_reviews VALUES (?, ?, ?)",
                [(uid, *args) for uid in doc["deleted"]],
            )
            for uid in doc["deleted"]:
                found = conn.execute("SELECT id FROM agent_turns WHERE uid = ?", (uid,)).fetchone()
                if found:
                    conn.execute(
                        "DELETE FROM agent_turns WHERE id = ?1 OR review_id = ?1", (found[0],)
                    )
            # Start turns first, so that each reply finds its review.
            for uid, turn in sorted(
                new.items(), key=lambda t: (bool(t[1]["review"]), t[1]["created_at"])
            ):
                review_id = None
                if turn["review"]:
                    found = conn.execute(
                        "SELECT id FROM agent_turns WHERE uid = ?", (turn["review"],)
                    ).fetchone()
                    if found is None:
                        continue
                    review_id = found[0]
                values = turn | where | {"uid": uid, "review_id": review_id, "prompt": ""}
                values |= {
                    "id": db.next_turn_id(conn),
                    "session_id": None,
                    "events": events[uid][0],
                }
                # Another process can import the same turn.
                if put_row(conn, "INSERT OR IGNORE", "agent_turns", values):
                    added.append(uid)
        # The events object of an imported turn is in the store; it is not put again.
        for uid in added:
            self.save(events_key(repo, number, uid), events[uid][1], "")
        return True

    def merge_views(self, doc: dict) -> bool:
        with self.conn:
            for name, rec in doc["views"].items():
                self.merge_value("views", {"name": name}, rec, "updated_at")
        return True

    def pull(self) -> set[str]:
        """List the store and merge each changed document. Return the keys in the store."""
        listed = {}
        for page in self.s3.get_paginator("list_objects").paginate(
            Bucket=self.bucket, Prefix=PREFIX
        ):
            listed |= {o["Key"]: o["ETag"] for o in page.get("Contents", [])}
        prs = {tuple(r) for r in self.conn.execute("SELECT repo, number FROM prs")}
        for key, etag in listed.items():
            m = PR_KEY.fullmatch(key)
            if not m and key != VIEWS:
                continue
            pr = m and (m[1], int(m[2]))
            if pr and pr not in prs:
                # Retention deleted the PR here; else a sync adds it later.
                if key in self.objects:
                    self.delete(key)
                continue
            row = self.objects.get(key)
            if row and row["etag"] == etag:
                continue
            got = self.get(key)
            if got is None:
                continue
            before = self.conn.total_changes
            try:
                doc = json.loads(gzip.decompress(got[0]))
                done = self.merge_pr(*pr, doc) if pr else self.merge_views(doc)
            # A document that does not parse or has another shape. Its transaction rolled back.
            except (*SHAPE_ERRORS, sqlite3.IntegrityError) as e:
                self.report["errors"].append(f"{key}: {type(e).__name__}: {e}")
                self.lost.clear()
                self.save(key, UNMERGED, "")
                continue
            self.keep_lost()
            self.report["changed"] += self.conn.total_changes - before
            self.report["merged"] += 1
            self.save(key, got[1] if done else UNMERGED, encode(doc)[1])
        return set(listed)

    def put(self, key: str, value) -> None:
        body, digest = encode(value)
        out = self.s3.put_object(Bucket=self.bucket, Key=key, Body=body)
        self.save(key, out["ETag"], digest)
        self.report["put"] += 1

    def push(self, listed: set[str]) -> None:
        """Put each local object that the store does not have. `listed` holds the keys in the
        store."""
        conn = self.conn

        def missing(key: str, digest: str | None = None) -> bool:
            row = self.objects.get(key)
            if row is None or key not in listed:
                return True
            return digest is not None and row["digest"] != digest

        # The events objects go before the documents, so that a document names no missing one.
        turns = conn.execute("SELECT id, repo, number, uid, status FROM agent_turns").fetchall()
        for t in turns:
            key = events_key(t["repo"], t["number"], t["uid"])
            if t["status"] != "running" and missing(key):
                (events,) = conn.execute(
                    "SELECT events FROM agent_turns WHERE id = ?", (t["id"],)
                ).fetchone()
                self.put(key, json.loads(events))
        # An events object of a turn that is gone here goes too: a delete or retention.
        known = {events_key(t["repo"], t["number"], t["uid"]) for t in turns}
        for key in [k for k in self.objects if k.startswith(EVENTS) and k not in known]:
            self.delete(key)
        keyed = conn.execute(
            """SELECT repo, number FROM prs WHERE (repo, number) IN (
                SELECT repo, number FROM user_state UNION SELECT repo, number FROM assessments
                UNION SELECT repo, number FROM agent_turns UNION SELECT repo, number FROM drafts
                UNION SELECT repo, number FROM deleted_reviews)"""
        ).fetchall()
        docs = [(pr_key(*pr), pr_document(conn, *pr)) for pr in keyed]
        docs.append((VIEWS, views_document(conn)))
        for key, doc in docs:
            row = self.objects.get(key)
            if doc is None or (row and row["etag"] == UNMERGED):
                continue
            if missing(key, encode(doc)[1]):
                self.put(key, doc)


def cycle(
    conn: sqlite3.Connection,
    s3,
    bucket: str,
    lost: Path,
    lock: AbstractContextManager | None = None,
) -> dict:
    """Run one cycle.

    Return `{merged, put, deleted, lost, errors, changed}`: the counts of merged documents, of
    puts, of deletes and of lost local values, the errors of single objects, and the count of
    changed rows.
    """
    c = Cycle(conn, s3, bucket, lost, lock or nullcontext())
    c.push(c.pull())
    return c.report


def run(config: Config, lock: AbstractContextManager | None = None) -> dict:
    """Run one cycle with its own connection, as `cycle` does. The store must be configured."""
    with closing(db.connect(config.db_path)) as conn:
        lost = config.root / "var" / "store-lost.jsonl"
        return cycle(conn, client(config.store), config.store.bucket, lost, lock)
