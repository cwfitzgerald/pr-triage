"""Tests of assessment validation and `triage submit`."""

import json

from pr_triage import assess, db

HEAD = "a" * 40


def valid(**over) -> dict:
    return {
        "repo": "o/r",
        "number": 1,
        "head_sha": HEAD,
        "base_ref": "trunk",
        "depth": "deep",
        "classification": "ready",
        "waiting_on": {"kind": "maintainer", "who": ["bob"], "why": "Needs approval."},
        "impact": None,
        "next_action": "Approve.",
        "summary": "Does a thing.",
        "findings": [{"severity": "low", "path": "a.rs", "line": 3, "text": "x", "basis": "code"}],
    } | over


def put_pr(conn):
    f = {"head_sha": HEAD, "base_ref": "trunk", "last_human_activity_at": None}
    conn.execute("INSERT INTO prs VALUES ('o/r', 1, 'id', 'open', NULL, ?)", (json.dumps(f),))


def test_valid(conn):
    put_pr(conn)
    assert assess.check(conn, [valid()]) == []


def test_errors_for_each_problem(conn):
    put_pr(conn)
    bad = valid(classification="great", extra=1)
    del bad["summary"]
    errs = assess.check(conn, [valid(), bad])
    assert len(errs) == 3
    assert all(e.startswith("[1]#1 ") for e in errs)
    assert any("'great' is not one of" in e for e in errs)
    assert any("'summary' is a required property" in e for e in errs)
    assert any("'extra' was unexpected" in e for e in errs)


def test_unknown_pr_and_not_a_list(conn):
    assert assess.check(conn, [valid()]) == ["[0]#1 unknown PR o/r#1; run `triage sync`"]
    assert assess.check(conn, {"a": 1}) == [
        "(root): the file must hold a JSON array of assessments"
    ]


def test_bad_finding_and_head(conn):
    put_pr(conn)
    item = valid(head_sha="abc", findings=[{"severity": "huge", "text": "x", "basis": "code"}])
    errs = assess.check(conn, [item])
    assert any(e.startswith("[0]#1 findings/0/severity") for e in errs)
    assert any(e.startswith("[0]#1 head_sha") for e in errs)


def test_submit_stores_and_clears_deep_request(conn):
    put_pr(conn)
    db.update_user_state(conn, "o/r", 1, {"deep_requested": True})
    assert assess.submit(conn, [valid(depth="light")]) == []
    assert db.row(conn, "o/r", 1)["user"]["deep_requested"] is True
    assert assess.submit(conn, [valid()]) == []
    row = db.row(conn, "o/r", 1)
    assert row["user"]["deep_requested"] is False
    assert row["assessment"]["imported"] is False
    assert row["assessment"]["head_sha"] == HEAD
    assert len(db.history(conn, "o/r", 1)) == 2


def test_submit_warns_on_old_head(conn):
    put_pr(conn)
    warnings = assess.submit(conn, [valid(head_sha="b" * 40)])
    assert len(warnings) == 1
    assert db.row(conn, "o/r", 1)["stale"] == "code"


def test_submit_accepts_old_head_with_same_diff_id(conn):
    put_pr(conn)
    conn.execute(
        "INSERT INTO diff_ids VALUES ('o/r', 'trunk', ?, 'x'), ('o/r', 'trunk', ?, 'x')",
        (HEAD, "b" * 40),
    )
    assert assess.submit(conn, [valid(head_sha="b" * 40)]) == []
    assert db.row(conn, "o/r", 1)["stale"] == "fresh"


def test_submit_stores_read_time(conn):
    put_pr(conn)
    assess.submit(conn, [valid(read_at="2020-01-01T00:00:00Z")])
    current = db.row(conn, "o/r", 1)["assessment"]
    assert current["assessed_at"] == "2020-01-01T00:00:00Z" and "read_at" not in current
    assert assess.errors(assess.SCHEMA, valid(read_at="yesterday"))


def test_user_state_schema():
    assert assess.errors(assess.USER_STATE_SCHEMA, {"note": "x", "snoozed_until": None}) == []
    assert assess.errors(assess.USER_STATE_SCHEMA, {"override_waiting_on": {"kind": "x"}})
    assert assess.errors(assess.USER_STATE_SCHEMA, {"snoozed_until": "next week"})
    assert assess.errors(assess.USER_STATE_SCHEMA, {"head_sha": "x"})


def test_schema_rules(conn):
    put_pr(conn)
    assert assess.check(conn, [valid(model="sonnet", serious_fix=True, impact="high")]) == []
    errs = assess.check(conn, [valid(summary="", next_action="")])
    assert len(errs) == 2 and all("should be non-empty" in e for e in errs)
    assert assess.check(conn, [valid(model="gpt")])
    assert assess.check(conn, [valid(serious_fix=True, impact="low")])
    assert assess.check(conn, [valid(serious_fix=True, impact=None)])
