"""Tests of the sync pipeline with a fake GitHub client."""

import json
import re

import pytest
from conftest import commit, node

from pr_triage import db, sync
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

    def __init__(self, pages, follow, states):
        self.pages = pages  # `after` cursor -> page of open PRs
        self.follow = follow  # (node ID, connection, cursor) -> page
        self.states = states  # node ID -> node of `state closedAt`

    def query(self, query, **v):
        if "collaborators" in query:
            return {"repository": {"collaborators": None}}
        if "pullRequests(states: OPEN" in query:
            total = sum(len(p["nodes"]) for p in self.pages.values())
            return {"repository": {"pullRequests": self.pages[v["after"]] | {"totalCount": total}}}
        if "nodes(ids:" in query:
            return {"nodes": [self.states.get(i) for i in v["ids"]]}
        aliases = re.findall(r'(a\d+_(\w+)): node\(id: "(\w+)"\).*?after: "(\w+)"([^)]*)\)', query)
        assert aliases, query
        out = {}
        for alias, conn, id_, cursor, rest in aliases:
            assert ("itemTypes" in rest) == (conn == "timelineItems")
            out[alias] = {conn: self.follow[id_, conn, cursor]}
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
    assert steps == [
        ("Permissions",),
        ("Open PRs", 2, 3),
        ("Open PRs", 3, 3),
        ("More pages",),
        ("Mergeable",),
        ("Authors",),
        ("Closed PRs",),
        ("Diff ids",),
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
    conn.execute("INSERT INTO prs VALUES ('x/y', 1, 'x', 'closed', '2020-01-01T00:00:00Z', '{}')")
    assert sync.delete_old(conn, repo, 30) == 1
    rows = conn.execute("SELECT repo, number FROM prs ORDER BY repo, number")
    assert [tuple(r) for r in rows] == [
        ("o/r", 2),
        ("o/r", 3),
        ("x/y", 1),
    ]
    assert [r[0] for r in conn.execute("SELECT number FROM user_state ORDER BY number")] == [2, 3]


def test_delete_old_prunes_diff_ids(repo, conn):
    conn.execute("""INSERT INTO prs VALUES ('o/r', 1, 'x', 'open', NULL, '{"head_sha": "h1"}')""")
    conn.execute("INSERT INTO prs VALUES ('o/r', 2, 'x', 'open', NULL, '{}')")
    conn.execute(
        "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
        "VALUES ('o/r', 1, '2026-01-01T00:00:00Z', 'h0', '{}')"
    )
    for repo_slug, head in [("o/r", "h0"), ("o/r", "h1"), ("o/r", "gone"), ("x/y", "gone")]:
        conn.execute("INSERT INTO diff_ids VALUES (?, ?, 'id')", (repo_slug, head))
    sync.delete_old(conn, repo, 30)
    rows = conn.execute("SELECT repo, head_sha FROM diff_ids ORDER BY repo, head_sha")
    assert [tuple(r) for r in rows] == [("o/r", "h0"), ("o/r", "h1"), ("x/y", "gone")]
