"""Sync of PR facts from GitHub into the database."""

import json
import sqlite3
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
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

ROLLUP = """
commits(last: 1) { nodes { commit { statusCheckRollup {
  state
  contexts(first: 0) {
    checkRunCountsByState { state count }
    statusContextCountsByState { state count }
  }
} } } }
"""

# The fields that a quick sync reads for each open PR: those that change with no change of
# `updatedAt` (and `ROLLUP`), and those that tell if the other facts changed.
LIGHT_FIELDS = """
id number updatedAt author { login } authorAssociation reviewDecision
headRefOid baseRefName baseRef { target { oid } } mergeable
"""

PR_FIELDS = f"""
{LIGHT_FIELDS}
{ROLLUP}
title url state isDraft createdAt closedAt
author {{ login __typename avatarUrl }}
body changedFiles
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
files(first: 100) {{ {FILES} }}
reviews(first: 100) {{ {REVIEWS} }}
timelineItems(first: 100, itemTypes: {TIMELINE_TYPES}) {{ {TIMELINE} }}
"""

PAGE_SIZE = 40

Progress = Callable[..., None]
"""Gets each step of a sync as `(name, done=None, total=None)`. `name` is text for the user."""


def no_progress(*args) -> None:
    pass


def open_query(fields: str, size: int) -> str:
    return f"""
query($owner: String!, $name: String!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(states: OPEN, first: {size}, after: $after) {{
      totalCount
      pageInfo {{ hasNextPage endCursor }}
      nodes {{ {fields} }}
    }}
  }}
}}
"""


OPEN_PRS = open_query(PR_FIELDS, PAGE_SIZE)
LIGHT_PRS = open_query(LIGHT_FIELDS, 100)


