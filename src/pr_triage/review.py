"""The writes of the user on a PR: the review, comments, reactions, edits, the queue command, the
close, and the change between draft and ready.

The user starts each write in the UI. Nothing else calls this module. Comments go into the
pending review unless the user selects the standalone post action.
"""

import hashlib
import json
import sqlite3
from dataclasses import replace

import httpx

from . import db, facts
from .config import Repo
from .github import Client, GraphQLError

STATE = """
query($pr: ID!) { node(id: $pr) { ... on PullRequest {
  headRefOid baseRefOid
  reviews(states: [PENDING], first: 1) { nodes { id commit { oid }
    comments(first: 100) { totalCount nodes { id body } pageInfo { hasNextPage endCursor } }
  } }
  latestReviews(first: 100) { nodes { viewerDidAuthor state commit { oid } } }
  latestOpinionatedReviews(first: 100) { nodes { viewerDidAuthor state commit { oid } } }
} } }
"""

REVIEW_COMMENTS = """
query($review: ID!, $after: String!) { node(id: $review) { ... on PullRequestReview {
  comments(first: 100, after: $after) {
    nodes { id body } pageInfo { hasNextPage endCursor }
  }
} } }
"""

# The PR of a comment, a review or a thread, and the text, for the checks before a write.
NODE = """
query($id: ID!) { node(id: $id) { __typename id
  ... on PullRequest { body title }
  ... on PullRequestReviewComment { state viewerDidAuthor body pullRequest { id } }
  ... on PullRequestReviewThread { pullRequest { id } }
  ... on PullRequestReview { body pullRequest { id } }
  ... on IssueComment { body issuePr: pullRequest { id } }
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

INLINE = """
mutation($pr: ID!, $head: GitObjectID!, $threads: [DraftPullRequestReviewThread!]) {
  addPullRequestReview(input: {pullRequestId: $pr, commitOID: $head, event: COMMENT,
    threads: $threads}) { pullRequestReview { id } }
}
"""

INLINE_REPLY = """
mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
    comment { id }
  }
}
"""

# `{name}` is the mutation, `{key}` its input field of the ID, and `{field}` `body` or `title`.
UPDATE = """
mutation($id: ID!, $text: String!) {{
  {name}(input: {{{key}: $id, {field}: $text}}) {{ clientMutationId }}
}}
"""

UPDATES = {
    "PullRequest": ("updatePullRequest", "pullRequestId"),
    "IssueComment": ("updateIssueComment", "id"),
    "PullRequestReview": ("updatePullRequestReview", "pullRequestReviewId"),
    "PullRequestReviewComment": ("updatePullRequestReviewComment", "pullRequestReviewCommentId"),
}
"""The mutation and its ID field for each kind of node with a text, for `UPDATE`."""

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

# The state of a PR, for the checks before a close, a draft or a ready.
PR_STATE = "query($pr: ID!) { node(id: $pr) { ... on PullRequest { state isDraft } } }"

CLOSE = """
mutation($pr: ID!) {
  closePullRequest(input: {pullRequestId: $pr}) { pullRequest { closedAt } }
}
"""

DRAFT = """
mutation($pr: ID!) {
  convertPullRequestToDraft(input: {pullRequestId: $pr}) { pullRequest { isDraft } }
}
"""

READY = """
mutation($pr: ID!) {
  markPullRequestReadyForReview(input: {pullRequestId: $pr}) { pullRequest { isDraft } }
}
"""

# `{field}` is `addReaction` or `removeReaction`.
REACTION = """
mutation($id: ID!, $content: ReactionContent!) {{
  {field}(input: {{subjectId: $id, content: $content}}) {{ reaction {{ content }} }}
}}
"""

CONTENTS = ["THUMBS_UP", "THUMBS_DOWN", "LAUGH", "HOORAY", "CONFUSED", "HEART", "ROCKET", "EYES"]
"""The reactions of GitHub."""

OLD_PENDING = (
    "The pending review is of an older commit. Submit it as a comment or discard it, then approve."
)


class ReviewError(Exception):
    """A write that is not done: GitHub or this module refused it, or it did not reach GitHub.

    The text is for the user.
    """


class WriteUnknown(Exception):
    """A write that went to GitHub with no answer back, so it can be done or not."""


def run(client: Client, query: str, **variables) -> dict:
    """Run a query or a mutation. Raise `ReviewError` with the text of the GitHub errors."""
    try:
        return client.run(query, **variables)
    except GraphQLError as e:
        raise ReviewError("; ".join(e.messages) or str(e)) from e


def write(client: Client, mutation: str, **variables) -> dict:
    """Run a mutation. Raise `ReviewError` if it is not done, `WriteUnknown` if it can be done.

    An HTTP 4xx answer and a failed connection are not done. A 5xx answer, a timeout and another
    failure after the send can be done.
    """
    try:
        return run(client, mutation, **variables)
    except ReviewError:
        raise
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        if status >= 500:
            raise unknown(f"HTTP {status}") from e
        raise ReviewError(f"GitHub refused the write with HTTP {status}.") from e
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        raise ReviewError(f"The write did not reach GitHub ({type(e).__name__}: {e}).") from e
    except Exception as e:
        raise unknown(f"{type(e).__name__}: {e}") from e


def unknown(cause: str) -> WriteUnknown:
    return WriteUnknown(
        f"The write can have reached GitHub, but no answer came back ({cause})."
        " Look at the discussion again before a retry."
    )


def state(
    client: Client, pr_id: str, base: str | None = None
) -> tuple[str, dict | None, str | None]:
    """Return the head of the PR on GitHub, the pending review of the user, and the approval.

    The pending review has an ID, comment count, commit and snapshot.
    The approval names the commit of the latest approval, if it still applies.
    """
    pr = run(client, STATE, pr=pr_id)["node"]
    if pr is None:
        raise ReviewError("GitHub has no such PR.")
    if base is not None and pr["baseRefOid"] != base:
        raise ReviewError("The base branch changed. Refresh the PR before you comment.")
    # As in sync, a review with a verdict wins over a later comment.
    mine = [
        r
        for k in ("latestReviews", "latestOpinionatedReviews")
        for r in pr[k]["nodes"]
        if r["viewerDidAuthor"]
    ]
    latest = mine[-1] if mine else None
    approved = (
        (latest["commit"] or {}).get("oid") if latest and latest["state"] == "APPROVED" else None
    )
    nodes = pr["reviews"]["nodes"]
    if not nodes:
        return pr["headRefOid"], None, approved
    r = nodes[0]
    comments = list(r["comments"]["nodes"])
    page = r["comments"]["pageInfo"]
    while page["hasNextPage"]:
        more = run(client, REVIEW_COMMENTS, review=r["id"], after=page["endCursor"])
        connection = more["node"]["comments"]
        comments.extend(connection["nodes"])
        page = connection["pageInfo"]
    pending = {
        "id": r["id"],
        "comments": r["comments"]["totalCount"],
        "commit": (r["commit"] or {}).get("oid"),
        "snapshot": comment_snapshot(r["comments"]["totalCount"], comments),
    }
    return pr["headRefOid"], pending, approved


def check_head(head: str, now: str) -> None:
    """Refuse if the user saw the PR at `head` and GitHub has the head `now`."""
    if now != head:
        raise ReviewError(
            f"The PR shows {head[:7]}, but the head on GitHub is {now[:7]}."
            " Sync, then look at the PR again."
        )


def comment_snapshot(total: int, comments: list[dict]) -> str | None:
    """Hash the comment IDs and text, or return None if some comments were not read."""
    if len(comments) != total:
        return None
    content = sorted((c["id"], c["body"]) for c in comments)
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


def check_shown(shown: dict | None, pending: dict | None) -> None:
    """Refuse if the pending review or any of its comments differs from what the UI showed."""

    def key(p):
        return p and (p["id"], p["comments"], p.get("snapshot"))

    if (pending and not pending.get("snapshot")) or key(shown) != key(pending):
        raise ReviewError(
            "Your pending review on GitHub changed or some comments were not shown. Reload"
            " the discussion, then try again. If comments are still missing, use GitHub."
        )


def check_node(client: Client, pr_id: str, node_id: str, *kinds: str) -> dict:
    """Refuse unless `node_id` is one of `kinds` in the PR. Return the node."""
    found = run(client, NODE, id=node_id)["node"] or {}
    kind = found.get("__typename")
    pr = found if kind == "PullRequest" else found.get("pullRequest") or found.get("issuePr") or {}
    if kind not in kinds or pr.get("id") != pr_id:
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


def pending_review(
    client: Client, pr_id: str, head: str | None = None, base: str | None = None
) -> str:
    """Return the ID of the pending review of the user. Make one at the head if there is none.

    With `head`, the commit of the diff that the user read, refuse if GitHub has another head:
    then the lines of the diff can differ.
    """
    now, pending, _ = state(client, pr_id, base)
    if head is not None:
        check_head(head, now)
    if pending:
        return pending["id"]
    # A review with no event stays pending.
    made = write(client, START, pr=pr_id, head=now)
    return made["addPullRequestReview"]["pullRequestReview"]["id"]


def add_thread(
    client: Client, pr_id: str, head: str, target: dict, body: str, base: str | None = None
) -> None:
    """Add a thread on the lines of `target` to the pending review, if GitHub has `head`.

    `target` is `{path, line, side, start_line?, start_side?}`.
    """
    write(
        client,
        THREAD,
        review=pending_review(client, pr_id, head, base),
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


def inline(
    client: Client, pr_id: str, head: str, target: dict, body: str, base: str | None = None
) -> None:
    """Publish one line comment in a separate comment review at the displayed commit."""
    now, _, _ = state(client, pr_id, base)
    check_head(head, now)
    thread = {"path": target["path"], "line": target["line"], "side": target["side"], "body": body}
    if target.get("start_line") is not None:
        thread |= {"startLine": target["start_line"], "startSide": target["start_side"]}
    write(client, INLINE, pr=pr_id, head=head, threads=[thread])


def inline_reply(client: Client, pr_id: str, thread_id: str, body: str) -> None:
    """Publish a reply without adding it to the pending review."""
    check_node(client, pr_id, thread_id, "PullRequestReviewThread")
    write(client, INLINE_REPLY, thread=thread_id, body=body)


def check_text(now: str, base: str) -> None:
    """Refuse if `now`, the text on GitHub, is not `base`, the text that the edit started from."""
    if now.replace("\r\n", "\n") != base.replace("\r\n", "\n"):
        raise ReviewError(
            "The text on GitHub changed after the edit started. Reload the discussion, then edit"
            " again."
        )


def update(client: Client, kind: str, node: str, field: str, text: str) -> None:
    """Set the text `field` of the node of `kind` to `text`."""
    name, key = UPDATES[kind]
    write(client, UPDATE.format(name=name, key=key, field=field), id=node, text=text)


def edit(client: Client, pr_id: str, node: str, base: str, body: str) -> None:
    """Change the markdown of the PR description, or of a comment, a review or an inline comment.

    Refuse if the text on GitHub is not `base`. GitHub decides if the user can change the text.
    """
    found = check_node(client, pr_id, node, *UPDATES)
    check_text(found["body"], base)
    update(client, found["__typename"], node, "body", body)


def retitle(client: Client, pr_id: str, base: str, title: str) -> None:
    """Change the title of the PR, if GitHub has the title `base`."""
    found = check_node(client, pr_id, pr_id, "PullRequest")
    check_text(found["title"], base)
    update(client, "PullRequest", pr_id, "title", title)


def delete(client: Client, pr_id: str, comment_id: str) -> None:
    """Delete a pending comment of the user."""
    check_comment(client, pr_id, comment_id)
    write(client, DELETE, id=comment_id)


def comment(client: Client, pr_id: str, body: str) -> None:
    """Add a comment to the PR. GitHub publishes it at once."""
    write(client, COMMENT, pr=pr_id, body=body)


def check_state(client: Client, pr_id: str, action: str) -> None:
    """Refuse `action` (`close`, `draft`, `ready`) if the state of the PR on GitHub forbids it."""
    pr = run(client, PR_STATE, pr=pr_id)["node"]
    if pr is None:
        raise ReviewError("GitHub has no such PR.")
    if pr["state"] != "OPEN":
        raise ReviewError(f"The PR is {pr['state'].lower()} on GitHub. Sync to see it.")
    if action == "draft" and pr["isDraft"]:
        raise ReviewError("The PR is a draft on GitHub already. Sync to see it.")
    if action == "ready" and not pr["isDraft"]:
        raise ReviewError("The PR is ready for review on GitHub already. Sync to see it.")


def close(client: Client, pr_id: str, body: str) -> tuple[str | None, str | None]:
    """Close the PR. A `body` that is not blank goes to the PR first, as a comment.

    Return the close time that GitHub gives, and None. For a close that fails after the comment,
    return None and the error.
    """
    check_state(client, pr_id, "close")
    if not body.strip():
        return closed_at(write(client, CLOSE, pr=pr_id)), None
    try:
        write(client, COMMENT, pr=pr_id, body=body)
    except WriteUnknown as e:
        raise WriteUnknown(f"The PR is not closed, and the comment can be on GitHub. {e}") from e
    try:
        return closed_at(write(client, CLOSE, pr=pr_id)), None
    except WriteUnknown as e:
        return None, f"Commented. The close is not known: {e}"
    except ReviewError as e:
        return None, f"Commented, but not closed: {e}"


def closed_at(data: dict) -> str:
    """Return the close time from the answer to `CLOSE`."""
    return data["closePullRequest"]["pullRequest"]["closedAt"]


def set_draft(client: Client, pr_id: str, draft: bool) -> None:
    """Convert the PR to a draft, or mark it ready for review."""
    check_state(client, pr_id, "draft" if draft else "ready")
    write(client, DRAFT if draft else READY, pr=pr_id)


def store_state(
    conn: sqlite3.Connection, repo: str, number: int, action: str, closed: str | None = None
) -> None:
    """Put the state that `action` (`close`, `draft`, `ready`) made into the stored row.

    A close stores what sync stores for a PR that closed, with `closed`, the close time from
    GitHub. A draft has no wait, as in sync. The wait of a ready PR comes from its events, so it
    changes at the next sync.
    """
    (text,) = conn.execute(
        "SELECT facts FROM prs WHERE repo = ? AND number = ?", (repo, number)
    ).fetchone()
    f = json.loads(text)
    if action == "close":
        f |= {"state": "closed", "closed_at": closed}
    elif action == "draft":
        f |= {
            "is_draft": True,
            "wait_starts": {},
            "wait_since": None,
            "wait_rule": None,
            "mech_waiting": "none",
        }
    else:
        f["is_draft"] = False
    with conn:
        conn.execute(
            "UPDATE prs SET state = ?, closed_at = ?, facts = ? WHERE repo = ? AND number = ?",
            (f["state"], f["closed_at"], json.dumps(f), repo, number),
        )


def react(client: Client, pr_id: str, subject: str, content: str, on: bool) -> None:
    """Add the reaction of the user to the PR or to a comment or review of it, or remove it."""
    if subject != pr_id:
        kinds = ("IssueComment", "PullRequestReview", "PullRequestReviewComment")
        check_node(client, pr_id, subject, *kinds)
    field = "addReaction" if on else "removeReaction"
    write(client, REACTION.format(field=field), id=subject, content=content)


def discard(client: Client, pr_id: str, shown: dict | None) -> None:
    """Delete the pending review of the user with its comments, if it is `shown`."""
    _, pending, _ = state(client, pr_id)
    check_shown(shown, pending)
    if not pending:
        raise ReviewError("There is no pending review.")
    write(client, DISCARD, review=pending["id"])


def submit(
    client: Client, pr_id: str, event: str, body: str | None, head: str, shown: dict | None
) -> str:
    """Submit the pending review with `event` (`COMMENT`, `APPROVE`, `REQUEST_CHANGES`).

    With no pending review, this makes a review of `head` at once. Refuse if GitHub has another
    head, if the pending review is not `shown`, an approval of a pending review of another commit,
    and an approval of a commit that the user approved. Return the author association of the
    review.
    """
    now, pending, approved = state(client, pr_id)
    check_head(head, now)
    check_shown(shown, pending)
    if event == "APPROVE" and approved == now:
        raise ReviewError("You approved this commit already.")
    if pending is None:
        made = write(client, CREATE, pr=pr_id, head=now, event=event, body=body)
        return made["addPullRequestReview"]["pullRequestReview"]["authorAssociation"]
    if event == "APPROVE" and pending["commit"] != now:
        raise ReviewError(OLD_PENDING)
    done = write(client, SUBMIT, review=pending["id"], event=event, body=body)
    return done["submitPullRequestReview"]["pullRequestReview"]["authorAssociation"]


def store_verdict(
    conn: sqlite3.Connection,
    repo: Repo,
    number: int,
    me: str,
    approved: bool,
    association: str,
    head: str,
) -> None:
    """Put `me` into the approvals of the stored row, or into its change requests.

    `head` is the commit of the review.
    """
    repo = replace(repo, permissions=db.permissions(conn, repo.slug))
    (text,) = conn.execute(
        "SELECT facts FROM prs WHERE repo = ? AND number = ?", (repo.slug, number)
    ).fetchone()
    f = json.loads(text)
    approvals = [a for a in f["approvals"] if a["login"] != me]
    changes = [login for login in f["changes_requested"] if login != me]
    if approved:
        approvals.append(facts.approval(repo, me, association, head))
    else:
        changes.append(me)
    with conn:
        conn.execute(
            "UPDATE prs SET facts = json_set(facts, '$.approvals', json(?),"
            " '$.changes_requested', json(?)) WHERE repo = ? AND number = ?",
            (json.dumps(approvals), json.dumps(changes), repo.slug, number),
        )


def store_title(conn: sqlite3.Connection, repo: str, number: int, title: str) -> None:
    """Put the new title into the stored row."""
    with conn:
        conn.execute(
            "UPDATE prs SET facts = json_set(facts, '$.title', ?) WHERE repo = ? AND number = ?",
            (title, repo, number),
        )


def queue(client: Client, pr_id: str, head: str, command: str) -> None:
    """Add the comment `command` to the PR, which puts it into the merge queue.

    Refuse if GitHub has another head than `head`, or if the latest review of the user is not an
    approval of that head.
    """
    now, _, approved = state(client, pr_id)
    check_head(head, now)
    if approved != now:
        raise ReviewError(
            f"Your approval is not of this commit, {now[:7]}. Approve it, then queue it."
        )
    write(client, COMMENT, pr=pr_id, body=command)
