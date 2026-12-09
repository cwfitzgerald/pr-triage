import json

import pytest

from pr_triage import db, review
from pr_triage.config import Repo
from pr_triage.github import GraphQLError

HEAD = "a" * 40


class FakeClient:
    """Answers the state query with `head` and `pending`, and records each mutation."""

    def __init__(self, pending=None, head=HEAD, fail=None):
        self.head = head
        self.pending = pending
        self.fail = fail
        self.calls = []

    def run(self, query: str, **v) -> dict:
        if query == review.STATE:
            nodes = [{"id": self.pending}] if self.pending else []
            return {"node": {"headRefOid": self.head, "reviews": {"nodes": nodes}}}
        name = query.split("{")[1].split("(")[0].strip()
        self.calls.append((name, v))
        if name == self.fail:
            raise GraphQLError([{"message": "Can not approve your own pull request"}])
        if name == "addPullRequestReview":
            self.pending = "R_new"
            return {name: {"pullRequestReview": {"id": "R_new"}}}
        return {name: {}}


TARGET = {"path": "a.rs", "line": 9, "side": "RIGHT", "start_line": 7, "start_side": "LEFT"}


def test_thread_goes_into_a_new_pending_review_at_the_head():
    c = FakeClient()
    review.add_thread(c, "PR_1", HEAD, TARGET, "hi")
    assert c.calls == [
        ("addPullRequestReview", {"pr": "PR_1", "head": HEAD}),
        (
            "addPullRequestReviewThread",
            {
                "review": "R_new",
                "path": "a.rs",
                "line": 9,
                "side": "RIGHT",
                "startLine": 7,
                "startSide": "LEFT",
                "body": "hi",
            },
        ),
    ]
    # The second thread uses the pending review.
    review.add_thread(c, "PR_1", HEAD, {**TARGET, "start_line": None, "start_side": None}, "x")
    assert c.calls[2][0] == "addPullRequestReviewThread"
    assert c.calls[2][1]["review"] == "R_new" and c.calls[2][1]["startLine"] is None


def test_thread_on_another_head_is_refused():
    c = FakeClient(head="b" * 40)
    with pytest.raises(review.ReviewError, match="Sync"):
        review.add_thread(c, "PR_1", HEAD, TARGET, "hi")
    assert c.calls == []


def test_reply_edit_delete_discard():
    c = FakeClient(pending="R_p")
    review.reply(c, "PR_1", "T_1", "yes")
    review.edit(c, "C_1", "new")
    review.delete(c, "C_1")
    review.discard(c, "PR_1")
    assert c.calls == [
        ("addPullRequestReviewThreadReply", {"review": "R_p", "thread": "T_1", "body": "yes"}),
        ("updatePullRequestReviewComment", {"id": "C_1", "body": "new"}),
        ("deletePullRequestReviewComment", {"id": "C_1"}),
        ("deletePullRequestReview", {"review": "R_p"}),
    ]
    # A reply with no pending review makes one, so the reply is pending too.
    c = FakeClient()
    review.reply(c, "PR_1", "T_1", "yes")
    assert [name for name, _ in c.calls] == [
        "addPullRequestReview",
        "addPullRequestReviewThreadReply",
    ]
    with pytest.raises(review.ReviewError, match="no pending"):
        review.discard(FakeClient(), "PR_1")


@pytest.fixture
def conn(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    facts = {"approvals": [{"login": "x", "counts": True}], "changes_requested": ["me", "y"]}
    conn.execute("INSERT INTO prs VALUES ('o/r', 5, 'PR_5', 'open', NULL, ?)", (json.dumps(facts),))
    conn.execute("INSERT INTO permissions VALUES ('o/r', 'me', 'write')")
    return conn


def stored(conn):
    (text,) = conn.execute("SELECT facts FROM prs").fetchone()
    return json.loads(text)


def test_submit_uses_the_pending_review_or_makes_a_review(conn):
    repo = Repo(slug="o/r")
    c = FakeClient(pending="R_p")
    review.submit(c, conn, repo, "me", 5, "COMMENT", "body")
    c2 = FakeClient()
    review.submit(c2, conn, repo, "me", 5, "REQUEST_CHANGES", "no")
    assert c.calls == [
        ("submitPullRequestReview", {"review": "R_p", "event": "COMMENT", "body": "body"})
    ]
    assert c2.calls == [
        ("addPullRequestReview", {"pr": "PR_5", "event": "REQUEST_CHANGES", "body": "no"})
    ]
    assert stored(conn)["approvals"] == [{"login": "x", "counts": True}]


def test_verdict_goes_into_the_row(conn):
    review.submit(FakeClient(), conn, Repo(slug="o/r"), "me", 5, "APPROVE", None)
    f = stored(conn)
    assert f["approvals"] == [{"login": "x", "counts": True}, {"login": "me", "counts": True}]
    assert f["changes_requested"] == ["y"]
    review.submit(FakeClient(), conn, Repo(slug="o/r"), "me", 5, "REQUEST_CHANGES", "no")
    f = stored(conn)
    assert f["approvals"] == [{"login": "x", "counts": True}]
    assert f["changes_requested"] == ["y", "me"]


def test_submit_on_another_head_is_refused(conn):
    c = FakeClient(head="b" * 40)
    with pytest.raises(review.ReviewError, match="Sync"):
        review.submit(c, conn, Repo(slug="o/r"), "me", 5, "APPROVE", None, HEAD)
    assert c.calls == [] and stored(conn)["approvals"] == [{"login": "x", "counts": True}]


def test_refusal_keeps_the_row_and_has_the_github_text(conn):
    c = FakeClient(fail="addPullRequestReview")
    with pytest.raises(review.ReviewError, match="own pull request"):
        review.submit(c, conn, Repo(slug="o/r"), "me", 5, "APPROVE", None)
    assert stored(conn)["approvals"] == [{"login": "x", "counts": True}]


def test_queue_adds_a_comment():
    c = FakeClient()
    review.queue(c, "PR_1", "@mergifyio queue")
    assert c.calls == [("addComment", {"pr": "PR_1", "body": "@mergifyio queue"})]
