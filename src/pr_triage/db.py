"""SQLite storage, and the assembly of rows from facts, assessments and user state."""

import json
import sqlite3
from collections.abc import Collection
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DIFF_IDS = """
-- The diff id of a PR head: a hash of the lines that the PR adds and removes (see DESIGN.md).
CREATE TABLE IF NOT EXISTS diff_ids (
    repo TEXT NOT NULL,
    base_ref TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    diff_id TEXT NOT NULL,
    PRIMARY KEY (repo, base_ref, head_sha)
);
"""

ASSESSMENTS = """
-- The assessments of the triage pass. `assessed_at` is the read time of the conversation, and
-- `data` holds the validated output, `base_ref`, `model` and `meta`. `uid` is the same on each
-- machine (see DESIGN.md, Store).
CREATE TABLE IF NOT EXISTS assessments (
    id INTEGER PRIMARY KEY,
    uid TEXT,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    assessed_at TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    data TEXT NOT NULL
);
"""
ASSESSMENTS_PR = """
CREATE INDEX IF NOT EXISTS assessments_pr ON assessments (repo, number, assessed_at);
"""

SCHEMA = (
    DIFF_IDS
    + ASSESSMENTS
    + ASSESSMENTS_PR
    + """
CREATE TABLE IF NOT EXISTS repos (
    slug TEXT PRIMARY KEY,
    last_sync_at TEXT,
    last_full_sync_at TEXT
);
CREATE TABLE IF NOT EXISTS prs (
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    node_id TEXT NOT NULL,
    state TEXT NOT NULL,
    closed_at TEXT,
    facts TEXT NOT NULL,
    PRIMARY KEY (repo, number)
);
CREATE TABLE IF NOT EXISTS agent_turns (
    id INTEGER PRIMARY KEY,
    uid TEXT,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    head TEXT NOT NULL,
    merge_base TEXT NOT NULL,
    created_at TEXT NOT NULL,
    action TEXT NOT NULL,
    review_id INTEGER,
    session_id TEXT,
    model TEXT,
    effort TEXT,
    message TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL,
    events TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    findings TEXT NOT NULL DEFAULT '[]',
    drafts TEXT NOT NULL DEFAULT '[]',
    threads TEXT NOT NULL DEFAULT '[]',
    responses TEXT NOT NULL DEFAULT '[]',
    error TEXT
);
CREATE INDEX IF NOT EXISTS agent_pr ON agent_turns (repo, number, id);
-- Turn IDs remain unique after a review is deleted.
CREATE TABLE IF NOT EXISTS agent_sequence (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS user_state (
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0,
    override_waiting_on TEXT,
    snoozed_until TEXT,
    snooze_until_change INTEGER NOT NULL DEFAULT 0,
    -- Head and last human activity when the snooze was set, for snooze_until_change.
    snooze_head_sha TEXT,
    snooze_activity_at TEXT,
    -- The time of the last edit by the user.
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (repo, number)
);
-- Permission level of each collaborator of a repository, from the last sync that could read it.
CREATE TABLE IF NOT EXISTS permissions (
    repo TEXT NOT NULL,
    login TEXT NOT NULL,
    level TEXT NOT NULL,
    PRIMARY KEY (repo, login)
);
-- Conflicted files of a PR head against a base commit, from the local checkout.
CREATE TABLE IF NOT EXISTS conflicts (
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    files TEXT NOT NULL,
    PRIMARY KEY (repo, number)
);
-- The global column layout of the UI. One row at most.
CREATE TABLE IF NOT EXISTS layout (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    value TEXT NOT NULL
);
-- A deleted view stays as a tombstone with `deleted` set.
CREATE TABLE IF NOT EXISTS views (
    name TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0
);
-- The unsent texts of the editors and the AI queues of each PR. `key` is the editor key, `at` the
-- time of the last edit, and `data` the draft as JSON, or NULL for a deleted draft.
CREATE TABLE IF NOT EXISTS drafts (
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    key TEXT NOT NULL,
    at TEXT NOT NULL,
    data TEXT,
    PRIMARY KEY (repo, number, key)
);
-- The uids of the deleted AI reviews, so that the store does not bring them back.
CREATE TABLE IF NOT EXISTS deleted_reviews (
    uid TEXT PRIMARY KEY,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL
);
-- The objects of the store that this machine read or wrote: the ETag, and the SHA-256 of the
-- document at that ETag.
CREATE TABLE IF NOT EXISTS store_objects (
    key TEXT PRIMARY KEY,
    etag TEXT NOT NULL,
    digest TEXT NOT NULL
);
-- Responses of the side panel as gzip JSON. `stamp` names the PR state that the body is for.
CREATE TABLE IF NOT EXISTS panel_cache (
    kind TEXT NOT NULL,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    stamp TEXT NOT NULL,
    body BLOB NOT NULL,
    PRIMARY KEY (kind, repo, number)
);
"""
)

