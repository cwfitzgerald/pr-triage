"""Tests of the sync pipeline with a fake GitHub client."""

import json
import re

import pytest
from conftest import commit, node

from pr_triage import db, facts, sync
from pr_triage.config import Config

FILE = {"path": "src/a.rs", "additions": 1, "deletions": 0}


def page(nodes, cursor=None):
    return {"pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}, "nodes": nodes}


def pr(number, author="alice", files=None, timeline=None):
    """A node of the open PR query. `files` and `timeline` are first pages."""
    return node(author=author, id=f"PR_{number}", number=number, baseRef=None) | {
        "files": files or page([]),
        "reviews": page([]),
        "timelineItems": timeline or page([]),
    }


class Fake:
    """Answers the queries of `sync_repo`. Fails on a query it does not expect."""

    cost, remaining = 0, None

    def __init__(self, pages, follow, states, full=None, rollups=None):
        self.pages = pages  # `after` cursor -> page of open PRs
        self.follow = follow  # (node ID, connection, cursor) -> page
        self.states = states  # node ID -> node of `state closedAt`
        self.full = full or {}  # node ID -> full node, for a read by node ID
        self.rollups = rollups or {}  # node ID -> `commits` of the check rollup
        self.read = []  # the node IDs of each full read by node ID

    def query(self, query, **v):
        if "collaborators" in query:
            return {"repository": {"collaborators": None}}
        if "pullRequests(states: OPEN" in query:
            total = sum(len(p["nodes"]) for p in self.pages.values())
            return {"repository": {"pullRequests": self.pages[v["after"]] | {"totalCount": total}}}
        if "nodes(ids:" in query and "timelineItems" in query:
            self.read.append(v["ids"])
            return {"nodes": [self.full.get(i) for i in v["ids"]]}
        if "nodes(ids:" in query and "statusCheckRollup" in query:
            return {"nodes": [{"id": i, "commits": self.rollups[i]} for i in v["ids"]]}
        if "nodes(ids:" in query:
            return {"nodes": [self.states.get(i) for i in v["ids"]]}
        aliases = re.findall(r'(a\d+_(\w+)): node\(id: "(\w+)"\).*?after: "(\w+)"([^)]*)\)', query)
        assert aliases, query
        out = {}
        for alias, conn, id_, cursor, rest in aliases:
            assert ("itemTypes" in rest) == (conn == "timelineItems")
            out[alias] = {
                "headRefOid": "a" * 40,
                "baseRefName": "trunk",
                "updatedAt": "2026-01-02T00:00:00Z",
                conn: self.follow[id_, conn, cursor],
            }
        return out


def stored(conn):
    rows = conn.execute("SELECT number, state, closed_at, facts FROM prs").fetchall()
    return {r["number"]: (r["state"], r["closed_at"], json.loads(r["facts"])) for r in rows}


def test_sync_repo(repo, conn, tmp_path):
    for number in (8, 9):
        conn.execute(
            "INSERT INTO prs VALUES ('o/r', ?, ?, 'open', NULL, '{}')", (number, f"PR_{number}")
        )
    merged_at = db.now()
    fake = Fake(
        pages={
            None: page([pr(1, files=page([FILE], "f1")), pr(2, "mergify")], "p1"),
            "p1": page([pr(3, timeline=page([], "t1"))]),
        },
        follow={
            ("PR_1", "files", "f1"): page([FILE], "f2"),
            ("PR_1", "files", "f2"): page([FILE]),
            ("PR_3", "timelineItems", "t1"): page([commit("2026-01-03T00:00:00Z", "alice")]),
        },
        # PR 8 was deleted on GitHub and has no node.
        states={"PR_9": {"id": "PR_9", "state": "MERGED", "closedAt": merged_at}},
    )
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[repo])
    steps = []
    out = sync.sync_repo(fake, conn, cfg, repo, lambda *a: steps.append(a))
    assert (out["open"], out["closed"], out["permissions"]) == (2, 2, None)
    synced = conn.execute("SELECT * FROM repos").fetchone()
    assert synced["last_full_sync_at"] == synced["last_sync_at"] is not None
    assert steps == [
        ("Permissions",),
        ("Open PRs", 2, 3),
        ("Open PRs", 3, 3),
        ("More pages",),
        ("Mergeable",),
        ("Authors",),
        ("Closed PRs",),
        ("Writing",),
    ]
    rows = stored(conn)
    assert sorted(rows) == [1, 3, 8, 9]
    assert rows[1][2]["loc"]["source"]["add"] == 3
    assert rows[3][2]["last_push_at"] == "2026-01-03T00:00:00Z"
    assert rows[9][:2] == ("merged", merged_at)
    assert rows[8][0] == "closed" and rows[8][1] and rows[8][2]["state"] == "closed"


def test_sync_repo_writes_nothing_on_error(repo, conn, tmp_path, monkeypatch):
    conn.execute("INSERT INTO prs VALUES ('o/r', 9, 'PR_9', 'open', NULL, '{}')")
    conn.commit()
    monkeypatch.setattr(db, "clear_snoozes", lambda *a: 1 / 0)
    fake = Fake({None: page([pr(1)])}, {}, {})
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[repo])
    with pytest.raises(ZeroDivisionError):
        sync.sync_repo(fake, conn, cfg, repo)
    assert stored(conn) == {9: ("open", None, {})}
    assert conn.execute("SELECT * FROM repos").fetchall() == []


