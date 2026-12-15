"""Tests of the HTTP API against the requests that the frontend sends."""

import json
import threading
import time
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from pr_triage import db, server, store
from pr_triage.config import Config, Repo, Store
from pr_triage.github import GraphQLError

LIMITS = {"core": {"limit": 5000, "remaining": 4999, "used": 1, "reset": 1765000000}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    # No test reads GitHub.
    monkeypatch.setattr(server.github, "token", lambda root: "t")
    monkeypatch.setattr(server.github.Client, "rate_limits", lambda self: LIMITS)
    monkeypatch.setattr(server.sync, "sync_facts", lambda *a: ({}, []))
    monkeypatch.setattr(server.sync, "sync_git", lambda *a: {"git_error": None})
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[Repo(slug="o/r")])
    conn = db.connect(cfg.db_path)
    f = {"head_sha": "a" * 40, "last_human_activity_at": None, "last_push_at": None}
    f |= {"updated_at": "t", "approvals": [], "changes_requested": []}
    conn.execute("INSERT INTO prs VALUES ('o/r', 1, 'id', 'open', NULL, ?)", (json.dumps(f),))
    conn.execute("INSERT INTO permissions VALUES ('o/r', 'bob', 'write')")
    conn.execute("INSERT INTO repos VALUES ('o/r', NULL, 't')")
    conn.commit()
    return TestClient(server.app(cfg), base_url="http://127.0.0.1")


def test_user_state_patch_and_clear(client):
    url = "/api/user-state/o/r/1"
    w = {"kind": "author", "who": ["a"], "why": "x"}
    body = {"override_waiting_on": w, "snoozed_until": "2026-12-10", "snooze_until_change": True}
    user = client.patch(url, json=body).json()["user"]
    assert user["override_waiting_on"] == w
    assert user["snoozed_until"] == "2026-12-10"
    user = client.patch(url, json={"pinned": True}).json()["user"]
    assert user["override_waiting_on"] == w and user["pinned"]
    clear = {"override_waiting_on": None, "snoozed_until": None, "snooze_until_change": False}
    user = client.patch(url, json=clear).json()["user"]
    assert user["override_waiting_on"] is None
    assert user["snoozed_until"] is None and user["snooze_until_change"] is False
    assert client.patch(url, json={"snoozed_until": "soon"}).status_code == 400
    assert client.patch("/api/user-state/o/r/2", json={}).status_code == 404


def test_views_with_encoded_names(client):
    assert client.put("/api/views/a%2Fb%20c", json={"state": {"x": 1}}).is_success
    assert client.get("/api/views").json() == {"views": [{"name": "a/b c", "state": {"x": 1}}]}
    assert client.delete("/api/views/a%2Fb%20c").is_success
    assert client.get("/api/views").json() == {"views": []}
    assert client.put("/api/views/a%2Fb%20c", json={"state": {"x": 2}}).is_success
    assert client.get("/api/views").json() == {"views": [{"name": "a/b c", "state": {"x": 2}}]}


def test_drafts(client, tmp_path):
    url = "/api/drafts/o/r/1"
    assert client.get(url).json() == {"drafts": {}}
    draft = {"text": "hi", "target": {"path": "a", "line": 1, "side": "RIGHT"}}
    assert client.put(url, json={"key": "new:x", "draft": draft}).is_success
    assert client.put(url, json={"key": "review", "draft": {"text": "", "event": "APPROVE"}})
    got = client.get(url).json()["drafts"]
    assert got["new:x"] == draft | {"at": got["new:x"]["at"]} and set(got) == {"new:x", "review"}
    assert client.put(url, json={"key": "new:x", "draft": None}).is_success
    assert set(client.get(url).json()["drafts"]) == {"review"}
    assert client.put(url, json={"key": "", "draft": None}).status_code == 400
    assert client.get("/api/drafts/o/r/2").status_code == 404
    with closing(db.connect(tmp_path / "var/triage.db")) as conn:
        assert conn.execute("SELECT data FROM drafts WHERE key = 'new:x'").fetchone()[0] is None
        # A draft does not expire by age.
        conn.execute("UPDATE drafts SET at = '2000-01-01T00:00:00Z'")
        conn.commit()
    assert set(client.get(url).json()["drafts"]) == {"review"}