USER_DEFAULTS = {
    "note": "",
    "pinned": False,
    "override_waiting_on": None,
    "snoozed_until": None,
    "snooze_until_change": False,
}


# The SQL expression of a new uid.
UID = "lower(hex(randomblob(16)))"


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
    # A table with the column `imported` holds assessments of an older format. Copy the database,
    # then drop the table; each open PR is then `new`.
    if "imported" in {r["name"] for r in conn.execute("PRAGMA table_info(assessments)")}:
        # A second connection reads the last commit. A backup through `conn`, which holds the
        # write lock, does not end.
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        with (
            closing(sqlite3.connect(path)) as source,
            closing(sqlite3.connect(path.with_name(f"{path.name}.bak-{stamp}"))) as copy,
        ):
            source.backup(copy)
        conn.execute("DROP TABLE assessments")
        # `execute` and not `executescript`, which commits first.
        conn.execute(ASSESSMENTS)
        conn.execute(ASSESSMENTS_PR)
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(user_state)")}
    if "deep_requested" in columns:
        conn.execute(
            "UPDATE user_state SET override_waiting_on = NULL"
            " WHERE json_extract(override_waiting_on, '$.kind') = 'ci'"
        )
    for column in ("override_classification", "deep_requested"):
        if column in columns:
            conn.execute(f"ALTER TABLE user_state DROP COLUMN {column}")
    conn.execute(
        "INSERT INTO agent_sequence VALUES (1, (SELECT coalesce(max(id), 0) FROM agent_turns))"
        " ON CONFLICT(id) DO UPDATE SET value=max(value, excluded.value)"
    )
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(agent_turns)")}
    for column in ("model", "effort", "session_id"):
        if column not in columns:
            conn.execute(f"ALTER TABLE agent_turns ADD COLUMN {column} TEXT")
    for column in ("drafts", "threads", "responses"):
        if column not in columns:
            conn.execute(f"ALTER TABLE agent_turns ADD COLUMN {column} TEXT NOT NULL DEFAULT '[]'")
    if "review_id" not in columns:
        conn.execute("ALTER TABLE agent_turns ADD COLUMN review_id INTEGER")
        conn.execute("""UPDATE agent_turns AS reply SET review_id = (
            SELECT max(review.id) FROM agent_turns AS review
            WHERE review.repo = reply.repo AND review.number = reply.number
            AND review.id < reply.id AND review.action = 'start'
        ) WHERE reply.action = 'reply'""")
    for table in ("assessments", "agent_turns"):
        if "uid" not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN uid TEXT")
            conn.execute(f"UPDATE {table} SET uid = {UID}")
        conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_uid ON {table} (uid)")
    for table, column, sql in (
        ("user_state", "updated_at", "TEXT NOT NULL DEFAULT ''"),
        ("views", "updated_at", "TEXT NOT NULL DEFAULT ''"),
        ("views", "deleted", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql}")
    # A database of an earlier version has no time of the last full sync.
    if "last_full_sync_at" not in {r["name"] for r in conn.execute("PRAGMA table_info(repos)")}:
        conn.execute("ALTER TABLE repos ADD COLUMN last_full_sync_at TEXT")
    if "base_ref" not in {r["name"] for r in conn.execute("PRAGMA table_info(diff_ids)")}:
        # Legacy patch IDs have no base. Sync recomputes them from the checkout.
        conn.execute("DROP TABLE diff_ids")
        conn.execute(DIFF_IDS)
        conn.execute("""UPDATE assessments SET data = json_set(data, '$.base_ref', (
            SELECT facts ->> 'base_ref' FROM prs
            WHERE prs.repo = assessments.repo AND prs.number = assessments.number
        )) WHERE json_type(data, '$.base_ref') IS NULL""")
    conn.commit()
    return conn


def next_turn_id(conn: sqlite3.Connection) -> int:
    """Return a new ID for an AI turn. IDs remain unique after a review is deleted."""
    (turn,) = conn.execute(
        "UPDATE agent_sequence SET value=max(value,"
        " (SELECT coalesce(max(id), 0) FROM agent_turns)) + 1 RETURNING value"
    ).fetchone()
    return turn


def last_full_sync(conn: sqlite3.Connection, repo: str) -> str | None:
    row = conn.execute("SELECT last_full_sync_at FROM repos WHERE slug = ?", (repo,)).fetchone()
    return row and row["last_full_sync_at"]


def permissions(conn: sqlite3.Connection, repo: str) -> dict[str, str]:
    cur = conn.execute("SELECT login, level FROM permissions WHERE repo = ?", (repo,))
    return dict(cur.fetchall())


def user_state(row: sqlite3.Row | None) -> dict:
    if row is None:
        return dict(USER_DEFAULTS)
    out = {k: row[k] for k in USER_DEFAULTS}
    for k in ("pinned", "snooze_until_change"):
        out[k] = bool(out[k])
    if out["override_waiting_on"] is not None:
        out["override_waiting_on"] = json.loads(out["override_waiting_on"])
    return out


def assessment(row: sqlite3.Row) -> dict:
    return {
        "repo": row["repo"],
        "number": row["number"],
        **json.loads(row["data"]),
        "head_sha": row["head_sha"],
        "assessed_at": row["assessed_at"],
    }


def diff_ids(conn: sqlite3.Connection, repo: str, base_ref: str = "") -> dict[str, str]:
    """Return the stored diff id of each head of a repository."""
    cur = conn.execute(
        "SELECT head_sha, diff_id FROM diff_ids WHERE repo = ? AND base_ref = ?",
        (repo, base_ref),
    )
    return dict(cur.fetchall())


def same_code(ids: dict[str, str], a: str, b: str) -> bool:
    """True if heads `a` and `b` are equal or have the same diff id that is not empty."""
    return a == b or (bool(ids.get(a)) and ids.get(a) == ids.get(b))


def stale(facts: dict, current: dict | None, ids: dict[str, str]) -> str:
    """Return `new`, `code`, `conversation` or `fresh` (see DESIGN.md, Staleness).

    `ids` holds the diff ids of the heads of the repository.
    """
    if current is None:
        return "new"
    if current.get("base_ref") != facts.get("base_ref"):
        return "code"
    at = current["assessed_at"]
    # Until a sync has the diff id of a new head, the head before it stands in (see "Diff ids").
    head = facts["head_sha"]
    if head not in ids:
        head = facts.get("head_before", head)
    if not same_code(ids, current["head_sha"], head):
        return "code"
    if (facts.get("last_conversation_at") or "") > at:
        return "conversation"
    return "fresh"


# The values of `stale` that make a PR a candidate of the triage pass.
STALE = ("new", "code", "conversation")


def candidates(
    conn: sqlite3.Connection,
    repo: str,
    numbers: set[int] = frozenset(),
    stale: Collection[str] = STALE,
) -> list[dict]:
    """Return the rows of the open PRs that the triage pass assesses (see DESIGN.md, Assessments).

    These are the open PRs in `numbers` if it is not empty. Else they are the PRs that are not
    drafts, not queued, and have a value of `stale` in `stale`.
    """
    if numbers:
        return [r for r in rows(conn, repo) if r["state"] == "open" and r["number"] in numbers]
    return [
        r
        for r in rows(conn, repo)
        if r["state"] == "open"
        and not r["is_draft"]
        and not r["merge_queue"]
        and r["stale"] in stale
    ]


def rows(
    conn: sqlite3.Connection, repo: str | None = None, number: int | None = None
) -> list[dict]:
    """Return the rows of the stored PRs, optionally of one repository or one PR."""
    where, args = "", []
    if repo is not None:
        where, args = "WHERE repo = ?", [repo]
        if number is not None:
            where, args = where + " AND number = ?", [repo, number]
    users = {
        (r["repo"], r["number"]): r for r in conn.execute(f"SELECT * FROM user_state {where}", args)
    }
    # The newest assessment of each PR.
    current = {
        (r["repo"], r["number"]): assessment(r)
        for r in conn.execute(
            f"""SELECT * FROM (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY repo, number ORDER BY assessed_at DESC, id DESC
                ) AS rank FROM assessments {where}
            ) WHERE rank = 1""",
            args,
        )
    }
    prs = conn.execute(f"SELECT * FROM prs {where} ORDER BY repo, number", args).fetchall()
    ids = {}
    out = []
    for r in prs:
        key = (r["repo"], r["number"])
        facts = json.loads(r["facts"])
        a = current.get(key)
        basis = (r["repo"], facts.get("base_ref", ""))
        if basis not in ids:
            ids[basis] = diff_ids(conn, *basis)
        stale_value = stale(facts, a, ids[basis])
        facts.pop("head_before", None)
        out.append(
            {
                "repo": r["repo"],
                "number": r["number"],
                **facts,
                "stale": stale_value,
                "assessment": a,
                "user": user_state(users.get(key)),
            }
        )
    return out


def row(conn: sqlite3.Connection, repo: str, number: int) -> dict | None:
    found = rows(conn, repo, number)
    return found[0] if found else None


def history(conn: sqlite3.Connection, repo: str, number: int) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM assessments WHERE repo = ? AND number = ? "
        "ORDER BY assessed_at DESC, id DESC",
        (repo, number),
    )
    return [assessment(r) for r in cur]