def read_open(client: Client, repo: Repo, query: str, step: Progress = no_progress) -> list[dict]:
    """Return the nodes of all open PRs from the pages of `query`.

    PRs by the Mergify app are merge queue PRs, and are left out.
    """
    nodes, after = [], None
    while True:
        data = client.query(query, owner=repo.owner, name=repo.name, after=after)
        page = data["repository"]["pullRequests"]
        nodes += page["nodes"]
        step("Open PRs", len(nodes), page["totalCount"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    return [n for n in nodes if (n["author"] or {}).get("login") != "mergify"]


def fetch_open(client: Client, repo: Repo, step: Progress = no_progress) -> list[dict]:
    """Return the nodes of all open PRs, with all pages of their nested connections."""
    nodes = read_open(client, repo, OPEN_PRS, step)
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
                    "headRefOid baseRefName updatedAt "
                    f"{conn}(first: 100, after: {cursor}{args[conn]}) {{ {shapes[conn]} }} }} }}"
                )
            data = client.query("query { " + "\n".join(parts) + " }")
            for i, conn in chunk:
                found = data[f"a{i}_{conn}"]
                if found is None or any(
                    found[k] != nodes[i][k] for k in ("headRefOid", "baseRefName", "updatedAt")
                ):
                    raise RuntimeError(f"#{nodes[i]['number']} changed during sync; sync again")
                page = found[conn]
                nodes[i][conn]["nodes"] += page["nodes"]
                nodes[i][conn]["pageInfo"] = page["pageInfo"]


def read_nodes(
    client: Client, ids: list[str], fields: str, size: int = 100, threads: int = 1
) -> dict[str, dict]:
    """Read PRs by node ID, at most `size` for each query. A deleted PR has no entry.

    Up to `threads` queries run at the same time. Only light reads that GitHub is slow to give,
    such as `ROLLUP`, run in parallel: parallel heavy reads can hit the secondary rate limit.
    """
    query = "query($ids: [ID!]!) { nodes(ids: $ids) { ... on PullRequest { id " + fields + " } } }"
    with ThreadPoolExecutor(threads) as pool:
        pages = pool.map(
            lambda k: client.query(query, ids=ids[k : k + size]), range(0, len(ids), size)
        )
        return {n["id"]: n for data in pages for n in data["nodes"] if n}


def read_first_pr_counts(client: Client, nodes: list[dict]) -> None:
    """Add `pullRequests.totalCount` to the authors that GitHub calls first-time contributors.

    The count is slow for GitHub to compute, so only these authors get it, in batched queries.
    """
    first = [
        n
        for n in nodes
        if n["authorAssociation"] in facts.FIRST_TIME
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


def closed(f: dict, n: dict | None) -> tuple[str, str, dict]:
    """Return `(state, closed_at, facts)` of a PR that is not open, from its stored facts `f`.

    `n` is its node with `state closedAt`. A deleted PR has no node, and is closed now.
    """
    state = n["state"].lower() if n else "closed"
    closed_at = (n and n["closedAt"]) or db.now()
    f = f | {"state": state, "closed_at": closed_at, "merge_queue": False}
    # The git steps are for open PRs only.
    f.pop("head_before", None)
    return state, closed_at, f


def read_gone(client: Client, conn: sqlite3.Connection, repo: Repo, open_ids: set[str]) -> list:
    """Return `(number, state, closed_at, facts)` of the stored open PRs that are now closed."""
    stored = conn.execute(
        "SELECT number, node_id, facts FROM prs WHERE repo = ? AND state = 'open'", (repo.slug,)
    ).fetchall()
    gone = [g for g in stored if g["node_id"] not in open_ids]
    found = read_nodes(client, [g["node_id"] for g in gone], "state closedAt")
    return [(g["number"], *closed(json.loads(g["facts"]), found.get(g["node_id"]))) for g in gone]


def delete_old(conn: sqlite3.Connection, repo: Repo, retention_days: int) -> int:
    """Delete the PRs that closed more than `retention_days` ago, and all data of a PR that is not
    in `prs`. Return the count of deleted PRs."""
    cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = conn.execute(
        "DELETE FROM prs WHERE repo = ? AND state != 'open' AND closed_at < ?", (repo.slug, cutoff)
    ).rowcount
    tables = ("assessments", "user_state", "conflicts", "agent_turns", "drafts", "deleted_reviews")
    for table in tables:
        conn.execute(
            f"DELETE FROM {table} WHERE repo = ?1"
            " AND number NOT IN (SELECT number FROM prs WHERE repo = ?1)",
            (repo.slug,),
        )
    # Delete the diff ids of heads that no PR and no assessment names.
    conn.execute(
        """DELETE FROM diff_ids WHERE repo = ?1
        AND head_sha NOT IN (
            SELECT facts ->> 'head_sha' FROM prs WHERE repo = ?1 AND facts ->> 'head_sha' NOT NULL
            UNION SELECT facts ->> 'head_before' FROM prs
            WHERE repo = ?1 AND facts ->> 'head_before' NOT NULL
            UNION SELECT head_sha FROM assessments WHERE repo = ?1 AND head_sha NOT NULL
        )""",
        (repo.slug,),
    )
    return old


def known_conflicts(
    conn: sqlite3.Connection, repo: Repo, nodes: list[dict]
) -> tuple[dict[int, list[str]], list[tuple[dict, str]]]:
    """Return the stored conflicted files of the conflicting PRs, and the `(node, base)` to compute.

    A PR whose head and base did not change since the last computation reuses the stored result.
    """
    if repo.checkout is None:
        return {}, []
    stored = {
        r["number"]: r for r in conn.execute("SELECT * FROM conflicts WHERE repo = ?", (repo.slug,))
    }
    files, todo = {}, []
    for n in nodes:
        if n["mergeable"] != "CONFLICTING" or not n["baseRef"]:
            continue
        base, s = n["baseRef"]["target"]["oid"], stored.get(n["number"])
        if s and s["head_sha"] == n["headRefOid"] and s["base_sha"] == base:
            files[n["number"]] = json.loads(s["files"])
        else:
            todo.append((n, base))
    return files, todo


def find_conflicts(
    conn: sqlite3.Connection,
    repo: Repo,
    nodes: list[dict],
    also_fetch: dict[int, str],
    step: Progress = no_progress,
) -> tuple[dict[int, list[str] | None], list[tuple], str | None]:
    """Compute the conflicted files of the conflicting PRs in the local checkout.

    Return the files of each PR (None if unknown), the new rows for the `conflicts` table, and
    the error of the git fetch, if any. Only the PRs that `known_conflicts` cannot answer need a
    fetch. The fetch also gets the PRs in `also_fetch`, a map of PR number to base branch.
    """
    files, todo = known_conflicts(conn, repo, nodes)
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
) -> tuple[list[tuple[str, str, str]], dict[int, str]]:
    """Return `(base_ref, base, head)` triples that need an id, and the PRs to fetch.

    The heads are the head of each open PR and the head of its current assessment. A PR is
    fetched if the checkout lacks its base commit or its head. GitHub has only the current head
    of a PR, so an assessment head that the checkout lacks gets no id.
    """
    if repo.checkout is None:
        return [], {}
    assessed = {r["number"]: r["assessment"] for r in db.rows(conn, repo.slug)}
    ids = {base: db.diff_ids(conn, repo.slug, base) for base in {n["baseRefName"] for n in nodes}}
    todo = []
    for n in nodes:
        a = assessed.get(n["number"])
        stored = ids[n["baseRefName"]]
        previous = a and a.get("base_ref") == n["baseRefName"] and a["head_sha"]
        heads = {h for h in (n["headRefOid"], previous) if h and h not in stored}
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
    return [(n["baseRefName"], base, head) for n, base, head in todo], fetch


def find_diff_ids(
    repo: Repo, todo: list[tuple[str, str, str]], step: Progress = no_progress
) -> list[tuple]:
    """Return new `diff_ids` rows for the `(base_ref, base, head)` triples."""
    new = []
    for i, (base_ref, base, head) in enumerate(todo):
        step("Diff ids", i, len(todo))
        if (found := checkout.diff_id(repo.checkout, base, head)) is not None:
            new.append((repo.slug, base_ref, head, found))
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


def changed(f: dict | None, n: dict) -> bool:
    """True if the light node `n` shows a change of the facts `f` that only a full read gives."""
    if f is None or f["state"] != "open" or "wait_starts" not in f:
        return True
    was = (f["updated_at"], f["head_sha"], f["base_ref"], f["review_decision"])
    if was != (n["updatedAt"], n["headRefOid"], n["baseRefName"], n["reviewDecision"]):
        return True
    # A full read finds a `first_timer` again with the count of PRs of the author.
    first = f["author_association"] == "first_timer" and n["authorAssociation"] in facts.FIRST_TIME
    return not first and f["author_association"] != n["authorAssociation"].lower()


def store(
    conn: sqlite3.Connection, repo: Repo, built: list[dict], patched: list[dict], stored: dict
) -> None:
    """Write the facts of open PRs, in the transaction of the caller.

    `built` are full nodes. `patched` are light nodes: they change only the light facts of the
    stored facts. `stored` holds the stored facts of each PR number. The conflicts and the diff
    ids that wait for `sync_git` are not known (see DESIGN.md).
    """
    known, _ = known_conflicts(conn, repo, built + patched)
    ids = {
        base: db.diff_ids(conn, repo.slug, base)
        for base in {n["baseRefName"] for n in built + patched}
    }
    for n, full in [(n, True) for n in built] + [(n, False) for n in patched]:
        old = stored.get(n["number"])
        if full:
            f = facts.build(repo, n)
        else:
            f = old | {
                "mergeable": n["mergeable"].lower(),
                "ci": facts.head_ci(n),
                "base_sha": n["baseRef"]["target"]["oid"] if n["baseRef"] else None,
            }
            f.pop("head_before", None)
        found = known.get(n["number"])
        f["conflict_files"] = found or []
        f["conflict_kind"] = checkout.conflict_kind(found, repo.trivial_conflict_paths)
        # Until `sync_git` has the diff id of a new head, the head before it decides the staleness.
        before = old and old.get("head_before", old["head_sha"])
        if (
            repo.checkout
            and before
            and before != f["head_sha"]
            and old.get("base_ref") == f["base_ref"]
            and f["head_sha"] not in ids[f["base_ref"]]
        ):
            f["head_before"] = before
        conn.execute(
            "INSERT OR REPLACE INTO prs VALUES (?, ?, ?, ?, ?, ?)",
            (repo.slug, n["number"], n["id"], f["state"], f["closed_at"], json.dumps(f)),
        )


def sync_facts(
    client: Client,
    conn: sqlite3.Connection,
    config: Config,
    repo: Repo,
    step: Progress = no_progress,
    quick: bool = False,
) -> tuple[dict, list[dict]]:
    """Read the facts of the open PRs of one repository from GitHub, and store them.

    Return counts for the report, and the nodes of the open PRs for `sync_git`. A quick sync
    reads the light fields of all open PRs, and all fields only of the PRs that `changed`.
    """
    start = time.monotonic()
    cost_before = client.cost
    stored = {
        r["number"]: json.loads(r["facts"])
        for r in conn.execute("SELECT number, facts FROM prs WHERE repo = ?", (repo.slug,))
    }
    if quick:
        permissions = None
        repo.permissions = db.permissions(conn, repo.slug)
        light = read_open(client, repo, LIGHT_PRS, step)
        todo = {n["id"] for n in light if changed(stored.get(n["number"]), n)}
        step(f"{len(todo)} changed PRs")
        built = list(read_nodes(client, sorted(todo), PR_FIELDS, PAGE_SIZE).values())
        step("More pages")
        complete_pages(client, built)
        step("CI")
        rest = [n for n in light if n["id"] not in todo]
        rollups = read_nodes(client, [n["id"] for n in rest], ROLLUP, 50, threads=4)
        # A PR with no node now is gone; the next sync reads its state.
        patched = [n | rollups[n["id"]] for n in rest if n["id"] in rollups]
    else:
        step("Permissions")
        permissions = read_permissions(client, repo)
        # Keep the stored map if GitHub refuses the query. Facts use the map through `repo`.
        repo.permissions = db.permissions(conn, repo.slug) if permissions is None else permissions
        light = built = fetch_open(client, repo, step)
        patched = []
    nodes = built + patched
    step("Mergeable")
    requery_mergeable(client, nodes)
    step("Authors")
    read_first_pr_counts(client, built)
    step("Closed PRs")
    gone = read_gone(client, conn, repo, {n["id"] for n in light})
    step("Writing")
    # All reads are done. Write in one short transaction.
    with conn:
        store(conn, repo, built, patched, stored)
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
        deleted = delete_old(conn, repo, config.closed_retention_days)
        # The UI compares snooze dates with the local date.
        unsnoozed = db.clear_snoozes(conn, repo.slug, date.today().isoformat())
        at = db.now()
        conn.execute(
            "INSERT INTO repos VALUES (?, ?, ?) ON CONFLICT (slug) DO UPDATE SET"
            " last_sync_at = excluded.last_sync_at,"
            " last_full_sync_at = coalesce(excluded.last_full_sync_at, last_full_sync_at)",
            (repo.slug, at, None if quick else at),
        )
    report = {
        "slug": repo.slug,
        "open": len(nodes),
        "read": len(built),
        "closed": len(gone),
        "deleted": deleted,
        "unsnoozed": unsnoozed,
        "cost": client.cost - cost_before,
        "remaining": client.remaining,
        "seconds": round(time.monotonic() - start, 1),
        "permissions": len(permissions) if permissions is not None else None,
    }
    return report, nodes


def sync_git(
    conn: sqlite3.Connection, repo: Repo, nodes: list[dict], step: Progress = no_progress
) -> dict:
    """Compute the conflicts and the diff ids of the open PRs `nodes` in the checkout.

    Store them, and set the conflict facts of each PR whose head is still the head of its node.
    Return counts for the report.
    """
    git_start = time.monotonic()
    id_todo, id_fetch = diff_id_todo(conn, repo, nodes)
    conflicts, new_conflicts, git_error = find_conflicts(conn, repo, nodes, id_fetch, step)
    git_seconds = time.monotonic() - git_start
    ids_start = time.monotonic()
    new_ids = find_diff_ids(repo, id_todo, step)
    ids_seconds = time.monotonic() - ids_start
    with conn:
        conn.executemany("INSERT OR REPLACE INTO conflicts VALUES (?, ?, ?, ?, ?)", new_conflicts)
        conn.executemany("INSERT OR REPLACE INTO diff_ids VALUES (?, ?, ?, ?)", new_ids)
        conn.executemany(
            """UPDATE prs SET facts = json_set(json_remove(facts, '$.head_before'),
            '$.conflict_files', json(?), '$.conflict_kind', ?)
            WHERE repo = ? AND number = ? AND state = 'open'
            AND facts ->> 'head_sha' = ? AND facts ->> 'base_ref' = ?
            AND facts ->> 'base_sha' IS ?""",
            [
                (
                    json.dumps(conflicts.get(n["number"]) or []),
                    checkout.conflict_kind(conflicts.get(n["number"]), repo.trivial_conflict_paths),
                    repo.slug,
                    n["number"],
                    n["headRefOid"],
                    n["baseRefName"],
                    n["baseRef"]["target"]["oid"] if n["baseRef"] else None,
                )
                for n in nodes
            ],
        )
    return {
        "conflicts_checked": len(new_conflicts),
        "conflicts_unknown": sum(v is None for v in conflicts.values()),
        "git_seconds": round(git_seconds, 1),
        "git_error": git_error,
        "diff_ids": len(new_ids),
        "diff_id_seconds": round(ids_seconds, 1),
    }


def sync_repo(
    client: Client,
    conn: sqlite3.Connection,
    config: Config,
    repo: Repo,
    step: Progress = no_progress,
    quick: bool = False,
) -> dict:
    """Sync one repository: `sync_facts`, then `sync_git`. Return counts for the report."""
    start = time.monotonic()
    report, nodes = sync_facts(client, conn, config, repo, step, quick)
    report |= sync_git(conn, repo, nodes, step)
    return report | {"seconds": round(time.monotonic() - start, 1)}


def refresh_pr(client: Client, conn: sqlite3.Connection, repo: Repo, number: int) -> str | None:
    """Read one stored PR again and store its facts as a sync does, with the git steps for it.

    One query reads the PR, unless it has more nested items than one page holds. Return the
    error of the git fetch, if any.
    """
    old = conn.execute(
        "SELECT node_id, facts FROM prs WHERE repo = ? AND number = ?", (repo.slug, number)
    ).fetchone()
    f = json.loads(old["facts"])
    repo.permissions = db.permissions(conn, repo.slug)
    n = read_nodes(client, [old["node_id"]], PR_FIELDS).get(old["node_id"])
    if n is None or n["state"] != "OPEN":
        state, closed_at, f = closed(f, n)
        with conn:
            conn.execute(
                "UPDATE prs SET state = ?, closed_at = ?, facts = ? WHERE repo = ? AND number = ?",
                (state, closed_at, json.dumps(f), repo.slug, number),
            )
        return None
    complete_pages(client, [n])
    # No second ask for `mergeable`: its wait of 3 s would slow each open of a PR after a push.
    read_first_pr_counts(client, [n])
    with conn:
        store(conn, repo, [n], [], {number: f})
        db.clear_snoozes(conn, repo.slug, date.today().isoformat())
    return sync_git(conn, repo, [n])["git_error"]
