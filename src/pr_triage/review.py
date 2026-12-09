"""The review of the user on a PR: pending inline comments, the submit, and the queue command.

The user starts each write in the UI. Nothing else calls this module. Each new comment goes into
the pending review of the user, which this module makes first if there is none, so nothing is
published before the submit.
"""

import json
import sqlite3
from dataclasses import replace

import httpx

from . import db, facts
from .config import Repo
from .github import Client, GraphQLError

STATE = """
query($pr: ID!) { node(id: $pr) { ... on PullRequest {
  headRefOid
  reviews(states: [PENDING], first: 1) { nodes { id commit { oid } comments { totalCount } } }
} } }
"""

# The PR of a review comment or a thread, for the checks before a write.
NODE = """
query($id: ID!) { node(id: $id) { __typename
  ... on PullRequestReviewComment { state viewerDidAuthor pullRequest { id } }
  ... on PullRequestReviewThread { pullRequest { id } }
} }
"""

START = """
mutation($pr: ID!, $head: GitObjectID!) {
  addPullRequestReview(input: {pullRequestId: $pr, commitOID: $head}) { pullRequestReview { id } }
}
"""

THREAD = """
mutation($review: ID!, $path: String!, $line: Int!, $side: DiffSide!, $startLine: Int,
         $startSide: DiffSide, $body: String!) {
  addPullRequestReviewThread(input: {pullRequestReviewId: $review, path: $path, line: $line,
    side: $side, startLine: $startLine, startSide: $startSide, body: $body}) { thread { id } }
}
"""

REPLY = """
mutation($review: ID!, $thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewId: $review,
    pullRequestReviewThreadId: $thread, body: $body}) { comment { id } }
}
"""

EDIT = """
mutation($id: ID!, $body: String!) {
  updatePullRequestReviewComment(input: {pullRequestReviewCommentId: $id, body: $body}) {
    pullRequestReviewComment { id }
  }
}
"""

DELETE = """
mutation($id: ID!) { deletePullRequestReviewComment(input: {id: $id}) { pullRequestReview { id } } }
"""

SUBMIT = """
mutation($review: ID!, $event: PullRequestReviewEvent!, $body: String) {
  submitPullRequestReview(input: {pullRequestReviewId: $review, event: $event, body: $body}) {
    pullRequestReview { authorAssociation }
  }
}
"""

CREATE = """
mutation($pr: ID!, $head: GitObjectID!, $event: PullRequestReviewEvent!, $body: String) {
  addPullRequestReview(input: {pullRequestId: $pr, commitOID: $head, event: $event, body: $body}) {
    pullRequestReview { authorAssociation }
  }
}
"""

DISCARD = """
mutation($review: ID!) { deletePullRequestReview(input: {pullRequestReviewId: $review}) {
  pullRequestReview { id }
} }
"""

COMMENT = """
mutation($pr: ID!, $body: String!) {
  addComment(input: {subjectId: $pr, body: $body}) { commentEdge { node { id } } }
}
"""

OLD_PENDING = (
    "The pending review is of an older commit. Submit it as a comment or discard it, then approve."
)


class ReviewError(Exception):
    """A write that GitHub or this module refused. The text is for the user."""


class WriteUnknown(Exception):
    """A write that went to GitHub with no answer back, so it can be done or not."""


def run(client: Client, query: str, **variables) -> dict:
    """Run a query or a mutation. Raise `ReviewError` with the text of the GitHub errors."""
    try:
        return client.run(query, **variables)
    except GraphQLError as e:
        raise ReviewError("; ".join(e.messages) or str(e)) from e


def write(client: Client, mutation: str, **variables) -> dict:
    """Run a mutation. Raise `WriteUnknown` if the request can have reached GitHub."""
    try:
        return run(client, mutation, **variables)
    except (ReviewError, httpx.ConnectError, httpx.ConnectTimeout):
        raise
    except Exception as e:
        raise WriteUnknown(
            f"The write can have reached GitHub, but no answer came back ({type(e).__name__}: {e})."
            " Reload the discussion before you try again."
        ) from e


def state(client: Client, pr_id: str) -> tuple[str, dict | None]:
    """Return the head of the PR on GitHub and the pending review of the user.

    The pending review is `{id, comments, commit}`: `comments` counts all its comments, and
    `commit` is the commit that it is of.
    """
    pr = run(client, STATE, pr=pr_id)["node"]
    if pr is None:
        raise ReviewError("GitHub has no such PR.")
    nodes = pr["reviews"]["nodes"]
    if not nodes:
        return pr["headRefOid"], None
    r = nodes[0]
    pending = {
        "id": r["id"],
        "comments": r["comments"]["totalCount"],
        "commit": (r["commit"] or {}).get("oid"),
    }
    return pr["headRefOid"], pending


def check_head(head: str, now: str) -> None:
    """Refuse if the user saw the PR at `head` and GitHub has the head `now`."""
    if now != head:
        raise ReviewError(
            f"The PR shows {head[:7]}, but the head on GitHub is {now[:7]}."
            " Sync, then look at the PR again."
        )


def check_shown(shown: dict | None, pending: dict | None) -> None:
    """Refuse if `shown`, the pending review that the UI showed, is not the one on GitHub.

    The ID and the comment count decide.
    """

    def key(p):
        return p and (p["id"], p["comments"])

    if key(shown) != key(pending):
        raise ReviewError(
            "Your pending review on GitHub is not the one shown. Reload the discussion, then try"
            " again."
        )


