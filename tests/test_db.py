"""Tests of staleness, the triage pass candidates, user state, snooze clearing and migrations."""

import json
import sqlite3
from contextlib import closing

from pr_triage import db

HEAD = "a" * 40


def facts(**over) -> dict:
    return {
        "head_sha": HEAD,
        "last_human_activity_at": "2026-01-05T00:00:00Z",
        "last_conversation_at": "2026-01-05T00:00:00Z",
        "last_push_at": "2026-01-04T00:00:00Z",
        "is_draft": False,
        "author_is_bot": False,
        "mech_waiting": "maintainer",
    } | over


def put_pr(conn, number=1, **over):
    f = facts(**over)
    conn.execute(
        "INSERT OR REPLACE INTO prs VALUES ('o/r', ?, 'id', 'open', NULL, ?)",
        (number, json.dumps(f)),
    )
    return f


def test_stale():
    assert db.stale(facts(), None, {}) == "new"
    at = "2026-01-06T00:00:00Z"
    assert db.stale(facts(), {"head_sha": HEAD, "assessed_at": at}, {}) == "fresh"
    assert db.stale(facts(), {"head_sha": "b" * 40, "assessed_at": at}, {}) == "code"
    early = "2026-01-04T12:00:00Z"
    assert db.stale(facts(), {"head_sha": HEAD, "assessed_at": early}, {}) == "conversation"


def test_stale_by_diff_id():
    old = {"head_sha": "b" * 40, "assessed_at": "2026-01-06T00:00:00Z"}
    assert db.stale(facts(), old, {HEAD: "x", "b" * 40: "x"}) == "fresh"
    assert db.stale(facts(), old, {HEAD: "x", "b" * 40: "y"}) == "code"
    # An unknown id is a change of the code.
    assert db.stale(facts(), old, {HEAD: "x"}) == "code"
    assert db.stale(facts(), old, {}) == "code"
    # The empty id (an empty diff, or no merge base) matches nothing.
    assert db.stale(facts(), old, {HEAD: "", "b" * 40: ""}) == "code"
    # Equal ids and a later conversation: the conversation decides.
    early = old | {"assessed_at": "2026-01-04T12:00:00Z"}
    assert db.stale(facts(), early, {HEAD: "x", "b" * 40: "x"}) == "conversation"


def test_stale_conversation_skips_pushes():
    # A push or a base merge moves the activity time but not the conversation time.
    f = facts(last_human_activity_at="2026-01-07T00:00:00Z")
    assert db.stale(f, {"head_sha": HEAD, "assessed_at": "2026-01-06T00:00:00Z"}, {}) == "fresh"


def test_rows_use_newest_assessment(conn):
    put_pr(conn)
    for at, cls in [("2026-01-06T00:00:00Z", "ready"), ("2026-01-03T00:00:00Z", "close")]:
        conn.execute(
            "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
            "VALUES ('o/r', 1, ?, ?, ?)",
            (at, HEAD, json.dumps({"summary": cls})),
        )
    row = db.row(conn, "o/r", 1)
    assert row["assessment"]["summary"] == "ready"
    assert row["stale"] == "fresh"
    assert row["user"] == db.USER_DEFAULTS
    assert [a["summary"] for a in db.history(conn, "o/r", 1)] == ["ready", "close"]


def test_snooze_by_date(conn):
    put_pr(conn)
    db.update_user_state(conn, "o/r", 1, {"snoozed_until": "2026-02-01", "note": "x"})
    # The PR stays snoozed on the date itself.
    assert db.clear_snoozes(conn, "o/r", "2026-02-01") == 0
    assert db.clear_snoozes(conn, "o/r", "2026-02-02") == 1
    user = db.row(conn, "o/r", 1)["user"]
    assert user["snoozed_until"] is None
    assert user["note"] == "x"


def test_snooze_until_change(conn):
    put_pr(conn)
    db.update_user_state(conn, "o/r", 1, {"snooze_until_change": True})
    assert db.clear_snoozes(conn, "o/r", "2026-01-10") == 0
    # A note does not move the snooze basis.
    db.update_user_state(conn, "o/r", 1, {"note": "later"})
    put_pr(conn, last_human_activity_at="2026-01-07T00:00:00Z")
    assert db.clear_snoozes(conn, "o/r", "2026-01-10") == 1
    assert db.row(conn, "o/r", 1)["user"]["snooze_until_change"] is False


def test_snooze_until_change_on_new_head(conn):
    put_pr(conn)
    db.update_user_state(conn, "o/r", 1, {"snooze_until_change": True})
    put_pr(conn, head_sha="c" * 40)
    assert db.clear_snoozes(conn, "o/r", "2026-01-10") == 1


def test_override_waiting_on_round_trip(conn):
    put_pr(conn)
    w = {"kind": "author", "who": ["alice"], "why": "rebase"}
    db.update_user_state(conn, "o/r", 1, {"override_waiting_on": w, "pinned": True})
    user = db.row(conn, "o/r", 1)["user"]
    assert user["override_waiting_on"] == w
    assert user["pinned"] is True