def test_draft_import_maps_turn_ids_to_uids(client, tmp_path):
    with closing(db.connect(tmp_path / "var/triage.db")) as conn:
        conn.execute(
            "INSERT INTO agent_turns (id, uid, repo, number, head, merge_base, created_at, action,"
            " message, prompt, status) VALUES (7, 'u7', 'o/r', 1, 'h', 'b', 't', 'start', '', '',"
            " 'done')"
        )
        conn.execute("INSERT INTO drafts VALUES ('o/r', 1, 'review', 'z', '{\"text\": \"x\"}')")
        conn.execute("INSERT INTO drafts VALUES ('o/r', 1, 'close', '0', '{\"text\": \"y\"}')")
        conn.commit()
    at = db.now()
    head = "1" + "a" * 39
    drafts = {
        "o/r#1:reply:T": {"text": "a", "at": at},
        "o/r#1:review": {"text": "b", "at": at},
        "o/r#1:close": {"text": "b2", "at": at},
        "o/r#1:ai:0:reply:G": {"text": "c0", "at": at},
        "o/r#1:ai:7:reply:F": {"text": "c", "at": at},
        f"o/r#1:ai:{head}:reply:F": {"text": "d", "at": at},
        "o/r#1:agent:7": {"text": "e", "notes": [["k", {}]], "at": at},
        "o/r#1:ai:8:x": {"text": "f", "at": at},
        "o/r#2:review": {"text": "g", "at": at},
        "bad": {"text": "h", "at": at},
    }
    assert client.post("/api/drafts/import", json={"drafts": drafts}).json() == {"imported": 6}
    got = client.get("/api/drafts/o/r/1").json()["drafts"]
    assert {k: d["text"] for k, d in got.items()} == {
        "reply:T": "a",
        "review": "x",
        "close": "b2",
        f"ai:{'a' * 40}:reply:G": "c0",
        "ai:u7:reply:F": "c",
        f"ai:{head}:reply:F": "d",
        "agent:u7": "e",
    }
    assert got["agent:u7"]["notes"] == [["k", {}]]


def test_sync_rejects_unknown_repo(client):
    assert client.post("/api/sync", json={"slug": "x/y"}).status_code == 404


def test_meta_has_no_enums(client):
    # The first request starts the read of the rate limits.
    assert client.get("/api/meta").json()["rate_limits"] in (None, LIMITS)
    for _ in range(200):
        meta = client.get("/api/meta").json()
        if meta["rate_limits"]:
            break
        time.sleep(0.01)
    assert Path(meta.pop("root")).is_absolute()
    assert meta == {
        "me": "me",
        "repos": [
            {
                "slug": "o/r",
                "last_sync_at": None,
                "last_full_sync_at": "t",
                "syncing": False,
                "last_error": None,
                "last_run": None,
                "permissions": {"bob": "write"},
                "queue_command": None,
            }
        ],
        "sync": None,
        "rows_version": 0,
        "warm": None,
        "rate_limits": LIMITS,
        "assess_settings": {"model": "claude-sonnet-5-5", "effort": "medium", "processes": 2},
        "assess": None,
        "last_assess": None,
        "store": None,
    }


def test_failed_rate_limit_read(client, monkeypatch):
    def fail(self):
        raise server.github.httpx.ConnectError("offline")

    monkeypatch.setattr(server.github.Client, "rate_limits", fail)
    assert sync_once(client)["last_error"] is None
    # The read after the sync runs after the sync frees its state.
    for _ in range(200):
        if client.get("/api/meta").json()["rate_limits"] == {"error": "ConnectError: offline"}:
            return
        time.sleep(0.01)
    raise TimeoutError


def test_hung_rate_limit_read_keeps_no_sync_busy(client, monkeypatch):
    release = threading.Event()
    reads = []

    def hang(self):
        reads.append(self)
        release.wait()
        return LIMITS

    monkeypatch.setattr(server.github.Client, "rate_limits", hang)
    assert sync_once(client)["syncing"] is False
    assert client.get("/api/meta").json()["sync"] is None
    # A second sync starts while the read hangs, and its read waits for none.
    assert sync_once(client)["last_error"] is None
    release.set()
    # One client serves all reads.
    assert len({id(c) for c in reads}) == 1


def test_rejects_other_hosts(client):
    assert client.get("/api/meta", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/api/meta", headers={"host": "localhost:8765"}).is_success


def test_allows_extra_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(server.github, "token", lambda root: "t")
    monkeypatch.setattr(server.github.Client, "rate_limits", lambda self: LIMITS)
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[Repo(slug="o/r")])
    client = TestClient(server.app(cfg, hosts=["mini.tail1.ts.net"]), base_url="http://127.0.0.1")
    # A proxy such as `tailscale serve` sends the host name of the client.
    assert client.get("/api/meta", headers={"host": "mini.tail1.ts.net"}).is_success
    assert client.get("/api/meta", headers={"host": "localhost"}).is_success
    assert client.get("/api/meta", headers={"host": "evil.example"}).status_code == 400


