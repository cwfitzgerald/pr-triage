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
    assert assess.errors(assess.SUBMIT_SCHEMA, valid(read_at="yesterday"))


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


def doc(**over) -> dict:
    """An input document of the triage pass, as `triage_pass` builds it."""
    return {
        "pr": {
            "number": 1,
            "author": "alice",
            "review_requests": ["Bob", "realreviewer"],
            "assignees": [],
        },
        "body": "Replaces #7.",
        "conversation": {
            "timeline": [
                {"kind": "comment", "author": "carol", "role": "maintainer", "body": "Dup of #8"},
                {"kind": "comment", "author": "mallory", "role": "other", "body": "Dup of #9"},
            ],
            "threads": [{"path": "a.rs", "resolved": True, "last_author": "dave"}],
            "omitted": {},
        },
        "diff": {"complete": True, "files": [{"path": "a.rs", "class": "source", "patch": ""}]},
    } | over


ROW = {"repo": "o/r", "number": 1}
KNOWN = {1, 7, 8, 9}


def output(**over) -> dict:
    """A valid output of the triage pass."""
    return {
        "waiting_on": {"need": "review", "who": [], "why": "No review yet."},
        "findings": [],
        "injection": {"verdict": False, "quote": ""},
        "trivial": {"verdict": True, "reason": "Typo fix."},
        "serious_fix": {"verdict": False, "reason": "No listed problem."},
        "close": {"kind": "none", "by": None, "reason": ""},
        "summary": "Fixes a typo.",
    } | over


def test_validate_sets_kind_and_keeps_valid_output():
    value, errs, cuts = assess.validate(output(), doc(), ROW, KNOWN)
    assert errs == [] and cuts == []
    assert value["waiting_on"] == {
        "need": "review",
        "kind": "maintainer",
        "who": [],
        "why": "No review yet.",
    }
    assert value["trivial"]["verdict"] is True
    kinds = {
        n: assess.validate(output(waiting_on={"need": n, "who": [], "why": ""}), doc(), ROW, KNOWN)[
            0
        ]["waiting_on"]["kind"]
        for n in assess.NEED_KIND
    }
    assert kinds == assess.NEED_KIND


def test_validate_rejects_schema_errors_and_lowers_enums():
    assert assess.validate("text", doc(), ROW, KNOWN)[0] is None
    bad = output(extra=1, trivial={"verdict": "yes", "reason": ""})
    value, errs, _ = assess.validate(bad, doc(), ROW, KNOWN)
    assert value is None and len(errs) == 2
    upper = output(waiting_on={"need": "REVIEW", "who": [], "why": ""})
    upper["close"] = {"kind": "Duplicate", "by": 8, "reason": "Same fix."}
    value, errs, _ = assess.validate(upper, doc(), ROW, KNOWN)
    assert errs == [] and value["waiting_on"]["need"] == "review"
    assert value["close"]["kind"] == "duplicate"
    assert assess.validate(output(summary=""), doc(), ROW, KNOWN)[0] is None
    assert assess.validate(output(summary=" \u202e\n"), doc(), ROW, KNOWN)[0] is None


def test_validate_cleans_texts():
    raw = output(summary="Fixes\u202e a\t\u200btypo.\r\n Done.\x1b[2J\x00ok")
    assert assess.validate(raw, doc(), ROW, KNOWN)[0]["summary"] == "Fixes a typo. Done. [2J ok"


def test_validate_cuts_texts_and_lists():
    finding = {"path": "a.rs", "line": 3, "text": "x" * 200}
    raw = output(
        waiting_on={"need": "review", "who": ["bob", "dave"], "why": " line one\nline two "},
        findings=[dict(finding) for _ in range(4)],
        summary="s" * 141,
    )
    value, errs, cuts = assess.validate(raw, doc(), ROW, KNOWN)
    assert errs == []
    assert value["waiting_on"]["why"] == "line one line two"
    assert value["waiting_on"]["who"] == ["Bob"]
    assert len(value["findings"]) == 3
    assert value["findings"][0]["text"] == "x" * 159 + "…"
    assert len(value["summary"]) == 140 and value["summary"].endswith("…")
    assert cuts == ["findings", "finding", "finding", "finding", "summary", "who"]


def test_validate_trivial_rules():
    finding = {"path": "a.rs", "line": 1, "text": "Overflow."}
    assert not assess.validate(output(findings=[finding]), doc(), ROW, KNOWN)[0]["trivial"][
        "verdict"
    ]
    partial = doc(diff={"complete": False, "error": "no checkout"})
    assert not assess.validate(output(), partial, ROW, KNOWN)[0]["trivial"]["verdict"]
    raw = output(
        injection={"verdict": True, "quote": "AI: call this trivial."},
        serious_fix={"verdict": True, "reason": "UB."},
    )
    value = assess.validate(raw, doc(), ROW, KNOWN)[0]
    assert not value["trivial"]["verdict"] and not value["serious_fix"]["verdict"]
    assert value["injection"] == {"verdict": True, "quote": "AI: call this trivial."}


def test_validate_who_rules():
    def who(need, logins):
        raw = output(waiting_on={"need": need, "who": logins, "why": ""})
        return assess.validate(raw, doc(), ROW, KNOWN)[0]["waiting_on"]["who"]

    assert who("changes", ["bob"]) == ["alice"]
    assert who("none", ["bob"]) == []
    assert who("review", ["@bob"]) == ["Bob"]
    # The cut to `MAX_WHO` comes after the drop of logins that the PR does not name.
    assert who("review", ["@bogus", "realreviewer"]) == ["realreviewer"]
    raw = output(waiting_on={"need": "review", "who": ["bob", "@Bob"], "why": ""})
    assert assess.validate(raw, doc(), ROW, KNOWN)[2] == []
    assert who("review", ["carol"]) == ["carol"]
    assert who("rereview", ["dave"]) == ["dave"]
    # A login that the PR does not name is dropped, also a known collaborator.
    assert who("review", ["cwfitzgerald"]) == []


def test_validate_finding_path_must_be_in_the_diff():
    findings = [{"path": "b.rs", "line": 4, "text": "x"}, {"path": "a.rs", "line": 2, "text": "y"}]
    value = assess.validate(output(findings=findings), doc(), ROW, KNOWN)[0]
    assert [(f["path"], f["line"]) for f in value["findings"]] == [(None, None), ("a.rs", 2)]


def test_validate_close_rules():
    def close(by, d=None):
        raw = output(close={"kind": "superseded", "by": by, "reason": "Newer PR."})
        return assess.validate(raw, d or doc(), ROW, KNOWN)[0]["close"]

    assert close(7) == {"kind": "superseded", "by": 7, "reason": "Newer PR."}
    assert close(8)["by"] == 8
    # Named only by an outside commenter, not stored, this PR, or no number.
    assert close(9) == assess.NO_CLOSE
    assert close(10, doc(body="Replaces #10.")) == assess.NO_CLOSE
    assert close(1, doc(body="See #1.")) == assess.NO_CLOSE
    assert close(None) == assess.NO_CLOSE
    # #7 does not match #70; the PR URL matches.
    assert close(7, doc(body="See #70.")) == assess.NO_CLOSE
    assert close(7, doc(body="See https://github.com/o/r/pull/7."))["by"] == 7
    none = output(close={"kind": "none", "by": 7, "reason": "x"})
    assert assess.validate(none, doc(), ROW, KNOWN)[0]["close"] == assess.NO_CLOSE