def test_connect_adds_the_full_sync_time_to_an_older_database(tmp_path):
    path = tmp_path / "triage.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE repos (slug TEXT PRIMARY KEY, last_sync_at TEXT)")
    old.execute("INSERT INTO repos VALUES ('o/r', 't')")
    old.commit()
    old.close()
    assert db.last_full_sync(db.connect(path), "o/r") is None
    assert db.last_full_sync(db.connect(path), "o/x") is None


def test_candidates(conn):
    def put(number, at=None, **over):
        put_pr(conn, number, **{"state": "open", "merge_queue": False} | over)
        if at:
            conn.execute(
                "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
                "VALUES ('o/r', ?, ?, ?, '{}')",
                (number, at, HEAD),
            )

    put(1)
    put(2, at="2026-01-06T00:00:00Z")
    put(3, at="2026-01-04T12:00:00Z")
    put(4, is_draft=True)
    put(5, merge_queue=True)
    put(6, state="closed")
    numbers = lambda **kw: [r["number"] for r in db.candidates(conn, "o/r", **kw)]  # noqa: E731
    assert numbers() == [1, 3]
    assert numbers(stale=db.STALE + ("fresh",)) == [1, 2, 3]
    assert numbers(stale=["new"]) == [1]
    assert numbers(numbers={2, 4, 6}) == [2, 4]


def test_connect_deletes_skill_assessments_and_user_state_fields(tmp_path):
    path = tmp_path / "triage.db"
    old = sqlite3.connect(path)
    old.executescript(
        """CREATE TABLE assessments (id INTEGER PRIMARY KEY, repo TEXT NOT NULL,
        number INTEGER NOT NULL, assessed_at TEXT NOT NULL, head_sha TEXT,
        imported INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL);
        INSERT INTO assessments VALUES (1, 'o/r', 1, 't', NULL, 1, '{}');
        CREATE TABLE user_state (repo TEXT NOT NULL, number INTEGER NOT NULL,
        note TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0,
        override_classification TEXT, override_waiting_on TEXT, snoozed_until TEXT,
        snooze_until_change INTEGER NOT NULL DEFAULT 0, deep_requested INTEGER NOT NULL DEFAULT 0,
        snooze_head_sha TEXT, snooze_activity_at TEXT, PRIMARY KEY (repo, number));
        INSERT INTO user_state (repo, number, note, override_classification, deep_requested)
        VALUES ('o/r', 1, 'keep', 'ready', 1);
        INSERT INTO user_state (repo, number, override_waiting_on)
        VALUES ('o/r', 2, '{"kind": "ci", "who": []}');"""
    )
    old.close()
    conn = db.connect(path)
    assert conn.execute("SELECT count(*) FROM assessments").fetchone()[0] == 0
    [backup] = tmp_path.glob("triage.db.bak-*")
    with closing(sqlite3.connect(backup)) as copy:
        assert copy.execute("SELECT imported FROM assessments").fetchall() == [(1,)]
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(assessments)")}
    assert columns == {"id", "uid", "repo", "number", "assessed_at", "head_sha", "data"}
    put_pr(conn)
    assert db.row(conn, "o/r", 1)["user"] == db.USER_DEFAULTS | {"note": "keep"}
    put_pr(conn, number=2)
    assert db.row(conn, "o/r", 2)["user"]["override_waiting_on"] is None
    db.update_user_state(conn, "o/r", 1, {"pinned": True})
    assert db.row(conn, "o/r", 1)["user"]["pinned"] is True
    conn.close()
    conn = db.connect(path)
    assert conn.execute("SELECT note FROM user_state WHERE number = 1").fetchone()[0] == "keep"
    assert len(list(tmp_path.glob("triage.db.bak-*"))) == 1


def test_connect_adds_uids_and_edit_times(tmp_path):
    path = tmp_path / "triage.db"
    with closing(db.connect(path)) as conn:
        for table in ("assessments", "agent_turns"):
            conn.execute(f"DROP INDEX {table}_uid")
            conn.execute(f"ALTER TABLE {table} DROP COLUMN uid")
        conn.execute("ALTER TABLE views DROP COLUMN deleted")
        conn.execute("ALTER TABLE views DROP COLUMN updated_at")
        conn.execute("ALTER TABLE user_state DROP COLUMN updated_at")
        conn.executemany(
            "INSERT INTO assessments (repo, number, assessed_at, head_sha, data)"
            " VALUES ('o/r', 1, 't', 'h', '{}')",
            [()] * 2,
        )
        conn.execute("INSERT INTO views VALUES ('v', '{}')")
        conn.execute("INSERT INTO user_state (repo, number) VALUES ('o/r', 1)")
        conn.commit()
    with closing(db.connect(path)) as conn:
        uids = [r[0] for r in conn.execute("SELECT uid FROM assessments")]
        assert len(set(uids)) == 2 and all(len(u) == 32 for u in uids)
        assert tuple(conn.execute("SELECT updated_at, deleted FROM views").fetchone()) == ("", 0)
        assert conn.execute("SELECT updated_at FROM user_state").fetchone()[0] == ""
        put_pr(conn)
        db.update_user_state(conn, "o/r", 1, {"pinned": True})
        assert conn.execute("SELECT updated_at FROM user_state").fetchone()[0] > ""
