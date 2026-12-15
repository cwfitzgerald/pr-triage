"""Tests of the sync with the store: two databases and one in-memory store. No network."""

import gzip
import json
import os
from contextlib import closing
from pathlib import Path

import pytest

from pr_triage import config, db, store

LOST = "store-lost.jsonl"
KEY = "v1/pr/o/r/1.json.gz"


def machine(tmp_path, name):
    conn = db.connect(tmp_path / name / "triage.db")
    conn.execute("INSERT INTO prs VALUES ('o/r', 1, 'id', 'open', NULL, '{}')")
    conn.commit()
    return conn


@pytest.fixture
def a(tmp_path):
    with closing(machine(tmp_path, "a")) as conn:
        yield conn


@pytest.fixture
def b(tmp_path):
    with closing(machine(tmp_path, "b")) as conn:
        yield conn


def run(conn, s3):
    s3.calls.clear()
    lost = conn.execute("PRAGMA database_list").fetchone()["file"]
    return store.cycle(conn, s3, "bucket", Path(lost).with_name(LOST))


def lost(conn):
    path = Path(conn.execute("PRAGMA database_list").fetchone()["file"]).with_name(LOST)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def add_turn(conn, uid, action="start", review=None, status="done", events=None, at="2026-01-01"):
    review_id = review and conn.execute("SELECT id FROM agent_turns WHERE uid = ?", (review,))
    review_id = review_id and review_id.fetchone()[0]
    conn.execute(
        "INSERT INTO agent_turns (id, uid, repo, number, head, merge_base, created_at, action,"
        " review_id, session_id, message, prompt, status, events, summary)"
        " VALUES (?, ?, 'o/r', 1, 'h', 'b', ?, ?, ?, 'session', 'm', 'prompt', ?, ?, 's')",
        (db.next_turn_id(conn), uid, at, action, review_id, status, json.dumps(events or [])),
    )
    conn.commit()


def user(conn):
    return db.user_state(conn.execute("SELECT * FROM user_state").fetchone())


def turns(conn):
    return [
        dict(r)
        for r in conn.execute(
            "SELECT t.uid, r.uid AS review, t.session_id, t.prompt, t.events, t.summary"
            " FROM agent_turns t LEFT JOIN agent_turns r ON r.id = t.review_id ORDER BY t.id"
        )
    ]


def test_round_trip_of_each_record_kind(a, b, s3):
    db.update_user_state(a, "o/r", 1, {"note": "n", "pinned": True})
    a.execute(
        f"INSERT INTO assessments (uid, repo, number, assessed_at, head_sha, data)"
        f" VALUES ({db.UID}, 'o/r', 1, 't', 'h', '{{\"x\": 1}}')"
    )
    add_turn(a, "r1", events=[{"kind": "tool", "text": "ls"}])
    add_turn(a, "r2", "reply", "r1", at="2026-01-02")
    add_turn(a, "run", "ask", status="running", at="2026-01-03")
    a.execute("INSERT INTO drafts VALUES ('o/r', 1, 'review', ?, '{\"text\": \"d\"}')", (db.now(),))
    a.execute("INSERT INTO views VALUES ('v', '{}', 't', 0)")
    a.commit()
    report = run(a, s3)
    keys = {KEY, "v1/views.json.gz"}
    keys |= {f"v1/events/o/r/1/{u}.json.gz" for u in ("r1", "r2")}
    assert set(s3.objects) == keys and report["put"] == 4
    assert set(s3.doc(KEY)["turns"]) == {"r1", "r2"}
    # A PR that this machine does not have is imported after a sync adds it.
    b.execute("DELETE FROM prs")
    assert run(b, s3)["merged"] == 1
    assert b.execute("SELECT count(*) FROM user_state").fetchone()[0] == 0
    b.execute("INSERT INTO prs VALUES ('o/r', 1, 'id', 'open', NULL, '{}')")
    b.commit()
    report = run(b, s3)
    assert (report["merged"], report["put"], report["errors"]) == (1, 0, [])
    assert user(b) == user(a)
    for query in ("SELECT uid, data FROM assessments", "SELECT * FROM views"):
        assert [tuple(r) for r in b.execute(query)] == [tuple(r) for r in a.execute(query)]
    assert [tuple(r) for r in b.execute("SELECT key, data FROM drafts")] == [
        ("review", '{"text": "d"}')
    ]
    assert turns(b) == [
        {"uid": "r1", "review": None, "session_id": None, "prompt": "", "summary": "s"}
        | {"events": '[{"kind":"tool","text":"ls"}]'},
        {"uid": "r2", "review": "r1", "session_id": None, "prompt": "", "summary": "s"}
        | {"events": "[]"},
    ]
    # Nothing changed: each machine lists the store and makes no other request.
    assert run(a, s3)["put"] == 0 and s3.calls == [("list", "")]
    assert run(b, s3)["put"] == 0 and s3.calls == [("list", "")]
    assert lost(a) == lost(b) == []


