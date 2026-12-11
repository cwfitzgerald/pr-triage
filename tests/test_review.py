import json

import httpx
import pytest

from pr_triage import db, review
from pr_triage.config import Repo
from pr_triage.github import GraphQLError

HEAD = "a" * 40
COMMENTS = [{"id": "C1", "body": "first"}, {"id": "C2", "body": "second"}]
SHOWN = {"id": "R_p", "comments": 2, "snapshot": review.comment_snapshot(2, COMMENTS)}


class FakeClient:
    """Answers the state and node queries, and records each mutation.

    `pending` is the pending review as `{id, comments, commit}`, or None. `approved` is the commit
    of the approval of the user, or None. `nodes` maps a node ID to its answer. `fail` names a
    mutation that GitHub refuses, `lost` one with no answer. `status` is the HTTP status of the
    answer to each mutation. `state` and `draft` are the state of the PR.
    """

    def __init__(
        self,
        pending=None,
        head=HEAD,
        nodes=None,
        fail=None,
        lost=None,
        approved=None,
        status=200,
        state="OPEN",
        draft=False,
    ):
        self.head = head
        self.state = state
        self.draft = draft
        self.pending = pending
        self.approved = approved
        self.status = status
        self.nodes = nodes or {}
        self.fail = fail
        self.lost = lost
        self.calls = []

    def run(self, query: str, **v) -> dict:
        if query == review.STATE:
            p = self.pending
            nodes = (
                [
                    {
                        "id": p["id"],
                        "commit": {"oid": p["commit"]},
                        "comments": {
                            "totalCount": p["comments"],
                            "nodes": p.get("nodes", COMMENTS),
                            "pageInfo": p.get("pageInfo", {"hasNextPage": False}),
                        },
                    }
                ]
                if p
                else []
            )
            # A comment after the approval does not hide it.
            mine = {"viewerDidAuthor": True, "commit": {"oid": self.approved}}
            return {
                "node": {
                    "headRefOid": self.head,
                    "reviews": {"nodes": nodes},
                    "latestReviews": {"nodes": [mine | {"state": "COMMENTED"}]},
                    "latestOpinionatedReviews": {
                        "nodes": [mine | {"state": "APPROVED"}] if self.approved else []
                    },
                }
            }
        if query == review.NODE:
            return {"node": self.nodes.get(v["id"])}
        if query == review.PR_STATE:
            return {"node": {"state": self.state, "isDraft": self.draft}}
        name = query.split("{")[1].split("(")[0].strip()
        self.calls.append((name, v))
        if name == self.fail:
            raise GraphQLError([{"message": "Can not approve your own pull request"}])
        if name == self.lost:
            raise httpx.ReadTimeout("timed out")
        if self.status != 200:
            request = httpx.Request("POST", "https://api.github.com/graphql")
            response = httpx.Response(self.status, request=request)
            raise httpx.HTTPStatusError("error", request=request, response=response)
        if name == "addPullRequestReview" and "event" not in v and "threads" not in v:
            self.pending = {"id": "R_new", "comments": 0, "commit": v["head"]}
            return {name: {"pullRequestReview": {"id": "R_new"}}}
        if name == "closePullRequest":
            return {name: {"pullRequest": {"closedAt": CLOSED_AT}}}
        return {name: {"pullRequestReview": {"id": "R", "authorAssociation": "MEMBER"}}}


CLOSED_AT = "2026-12-01T10:00:00Z"


def pending(commit=HEAD):
    return {**SHOWN, "commit": commit}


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
    # A pending review of an older commit takes new threads.
    c = FakeClient(pending=pending("b" * 40))
    review.add_thread(c, "PR_1", HEAD, TARGET, "hi")
    assert [(name, v["review"]) for name, v in c.calls] == [("addPullRequestReviewThread", "R_p")]


MINE = {
    "__typename": "PullRequestReviewComment",
    "state": "PENDING",
    "viewerDidAuthor": True,
    "body": "old",
    "pullRequest": {"id": "PR_1"},
}
THREAD = {"__typename": "PullRequestReviewThread", "pullRequest": {"id": "PR_1"}}