def test_delete_old(repo, conn):
    for number, state, closed_at in [
        (1, "closed", "2020-01-01T00:00:00Z"),
        (2, "merged", db.now()),
        (3, "open", None),
    ]:
        conn.execute(
            "INSERT INTO prs VALUES ('o/r', ?, 'x', ?, ?, '{}')", (number, state, closed_at)
        )
        conn.execute("INSERT INTO user_state (repo, number) VALUES ('o/r', ?)", (number,))
        conn.execute("INSERT INTO drafts VALUES ('o/r', ?, 'k', ?, '{}')", (number, db.now()))
    conn.execute("INSERT INTO drafts VALUES ('o/r', 3, 'old', '2020-01-01T00:00:00Z', NULL)")
    conn.execute("INSERT INTO prs VALUES ('x/y', 1, 'x', 'closed', '2020-01-01T00:00:00Z', '{}')")
    # The data of a PR that is not in `prs` goes too, but only of this repository.
    conn.execute("INSERT INTO user_state (repo, number) VALUES ('o/r', 9), ('x/y', 9)")
    conn.execute(
        "INSERT INTO agent_turns (repo, number, head, merge_base, created_at, action, message,"
        " prompt, status) VALUES ('o/r', 1, 'h', 'b', 't', 'start', 'm', 'p', 'done')"
    )
    conn.execute("INSERT INTO deleted_reviews VALUES ('u', 'o/r', 1)")
    assert sync.delete_old(conn, repo, 30) == 1
    rows = conn.execute("SELECT repo, number FROM prs ORDER BY repo, number")
    assert [tuple(r) for r in rows] == [
        ("o/r", 2),
        ("o/r", 3),
        ("x/y", 1),
    ]
    states = conn.execute("SELECT repo, number FROM user_state ORDER BY repo, number")
    assert [tuple(r) for r in states] == [("o/r", 2), ("o/r", 3), ("x/y", 9)]
    for table in ("agent_turns", "deleted_reviews"):
        assert conn.execute(f"SELECT * FROM {table}").fetchall() == []
    drafts = conn.execute("SELECT number, key FROM drafts ORDER BY number")
    assert [tuple(r) for r in drafts] == [(2, "k"), (3, "k"), (3, "old")]


def test_delete_old_prunes_diff_ids(repo, conn):
    conn.execute("""INSERT INTO prs VALUES ('o/r', 1, 'x', 'open', NULL, '{"head_sha": "h1"}')""")
    conn.execute("INSERT INTO prs VALUES ('o/r', 2, 'x', 'open', NULL, '{}')")
    conn.execute(
        "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
        "VALUES ('o/r', 1, '2026-01-01T00:00:00Z', 'h0', '{}')"
    )
    for repo_slug, head in [("o/r", "h0"), ("o/r", "h1"), ("o/r", "gone"), ("x/y", "gone")]:
        conn.execute("INSERT INTO diff_ids VALUES (?, 'trunk', ?, 'id')", (repo_slug, head))
    sync.delete_old(conn, repo, 30)
    rows = conn.execute("SELECT repo, head_sha FROM diff_ids ORDER BY repo, head_sha")
    assert [tuple(r) for r in rows] == [("o/r", "h0"), ("o/r", "h1"), ("x/y", "gone")]


def store_pr(conn, n, f):
    conn.execute(
        "INSERT INTO prs VALUES ('o/r', ?, ?, 'open', NULL, ?)",
        (n["number"], n["id"], json.dumps(f)),
    )


def test_quick_sync(repo, conn, tmp_path):
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[repo])
    same, moved = pr(1), pr(2)
    for n in (same, moved):
        store_pr(conn, n, facts.build(repo, n) | {"title": "stored"})
    conn.execute("INSERT INTO prs VALUES ('o/r', 9, 'PR_9', 'open', NULL, '{}')")
    closed_at = db.now()
    rollup = {
        "state": "FAILURE",
        "contexts": {"checkRunCountsByState": [], "statusContextCountsByState": []},
    }
    light_moved = moved | {"updatedAt": "2026-02-01T00:00:00Z"}
    fake = Fake(
        pages={
            None: page([same | {"mergeable": "CONFLICTING"}, light_moved, pr(3), pr(4, "mergify")])
        },
        follow={},
        states={"PR_9": {"id": "PR_9", "state": "CLOSED", "closedAt": closed_at}},
        full={"PR_2": light_moved | {"title": "moved"}, "PR_3": pr(3)},
        rollups={"PR_1": {"nodes": [{"commit": {"statusCheckRollup": rollup}}]}},
    )
    conn.execute("INSERT INTO repos VALUES ('o/r', 'old', 'full')")
    out = sync.sync_repo(fake, conn, cfg, repo, quick=True)
    assert (out["open"], out["read"], out["closed"], out["permissions"]) == (3, 2, 1, None)
    # A quick sync keeps the time of the last full sync.
    synced = conn.execute("SELECT * FROM repos").fetchone()
    assert (synced["last_sync_at"] != "old", synced["last_full_sync_at"]) == (True, "full")
    assert fake.read == [["PR_2", "PR_3"]]
    rows = stored(conn)
    # The light facts change; the others stay.
    assert rows[1][2]["title"] == "stored"
    assert rows[1][2]["mergeable"] == "conflicting"
    assert rows[1][2]["ci"] == {"state": "red", "failed": 0}
    assert rows[2][2]["title"] == "moved"
    assert rows[3][2]["title"] == "t"
    assert rows[9][:2] == ("closed", closed_at)