def test_the_newer_edit_wins_and_the_store_wins_a_tie(a, b, s3):
    db.update_user_state(a, "o/r", 1, {"note": "a"})
    run(a, s3)
    run(b, s3)
    db.update_user_state(b, "o/r", 1, {"note": "b"})
    b.execute("UPDATE user_state SET updated_at = '2099-01-01T00:00:00Z'")
    b.commit()
    run(b, s3)
    db.update_user_state(a, "o/r", 1, {"note": "a2"})
    run(a, s3)
    assert user(a)["note"] == "b"
    [line] = lost(a)
    assert line["table"] == "user_state" and line["row"]["note"] == "a2"
    # Equal times and another content: the store wins.
    a.execute("UPDATE user_state SET note = 'tie', updated_at = '2099-01-01T00:00:00Z'")
    a.commit()
    run(b, s3)
    db.update_user_state(b, "o/r", 1, {"note": "b2"})
    b.execute("UPDATE user_state SET updated_at = '2099-01-01T00:00:00Z'")
    b.commit()
    run(b, s3)
    run(a, s3)
    assert user(a)["note"] == "b2"
    assert lost(a)[-1]["row"]["note"] == "tie"
    # A newer local edit stays and is put.
    db.update_user_state(a, "o/r", 1, {"note": "a3"})
    a.execute("UPDATE user_state SET updated_at = '2099-02-01T00:00:00Z'")
    a.commit()
    run(a, s3)
    run(b, s3)
    assert user(b)["note"] == "a3"


def test_drafts_and_views_merge_by_time_with_tombstones(a, b, s3):
    a.execute("INSERT INTO drafts VALUES ('o/r', 1, 'k', ?, '{\"text\": \"a\"}')", (db.now(),))
    # An old draft merges too: a draft goes only with its PR.
    a.execute("INSERT INTO drafts VALUES ('o/r', 1, 'old', '2000-01-01T00:00:00Z', '{}')")
    a.execute("INSERT INTO views VALUES ('v', '{}', '2026-01-01T00:00:00Z', 0)")
    a.commit()
    run(a, s3)
    assert set(s3.doc(KEY)["drafts"]) == {"k", "old"}
    run(b, s3)
    assert [r[0] for r in b.execute("SELECT key FROM drafts ORDER BY key")] == ["k", "old"]
    b.execute("UPDATE drafts SET data = NULL, at = '2099-01-01T00:00:00Z' WHERE key = 'k'")
    b.execute("UPDATE views SET deleted = 1, updated_at = '2099-01-01T00:00:00Z'")
    b.commit()
    run(b, s3)
    run(a, s3)
    assert a.execute("SELECT data FROM drafts WHERE key = 'k'").fetchone()[0] is None
    assert a.execute("SELECT deleted FROM views").fetchone()[0] == 1
    assert [line["table"] for line in lost(a)] == ["drafts", "views"]


def test_deleted_review(a, b, s3):
    add_turn(a, "r1")
    add_turn(a, "r2", "reply", "r1", at="2026-01-02")
    add_turn(a, "q", "ask", at="2026-01-03")
    run(a, s3)
    run(b, s3)
    # The delete in `agent.Reviews.submit`.
    a.execute("INSERT INTO deleted_reviews VALUES ('r1', 'o/r', 1)")
    a.execute("DELETE FROM agent_turns WHERE uid != 'q'")
    a.commit()
    run(a, s3)
    assert {k.rsplit("/", 1)[1] for k in s3.objects if "events" in k} == {"q.json.gz"}
    assert s3.doc(KEY)["deleted"] == ["r1"]
    run(b, s3)
    assert [t["uid"] for t in turns(b)] == ["q"]
    assert [r[0] for r in b.execute("SELECT uid FROM deleted_reviews")] == ["r1"]
    assert run(b, s3)["put"] == 0


def test_running_turn_defers_the_import_of_turns(a, b, s3):
    add_turn(a, "r1")
    run(a, s3)
    add_turn(b, "x", status="running")
    db.update_user_state(a, "o/r", 1, {"note": "n"})
    run(a, s3)
    run(b, s3)
    assert [t["uid"] for t in turns(b)] == ["x"]
    assert user(b)["note"] == "n"
    # The events object stays for the next cycle.
    assert "v1/events/o/r/1/r1.json.gz" in s3.objects
    # No cycle puts over the turns that wait.
    assert run(b, s3)["put"] == 0 and set(s3.doc(KEY)["turns"]) == {"r1"}
    b.execute("UPDATE agent_turns SET status = 'failed'")
    b.commit()
    run(b, s3)
    assert [t["uid"] for t in turns(b)] == ["x", "r1"]
    assert set(s3.doc(KEY)["turns"]) == {"r1", "x"}


