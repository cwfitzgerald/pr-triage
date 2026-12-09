"""The review of the user on a PR: pending inline comments, the submit, and the queue command.

The user starts each write in the UI. Nothing else calls this module. Each new comment goes into
the pending review of the user, which this module makes first if there is none, so nothing is
published before the submit.
"""

import json
import sqlite3

from . import db, facts
from .config import Repo
from .github import Client, GraphQLError

STATE = """
query($pr: ID!) { node(id: $pr) { ... on PullRequest {
  headRefOid reviews(states: [PENDING], first: 1) { nodes { id } }
} } }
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
    pullRequestReview { id }
  }
}
"""

CREATE = """
mutation($pr: ID!, $event: PullRequestReviewEvent!, $body: String) {
  addPullRequestReview(input: {pullRequestId: $pr, event: $event, body: $body}) {
    pullRequestReview { id }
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


class ReviewError(Exception):
    """A write that GitHub or this module refused. The text is for the user."""


def run(client: Client, query: str, **variables) -> dict:
    """Run a query or a mutation. Raise `ReviewError` with the text of the GitHub errors."""
    try:
        return client.run(query, **variables)
    except GraphQLError as e:
        raise ReviewError("; ".join(e.messages) or str(e)) from e


def state(client: Client, pr_id: str) -> tuple[str, str | None]:
    """Return the head commit of the PR on GitHub and the ID of the pending review of the user."""
    pr = run(client, STATE, pr=pr_id)["node"]
    pending = pr["reviews"]["nodes"]
    return pr["headRefOid"], pending[0]["id"] if pending else None


def check_head(head: str | None, now: str) -> None:
    """Refuse if the user read the diff at `head` and GitHub has the head `now`."""
    if head and now != head:
        raise ReviewError(
            f"The diff shows {head[:7]}, but the head on GitHub is {now[:7]}."
            " Sync, then open the diff again."
        )


def node_id(conn: sqlite3.Connection, repo: str, number: int) -> str:
    """Return the GitHub node ID of a stored PR."""
    (pr_id,) = conn.execute(
        "SELECT node_id FROM prs WHERE repo = ? AND number = ?", (repo, number)
    ).fetchone()
    return pr_id


def pending_review(client: Client, pr_id: str, head: str | None = None) -> str:
    """Return the ID of the pending review of the user. Make one at the head if there is none.

    With `head`, the commit of the diff that the user read, refuse if GitHub has another head:
    then the lines of the diff can differ from the lines on GitHub.
    """
    now, pending = state(client, pr_id)
    check_head(head, now)
    if pending:
        return pending
    # A review with no event stays pending.
    made = run(client, START, pr=pr_id, head=now)
    return made["addPullRequestReview"]["pullRequestReview"]["id"]


def add_thread(client: Client, pr_id: str, head: str, target: dict, body: str) -> None:
    """Add a thread on the lines of `target` to the pending review, if GitHub has `head`.

    `target` is `{path, line, side, start_line?, start_side?}`.
    """
    run(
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
    """Add a reply to a thread, in the pending review."""
    run(client, REPLY, review=pending_review(client, pr_id), thread=thread_id, body=body)


def edit(client: Client, comment_id: str, body: str) -> None:
    """Change the text of a comment of the user."""
    run(client, EDIT, id=comment_id, body=body)


def delete(client: Client, comment_id: str) -> None:
    """Delete a comment of the user."""
    run(client, DELETE, id=comment_id)


def discard(client: Client, pr_id: str) -> None:
    """Delete the pending review of the user with its comments."""
    _, pending = state(client, pr_id)
    if not pending:
        raise ReviewError("There is no pending review.")
    run(client, DISCARD, review=pending)


def submit(
    client: Client,
    conn: sqlite3.Connection,
    repo: Repo,
    me: str,
    number: int,
    event: str,
    body: str | None,
    head: str | None = None,
) -> None:
    """Submit the pending review with `event` (`COMMENT`, `APPROVE`, `REQUEST_CHANGES`).

    With no pending review, this makes a review at once. With `head`, the commit of the diff that
    the user read, refuse if GitHub has another head. The verdict goes into the stored row.
    """
    pr_id = node_id(conn, repo.slug, number)
    now, pending = state(client, pr_id)
    check_head(head, now)
    if pending:
        run(client, SUBMIT, review=pending, event=event, body=body)
    else:
        run(client, CREATE, pr=pr_id, event=event, body=body)
    if event != "COMMENT":
        store_verdict(conn, repo, number, me, event == "APPROVE")


def store_verdict(conn: sqlite3.Connection, repo: Repo, number: int, me: str, approved: bool):
    """Put `me` into the approvals of the stored row, or into its change requests."""
    repo.permissions = db.permissions(conn, repo.slug)
    (text,) = conn.execute(
        "SELECT facts FROM prs WHERE repo = ? AND number = ?", (repo.slug, number)
    ).fetchone()
    f = json.loads(text)
    approvals = [a for a in f["approvals"] if a["login"] != me]
    changes = [login for login in f["changes_requested"] if login != me]
    if approved:
        approvals.append({"login": me, "counts": facts.is_maintainer(repo, me, None)})
    else:
        changes.append(me)
    with conn:
        conn.execute(
            "UPDATE prs SET facts = json_set(facts, '$.approvals', json(?),"
            " '$.changes_requested', json(?)) WHERE repo = ? AND number = ?",
            (json.dumps(approvals), json.dumps(changes), repo.slug, number),
        )


def queue(client: Client, pr_id: str, command: str) -> None:
    """Add the comment `command` to the PR, which puts it into the merge queue."""
    run(client, COMMENT, pr=pr_id, body=command)