def test_rejects_bad_bodies(client):
    url = "/api/user-state/o/r/1"
    plain = {"content-type": "text/plain"}
    assert client.patch(url, content='{"note": "x"}', headers=plain).status_code == 415
    assert client.post("/api/sync", content="{}", headers=plain).status_code == 415
    assert client.put("/api/views/v", content="{}", headers=plain).status_code == 415
    as_json = {"content-type": "application/json"}
    assert client.patch(url, content="{", headers=as_json).status_code == 400
    assert client.post("/api/sync", content="[]", headers=as_json).status_code == 400


def test_layout(client):
    assert client.get("/api/layout").json() == {"layout": None}
    layout = {"order": ["pin", "number"], "widths": {"title": 300}}
    assert client.put("/api/layout", json={"layout": layout}).json() == {"layout": layout}
    assert client.put("/api/layout", json={"layout": {"order": []}}).is_success
    assert client.get("/api/layout").json() == {"layout": {"order": []}}
    assert client.put("/api/layout", json={"layout": [1]}).status_code == 400
    plain = {"content-type": "text/plain"}
    assert client.put("/api/layout", content="{}", headers=plain).status_code == 415


class ReviewClient:
    """Records the review mutations. The PR has no pending review.

    `heads` are the heads that the state reads see, one for each read; the last one stays.
    `fail` names a mutation that GitHub refuses. `approved` is the commit of the approval of the
    user; an approval sets it. `draft` is the draft state of the open PR.
    """

    def __init__(self, heads=("a" * 40,), fail=None, approved=None, draft=False):
        self.heads = list(heads)
        self.fail = fail
        self.approved = approved
        self.draft = draft
        self.nodes = {}
        self.calls = []
        self.viewer = "me"

    def run(self, query, **v):
        if query == server.github.VIEWER:
            return {"viewer": {"login": self.viewer}}
        if query == server.review.STATE:
            head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            mine = {"viewerDidAuthor": True, "state": "APPROVED"}
            latest = [mine | {"commit": {"oid": self.approved}}] if self.approved else []
            return {
                "node": {
                    "headRefOid": head,
                    "baseRefOid": "c" * 40,
                    "reviews": {"nodes": []},
                    "latestReviews": {"nodes": []},
                    "latestOpinionatedReviews": {"nodes": latest},
                }
            }
        if query == server.review.NODE:
            return {"node": self.nodes.get(v["id"])}
        if query == server.review.PR_STATE:
            return {"node": {"state": "OPEN", "isDraft": self.draft}}
        name = query.split("{")[1].split("(")[0].strip()
        self.calls.append(name)
        if name == self.fail:
            raise GraphQLError([{"message": "refused"}])
        if v.get("event") == "APPROVE":
            self.approved = v["head"]
        if name == "closePullRequest":
            return {name: {"pullRequest": {"closedAt": "2026-12-01T10:00:00Z"}}}
        return {name: {"pullRequestReview": {"id": "R", "authorAssociation": "MEMBER"}}}


def review_app(tmp_path, monkeypatch, fake, queue_command=None):
    """Return a test client of a server with PR 1 and the fake GitHub client `fake`."""
    repo = Repo("o/r", queue_command=queue_command)
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[repo])
    conn = db.connect(cfg.db_path)
    f = {"head_sha": "a" * 40, "approvals": [], "changes_requested": [], "updated_at": "t"}
    f |= {"state": "open", "closed_at": None, "is_draft": fake.draft}
    conn.execute("INSERT INTO prs VALUES ('o/r', 1, 'id', 'open', NULL, ?)", (json.dumps(f),))
    conn.commit()
    monkeypatch.setattr(server.github, "token", lambda root: "t")
    monkeypatch.setattr(server.github, "Client", lambda token: fake)
    monkeypatch.setattr(
        server.panel.discussion, "read", lambda *a: {"items": [], "n": len(fake.calls)}
    )
    return TestClient(server.app(cfg), base_url="http://127.0.0.1")


URL = "/api/review/o/r/1"
APPROVE = {"event": "APPROVE", "body": "", "head": "a" * 40, "pending": None}


