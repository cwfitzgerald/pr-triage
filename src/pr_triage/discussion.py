"""The discussion of one PR, read from GitHub when the user opens it.

GitHub renders the bodies (`bodyHTML`). The frontend sanitizes them. GitHub gives the pending
review of the user, and its comments, only to the user: the token is the token of the user.
"""

from collections import Counter
from dataclasses import replace

from . import db
from .config import Repo
from .context import who
from .github import Client
from .review import comment_snapshot

ACTOR = "login __typename avatarUrl"
ASSIGNEE = "... on Actor { login }"
# The reactors of each comment of each thread would cost about 50 points for one PR.
REACTIONS = (
    "reactionGroups { content viewerHasReacted"
    " reactors(first: 10) { totalCount nodes { ... on Actor { login } } } }"
)
THREAD_REACTIONS = "reactionGroups { content viewerHasReacted reactors { totalCount } }"

EVENT_TYPES = (
    "[PULL_REQUEST_COMMIT, HEAD_REF_FORCE_PUSHED_EVENT, LABELED_EVENT, UNLABELED_EVENT, "
    "ASSIGNED_EVENT, UNASSIGNED_EVENT, REVIEW_REQUESTED_EVENT, CLOSED_EVENT, REOPENED_EVENT, "
    "MERGED_EVENT, RENAMED_TITLE_EVENT, CONVERT_TO_DRAFT_EVENT, READY_FOR_REVIEW_EVENT, "
    "CROSS_REFERENCED_EVENT]"
)

QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
repository(owner: $owner, name: $name) {{ pullRequest(number: $number) {{
  id body bodyHTML viewerCanUpdate createdAt author {{ {ACTOR} }} authorAssociation {REACTIONS}
  comments(last: 100) {{ totalCount nodes {{
    id author {{ {ACTOR} }} authorAssociation body bodyHTML viewerCanUpdate createdAt isMinimized
    url {REACTIONS}
  }} }}
  reviews(last: 100) {{ totalCount nodes {{
    id author {{ {ACTOR} }} authorAssociation state body bodyHTML viewerCanUpdate createdAt
    submittedAt url viewerDidAuthor commit {{ oid }} comments {{ totalCount }} {REACTIONS}
  }} }}
  reviewThreads(last: 100) {{ totalCount nodes {{
    id isResolved isOutdated path line originalLine diffSide startLine originalStartLine
    startDiffSide viewerCanReply
    comments(first: 50) {{ totalCount nodes {{
      id author {{ {ACTOR} }} authorAssociation body bodyHTML viewerCanUpdate createdAt url
      diffHunk state viewerDidAuthor pullRequestReview {{ id }} {THREAD_REACTIONS}
    }} }}
  }} }}
  timelineItems(last: 100, itemTypes: {EVENT_TYPES}) {{ totalCount nodes {{
    __typename
    ... on PullRequestCommit {{ commit {{
      abbreviatedOid messageHeadline committedDate url author {{ name user {{ {ACTOR} }} }}
    }} }}
    ... on HeadRefForcePushedEvent {{
      createdAt actor {{ {ACTOR} }}
      beforeCommit {{ abbreviatedOid }} afterCommit {{ abbreviatedOid }}
    }}
    ... on LabeledEvent {{ createdAt actor {{ {ACTOR} }} label {{ name }} }}
    ... on UnlabeledEvent {{ createdAt actor {{ {ACTOR} }} label {{ name }} }}
    ... on AssignedEvent {{ createdAt actor {{ {ACTOR} }} assignee {{ {ASSIGNEE} }} }}
    ... on UnassignedEvent {{ createdAt actor {{ {ACTOR} }} assignee {{ {ASSIGNEE} }} }}
    ... on ReviewRequestedEvent {{
      createdAt actor {{ {ACTOR} }}
      requestedReviewer {{ ... on Actor {{ login }} ... on Team {{ name }} }}
    }}
    ... on ClosedEvent {{ createdAt actor {{ {ACTOR} }} }}
    ... on ReopenedEvent {{ createdAt actor {{ {ACTOR} }} }}
    ... on MergedEvent {{ createdAt actor {{ {ACTOR} }} }}
    ... on ConvertToDraftEvent {{ createdAt actor {{ {ACTOR} }} }}
    ... on ReadyForReviewEvent {{ createdAt actor {{ {ACTOR} }} }}
    ... on RenamedTitleEvent {{ createdAt actor {{ {ACTOR} }} previousTitle currentTitle }}
    ... on CrossReferencedEvent {{
      createdAt actor {{ {ACTOR} }}
      source {{ ... on Issue {{ number title url }} ... on PullRequest {{ number title url }} }}
    }}
  }} }}
}} }} }}
"""

HUNK_LINES = 6
"""Number of lines of the diff hunk that a thread shows: the lines just before the comment."""

PLAIN_EVENTS = {
    "ClosedEvent": "closed the PR",
    "ReopenedEvent": "reopened the PR",
    "MergedEvent": "merged the PR",
    "ConvertToDraftEvent": "made the PR a draft",
    "ReadyForReviewEvent": "marked the PR ready for review",
}


def person(repo: Repo, actor: dict | None, association: str | None = None) -> dict:
    """Return `{author, role, avatar}` of an actor. A deleted account is `ghost`."""
    return {**who(repo, actor, association), "avatar": (actor or {}).get("avatarUrl")}


def event(repo: Repo, node: dict) -> dict:
    """Return a timeline event as `{kind: event, at, author, text, url?}`."""
    kind = node["__typename"]
    if kind == "PullRequestCommit":
        c = node["commit"]
        git_author = c["author"] or {}
        author = person(repo, git_author.get("user"))
        if not git_author.get("user"):
            author["author"] = git_author.get("name") or "ghost"
        text = f"committed {c['abbreviatedOid']}: {c['messageHeadline']}"
        return {"kind": "event", "at": c["committedDate"], **author, "text": text, "url": c["url"]}
    out = {"kind": "event", "at": node["createdAt"], **person(repo, node["actor"])}
    if kind == "HeadRefForcePushedEvent":
        before, after = (
            (node[k] or {}).get("abbreviatedOid", "?") for k in ("beforeCommit", "afterCommit")
        )
        out["text"] = f"force-pushed {before} to {after}"
    elif kind in ("LabeledEvent", "UnlabeledEvent"):
        verb = "added" if kind == "LabeledEvent" else "removed"
        out["text"] = f"{verb} the label {node['label']['name']}"
    elif kind in ("AssignedEvent", "UnassignedEvent"):
        verb = "assigned" if kind == "AssignedEvent" else "unassigned"
        out["text"] = f"{verb} {(node['assignee'] or {}).get('login', 'ghost')}"
    elif kind == "ReviewRequestedEvent":
        r = node["requestedReviewer"] or {}
        out["text"] = f"requested a review from {r.get('login') or r.get('name') or 'ghost'}"
    elif kind == "RenamedTitleEvent":
        out["text"] = (
            f"changed the title from “{node['previousTitle']}” to “{node['currentTitle']}”"
        )
    elif kind == "CrossReferencedEvent":
        s = node["source"]
        out["text"] = f"mentioned this in #{s['number']}: {s['title']}"
        out["url"] = s["url"]
    else:
        out["text"] = PLAIN_EVENTS[kind]
    return out


def reactions(node: dict) -> list[dict]:
    """Return the reactions of a node as `{content, count, mine, who}`, without the empty groups.

    `mine` tells if the user reacted. `who` holds the first logins, and is empty for a comment
    of a thread.
    """
    return [
        {
            "content": g["content"].lower(),
            "count": g["reactors"]["totalCount"],
            "mine": g["viewerHasReacted"],
            "who": [n.get("login", "ghost") for n in g["reactors"].get("nodes") or []],
        }
        for g in node["reactionGroups"] or []
        if g["reactors"]["totalCount"]
    ]


def editable(node: dict) -> dict:
    """Return `{body}`, the markdown of the node, if the user can edit it, else nothing."""
    return {"body": node["body"]} if node["viewerCanUpdate"] else {}


def review_of(comment: dict) -> str | None:
    """Return the node ID of the review that holds an inline comment."""
    return (comment["pullRequestReview"] or {}).get("id")


def thread(repo: Repo, t: dict) -> dict | None:
    """Return an inline review thread as `{kind: thread, ...}`, or None if it has no comment.

    `review` is the review of its first comment.
    """
    comments = t["comments"]["nodes"]
    if not comments:
        return None
    # An outdated thread has no current line; the original line names its place.
    current = t["line"] is not None
    # A thread on one line has no start side. GitHub can give it a start line equal to the line.
    start = (t["startLine"] if current else t["originalStartLine"]) if t["startDiffSide"] else None
    out = []
    for c in comments:
        pending = c["state"] == "PENDING"
        out.append(
            {
                "id": c["id"],
                "at": c["createdAt"],
                **person(repo, c["author"], c["authorAssociation"]),
                "html": c["bodyHTML"],
                "url": c["url"],
                "reactions": reactions(c),
                "pending": pending,
                "mine": c["viewerDidAuthor"],
                **editable(c),
            }
        )
    return {
        "kind": "thread",
        "id": t["id"],
        "review": review_of(comments[0]),
        "at": comments[0]["createdAt"],
        "path": t["path"],
        "line": t["line"] if current else t["originalLine"],
        "side": t["diffSide"],
        "start_line": start,
        "start_side": t["startDiffSide"],
        "resolved": t["isResolved"],
        "outdated": t["isOutdated"],
        "can_reply": t["viewerCanReply"],
        "pending": any(c["pending"] for c in out),
        "hunk": "\n".join(comments[0]["diffHunk"].split("\n")[-HUNK_LINES:]),
        "comments": out,
        "more_comments": t["comments"]["totalCount"] - len(comments),
    }


def build(repo: Repo, pr: dict) -> dict:
    """Return the description and the items of a PR node, oldest item first."""
    items = []
    for c in pr["comments"]["nodes"]:
        if not c["isMinimized"]:
            who_ = person(repo, c["author"], c["authorAssociation"])
            items.append(
                {
                    "kind": "comment",
                    "id": c["id"],
                    "at": c["createdAt"],
                    **who_,
                    "html": c["bodyHTML"],
                    **editable(c),
                    "url": c["url"],
                    "reactions": reactions(c),
                }
            )
    threads = pr["reviewThreads"]["nodes"]
    # The inline comments of each review, and the reviews that start a thread.
    counts = Counter(review_of(c) for t in threads for c in t["comments"]["nodes"])
    starts = {review_of(t["comments"]["nodes"][0]) for t in threads if t["comments"]["nodes"]}
    pending = None
    for r in pr["reviews"]["nodes"]:
        if r["state"] == "PENDING":
            if not r["viewerDidAuthor"]:
                continue
            commit = (r["commit"] or {}).get("oid")
            total = r["comments"]["totalCount"]
            comments = [
                c for t in threads for c in t["comments"]["nodes"] if review_of(c) == r["id"]
            ]
            pending = {
                "id": r["id"],
                "comments": total,
                "commit": commit,
                "snapshot": comment_snapshot(total, comments),
            }
        # A COMMENTED review with no body that starts no thread only holds replies, which the
        # threads show.
        elif r["state"] == "COMMENTED" and not r["bodyHTML"].strip() and r["id"] not in starts:
            continue
        items.append(
            {
                "kind": "review",
                "id": r["id"],
                "at": r["submittedAt"] or r["createdAt"],
                **person(repo, r["author"], r["authorAssociation"]),
                "state": r["state"].lower(),
                "html": r["bodyHTML"],
                **editable(r),
                "url": r["url"],
                "reactions": reactions(r),
                "comments": counts[r["id"]],
            }
        )
    items += filter(None, (thread(repo, t) for t in threads))
    items += [event(repo, n) for n in pr["timelineItems"]["nodes"]]
    items.sort(key=lambda i: i["at"] or "")
    older = {
        k: pr[k]["totalCount"] - len(pr[k]["nodes"])
        for k in ("comments", "reviews", "reviewThreads", "timelineItems")
    }
    return {
        "read_at": db.now(),
        "created_at": pr["createdAt"],
        **person(repo, pr["author"], pr["authorAssociation"]),
        "id": pr["id"],
        "html": pr["bodyHTML"],
        **editable(pr),
        "reactions": reactions(pr),
        "items": items,
        "pending": pending,
        "older": {k: v for k, v in older.items() if v},
    }


def read(client: Client, conn, repo: Repo, number: int) -> dict | None:
    """Read the discussion of a PR from GitHub. Returns None if GitHub has no such PR."""
    # A copy: request threads share the config.
    repo = replace(repo, permissions=db.permissions(conn, repo.slug))
    data = client.query(QUERY, owner=repo.owner, name=repo.name, number=number)
    pr = data["repository"]["pullRequest"]
    return pr and build(repo, pr)
