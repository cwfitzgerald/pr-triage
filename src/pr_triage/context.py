"""`triage context`: the facts and the conversation of PRs, for the LLM that assesses them."""

import re
import sqlite3

from . import db, facts
from .config import Repo
from .github import Client

QUERY_PR = """
headRefOid baseRefName updatedAt
body
reviews(last: 100) { totalCount nodes {
  author { login __typename } authorAssociation state body submittedAt
} }
comments(last: 100) { totalCount nodes {
  author { login __typename } authorAssociation body createdAt isMinimized
} }
reviewThreads(last: 100) { totalCount nodes {
  isResolved isOutdated path line originalLine
  comments(first: 30) { totalCount nodes {
    author { login __typename } authorAssociation body createdAt
  } }
} }
commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { nodes {
  __typename
  ... on CheckRun { name conclusion detailsUrl }
  ... on StatusContext { context state targetUrl }
} } } } } }
"""

BOT_LIMIT = 1500
HUMAN_LIMIT = 16000
BODY_LIMIT = 40000
FAILED_CHECK_LIMIT = 10
CLOSED_THREAD_LIMIT = 400

# The error of a PR whose head, base branch or update time on GitHub differs from the sync.
CHANGED = "changed since sync; sync first"


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + f"\n[... {len(text) - limit} chars cut]"


def strip_template(body: str) -> str:
    """Drop HTML comments, which in a PR body are mostly template help text."""
    return re.sub(r"<!--.*?-->", "", body or "", flags=re.DOTALL).strip()


def who(repo: Repo, actor: dict | None, association: str | None) -> dict:
    login = facts.login_of(actor) or "ghost"
    if facts.is_bot(repo, actor):
        role = "bot"
    elif facts.is_maintainer(repo, login, association):
        role = "maintainer"
    elif facts.is_reviewer(repo, login, association):
        role = "reviewer"
    else:
        role = "other"
    return {"author": login, "role": role}


def conversation(repo: Repo, pr: dict) -> dict:
    """Return the reviews, comments and inline threads of a PR, with noise cut down."""
    items = []
    minimized = 0
    for c in pr["comments"]["nodes"]:
        if c["isMinimized"]:
            minimized += 1
            continue
        w = who(repo, c["author"], c["authorAssociation"])
        limit = BOT_LIMIT if w["role"] == "bot" else HUMAN_LIMIT
        items.append({"kind": "comment", "at": c["createdAt"], **w, "body": clip(c["body"], limit)})
    for r in pr["reviews"]["nodes"]:
        # A COMMENTED review with no body only holds inline comments; the threads show them.
        if r["state"] == "PENDING" or (r["state"] == "COMMENTED" and not r["body"].strip()):
            continue
        w = who(repo, r["author"], r["authorAssociation"])
        items.append(
            {
                "kind": "review",
                "at": r["submittedAt"],
                **w,
                "state": r["state"],
                "body": clip(r["body"], HUMAN_LIMIT),
            }
        )
    items.sort(key=lambda i: i["at"] or "")
    threads = []
    for t in pr["reviewThreads"]["nodes"]:
        closed = t["isResolved"] or t["isOutdated"]
        limit = CLOSED_THREAD_LIMIT if closed else HUMAN_LIMIT
        threads.append(
            {
                "path": t["path"],
                "line": t["line"] or t["originalLine"],
                "resolved": t["isResolved"],
                "outdated": t["isOutdated"],
                "comments": [
                    {
                        "at": c["createdAt"],
                        **who(repo, c["author"], c["authorAssociation"]),
                        "body": clip(c["body"], limit),
                    }
                    for c in t["comments"]["nodes"]
                ],
                "more_comments": t["comments"]["totalCount"] - len(t["comments"]["nodes"]),
            }
        )
    omitted = {
        "minimized_comments": minimized,
        "older_comments": pr["comments"]["totalCount"] - len(pr["comments"]["nodes"]),
        "older_reviews": pr["reviews"]["totalCount"] - len(pr["reviews"]["nodes"]),
        "older_threads": pr["reviewThreads"]["totalCount"] - len(pr["reviewThreads"]["nodes"]),
    }
    return {
        "timeline": items,
        "threads": threads,
        "omitted": {k: v for k, v in omitted.items() if v},
    }


def failed_checks(pr: dict) -> list[dict]:
    commits = pr["commits"]["nodes"]
    rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
    out = []
    for c in rollup["contexts"]["nodes"] if rollup else []:
        if c["__typename"] == "CheckRun" and c["conclusion"] in facts.FAILED_CHECK_STATES:
            out.append({"name": c["name"], "conclusion": c["conclusion"], "url": c["detailsUrl"]})
        elif c["__typename"] == "StatusContext" and c["state"] in facts.FAILED_CHECK_STATES:
            out.append({"name": c["context"], "conclusion": c["state"], "url": c["targetUrl"]})
    return out


def build(
    client: Client, conn: sqlite3.Connection, repo: Repo, numbers: list[int], strict: bool = True
) -> list[dict]:
    """Return the context of each PR in `numbers`, read in one GraphQL query.

    A PR that is not stored, or that changed since sync, stops the batch. With `strict` False, it
    gets an `error` instead, and the other PRs are read.
    """
    repo.permissions = db.permissions(conn, repo.slug)
    numbers = list(dict.fromkeys(numbers))
    read_at = db.now()
    rows = {n: db.row(conn, repo.slug, n) for n in numbers}
    missing = [n for n, r in rows.items() if r is None]
    if missing and strict:
        raise SystemExit(f"not in the database: {missing}; run `triage sync`")
    aliases = "\n".join(f"p{n}: pullRequest(number: {n}) {{ {QUERY_PR} }}" for n in numbers)
    data = client.query(
        "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
        + aliases
        + " } }",
        owner=repo.owner,
        name=repo.name,
    )["repository"]
    out = []
    for n in numbers:
        row, pr = rows[n], data[f"p{n}"]
        if row is None:
            out.append({"facts": None, "error": "not in the database; sync first"})
            continue
        fact_fields = {k: v for k, v in row.items() if k not in ("assessment", "user")}
        if pr is None:
            out.append({"facts": fact_fields, "error": "GitHub has no such PR; it was deleted"})
            continue
        if (
            pr["headRefOid"] != row["head_sha"]
            or pr["baseRefName"] != row["base_ref"]
            or pr["updatedAt"] != row["updated_at"]
        ):
            if strict:
                raise SystemExit(
                    f"#{n} changed since sync; run `triage sync` and read context again"
                )
            out.append({"facts": fact_fields, "error": CHANGED})
            continue
        out.append(
            {
                "read_at": read_at,
                "facts": fact_fields,
                "body": clip(strip_template(pr["body"]), BODY_LIMIT),
                "conversation": conversation(repo, pr),
                "failed_checks": (failed := failed_checks(pr))[:FAILED_CHECK_LIMIT],
                "failed_checks_total": len(failed),
                "user_note": row["user"]["note"],
            }
        )
    return out