def test_review_writes(tmp_path, monkeypatch):
    fake = ReviewClient()
    client = review_app(tmp_path, monkeypatch, fake)
    thread = {
        "head": "a" * 40,
        "base": "c" * 40,
        "path": "a.rs",
        "line": 3,
        "side": "RIGHT",
        "body": "x",
    }
    stale = client.post(f"{URL}/thread", json={**thread, "base": "d" * 40})
    assert stale.status_code == 422 and not fake.calls
    out = client.post(f"{URL}/thread", json=thread).json()
    assert out["discussion"]["n"] == 2 and out["error"] is None and out["row"]["number"] == 1
    assert fake.calls == ["addPullRequestReview", "addPullRequestReviewThread"]
    stale = client.post(f"{URL}/thread", json={**thread, "head": "b" * 40})
    assert stale.status_code == 422 and "Sync" in stale.json()["error"]
    assert client.post(f"{URL}/thread", json={**thread, "side": "UP"}).status_code == 400
    assert client.post(f"{URL}/thread", json={**thread, "start_line": 2}).status_code == 400
    assert client.post(f"{URL}/edit", json={"id": "C", "base": "", "body": ""}).status_code == 400
    assert client.post(f"{URL}/edit", json={"id": "C", "body": "x"}).status_code == 400
    assert client.post(f"{URL}/title", json={"base": "a", "title": ""}).status_code == 400
    assert client.post(f"{URL}/nope", json={}).status_code == 404
    assert client.post("/api/review/o/r/2/discard", json={"pending": None}).status_code == 404
    # The repository has no queue command.
    assert client.post(f"{URL}/submit", json={**APPROVE, "queue": True}).status_code == 400
    assert client.post(f"{URL}/queue", json={"head": "a" * 40}).status_code == 400
    # Each submit names the head and the pending review that the UI showed.
    for key in ("head", "pending"):
        no_key = {k: v for k, v in APPROVE.items() if k != key}
        assert client.post(f"{URL}/submit", json=no_key).status_code == 400
    assert client.post(f"{URL}/discard", json={}).status_code == 400
    fake.calls.clear()
    out = client.post(f"{URL}/submit", json=APPROVE).json()
    assert fake.calls == ["addPullRequestReview"]
    assert out["row"]["approvals"] == [{"login": "me", "counts": True, "commit": "a" * 40}]
    # A second approval of the same commit is refused.
    again = client.post(f"{URL}/submit", json=APPROVE)
    assert again.status_code == 422 and again.json()["error"] == "You approved this commit already."
    # A pending review that the UI did not show.
    shown = {**APPROVE, "pending": {"id": "R_p", "comments": 1, "snapshot": "a" * 64}}
    mismatch = client.post(f"{URL}/submit", json=shown)
    assert mismatch.status_code == 422 and "Reload the discussion" in mismatch.json()["error"]

    # After the write, a failed read is no failure of the request.
    def fail(*a):
        raise RuntimeError("down")

    fake.nodes["T"] = {"__typename": "PullRequestReviewThread", "pullRequest": {"id": "id"}}
    monkeypatch.setattr(server.panel.discussion, "read", fail)
    out = client.post(f"{URL}/reply", json={"thread": "T", "body": "y"}).json()
    assert out["discussion"] is None and out["error"].startswith("Saved on GitHub")


@pytest.mark.parametrize(
    "node",
    [
        {"state": "SUBMITTED"},
        {"viewerDidAuthor": False},
        {"pullRequest": {"id": "other"}},
    ],
)
def test_delete_refuses_other_comments(tmp_path, monkeypatch, node):
    fake = ReviewClient()
    comment = {"__typename": "PullRequestReviewComment", "state": "PENDING"}
    comment |= {"viewerDidAuthor": True, "pullRequest": {"id": "id"}}
    fake.nodes["C"] = comment | node
    client = review_app(tmp_path, monkeypatch, fake)
    assert client.post(f"{URL}/delete", json={"comment": "C"}).status_code == 422
    assert fake.calls == []
    fake.nodes["C"] = comment
    assert client.post(f"{URL}/delete", json={"comment": "C"}).is_success
    assert fake.calls == ["deletePullRequestReviewComment"]


def test_title_goes_into_the_row(tmp_path, monkeypatch):
    fake = ReviewClient()
    fake.nodes["id"] = {"__typename": "PullRequest", "id": "id", "body": "", "title": "Old"}
    client = review_app(tmp_path, monkeypatch, fake)
    stale = client.post(f"{URL}/title", json={"base": "Older", "title": "New"})
    assert stale.status_code == 422 and "Reload" in stale.json()["error"]
    out = client.post(f"{URL}/title", json={"base": "Old", "title": "New"}).json()
    assert fake.calls == ["updatePullRequest"]
    assert out["row"]["title"] == "New" and out["error"] is None


def test_store_failure_after_the_write(tmp_path, monkeypatch):
    fake = ReviewClient()
    client = review_app(tmp_path, monkeypatch, fake)

    def fail(*a):
        raise RuntimeError("disk")

    monkeypatch.setattr(server.review, "store_verdict", fail)
    out = client.post(f"{URL}/submit", json=APPROVE)
    assert out.status_code == 200 and "store of the verdict failed" in out.json()["error"]


def test_write_with_no_answer(tmp_path, monkeypatch):
    class Lost(ReviewClient):
        def run(self, query, **v):
            if query.lstrip().startswith("mutation"):
                raise server.github.httpx.ReadTimeout("timed out")
            return super().run(query, **v)

    client = review_app(tmp_path, monkeypatch, Lost())
    out = client.post(f"{URL}/submit", json=APPROVE)
    assert out.status_code == 502 and "can have reached GitHub" in out.json()["error"]