def test_reply_edit_delete_discard():
    c = FakeClient(pending=pending("b" * 40), nodes={"C_1": MINE, "T_1": THREAD})
    # A pending review of an older commit takes replies.
    review.reply(c, "PR_1", "T_1", "yes")
    review.delete(c, "PR_1", "C_1")
    review.discard(c, "PR_1", SHOWN)
    assert c.calls == [
        ("addPullRequestReviewThreadReply", {"review": "R_p", "thread": "T_1", "body": "yes"}),
        ("deletePullRequestReviewComment", {"id": "C_1"}),
        ("deletePullRequestReview", {"review": "R_p"}),
    ]
    # A reply with no pending review makes one, so the reply is pending too.
    c = FakeClient(nodes={"T_1": THREAD})
    review.reply(c, "PR_1", "T_1", "yes")
    assert [name for name, _ in c.calls] == [
        "addPullRequestReview",
        "addPullRequestReviewThreadReply",
    ]
    with pytest.raises(review.ReviewError, match="no pending"):
        review.discard(FakeClient(), "PR_1", None)


@pytest.mark.parametrize(
    "node",
    [
        None,
        THREAD,
        MINE | {"state": "SUBMITTED"},
        MINE | {"viewerDidAuthor": False},
        MINE | {"pullRequest": {"id": "PR_2"}},
    ],
)
def test_delete_only_a_pending_comment_of_the_user_in_the_pr(node):
    c = FakeClient(nodes={"C_1": node})
    with pytest.raises(review.ReviewError):
        review.delete(c, "PR_1", "C_1")
    assert c.calls == []


PR = {"__typename": "PullRequest", "id": "PR_1", "body": "a\r\nb", "title": "Fix"}


def test_edit_each_text_of_the_pr():
    texts = {
        "PR_1": PR,
        "IC_1": {"__typename": "IssueComment", "body": "x", "issuePr": {"id": "PR_1"}},
        "R_1": {"__typename": "PullRequestReview", "body": "", "pullRequest": {"id": "PR_1"}},
        # A comment of another user: GitHub decides.
        "C_1": MINE | {"state": "SUBMITTED", "viewerDidAuthor": False},
    }
    c = FakeClient(nodes=texts)
    # The line ends do not count.
    review.edit(c, "PR_1", "PR_1", "a\nb", "new")
    for node in ("IC_1", "R_1", "C_1"):
        review.edit(c, "PR_1", node, texts[node]["body"], "new")
    review.retitle(c, "PR_1", "Fix", "Fix it")
    assert c.calls == [
        ("updatePullRequest", {"id": "PR_1", "text": "new"}),
        ("updateIssueComment", {"id": "IC_1", "text": "new"}),
        ("updatePullRequestReview", {"id": "R_1", "text": "new"}),
        ("updatePullRequestReviewComment", {"id": "C_1", "text": "new"}),
        ("updatePullRequest", {"id": "PR_1", "text": "Fix it"}),
    ]
    assert "title: $text" in review.UPDATE.format(name="n", key="k", field="title")


def test_edit_of_a_changed_text_or_of_another_pr_is_refused():
    other = {"__typename": "IssueComment", "body": "x", "issuePr": {"id": "PR_2"}}
    c = FakeClient(nodes={"PR_1": PR, "IC_2": other, "T_1": THREAD})
    with pytest.raises(review.ReviewError, match="changed after the edit started"):
        review.edit(c, "PR_1", "PR_1", "a", "new")
    with pytest.raises(review.ReviewError, match="changed after the edit started"):
        review.retitle(c, "PR_1", "Fox", "new")
    for node in ("IC_2", "T_1", "X"):
        with pytest.raises(review.ReviewError, match="not in this PR"):
            review.edit(c, "PR_1", node, "x", "new")
    assert c.calls == []


def test_reply_to_a_thread_of_another_pr_makes_no_pending_review():
    c = FakeClient(nodes={"T_1": THREAD | {"pullRequest": {"id": "PR_2"}}, "C_1": MINE})
    for thread in ("T_1", "C_1", "T_none"):
        with pytest.raises(review.ReviewError, match="not in this PR"):
            review.reply(c, "PR_1", thread, "yes")
    assert c.calls == []


@pytest.mark.parametrize(
    ("shown", "real"),
    [
        (None, pending()),
        (SHOWN, None),
        ({**SHOWN, "comments": 1}, pending()),
        (SHOWN | {"id": "x"}, pending()),
    ],
)
def test_submit_and_discard_refuse_another_pending_review(shown, real):
    c = FakeClient(pending=real)
    with pytest.raises(review.ReviewError, match="Reload"):
        review.submit(c, "PR_1", "COMMENT", None, HEAD, shown)
    with pytest.raises(review.ReviewError, match="Reload"):
        review.discard(c, "PR_1", shown)
    assert c.calls == []