def check_node(client: Client, pr_id: str, node_id: str, kind: str) -> dict:
    """Refuse unless `node_id` is a `kind` in the PR. Return the node."""
    found = run(client, NODE, id=node_id)["node"]
    if not found or found["__typename"] != kind or found["pullRequest"]["id"] != pr_id:
        raise ReviewError("That item is not in this PR. Reload the discussion.")
    return found


def check_comment(client: Client, pr_id: str, comment_id: str) -> None:
    """Refuse unless the comment is a pending comment of the user in the PR."""
    c = check_node(client, pr_id, comment_id, "PullRequestReviewComment")
    if c["state"] != "PENDING" or not c["viewerDidAuthor"]:
        raise ReviewError("Only a pending comment of yours can change. Reload the discussion.")


def node_id(conn: sqlite3.Connection, repo: str, number: int) -> str:
    """Return the GitHub node ID of a stored PR."""
    (pr_id,) = conn.execute(
        "SELECT node_id FROM prs WHERE repo = ? AND number = ?", (repo, number)
    ).fetchone()
    return pr_id


def pending_review(client: Client, pr_id: str, head: str | None = None) -> str:
    """Return the ID of the pending review of the user. Make one at the head if there is none.

    With `head`, the commit of the diff that the user read, refuse if GitHub has another head:
    then the lines of the diff can differ.
    """
    now, pending = state(client, pr_id)
    if head is not None:
        check_head(head, now)
    if pending:
        return pending["id"]
    # A review with no event stays pending.
    made = write(client, START, pr=pr_id, head=now)
    return made["addPullRequestReview"]["pullRequestReview"]["id"]


def add_thread(client: Client, pr_id: str, head: str, target: dict, body: str) -> None:
    """Add a thread on the lines of `target` to the pending review, if GitHub has `head`.

    `target` is `{path, line, side, start_line?, start_side?}`.
    """
    write(
        client,
        THREAD,
        review=pending_review(client, pr_id, head),
        path=target["path"],
        line=target["line"],
        side=target["side"],
        startLine=target.get("start_line"),
        startSide=target.get("start_side"),
        body=body,
    )


def reply(client: Client, pr_id: str, thread_id: str, body: str) -> None:
    """Add a reply to a thread of the PR, in the pending review."""
    check_node(client, pr_id, thread_id, "PullRequestReviewThread")
    write(client, REPLY, review=pending_review(client, pr_id), thread=thread_id, body=body)


def edit(client: Client, pr_id: str, comment_id: str, body: str) -> None:
    """Change the text of a pending comment of the user."""
    check_comment(client, pr_id, comment_id)
    write(client, EDIT, id=comment_id, body=body)


def delete(client: Client, pr_id: str, comment_id: str) -> None:
    """Delete a pending comment of the user."""
    check_comment(client, pr_id, comment_id)
    write(client, DELETE, id=comment_id)


def discard(client: Client, pr_id: str, shown: dict | None) -> None:
    """Delete the pending review of the user with its comments, if it is `shown`."""
    _, pending = state(client, pr_id)
    check_shown(shown, pending)
    if not pending:
        raise ReviewError("There is no pending review.")
    write(client, DISCARD, review=pending["id"])


def submit(
    client: Client, pr_id: str, event: str, body: str | None, head: str, shown: dict | None
) -> str:
    """Submit the pending review with `event` (`COMMENT`, `APPROVE`, `REQUEST_CHANGES`).

    With no pending review, this makes a review of `head` at once. Refuse if GitHub has another
    head, if the pending review is not `shown`, or an approval of a pending review of another
    commit. Return the author association of the review.
    """
    now, pending = state(client, pr_id)
    check_head(head, now)
    check_shown(shown, pending)
    if pending is None:
        made = write(client, CREATE, pr=pr_id, head=now, event=event, body=body)
        return made["addPullRequestReview"]["pullRequestReview"]["authorAssociation"]
    if event == "APPROVE" and pending["commit"] != now:
        raise ReviewError(OLD_PENDING)
    done = write(client, SUBMIT, review=pending["id"], event=event, body=body)
    return done["submitPullRequestReview"]["pullRequestReview"]["authorAssociation"]


def store_verdict(
    conn: sqlite3.Connection, repo: Repo, number: int, me: str, approved: bool, association: str
) -> None:
    """Put `me` into the approvals of the stored row, or into its change requests."""
    repo = replace(repo, permissions=db.permissions(conn, repo.slug))
    (text,) = conn.execute(
        "SELECT facts FROM prs WHERE repo = ? AND number = ?", (repo.slug, number)
    ).fetchone()
    f = json.loads(text)
    approvals = [a for a in f["approvals"] if a["login"] != me]
    changes = [login for login in f["changes_requested"] if login != me]
    if approved:
        approvals.append(facts.approval(repo, me, association))
    else:
        changes.append(me)
    with conn:
        conn.execute(
            "UPDATE prs SET facts = json_set(facts, '$.approvals', json(?),"
            " '$.changes_requested', json(?)) WHERE repo = ? AND number = ?",
            (json.dumps(approvals), json.dumps(changes), repo.slug, number),
        )


def queue(client: Client, pr_id: str, head: str, command: str) -> None:
    """Add the comment `command` to the PR, which puts it into the merge queue.

    Refuse if GitHub has another head than `head`, the head that the user approved.
    """
    now, _ = state(client, pr_id)
    check_head(head, now)
    write(client, COMMENT, pr=pr_id, body=command)