def test_queue(tmp_path, monkeypatch):
    fake = ReviewClient()
    client = review_app(tmp_path, monkeypatch, fake, queue_command="q")
    assert (
        client.post(
            f"{URL}/submit", json={**APPROVE, "event": "COMMENT", "queue": True}
        ).status_code
        == 400
    )
    # With no approval of the user, the queue action is refused.
    refused = client.post(f"{URL}/queue", json={"head": "a" * 40})
    assert refused.status_code == 422 and "not of this commit" in refused.json()["error"]
    out = client.post(f"{URL}/submit", json={**APPROVE, "queue": True}).json()
    assert out["error"] is None and fake.calls == ["addPullRequestReview", "addComment"]
    # The queue action alone checks the head first.
    fake.calls.clear()
    assert client.post(f"{URL}/queue", json={"head": "a" * 40}).is_success
    stale = client.post(f"{URL}/queue", json={"head": "b" * 40})
    assert stale.status_code == 422 and fake.calls == ["addComment"]


def test_queue_needs_an_approval_of_the_head(tmp_path, monkeypatch):
    fake = ReviewClient(approved="b" * 40)
    client = review_app(tmp_path, monkeypatch, fake, queue_command="q")
    refused = client.post(f"{URL}/queue", json={"head": "a" * 40})
    assert refused.status_code == 422 and "not of this commit, aaaaaaa" in refused.json()["error"]
    assert fake.calls == []
    # An approval of an older commit does not stop a new approval.
    out = client.post(f"{URL}/submit", json={**APPROVE, "queue": True}).json()
    assert out["error"] is None and fake.calls == ["addPullRequestReview", "addComment"]


def test_close_draft_and_ready_store_the_state(tmp_path, monkeypatch):
    fake = ReviewClient(draft=True)
    client = review_app(tmp_path, monkeypatch, fake)
    assert client.post(f"{URL}/draft", json={"x": 1}).status_code == 400
    refused = client.post(f"{URL}/draft", json={})
    assert refused.status_code == 422 and "a draft on GitHub already" in refused.json()["error"]
    out = client.post(f"{URL}/ready", json={}).json()
    assert out["error"] is None and out["row"]["is_draft"] is False
    fake.draft = False
    assert client.post(f"{URL}/draft", json={}).json()["row"]["is_draft"] is True
    out = client.post(f"{URL}/close?discussion=0", json={"body": "bye"}).json()
    assert out["error"] is None and out["row"]["state"] == "closed"
    # The close time comes from GitHub, and the caller asked for no discussion.
    assert out["row"]["closed_at"] == "2026-12-01T10:00:00Z" and out["discussion"] is None
    assert fake.calls == [
        "markPullRequestReadyForReview",
        "convertPullRequestToDraft",
        "addComment",
        "closePullRequest",
    ]


def test_close_that_fails_after_the_comment(tmp_path, monkeypatch):
    fake = ReviewClient(fail="closePullRequest")
    client = review_app(tmp_path, monkeypatch, fake)
    out = client.post(f"{URL}/close", json={"body": "bye"})
    # The comment is on GitHub, so the request does not fail: a retry would comment again.
    assert out.status_code == 200
    assert out.json()["error"] == "Commented, but not closed: refused"
    assert out.json()["row"]["state"] == "open"
    refused = client.post(f"{URL}/close", json={"body": ""})
    assert refused.status_code == 422 and refused.json()["error"] == "refused"


def test_failed_read_before_a_write(tmp_path, monkeypatch):
    class Down(ReviewClient):
        def run(self, query, **v):
            request = httpx.Request("POST", "https://api.github.com/graphql")
            response = httpx.Response(401, request=request)
            raise httpx.HTTPStatusError(
                "Client error '401'\nFor more information", request=request, response=response
            )

    client = review_app(tmp_path, monkeypatch, Down())
    out = client.post(f"{URL}/submit", json=APPROVE)
    assert out.status_code == 502
    assert out.json()["error"] == "GitHub read failed: HTTPStatusError: Client error '401'"


def test_refused_approval_sends_no_queue_comment(tmp_path, monkeypatch):
    fake = ReviewClient(fail="addPullRequestReview")
    client = review_app(tmp_path, monkeypatch, fake, queue_command="q")
    out = client.post(f"{URL}/submit", json={**APPROVE, "queue": True})
    assert out.status_code == 422 and out.json()["error"] == "refused"
    assert fake.calls == ["addPullRequestReview"]