def test_submit_uses_the_pending_review_or_makes_a_review_of_the_head():
    c = FakeClient(pending=pending())
    assert review.submit(c, "PR_1", "COMMENT", "body", HEAD, SHOWN) == "MEMBER"
    c2 = FakeClient()
    review.submit(c2, "PR_1", "REQUEST_CHANGES", "no", HEAD, None)
    assert c.calls == [
        ("submitPullRequestReview", {"review": "R_p", "event": "COMMENT", "body": "body"})
    ]
    assert c2.calls == [
        (
            "addPullRequestReview",
            {"pr": "PR_1", "head": HEAD, "event": "REQUEST_CHANGES", "body": "no"},
        )
    ]


def test_old_pending_review_is_not_approved():
    c = FakeClient(pending=pending("b" * 40))
    with pytest.raises(review.ReviewError, match="older commit"):
        review.submit(c, "PR_1", "APPROVE", None, HEAD, SHOWN)
    assert c.calls == []
    review.submit(c, "PR_1", "REQUEST_CHANGES", None, HEAD, SHOWN)
    # The UI can send the commit of the pending review too.
    review.submit(c, "PR_1", "COMMENT", None, HEAD, {**SHOWN, "commit": "b" * 40})
    assert [v["event"] for _, v in c.calls] == ["REQUEST_CHANGES", "COMMENT"]


def test_submit_on_another_head_is_refused():
    c = FakeClient(head="b" * 40)
    with pytest.raises(review.ReviewError, match="Sync"):
        review.submit(c, "PR_1", "APPROVE", None, HEAD, None)
    assert c.calls == []


def test_refusal_has_the_github_text():
    c = FakeClient(fail="addPullRequestReview")
    with pytest.raises(review.ReviewError, match="own pull request"):
        review.submit(c, "PR_1", "APPROVE", None, HEAD, None)


def test_write_with_no_answer_can_be_done():
    c = FakeClient(lost="addPullRequestReview")
    with pytest.raises(review.WriteUnknown, match="can have reached"):
        review.submit(c, "PR_1", "APPROVE", None, HEAD, None)
    with pytest.raises(review.WriteUnknown, match="HTTP 502"):
        review.submit(FakeClient(status=502), "PR_1", "APPROVE", None, HEAD, None)


def test_http_4xx_on_a_write_is_not_done():
    with pytest.raises(review.ReviewError, match="refused the write with HTTP 403"):
        review.submit(FakeClient(status=403), "PR_1", "APPROVE", None, HEAD, None)


def test_approval_of_an_approved_commit_is_refused():
    c = FakeClient(approved=HEAD)
    with pytest.raises(review.ReviewError, match="approved this commit already"):
        review.submit(c, "PR_1", "APPROVE", None, HEAD, None)
    assert c.calls == []
    # An approval of an older commit, and another verdict, go.
    review.submit(c, "PR_1", "COMMENT", "x", HEAD, None)
    review.submit(FakeClient(approved="b" * 40), "PR_1", "APPROVE", None, HEAD, None)


