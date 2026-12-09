"""Sync of PR facts from GitHub into the database."""

import json
import sqlite3
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import httpx

from . import checkout, db, facts
from .config import Config, Repo
from .github import Client

# Reviews come from the `reviews` connection: the timeline leaves out reviews that only reply
# to a thread.
TIMELINE_TYPES = (
    "[ISSUE_COMMENT, PULL_REQUEST_COMMIT, HEAD_REF_FORCE_PUSHED_EVENT, READY_FOR_REVIEW_EVENT]"
)

FILES = "pageInfo { hasNextPage endCursor } nodes { path additions deletions }"

REVIEWS = """
pageInfo { hasNextPage endCursor }
nodes { author { login __typename } authorAssociation submittedAt state }
"""

TIMELINE = """
pageInfo { hasNextPage endCursor }
nodes {
  __typename
  ... on IssueComment { author { login __typename } authorAssociation createdAt body }
  ... on PullRequestCommit {
    commit { committedDate parents { totalCount } author { user { login __typename } } }
  }
  ... on HeadRefForcePushedEvent { createdAt actor { login __typename } }
  ... on ReadyForReviewEvent { createdAt actor { login __typename } }
}
"""

PR_FIELDS = f"""
id number title url state isDraft createdAt updatedAt closedAt
author {{ login __typename avatarUrl }}
authorAssociation
headRefOid baseRefName baseRef {{ target {{ oid }} }} body mergeable reviewDecision changedFiles
labels(first: 50) {{ nodes {{ name color }} }}
assignees(first: 20) {{ nodes {{ login }} }}
reviewRequests(first: 20) {{
  nodes {{ requestedReviewer {{ ... on User {{ login }} ... on Team {{ slug }} }} }}
}}
latestOpinionatedReviews(first: 50) {{
  nodes {{ author {{ login }} authorAssociation state commit {{ oid }} }}
}}
latestReviews(first: 50) {{
  nodes {{ author {{ login }} authorAssociation state commit {{ oid }} }}
}}
commits(last: 1) {{ nodes {{ commit {{ statusCheckRollup {{
  state
  contexts(first: 0) {{
    checkRunCountsByState {{ state count }}
    statusContextCountsByState {{ state count }}
  }}
}} }} }} }}
files(first: 100) {{ {FILES} }}
reviews(first: 100) {{ {REVIEWS} }}
timelineItems(first: 100, itemTypes: {TIMELINE_TYPES}) {{ {TIMELINE} }}
"""

PAGE_SIZE = 40

Progress = Callable[..., None]
"""Gets each step of a sync as `(name, done=None, total=None)`. `name` is text for the user."""


def no_progress(*args) -> None:
    pass


OPEN_PRS = f"""
query($owner: String!, $name: String!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(states: OPEN, first: {PAGE_SIZE}, after: $after) {{
      totalCount
      pageInfo {{ hasNextPage endCursor }}
      nodes {{ {PR_FIELDS} }}
    }}
  }}
}}
"""