def test_head_moves_between_the_approval_and_the_queue(tmp_path, monkeypatch):
    fake = ReviewClient(heads=("a" * 40, "b" * 40))
    client = review_app(tmp_path, monkeypatch, fake, queue_command="q")
    out = client.post(f"{URL}/submit", json={**APPROVE, "queue": True}).json()
    assert out["error"].startswith("Approved, but not queued") and "Sync" in out["error"]
    assert out["row"]["approvals"] == [{"login": "me", "counts": True, "commit": "a" * 40}]
    assert fake.calls == ["addPullRequestReview"]


def wait_idle(client):
    for _ in range(200):
        [repo] = client.get("/api/meta").json()["repos"]
        if not repo["syncing"]:
            return repo
        time.sleep(0.01)
    raise TimeoutError


def sync_once(client):
    # The Syncer clears `syncing` just before it frees the lock, so a quick POST can get 409.
    while client.post("/api/sync", json={}).status_code == 409:
        time.sleep(0.01)
    return wait_idle(client)


def test_sync_runs_one_at_a_time(client, monkeypatch):
    stepped, release = threading.Event(), threading.Event()

    def pause(step, *args):
        step(*args)
        stepped.set()
        release.wait()
        stepped.clear()
        release.clear()

    def facts(client, conn, config, repo, step, quick):
        assert quick
        pause(step, "Open PRs", 40, 120)
        return {}, ["node"]

    def git(conn, repo, nodes, step):
        assert nodes == ["node"]
        pause(step, "Conflicts", 1, 2)
        return {"git_error": None}

    monkeypatch.setattr(server.sync, "sync_facts", facts)
    monkeypatch.setattr(server.sync, "sync_git", git)
    assert client.post("/api/sync", json={}).status_code == 202
    assert client.post("/api/sync", json={"slug": "o/r"}).status_code == 409
    stepped.wait()
    meta = client.get("/api/meta").json()
    assert meta["sync"].pop("started_at")
    assert meta["sync"] == {
        "repo": "o/r",
        "full": False,
        "phase": "github",
        "step": "Open PRs",
        "done": 40,
        "total": 120,
    }
    assert meta["rows_version"] == 0
    release.set()
    # The rows are written before the git steps run.
    while not stepped.wait(0.01) or client.get("/api/meta").json()["sync"]["phase"] != "git":
        pass
    meta = client.get("/api/meta").json()
    assert meta["sync"]["step"] == "Conflicts" and meta["rows_version"] == 1
    release.set()
    repo = wait_idle(client)
    assert repo["last_error"] is None
    assert repo["last_run"]["cost"] == 0 and repo["last_run"]["full"] is False
    meta = client.get("/api/meta").json()
    assert meta["sync"] is None and meta["rows_version"] == 2


def test_full_sync(client, monkeypatch):
    calls = []
    monkeypatch.setattr(server.sync, "sync_facts", lambda *a: calls.append(a[5]) or ({}, []))
    while client.post("/api/sync", json={"full": True}).status_code == 409:
        time.sleep(0.01)
    assert wait_idle(client)["last_run"]["full"] is True
    assert calls == [False]


def test_sync_with_no_full_sync_yet_is_full(client, monkeypatch, tmp_path):
    conn = db.connect(tmp_path / "var" / "triage.db")
    with conn:
        conn.execute("DELETE FROM repos")
    calls = []
    monkeypatch.setattr(server.sync, "sync_facts", lambda *a: calls.append(a[5]) or ({}, []))
    assert sync_once(client)["last_run"]["full"] is True
    assert calls == [False]


def test_sync_errors(client, monkeypatch):
    def fail(*a):
        raise RuntimeError("boom")

    def no_token(root):
        raise SystemExit("no token")

    monkeypatch.setattr(server.sync, "sync_facts", fail)
    assert sync_once(client)["last_error"] == "RuntimeError: boom"
    monkeypatch.setattr(server.sync, "sync_facts", lambda *a: ({}, []))
    monkeypatch.setattr(server.sync, "sync_git", lambda *a: {"git_error": "fetch failed"})
    assert sync_once(client)["last_error"] == "fetch failed"
    monkeypatch.setattr(server.sync, "sync_git", lambda *a: {"git_error": None})
    assert sync_once(client)["last_error"] is None
    # An error before the repository loop also sets the error.
    monkeypatch.setattr(server.github, "token", no_token)
    assert sync_once(client)["last_error"] == "SystemExit: no token"


def test_refresh(client, monkeypatch):
    def refresh(client, conn, repo, number):
        conn.execute("UPDATE prs SET facts = json_set(facts, '$.title', 'new')")
        conn.commit()

    monkeypatch.setattr(server.sync, "refresh_pr", refresh)
    assert client.post("/api/refresh/o/r/1", json={}).json()["row"]["title"] == "new"
    assert client.post("/api/refresh/o/r/2", json={}).status_code == 404
    monkeypatch.setattr(server.sync, "refresh_pr", lambda *a: 1 / 0)
    out = client.post("/api/refresh/o/r/1", json={})
    assert (out.status_code, out.json()) == (
        502,
        {"error": "refresh failed: ZeroDivisionError: division by zero"},
    )