def update_user_state(conn: sqlite3.Connection, repo: str, number: int, patch: dict) -> None:
    """Apply a validated part of the user state. Setting a snooze records its basis."""
    old = conn.execute(
        "SELECT * FROM user_state WHERE repo = ? AND number = ?", (repo, number)
    ).fetchone()
    state = user_state(old) | patch
    basis = (old["snooze_head_sha"], old["snooze_activity_at"]) if old else (None, None)
    if "snoozed_until" in patch or "snooze_until_change" in patch:
        facts = json.loads(
            conn.execute(
                "SELECT facts FROM prs WHERE repo = ? AND number = ?", (repo, number)
            ).fetchone()["facts"]
        )
        basis = (facts["head_sha"], facts["last_human_activity_at"])
    waiting = state["override_waiting_on"]
    conn.execute(
        """INSERT OR REPLACE INTO user_state (repo, number, note, pinned, override_waiting_on,
        snoozed_until, snooze_until_change, snooze_head_sha, snooze_activity_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            repo,
            number,
            state["note"],
            state["pinned"],
            json.dumps(waiting) if waiting is not None else None,
            state["snoozed_until"],
            state["snooze_until_change"],
            *basis,
            now(),
        ),
    )
    conn.commit()


def snooze_expired(user: sqlite3.Row, facts: dict, today: str) -> bool:
    """True if the snooze of `user` ends: its date passed, or the PR changed after it was set."""
    if user["snoozed_until"] and user["snoozed_until"] < today:
        return True
    return bool(user["snooze_until_change"]) and (
        facts["head_sha"] != user["snooze_head_sha"]
        or facts["last_human_activity_at"] != user["snooze_activity_at"]
    )


def clear_snoozes(conn: sqlite3.Connection, repo: str, today: str) -> int:
    """Clear the snoozes that ended. Return their count."""
    snoozed = conn.execute(
        """SELECT u.*, p.facts FROM user_state u JOIN prs p USING (repo, number)
        WHERE u.repo = ? AND (u.snoozed_until IS NOT NULL OR u.snooze_until_change)""",
        (repo,),
    ).fetchall()
    ended = [u for u in snoozed if snooze_expired(u, json.loads(u["facts"]), today)]
    conn.executemany(
        """UPDATE user_state SET snoozed_until = NULL, snooze_until_change = 0,
        snooze_head_sha = NULL, snooze_activity_at = NULL WHERE repo = ? AND number = ?""",
        [(u["repo"], u["number"]) for u in ended],
    )
    return len(ended)
