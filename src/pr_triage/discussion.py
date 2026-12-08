"""The discussion of one PR, read from GitHub when the user opens it.

GitHub renders the bodies (`bodyHTML`). The frontend sanitizes them.
"""

from . import db
from .config import Repo
from .context import who
from .github import Client

ACTOR = "login __typename avatarUrl"
ASSIGNEE = "... on Actor { login }"

EVENT_TYPES = (
    "[PULL_REQUEST_COMMIT, HEAD_REF_FORCE_PUSHED_EVENT, LABELED_EVENT, UNLABELED_EVENT, "
    "ASSIGNED_EVENT, UNASSIGNED_EVENT, REVIEW_REQUESTED_EVENT, CLOSED_EVENT, REOPENED_EVENT, "
    "MERGED_EVENT, RENAMED_TITLE_EVENT, CONVERT_TO_DRAFT_EVENT, READY_FOR_REVIEW_EVENT, "
    "CROSS_REFERENCED_EVENT]"
)

QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
repository(owner: $owner, name: $name) {{ pullRequest(number: $number) {{
  bodyHTML createdAt author {{ {ACTOR} }} authorAssociation
  comments(last: 100) {{ totalCount nodes {{
    author {{ {ACTOR} }} authorAssociation bodyHTML createdAt isMinimized url
  }} }}
  reviews(last: 100) {{ totalCount nodes {{
    author {{ {ACTOR} }} authorAssociation state bodyHTML submittedAt url
  }} }}
  reviewThreads(last: 100) {{ totalCount nodes {{
    isResolved isOutdated path line originalLine diffSide
    comments(first: 50) {{ totalCount nodes {{
      author {{ {ACTOR} }} authorAssociation bodyHTML createdAt url diffHunk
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


def thread(repo: Repo, t: dict) -> dict | None:
    """Return an inline review thread as `{kind: thread, ...}`, or None if it has no comment."""
    comments = t["comments"]["nodes"]
    if not comments:
        return None
    return {
        "kind": "thread",
        "at": comments[0]["createdAt"],
        "path": t["path"],
        "line": t["line"] or t["originalLine"],
        "side": t["diffSide"],
        "resolved": t["isResolved"],
        "outdated": t["isOutdated"],
        "hunk": "\n".join(comments[0]["diffHunk"].split("\n")[-HUNK_LINES:]),
        "comments": [
            {
                "at": c["createdAt"],
                **person(repo, c["author"], c["authorAssociation"]),
                "html": c["bodyHTML"],
                "url": c["url"],
            }
            for c in comments
        ],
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
                    "at": c["createdAt"],
                    **who_,
                    "html": c["bodyHTML"],
                    "url": c["url"],
                }
            )
    for r in pr["reviews"]["nodes"]:
        # A COMMENTED review with no body only holds inline comments; the threads show them.
        if r["state"] == "PENDING" or (r["state"] == "COMMENTED" and not r["bodyHTML"].strip()):
            continue
        items.append(
            {
                "kind": "review",
                "at": r["submittedAt"],
                **person(repo, r["author"], r["authorAssociation"]),
                "state": r["state"].lower(),
                "html": r["bodyHTML"],
                "url": r["url"],
            }
        )
    items += filter(None, (thread(repo, t) for t in pr["reviewThreads"]["nodes"]))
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
        "html": pr["bodyHTML"],
        "items": items,
        "older": {k: v for k, v in older.items() if v},
    }


def read(client: Client, conn, repo: Repo, number: int) -> dict | None:
    """Read the discussion of a PR from GitHub. Returns None if GitHub has no such PR."""
    repo.permissions = db.permissions(conn, repo.slug)
    data = client.query(QUERY, owner=repo.owner, name=repo.name, number=number)
    pr = data["repository"]["pullRequest"]
    return pr and build(repo, pr)