@pytest.fixture
def conn(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    x = {"login": "x", "counts": True, "commit": "c" * 40}
    facts = {"approvals": [x], "changes_requested": ["me", "y"]}
    conn.execute("INSERT INTO prs VALUES ('o/r', 5, 'PR_5', 'open', NULL, ?)", (json.dumps(facts),))
    return conn


def stored(conn):
    (text,) = conn.execute("SELECT facts FROM prs").fetchone()
    return json.loads(text)


def test_verdict_goes_into_the_row(conn):
    repo = Repo(slug="o/r")
    x = {"login": "x", "counts": True, "commit": "c" * 40}
    # With no known permission, the association decides, as in sync.
    review.store_verdict(conn, repo, 5, "me", True, "MEMBER", HEAD)
    f = stored(conn)
    assert f["approvals"] == [x, {"login": "me", "counts": True, "commit": HEAD}]
    assert f["changes_requested"] == ["y"]
    review.store_verdict(conn, repo, 5, "me", False, "MEMBER", HEAD)
    f = stored(conn)
    assert f["approvals"] == [x]
    assert f["changes_requested"] == ["y", "me"]
    # A known permission decides, and the shared config keeps its permissions.
    conn.execute("INSERT INTO permissions VALUES ('o/r', 'me', 'triage')")
    review.store_verdict(conn, repo, 5, "me", True, "MEMBER", HEAD)
    assert stored(conn)["approvals"][-1] == {"login": "me", "counts": False, "commit": HEAD}
    assert repo.permissions == {}


def test_close_with_and_without_a_message():
    c = FakeClient()
    assert review.close(c, "PR_1", " \n") == (CLOSED_AT, None)
    assert review.close(c, "PR_1", "Thanks, but no.") == (CLOSED_AT, None)
    assert c.calls == [
        ("closePullRequest", {"pr": "PR_1"}),
        ("addComment", {"pr": "PR_1", "body": "Thanks, but no."}),
        ("closePullRequest", {"pr": "PR_1"}),
    ]


def test_close_that_fails_after_the_comment_says_so():
    c = FakeClient(fail="closePullRequest")
    assert review.close(c, "PR_1", "bye")[1].startswith("Commented, but not closed: ")
    c = FakeClient(lost="closePullRequest")
    closed, error = review.close(c, "PR_1", "bye")
    assert closed is None and error.startswith("Commented. The close is not known: ")
    assert [name for name, _ in c.calls] == ["addComment", "closePullRequest"]
    # With no comment, the failure is the failure of the request.
    with pytest.raises(review.ReviewError, match="own pull request"):
        review.close(FakeClient(fail="closePullRequest"), "PR_1", "")


def test_close_with_a_comment_that_has_no_answer_says_that_it_can_be_on_github():
    c = FakeClient(lost="addComment")
    with pytest.raises(review.WriteUnknown, match="not closed, and the comment can be on GitHub"):
        review.close(c, "PR_1", "bye")
    assert [name for name, _ in c.calls] == ["addComment"]


@pytest.mark.parametrize(
    ("state", "draft", "action", "text"),
    [
        ("CLOSED", False, "close", "closed on GitHub"),
        ("MERGED", False, "draft", "merged on GitHub"),
        ("OPEN", True, "draft", "a draft on GitHub already"),
        ("OPEN", False, "ready", "ready for review on GitHub already"),
    ],
)
def test_state_writes_that_make_no_sense_are_refused(state, draft, action, text):
    c = FakeClient(state=state, draft=draft)
    with pytest.raises(review.ReviewError, match=text):
        if action == "close":
            review.close(c, "PR_1", "a comment")
        else:
            review.set_draft(c, "PR_1", action == "draft")
    assert c.calls == []


def test_draft_and_ready():
    review.set_draft(c := FakeClient(), "PR_1", True)
    review.set_draft(c2 := FakeClient(draft=True), "PR_1", False)
    assert c.calls == [("convertPullRequestToDraft", {"pr": "PR_1"})]
    assert c2.calls == [("markPullRequestReadyForReview", {"pr": "PR_1"})]


def test_state_goes_into_the_row(conn):
    facts = {"state": "open", "closed_at": None, "is_draft": False, "mech_waiting": "maintainer"}
    facts |= {"wait_since": "2026-01-01T00:00:00Z", "wait_rule": "opened"}
    conn.execute("UPDATE prs SET facts = ?", (json.dumps(facts),))
    review.store_state(conn, "o/r", 5, "draft")
    f = stored(conn)
    assert f["is_draft"] and f["mech_waiting"] == "none" and f["wait_since"] is None
    review.store_state(conn, "o/r", 5, "ready")
    assert not stored(conn)["is_draft"]
    review.store_state(conn, "o/r", 5, "close", CLOSED_AT)
    f = stored(conn)
    (state, closed_at) = conn.execute("SELECT state, closed_at FROM prs").fetchone()
    assert f["state"] == state == "closed" and f["closed_at"] == closed_at == CLOSED_AT


def test_queue_checks_the_head_and_adds_a_comment():
    c = FakeClient(approved=HEAD)
    review.queue(c, "PR_1", HEAD, "@mergifyio queue")
    assert c.calls == [("addComment", {"pr": "PR_1", "body": "@mergifyio queue"})]
    c = FakeClient(head="b" * 40, approved="b" * 40)
    with pytest.raises(review.ReviewError, match="Sync"):
        review.queue(c, "PR_1", HEAD, "@mergifyio queue")
    assert c.calls == []


@pytest.mark.parametrize("approved", [None, "b" * 40])
def test_queue_needs_an_approval_of_the_head(approved):
    c = FakeClient(approved=approved)
    with pytest.raises(review.ReviewError, match="not of this commit"):
        review.queue(c, "PR_1", HEAD, "@mergifyio queue")
    assert c.calls == []


def test_comment_and_reaction():
    comment = {"__typename": "IssueComment", "issuePr": {"id": "PR_1"}}
    c = FakeClient(nodes={"IC_1": comment, "IC_2": comment | {"issuePr": {"id": "PR_2"}}})
    review.comment(c, "PR_1", "hello")
    review.react(c, "PR_1", "IC_1", "THUMBS_UP", True)
    # The PR itself needs no node read.
    review.react(c, "PR_1", "PR_1", "EYES", False)
    assert c.calls == [
        ("addComment", {"pr": "PR_1", "body": "hello"}),
        ("addReaction", {"id": "IC_1", "content": "THUMBS_UP"}),
        ("removeReaction", {"id": "PR_1", "content": "EYES"}),
    ]
    for subject in ("IC_2", "T_none"):
        with pytest.raises(review.ReviewError, match="not in this PR"):
            review.react(c, "PR_1", subject, "HEART", True)
    assert len(c.calls) == 3


@pytest.mark.parametrize(
    "comments",
    [
        [COMMENTS[0] | {"body": "edited"}, COMMENTS[1]],
        [COMMENTS[0] | {"id": "replacement"}, COMMENTS[1]],
        [COMMENTS[0]],
    ],
)
def test_changed_or_missing_comments_block_submit_and_discard(comments):
    c = FakeClient(pending=pending() | {"nodes": comments})
    with pytest.raises(review.ReviewError, match="Reload"):
        review.submit(c, "PR_1", "COMMENT", None, HEAD, SHOWN)
    with pytest.raises(review.ReviewError, match="Reload"):
        review.discard(c, "PR_1", SHOWN)
    assert c.calls == []


def test_comment_snapshot_is_independent_of_comment_order():
    assert review.comment_snapshot(2, COMMENTS) == review.comment_snapshot(2, COMMENTS[::-1])


def test_pending_comments_are_read_on_every_page():
    class Paged(FakeClient):
        def run(self, query, **variables):
            if query == review.REVIEW_COMMENTS:
                assert variables == {"review": "R_p", "after": "cursor"}
                return {
                    "node": {
                        "comments": {
                            "nodes": [COMMENTS[1]],
                            "pageInfo": {"hasNextPage": False},
                        }
                    }
                }
            return super().run(query, **variables)

    c = Paged(
        pending=pending()
        | {
            "nodes": [COMMENTS[0]],
            "pageInfo": {"hasNextPage": True, "endCursor": "cursor"},
        }
    )
    review.submit(c, "PR_1", "COMMENT", None, HEAD, SHOWN)
    assert c.calls[0][0] == "submitPullRequestReview"


@pytest.mark.parametrize("existing", [None, pending()])
def test_inline_publishes_only_the_selected_comment(existing):
    c = FakeClient(pending=existing)
    review.inline(c, "PR_1", HEAD, TARGET, "publish this")
    assert c.pending == existing
    assert c.calls == [
        (
            "addPullRequestReview",
            {
                "pr": "PR_1",
                "head": HEAD,
                "threads": [
                    {
                        "path": "a.rs",
                        "line": 9,
                        "side": "RIGHT",
                        "startLine": 7,
                        "startSide": "LEFT",
                        "body": "publish this",
                    }
                ],
            },
        )
    ]
    assert "event: COMMENT" in review.INLINE
    assert "pullRequestReviewId" not in review.INLINE


def test_inline_rejects_stale_head_before_write():
    c = FakeClient(head="b" * 40)
    with pytest.raises(review.ReviewError, match="Sync"):
        review.inline(c, "PR_1", HEAD, TARGET, "hi")
    assert not c.calls


def test_inline_reply_checks_pr_and_does_not_use_pending_review():
    c = FakeClient(
        pending=pending(),
        nodes={"T": {"__typename": "PullRequestReviewThread", "pullRequest": {"id": "PR_1"}}},
    )
    review.inline_reply(c, "PR_1", "T", "reply")
    assert c.calls == [("addPullRequestReviewThreadReply", {"thread": "T", "body": "reply"})]
    assert "pullRequestReviewId" not in review.INLINE_REPLY
    with pytest.raises(review.ReviewError, match="not in this PR"):
        review.inline_reply(c, "PR_2", "T", "reply")
    assert len(c.calls) == 1