def test_retention_deletes_the_document(a, b, s3):
    add_turn(a, "r1")
    run(a, s3)
    run(b, s3)
    # `sync.delete_old` deletes the PR with its turns.
    a.execute("DELETE FROM prs")
    a.execute("DELETE FROM agent_turns")
    a.commit()
    run(a, s3)
    assert s3.objects == {}
    # A machine that still has the PR puts it again, and this machine leaves it.
    run(b, s3)
    assert set(s3.objects) == {KEY, "v1/events/o/r/1/r1.json.gz"}
    report = run(a, s3)
    assert (report["merged"], report["deleted"]) == (0, 0) and turns(a) == []
    # The retention of that machine deletes it too.
    b.execute("DELETE FROM prs")
    b.execute("DELETE FROM agent_turns")
    b.commit()
    run(b, s3)
    assert s3.objects == {}


def test_an_unchanged_cycle_and_an_emptied_store(a, s3):
    db.update_user_state(a, "o/r", 1, {"note": "n"})
    assert run(a, s3)["put"] == 1
    assert run(a, s3)["put"] == 0 and s3.calls == [("list", "")]
    s3.objects.clear()
    assert run(a, s3)["put"] == 1


def test_a_bad_object_is_reported_and_not_replaced(a, s3):
    db.update_user_state(a, "o/r", 1, {"note": "n"})
    s3.objects[KEY] = (b"bad", '"x"')
    report = run(a, s3)
    assert report["put"] == 0 and KEY in report["errors"][0]
    assert run(a, s3)["put"] == 0 and s3.objects[KEY][0] == b"bad"
    s3.objects[KEY] = (gzip.compress(b'{"views": {}}'), '"y"')
    assert "KeyError" in run(a, s3)["errors"][0]
    s3.objects[KEY] = (
        gzip.compress(
            b'{"assessments": {}, "deleted": [], "drafts": {}, "state": null, "turns": {}}'
        ),
        '"z"',
    )
    assert run(a, s3)["errors"] == [] and s3.doc(KEY)["state"]["note"] == "n"


def test_config_reads_the_store_from_the_local_file(tmp_path):
    (tmp_path / "triage.toml").write_text('me = "me"\n')
    assert config.load(tmp_path / "triage.toml").store is None
    local = tmp_path / "triage.local.toml"
    fields = ("endpoint", "region", "bucket", "access_key", "secret_key")
    local.write_text("[store]\n" + "".join(f'{f} = "{f[0]}"\n' for f in fields))
    os.chmod(local, 0o644)
    with pytest.raises(SystemExit, match="chmod 600"):
        config.load(tmp_path / "triage.toml")
    os.chmod(local, 0o600)
    found = config.load(tmp_path / "triage.toml").store
    assert found == config.Store("e", "r", "b", "a", "s") and "'s'" not in repr(found)


def test_turn_import_order_and_a_missing_events_object(a, b, s3):
    # A reply with an earlier time than its review still finds the review.
    add_turn(a, "r1", at="2026-01-02")
    add_turn(a, "r2", "reply", "r1", at="2026-01-01")
    run(a, s3)
    del s3.objects["v1/events/o/r/1/r2.json.gz"]
    report = run(b, s3)
    assert report["errors"] == ["no events object for turn r2 of o/r#1"]
    assert [(t["uid"], t["review"], t["events"]) for t in turns(b)] == [
        ("r1", None, "[]"),
        ("r2", "r1", "[]"),
    ]


def test_a_failed_merge_rolls_back_and_loses_nothing(a, b, s3):
    db.update_user_state(a, "o/r", 1, {"note": "a"})
    add_turn(a, "r1")
    run(a, s3)
    db.update_user_state(b, "o/r", 1, {"note": "b"})
    doc = s3.doc(KEY)
    doc["state"]["updated_at"] = "2099-01-01T00:00:00Z"
    del doc["turns"]["r1"]["created_at"]
    s3.put_object(Bucket="b", Key=KEY, Body=store.encode(doc)[0])
    report = run(b, s3)
    assert "KeyError" in report["errors"][0] and report["lost"] == 0
    assert user(b)["note"] == "b" and turns(b) == [] and lost(b) == []