def test_refresh_and_sync_do_not_overlap(client, monkeypatch):
    started, release = threading.Event(), threading.Event()
    order = []

    def refresh(client, conn, repo, number):
        started.set()
        release.wait()
        order.append("refresh")

    monkeypatch.setattr(server.sync, "refresh_pr", refresh)
    monkeypatch.setattr(server.sync, "sync_facts", lambda *a: order.append("sync") or ({}, []))
    first = threading.Thread(target=client.post, args=("/api/refresh/o/r/1",), kwargs={"json": {}})
    first.start()
    started.wait()
    # A sync waits for the refresh that runs.
    assert client.post("/api/sync", json={}).status_code == 202
    # A refresh while a sync runs does nothing: the sync reads the PR too.
    assert client.post("/api/refresh/o/r/1", json={}).status_code == 409
    release.set()
    first.join()
    wait_idle(client)
    assert order == ["refresh", "sync"]


@pytest.mark.parametrize(
    "path, body",
    [
        (f"{URL}/submit", APPROVE),
        (f"{URL}/comment", {"body": "hello"}),
        ("/api/assignee/o/r/1", {"login": "bob", "assigned": True}),
    ],
)
def test_writes_refuse_a_token_of_another_user(tmp_path, monkeypatch, path, body):
    fake = ReviewClient()
    fake.viewer = "other"
    client = review_app(tmp_path, monkeypatch, fake)
    response = client.post(path, json=body)
    assert response.status_code == 422
    assert "token belongs to other" in response.json()["error"]
    assert fake.calls == []


def test_rows_detect_external_assessments(client, tmp_path):
    current = client.get("/api/rows").json()
    url = f"/api/rows?after={current['assessment_id']}"
    assert "rows" not in client.get(url).json()
    with db.connect(tmp_path / "var/triage.db") as writer:
        writer.execute(
            """INSERT INTO assessments(repo, number, assessed_at, head_sha, data)
               VALUES ('o/r', 1, '2026-01-01', 'h', '{"summary":"new"}')"""
        )
    assert client.get(url).json()["rows"][0]["assessment"]["summary"] == "new"


def test_inline_post_route(tmp_path, monkeypatch):
    fake = ReviewClient()
    client = review_app(tmp_path, monkeypatch, fake)
    body = {
        "head": "a" * 40,
        "base": "c" * 40,
        "path": "a.rs",
        "line": 3,
        "side": "RIGHT",
        "body": "one comment",
    }
    assert client.post(f"{URL}/inline", json={**body, "base": "d" * 40}).status_code == 422
    assert not fake.calls
    assert client.post(f"{URL}/inline", json=body).status_code == 200
    assert fake.calls == ["addPullRequestReview"]
    assert client.post(f"{URL}/inline", json={**body, "start_line": 1}).status_code == 400
    fake.nodes["T"] = {"__typename": "PullRequestReviewThread", "pullRequest": {"id": "id"}}
    assert client.post(f"{URL}/inline", json={"thread": "T", "body": "reply"}).status_code == 200
    assert fake.calls[-1] == "addPullRequestReviewThreadReply"
    assert client.post(f"{URL}/inline", json={**body, "thread": "T"}).status_code == 400