def test_changed(repo):
    n = pr(1, timeline=page([]))
    f = facts.build(repo, n)
    assert not sync.changed(f, n)
    assert sync.changed(None, n)
    assert sync.changed({k: v for k, v in f.items() if k != "wait_starts"}, n)
    assert sync.changed(f | {"state": "closed"}, n)
    for k, v in [("updatedAt", "x"), ("headRefOid", "b" * 40), ("baseRefName", "x")]:
        assert sync.changed(f, n | {k: v})
    assert sync.changed(f, n | {"reviewDecision": "APPROVED"})
    assert sync.changed(f, n | {"authorAssociation": "MEMBER"})
    # Only a full read tells a first timer from a first-time contributor.
    first = f | {"author_association": "first_timer"}
    assert not sync.changed(first, n | {"authorAssociation": "FIRST_TIME_CONTRIBUTOR"})
    assert sync.changed(first, n)


def test_head_before_holds_the_staleness(repo, conn, tmp_path, monkeypatch):
    repo.checkout = tmp_path
    old, new = pr(1), pr(1) | {"headRefOid": "b" * 40}
    store_pr(conn, old, facts.build(repo, old))
    conn.execute(
        "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
        "VALUES ('o/r', 1, '2026-01-05T00:00:00Z', ?, '{\"base_ref\": \"trunk\"}')",
        ("a" * 40,),
    )
    conn.execute("INSERT INTO diff_ids VALUES ('o/r', 'trunk', ?, 'same')", ("a" * 40,))
    with conn:
        sync.store(conn, repo, [new], [], {1: json.loads(stored_facts(conn))})
    row = db.row(conn, "o/r", 1)
    assert row["head_sha"] == "b" * 40 and row["stale"] == "fresh" and "head_before" not in row
    # The git steps find the same diff id for the new head, and drop the head before.
    monkeypatch.setattr(sync, "diff_id_todo", lambda *a: ([("trunk", "base", "b" * 40)], {}))
    monkeypatch.setattr(sync, "find_conflicts", lambda *a: ({}, [], None))
    monkeypatch.setattr(sync, "find_diff_ids", lambda *a: [("o/r", "trunk", "b" * 40, "same")])
    sync.sync_git(conn, repo, [new])
    assert "head_before" not in json.loads(stored_facts(conn))
    assert db.row(conn, "o/r", 1)["stale"] == "fresh"
    # A head with another diff id is changed code.
    conn.execute("UPDATE diff_ids SET diff_id = 'other' WHERE head_sha = ?", ("b" * 40,))
    assert db.row(conn, "o/r", 1)["stale"] == "code"


def stored_facts(conn):
    return conn.execute("SELECT facts FROM prs WHERE number = 1").fetchone()[0]


def test_sync_git_keeps_a_newer_head(repo, conn, monkeypatch):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n) | {"head_sha": "c" * 40, "head_before": "x"})
    monkeypatch.setattr(sync, "find_conflicts", lambda *a: ({1: ["a.rs"]}, [], None))
    sync.sync_git(conn, repo, [n])
    f = json.loads(stored_facts(conn))
    assert "conflict_files" not in f and f["head_before"] == "x"


def test_refresh_pr(repo, conn, monkeypatch):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n) | {"title": "old"})
    # An unknown `mergeable` is not asked again, so the refresh does not wait.
    monkeypatch.setattr(sync.time, "sleep", lambda s: pytest.fail("refresh waited"))
    fake = Fake({}, {}, {}, full={"PR_1": n | {"title": "new", "mergeable": "UNKNOWN"}})
    assert sync.refresh_pr(fake, conn, repo, 1) is None
    assert stored(conn)[1][2]["title"] == "new"
    # A merged PR keeps its facts, with the new state, and no head before.
    conn.execute("UPDATE prs SET facts = json_set(facts, '$.head_before', 'x')")
    fake.full["PR_1"] = n | {
        "title": "merged",
        "state": "MERGED",
        "closedAt": "2026-03-01T00:00:00Z",
    }
    sync.refresh_pr(fake, conn, repo, 1)
    state, closed_at, f = stored(conn)[1]
    assert (state, closed_at, f["state"], f["title"]) == (
        "merged",
        "2026-03-01T00:00:00Z",
        "merged",
        "new",
    )
    assert "head_before" not in f
    assert fake.read == [["PR_1"], ["PR_1"]]
