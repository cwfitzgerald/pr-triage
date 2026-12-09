"""Tests of staleness, tier, user state and snooze clearing."""

import json
import sqlite3

import pytest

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


def test_stale_imported_uses_push_time():
    f = facts()
    imported = {"head_sha": None}
    assert db.stale(f, imported | {"assessed_at": "2026-01-06T00:00:00Z"}, {}) == "fresh"
    assert db.stale(f, imported | {"assessed_at": "2026-01-04T12:00:00Z"}, {}) == "conversation"
    assert db.stale(f, imported | {"assessed_at": "2026-01-03T00:00:00Z"}, {}) == "code"


def test_tier():
    def t(**over):
        user = {"deep_requested": over.pop("deep_requested", False)}
        return db.tier(facts(**over) | {"user": user})

    assert t() == "deep"
    assert t(mech_waiting="author") == "light"
    assert t(is_draft=True) == "status"
    assert t(author_is_bot=True) == "status"
    assert t(is_draft=True, deep_requested=True) == "deep"


def test_rows_use_newest_assessment(conn):
    put_pr(conn)
    for at, cls in [("2026-01-06T00:00:00Z", "ready"), ("2026-01-03T00:00:00Z", "close")]:
        conn.execute(
            "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
            "VALUES ('o/r', 1, ?, ?, ?)",
            (at, HEAD, json.dumps({"classification": cls})),
        )
    row = db.row(conn, "o/r", 1)
    assert row["assessment"]["classification"] == "ready"
    assert row["stale"] == "fresh"
    assert row["user"] == db.USER_DEFAULTS
    assert [a["classification"] for a in db.history(conn, "o/r", 1)] == ["ready", "close"]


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


def put_assessment(conn, depth, at="2026-01-04T12:00:00Z"):
    conn.execute(
        "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
        "VALUES ('o/r', 1, ?, ?, ?)",
        (at, HEAD, json.dumps({"depth": depth})),
    )


@pytest.mark.parametrize("depth", ["reviewed", "deep"])
def test_worklist_conversation_only(conn, depth):
    put_pr(conn, state="open", merge_queue=False, title="t", author="a", areas=[], loc={})
    put_assessment(conn, depth)
    [item] = db.worklist(conn, "o/r")
    assert item["stale"] == "conversation" and item["conversation_only"] is True
    db.update_user_state(conn, "o/r", 1, {"deep_requested": True})
    [item] = db.worklist(conn, "o/r")
    assert item["tier"] == "deep" and item["conversation_only"] is False


def test_worklist_skips_queue_closed_and_fresh(conn):
    put_pr(conn, state="open", merge_queue=True, title="t", author="a", areas=[], loc={})
    assert db.worklist(conn, "o/r") == []
    put_pr(conn, state="open", merge_queue=False, title="t", author="a", areas=[], loc={})
    put_assessment(conn, "light", at="2026-01-06T00:00:00Z")
    assert db.worklist(conn, "o/r") == []
    assert len(db.worklist(conn, "o/r", include_fresh=True)) == 1
    put_pr(conn, state="closed", merge_queue=False, title="t", author="a", areas=[], loc={})
    assert db.worklist(conn, "o/r", include_fresh=True) == []


def test_connect_adds_the_full_sync_time_to_an_older_database(tmp_path):
    path = tmp_path / "triage.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE repos (slug TEXT PRIMARY KEY, last_sync_at TEXT)")
    old.execute("INSERT INTO repos VALUES ('o/r', 't')")
    old.commit()
    old.close()
    assert db.last_full_sync(db.connect(path), "o/r") is None
    assert db.last_full_sync(db.connect(path), "o/x") is None