def test_assess_runs_in_the_background_and_stops(client, monkeypatch, tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    def run(cfg, conn, gh, selection, cancel, progress):
        calls.append(selection)
        progress({"phase": "assess", "done": 1, "total": 3, "failed": 0, "items": []})
        started.set()
        release.wait(5)
        return {"assessed": 1, "failed": [], "stopped": "cancelled" if cancel.is_set() else None}

    monkeypatch.setattr(server.triage_pass, "run", run)
    assert client.post("/api/assess", json={"numbers": [1]}).status_code == 400
    assert client.post("/api/assess", json={"slug": "x/y"}).status_code == 404
    assert client.post("/api/assess", json={"all": "yes"}).status_code == 400
    assert client.post("/api/assess", json={"stale": []}).status_code == 400
    assert client.post("/api/assess", json={"stale": ["fresh"]}).status_code == 400
    both = {"slug": "o/r", "numbers": [1], "stale": ["code"]}
    assert client.post("/api/assess", json=both).status_code == 400
    assert client.post("/api/assess", json={"stale": ["code"], "all": True}).status_code == 400
    assert client.post("/api/assess", json={"exclude": [{"slug": "o/r"}]}).status_code == 400
    one = {"slug": "o/r", "numbers": [1], "exclude": [{"slug": "o/r", "number": 2}]}
    assert client.post("/api/assess", json=one).status_code == 400
    assert client.post("/api/assess", json={"slug": "o/r", "numbers": [1]}).status_code == 202
    started.wait(5)
    meta = client.get("/api/meta").json()
    assert meta["assess"]["done"] == 1 and meta["assess"]["total"] == 3
    assert meta["assess"]["phase"] == "assess" and meta["assess"]["started_at"]
    assert client.post("/api/assess", json={}).status_code == 409
    # A sync and a refresh run during a pass.
    assert client.post("/api/sync", json={}).status_code == 202
    assert wait_idle(client)["last_error"] is None
    monkeypatch.setattr(server.sync, "refresh_pr", lambda *a: None)
    assert client.post("/api/refresh/o/r/1", json={}).status_code == 200
    assert client.delete("/api/assess").json() == {"stopping": True}
    release.set()
    deadline = time.monotonic() + 5
    while client.get("/api/meta").json()["assess"] and time.monotonic() < deadline:
        time.sleep(0.01)
    meta = client.get("/api/meta").json()
    assert meta["assess"] is None and meta["last_assess"]["stopped"] == "cancelled"
    assert calls == [{"slug": "o/r", "numbers": [1]}]
    # The report persists for the next server.
    report = json.loads((tmp_path / "var" / "last-assess.json").read_text())
    assert report == meta["last_assess"]
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[Repo(slug="o/r")])
    assert server.Syncer(cfg, False).last_assess == report


def test_server_stop_stops_a_pass(client, monkeypatch, tmp_path):
    def run(cfg, conn, gh, selection, cancel, progress):
        return {"assessed": 0, "failed": [], "stopped": "cancelled" if cancel.wait(5) else None}

    monkeypatch.setattr(server.triage_pass, "run", run)
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[Repo(slug="o/r")])
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as c:
        assert c.post("/api/assess", json={"slug": "o/r", "numbers": [1]}).status_code == 202
    report = json.loads((tmp_path / "var" / "last-assess.json").read_text())
    assert report["stopped"] == "cancelled"


def test_store_cycles_at_start_around_a_sync_and_at_stop(client, monkeypatch, tmp_path, s3):
    monkeypatch.setattr(store, "client", lambda _: s3)
    cfg = Config("me", tmp_path, 30, [Repo(slug="o/r")], store=Store("e", "r", "b", "a", "s"))
    assert client.patch("/api/user-state/o/r/1", json={"note": "n"}).is_success
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as c:
        assert s3.calls[0] == ("list", "") and "v1/pr/o/r/1.json.gz" in s3.objects
        meta = c.get("/api/meta").json()
        assert meta["store"]["at"] and meta["store"]["error"] is None
        s3.calls.clear()
        # Another machine changes the note.
        doc = s3.doc("v1/pr/o/r/1.json.gz")
        doc["state"] |= {"note": "other", "updated_at": "2099-01-01T00:00:00Z"}
        s3.put_object(Bucket="b", Key="v1/pr/o/r/1.json.gz", Body=store.encode(doc)[0])
        version = meta["rows_version"]
        sync_once(c)
        assert [k for k, _ in s3.calls].count("list") == 2
        assert c.get("/api/meta").json()["rows_version"] > version + 1
        assert c.get("/api/rows").json()["rows"][0]["user"]["note"] == "other"
        c.patch("/api/user-state/o/r/1", json={"note": "last"})
        s3.calls.clear()
    assert s3.calls == [("list", ""), ("put", "v1/pr/o/r/1.json.gz")]


def test_store_timer_runs_a_cycle_each_60_s(monkeypatch, tmp_path):
    cycles = []
    report = {"errors": [], "changed": 0}
    monkeypatch.setattr(store, "run", lambda config, lock: cycles.append(config) or report)
    cfg = Config("me", tmp_path, 30, [], store=Store("e", "r", "b", "a", "s"))

    # Nothing writes to the database between the ticks, and each tick runs a cycle.
    class Stop:
        ticks = 0

        def wait(self, seconds):
            assert seconds == 60
            self.ticks += 1
            return self.ticks > 3

    syncer = server.Syncer(cfg, False)
    syncer.store_timer(Stop())
    assert cycles == [cfg] * 3 and syncer.store_status["error"] is None


def test_failed_store_cycle(client, monkeypatch, tmp_path):
    def fail(*args):
        raise OSError("offline")

    monkeypatch.setattr(store, "run", fail)
    cfg = Config("me", tmp_path, 30, [Repo(slug="o/r")], store=Store("e", "r", "b", "a", "s"))
    c = TestClient(server.app(cfg), base_url="http://127.0.0.1")
    assert c.get("/api/meta").json()["store"] == {"at": None, "error": "OSError: offline"}
    assert c.get("/api/rows").is_success