def fetch_open(client: Client, repo: Repo, step: Progress = no_progress) -> list[dict]:
    """Return the nodes of all open PRs, with all pages of their nested connections."""
    nodes, after = [], None
    while True:
        data = client.query(OPEN_PRS, owner=repo.owner, name=repo.name, after=after)
        page = data["repository"]["pullRequests"]
        nodes += page["nodes"]
        step("Open PRs", len(nodes), page["totalCount"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    step("More pages")
    complete_pages(client, nodes)
    return nodes


def complete_pages(client: Client, nodes: list[dict]) -> None:
    """Read the follow-up pages of the nested connections, batched as aliases."""
    shapes = {"files": FILES, "reviews": REVIEWS, "timelineItems": TIMELINE}
    args = {"files": "", "reviews": "", "timelineItems": f", itemTypes: {TIMELINE_TYPES}"}
    while True:
        todo = [
            (i, conn)
            for i, n in enumerate(nodes)
            for conn in shapes
            if n[conn]["pageInfo"]["hasNextPage"]
        ]
        if not todo:
            return
        # At most 20 aliases per query keeps each query small.
        for chunk in (todo[k : k + 20] for k in range(0, len(todo), 20)):
            parts = []
            for i, conn in chunk:
                n = nodes[i]
                cursor = json.dumps(n[conn]["pageInfo"]["endCursor"])
                parts.append(
                    f"a{i}_{conn}: node(id: {json.dumps(n['id'])}) {{ ... on PullRequest {{ "
                    f"{conn}(first: 100, after: {cursor}{args[conn]}) {{ {shapes[conn]} }} }} }}"
                )
            data = client.query("query { " + "\n".join(parts) + " }")
            for i, conn in chunk:
                page = data[f"a{i}_{conn}"][conn]
                nodes[i][conn]["nodes"] += page["nodes"]
                nodes[i][conn]["pageInfo"] = page["pageInfo"]


def read_nodes(client: Client, ids: list[str], fields: str) -> dict[str, dict]:
    """Read PRs by node ID, at most 100 for each query. A deleted PR has no entry."""
    out = {}
    for k in range(0, len(ids), 100):
        data = client.query(
            "query($ids: [ID!]!) { nodes(ids: $ids) { ... on PullRequest { id " + fields + " } } }",
            ids=ids[k : k + 100],
        )
        out |= {n["id"]: n for n in data["nodes"] if n}
    return out


def read_first_pr_counts(client: Client, nodes: list[dict]) -> None:
    """Add `pullRequests.totalCount` to the authors that GitHub calls first-time contributors.

    The count is slow for GitHub to compute, so only these authors get it, in batched queries.
    """
    first = [
        n
        for n in nodes
        if n["authorAssociation"] in ("FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER")
        and (n["author"] or {}).get("__typename") == "User"
    ]
    logins = sorted({n["author"]["login"] for n in first})
    totals = {}
    for k in range(0, len(logins), 50):
        chunk = logins[k : k + 50]
        parts = [
            f"u{i}: user(login: {json.dumps(login)}) {{ pullRequests {{ totalCount }} }}"
            for i, login in enumerate(chunk)
        ]
        data = client.query("query { " + "\n".join(parts) + " }")
        totals |= {login: data[f"u{i}"] for i, login in enumerate(chunk) if data[f"u{i}"]}
    for n in first:
        if user := totals.get(n["author"]["login"]):
            n["author"]["pullRequests"] = user["pullRequests"]


def requery_mergeable(client: Client, nodes: list[dict]) -> None:
    """GitHub computes `mergeable` lazily. Ask once more for the PRs where it is UNKNOWN."""
    unknown = [n for n in nodes if n["mergeable"] == "UNKNOWN"]
    if not unknown:
        return
    time.sleep(3)
    found = read_nodes(client, [n["id"] for n in unknown], "mergeable")
    for n in unknown:
        if n["id"] in found:
            n["mergeable"] = found[n["id"]]["mergeable"]


def read_gone(client: Client, conn: sqlite3.Connection, repo: Repo, open_ids: set[str]) -> list:
    """Return `(number, state, closed_at, facts)` of the stored open PRs that are now closed."""
    stored = conn.execute(
        "SELECT number, node_id, facts FROM prs WHERE repo = ? AND state = 'open'", (repo.slug,)
    ).fetchall()
    gone = [g for g in stored if g["node_id"] not in open_ids]
    found = read_nodes(client, [g["node_id"] for g in gone], "state closedAt")
    out = []
    for g in gone:
        n = found.get(g["node_id"])
        # A deleted PR has no node. Store it as closed now.
        state = n["state"].lower() if n else "closed"
        closed_at = (n and n["closedAt"]) or db.now()
        f = json.loads(g["facts"]) | {"state": state, "closed_at": closed_at}
        out.append((g["number"], state, closed_at, f))
    return out


def delete_old(conn: sqlite3.Connection, repo: Repo, retention_days: int) -> int:
    cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = conn.execute(
        "SELECT number FROM prs WHERE repo = ? AND state != 'open' AND closed_at < ?",
        (repo.slug, cutoff),
    ).fetchall()
    for table in ("prs", "assessments", "user_state", "conflicts"):
        conn.executemany(
            f"DELETE FROM {table} WHERE repo = ? AND number = ?",
            [(repo.slug, o["number"]) for o in old],
        )
    # Delete the diff ids of heads that no PR and no assessment names.
    conn.execute(
        """DELETE FROM diff_ids WHERE repo = ?1
        AND head_sha NOT IN (
            SELECT facts ->> 'head_sha' FROM prs WHERE repo = ?1 AND facts ->> 'head_sha' NOT NULL
            UNION SELECT head_sha FROM assessments WHERE repo = ?1 AND head_sha NOT NULL
        )""",
        (repo.slug,),
    )
    return len(old)


def find_conflicts(
    conn: sqlite3.Connection,
    repo: Repo,
    nodes: list[dict],
    also_fetch: dict[int, str],
    step: Progress = no_progress,
) -> tuple[dict[int, list[str] | None], list[tuple], str | None]:
    """Compute the conflicted files of the conflicting PRs in the local checkout.

    Return the files of each PR (None if unknown), the new rows for the `conflicts` table, and
    the error of the git fetch, if any. A PR whose head and base did not change since the last
    computation reuses the stored result and needs no fetch. The fetch also gets the PRs in
    `also_fetch`, a map of PR number to base branch.
    """
    if repo.checkout is None:
        return {}, [], None
    stored = {
        r["number"]: r for r in conn.execute("SELECT * FROM conflicts WHERE repo = ?", (repo.slug,))
    }
    files: dict[int, list[str] | None] = {}
    todo = []
    for n in nodes:
        if n["mergeable"] != "CONFLICTING" or not n["baseRef"]:
            continue
        base, s = n["baseRef"]["target"]["oid"], stored.get(n["number"])
        if s and s["head_sha"] == n["headRefOid"] and s["base_sha"] == base:
            files[n["number"]] = json.loads(s["files"])
        else:
            todo.append((n, base))
    if not todo and not also_fetch:
        return files, [], None
    step("Git fetch")
    try:
        checkout.fetch(repo, also_fetch | {n["number"]: n["baseRefName"] for n, _ in todo})
    except (OSError, subprocess.CalledProcessError) as e:
        detail = getattr(e, "stderr", None) or str(e)
        files |= {n["number"]: None for n, _ in todo}
        return files, [], f"git fetch failed: {detail.strip()}"
    new = []
    for i, (n, base) in enumerate(todo):
        step("Conflicts", i, len(todo))
        found = checkout.conflicted_files(repo.checkout, base, n["headRefOid"])
        files[n["number"]] = found
        if found is not None:
            new.append((repo.slug, n["number"], n["headRefOid"], base, json.dumps(found)))
    return files, new, None


def diff_id_todo(
    conn: sqlite3.Connection, repo: Repo, nodes: list[dict]
) -> tuple[list[tuple[str, str]], dict[int, str]]:
    """Return the `(base, head)` pairs that need a diff id, and the PRs to fetch for them.

    The heads are the head of each open PR and the head of its current assessment. A PR is
    fetched if the checkout lacks its base commit or its head. GitHub has only the current head
    of a PR, so an assessment head that the checkout lacks gets no id.
    """
    if repo.checkout is None:
        return [], {}
    stored = db.diff_ids(conn, repo.slug)
    assessed = {r["number"]: r["assessment"] for r in db.rows(conn, repo.slug)}
    todo = []
    for n in nodes:
        a = assessed.get(n["number"])
        heads = {n["headRefOid"], a and a["head_sha"]} - {None, *stored}
        if n["baseRef"]:
            todo += [(n, n["baseRef"]["target"]["oid"], head) for head in sorted(heads)]
    oids = sorted({o for _, base, head in todo for o in (base, head)})
    try:
        absent = {o for o, found in checkout.resolve(repo.checkout, oids).items() if found is None}
    except (OSError, subprocess.CalledProcessError):
        absent = set(oids)
    fetch = {
        n["number"]: n["baseRefName"]
        for n, base, head in todo
        if base in absent or (head == n["headRefOid"] and head in absent)
    }
    return [(base, head) for _, base, head in todo], fetch


def find_diff_ids(
    repo: Repo, todo: list[tuple[str, str]], step: Progress = no_progress
) -> list[tuple]:
    """Compute the diff id of each `(base, head)` pair. Return the new rows for `diff_ids`."""
    new = []
    for i, (base, head) in enumerate(todo):
        step("Diff ids", i, len(todo))
        if (found := checkout.diff_id(repo.checkout, base, head)) is not None:
            new.append((repo.slug, head, found))
    return new


COLLABORATORS = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    collaborators(first: 100, affiliation: ALL, after: $after) {
      pageInfo { hasNextPage endCursor }
      edges { permission node { login } }
    }
  }
}
"""


def read_permissions(client: Client, repo: Repo) -> dict[str, str] | None:
    """Return the permission level of each collaborator, or None if GitHub refuses the query.

    GitHub gives the collaborators only to a token with push access.
    """
    out, after = {}, None
    try:
        while True:
            data = client.query(COLLABORATORS, owner=repo.owner, name=repo.name, after=after)
            page = data["repository"]["collaborators"]
            if page is None:
                return None
            out |= {e["node"]["login"]: e["permission"].lower() for e in page["edges"]}
            if not page["pageInfo"]["hasNextPage"]:
                return out
            after = page["pageInfo"]["endCursor"]
    except (RuntimeError, httpx.HTTPError):
        return None


def sync_repo(
    client: Client,
    conn: sqlite3.Connection,
    config: Config,
    repo: Repo,
    step: Progress = no_progress,
) -> dict:
    """Sync one repository. Return counts for the report."""
    start = time.monotonic()
    cost_before = client.cost
    step("Permissions")
    permissions = read_permissions(client, repo)
    # Keep the stored map if GitHub refuses the query. Facts use the map through `repo`.
    repo.permissions = db.permissions(conn, repo.slug) if permissions is None else permissions
    nodes = fetch_open(client, repo, step)
    # PRs by the Mergify app are merge queue PRs.
    nodes = [n for n in nodes if (n["author"] or {}).get("login") != "mergify"]
    step("Mergeable")
    requery_mergeable(client, nodes)
    step("Authors")
    read_first_pr_counts(client, nodes)
    step("Closed PRs")
    gone = read_gone(client, conn, repo, {n["id"] for n in nodes})
    git_start = time.monotonic()
    id_todo, id_fetch = diff_id_todo(conn, repo, nodes)
    conflicts, new_conflicts, git_error = find_conflicts(conn, repo, nodes, id_fetch, step)
    git_seconds = time.monotonic() - git_start
    ids_start = time.monotonic()
    new_ids = find_diff_ids(repo, id_todo, step)
    ids_seconds = time.monotonic() - ids_start
    step("Writing")
    # All reads are done. Write in one short transaction.
    with conn:
        for n in nodes:
            f = facts.build(repo, n)
            found = conflicts.get(n["number"])
            f["conflict_files"] = found or []
            f["conflict_kind"] = checkout.conflict_kind(found, repo.trivial_conflict_paths)
            conn.execute(
                "INSERT OR REPLACE INTO prs VALUES (?, ?, ?, ?, ?, ?)",
                (repo.slug, n["number"], n["id"], f["state"], f["closed_at"], json.dumps(f)),
            )
        conn.executemany(
            "UPDATE prs SET state = ?, closed_at = ?, facts = ? WHERE repo = ? AND number = ?",
            [(state, at, json.dumps(f), repo.slug, num) for num, state, at, f in gone],
        )
        if permissions is not None:
            conn.execute("DELETE FROM permissions WHERE repo = ?", (repo.slug,))
            conn.executemany(
                "INSERT INTO permissions VALUES (?, ?, ?)",
                [(repo.slug, login, level) for login, level in permissions.items()],
            )
        conn.executemany("INSERT OR REPLACE INTO conflicts VALUES (?, ?, ?, ?, ?)", new_conflicts)
        conn.executemany("INSERT OR REPLACE INTO diff_ids VALUES (?, ?, ?)", new_ids)
        deleted = delete_old(conn, repo, config.closed_retention_days)
        # The UI compares snooze dates with the local date.
        unsnoozed = db.clear_snoozes(conn, repo.slug, date.today().isoformat())
        conn.execute(
            "INSERT OR REPLACE INTO repos (slug, last_sync_at) VALUES (?, ?)",
            (repo.slug, db.now()),
        )
    return {
        "slug": repo.slug,
        "open": len(nodes),
        "closed": len(gone),
        "deleted": deleted,
        "unsnoozed": unsnoozed,
        "cost": client.cost - cost_before,
        "remaining": client.remaining,
        "seconds": round(time.monotonic() - start, 1),
        "conflicts_checked": len(new_conflicts),
        "conflicts_unknown": sum(v is None for v in conflicts.values()),
        "git_seconds": round(git_seconds, 1),
        "git_error": git_error,
        "diff_ids": len(new_ids),
        "diff_id_seconds": round(ids_seconds, 1),
        "permissions": len(permissions) if permissions is not None else None,
    }
