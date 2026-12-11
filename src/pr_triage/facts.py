"""Derived facts of one PR, computed from its GraphQL node.

The functions here are pure. `sync` gives them a node whose `files`, `reviews` and
`timelineItems` hold all pages.
"""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from .config import Repo

REVIEWER_ASSOCIATIONS = {"MEMBER", "OWNER", "COLLABORATOR"}
REVIEWER_LEVELS = {"admin", "maintain", "write", "triage"}
WRITE_LEVELS = {"admin", "maintain", "write"}
MERGIFY_COMMAND = re.compile(r"\s*@mergifyio\b", re.IGNORECASE)
FAILED_CHECK_STATES = {"FAILURE", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED", "ERROR"}


@dataclass
class Event:
    """One timeline item, in the shape that the wait rules need."""

    at: str
    kind: str
    """`comment`, `review`, `commit`, `force_push` or `ready`."""
    login: str | None
    is_bot: bool = False
    association: str | None = None
    body: str = ""
    is_merge: bool = False
    review_state: str | None = None


def login_of(actor: dict | None) -> str | None:
    return actor["login"] if actor else None


def is_bot(repo: Repo, actor: dict | None) -> bool:
    if actor is None:
        return False
    login = actor["login"]
    return actor.get("__typename") == "Bot" or login in repo.bots or login.endswith("[bot]")


def is_reviewer(repo: Repo, login: str | None, association: str | None) -> bool:
    """True for a login with `triage` permission or more: its reviews are review contact.

    Without a known permission, the association `MEMBER`, `OWNER` or `COLLABORATOR`, or
    `extra_maintainers`, decides.
    """
    if (level := repo.permissions.get(login)) is not None:
        return level in REVIEWER_LEVELS
    return association in REVIEWER_ASSOCIATIONS or login in repo.extra_maintainers


def is_maintainer(repo: Repo, login: str | None, association: str | None) -> bool:
    """True for a login with write permission: its approval counts for branch protection.

    Without a known permission, the association `MEMBER` or `OWNER`, or `extra_maintainers`,
    decides.
    """
    if (level := repo.permissions.get(login)) is not None:
        return level in WRITE_LEVELS
    return association in {"MEMBER", "OWNER"} or login in repo.extra_maintainers


def approval(repo: Repo, login: str | None, association: str | None, commit: str | None) -> dict:
    """Return an entry of `approvals`. `counts` is true for a maintainer.

    `commit` is the commit that the approval is of.
    """
    return {"login": login, "counts": is_maintainer(repo, login, association), "commit": commit}


def is_command(repo: Repo, body: str) -> bool:
    """True for a Mergify command or the `queue_command` of the repository."""
    if repo.queue_command and body.strip() == repo.queue_command.strip():
        return True
    return bool(MERGIFY_COMMAND.match(body))


def matches(path: str, patterns: list[str]) -> bool:
    p = PurePosixPath(path)
    return any(p.full_match(pattern) for pattern in patterns)


def file_class(repo: Repo, path: str) -> str:
    if matches(path, repo.generated_paths):
        return "generated"
    if matches(path, repo.test_paths):
        return "test"
    return "source"


def loc(repo: Repo, files: list[dict]) -> dict:
    out = {c: {"add": 0, "del": 0} for c in ("source", "test", "generated")}
    for f in files:
        c = out[file_class(repo, f["path"])]
        c["add"] += f["additions"]
        c["del"] += f["deletions"]
    return out


def areas(repo: Repo, files: list[dict]) -> list[str]:
    """Return the areas with at least 10% of the changed lines in areas, largest share first.

    Ties go to the area that is first in the config. Only source files count. If the PR has none,
    test files count, and if it has none of those either, all files count.
    """
    lines = {a.name: 0 for a in repo.areas}
    source = [f for f in files if file_class(repo, f["path"]) == "source"]
    test = [f for f in files if file_class(repo, f["path"]) == "test"]
    for f in source or test or files:
        for a in repo.areas:
            if matches(f["path"], a.paths):
                lines[a.name] += f["additions"] + f["deletions"]
                break
    total = sum(lines.values())
    # `sorted` is stable, so equal counts keep the config order.
    ranked = sorted(lines.items(), key=lambda kv: -kv[1])
    return [name for name, n in ranked if n > 0 and n * 10 >= total]


def events(repo: Repo, node: dict) -> list[Event]:
    out = []
    reviews = [{"__typename": "PullRequestReview", **r} for r in node["reviews"]["nodes"]]
    for item in node["timelineItems"]["nodes"] + reviews:
        match item["__typename"]:
            case "IssueComment":
                a = item["author"]
                out.append(
                    Event(
                        item["createdAt"],
                        "comment",
                        login_of(a),
                        is_bot(repo, a),
                        item["authorAssociation"],
                        item["body"],
                    )
                )
            case "PullRequestReview":
                if item["state"] == "PENDING" or not item["submittedAt"]:
                    continue
                a = item["author"]
                out.append(
                    Event(
                        item["submittedAt"],
                        "review",
                        login_of(a),
                        is_bot(repo, a),
                        item["authorAssociation"],
                        review_state=item["state"],
                    )
                )
            case "PullRequestCommit":
                c = item["commit"]
                user = (c["author"] or {}).get("user")
                out.append(
                    Event(
                        c["committedDate"],
                        "commit",
                        login_of(user),
                        is_bot(repo, user),
                        is_merge=c["parents"]["totalCount"] > 1,
                    )
                )
            case "HeadRefForcePushedEvent":
                a = item["actor"]
                out.append(Event(item["createdAt"], "force_push", login_of(a), is_bot(repo, a)))
            case "ReadyForReviewEvent":
                a = item["actor"]
                out.append(Event(item["createdAt"], "ready", login_of(a), is_bot(repo, a)))
    out.sort(key=lambda e: e.at)
    return out


def is_contact(repo: Repo, author: str | None, e: Event) -> bool:
    """True for a review or comment by a reviewer who is not the author.

    Bot comments and commands (see `is_command`) are not contact.
    """
    if e.kind not in ("review", "comment") or e.is_bot or e.login == author:
        return False
    if e.kind == "comment" and is_command(repo, e.body):
        return False
    return is_reviewer(repo, e.login, e.association)


def is_author_action(repo: Repo, author: str | None, e: Event) -> bool:
    if e.kind == "ready":
        return True
    if e.login != author:
        return False
    if e.kind == "commit":
        return not e.is_merge
    if e.kind == "comment":
        return not is_command(repo, e.body)
    return e.kind in ("force_push", "review")


def wait(repo: Repo, node: dict, evs: list[Event]) -> dict:
    """Keep each party's start date so the table can use the party named in the assessment."""
    starts = {}
    party = "none"
    if not node["isDraft"]:
        author = login_of(node["author"])
        party = "maintainer"
        starts[party] = {"since": node["createdAt"], "rule": "opened"}
        for e in evs:
            if e.at < node["createdAt"]:
                continue
            if e.kind == "ready":
                party = "maintainer"
                starts = {party: {"since": e.at, "rule": "ready"}}
            elif e.review_state == "APPROVED":
                # One reviewer can approve while another still needs changes.
                continue
            elif party == "maintainer" and is_contact(repo, author, e):
                party = "author"
                starts[party] = {"since": e.at, "rule": "contact"}
            elif party == "author" and is_author_action(repo, author, e):
                party = "maintainer"
                starts[party] = {"since": e.at, "rule": "author_acted"}
        # An approved PR needs the queue command from a maintainer.
        if node["reviewDecision"] == "APPROVED":
            party = "maintainer"
    current = starts.get(party, {})
    return {
        "mech_waiting": party,
        "wait_starts": starts,
        "wait_since": current.get("since"),
        "wait_rule": current.get("rule"),
    }


def ci(rollup: dict | None) -> dict:
    if rollup is None:
        return {"state": "none", "failed": 0}
    state = {"SUCCESS": "green", "FAILURE": "red", "ERROR": "red"}.get(rollup["state"], "pending")
    contexts = rollup["contexts"]
    counts = contexts["checkRunCountsByState"] + contexts["statusContextCountsByState"]
    failed = sum(c["count"] for c in counts if c["state"] in FAILED_CHECK_STATES)
    return {"state": state, "failed": failed}


def head_ci(node: dict) -> dict:
    """Return the `ci` fact from the check rollup of the head commit of `node`."""
    commits = node["commits"]["nodes"]
    return ci(commits[0]["commit"]["statusCheckRollup"] if commits else None)


def last_push(evs: list[Event]) -> str | None:
    """Return the time of the last force push or commit that is not a merge."""
    pushes = [
        e.at for e in evs if e.kind == "force_push" or (e.kind == "commit" and not e.is_merge)
    ]
    return pushes[-1] if pushes else None


def last_human_activity(evs: list[Event]) -> str | None:
    times = [e.at for e in evs if e.kind != "ready" and not e.is_bot]
    return times[-1] if times else None


def last_conversation(repo: Repo, evs: list[Event]) -> str | None:
    """Return the time of the last review or comment that is not from a bot or a command."""
    times = [
        e.at
        for e in evs
        if e.kind in ("review", "comment") and not e.is_bot and not is_command(repo, e.body)
    ]
    return times[-1] if times else None


AGENT_CREATED = re.compile(r"-\s*\[([ xX])\]\s*This PR was automatically created by an Agent")
AGENT_DESCRIBED = re.compile(
    r"-\s*\[([ xX])\]\s*The description was automatically written by an Agent"
)
LLM_SECTION = re.compile(r"^#+\s*LLM Use\??\s*$(.*?)(?=^#+\s|\Z)", re.MULTILINE | re.DOTALL)
ITALIC = re.compile(r"(?<!\w)_[^_]+_(?!\w)")
NO_LLM = re.compile(r"(no\b|none|n/?a\b|not\b|nothing|did not|didn'?t)", re.IGNORECASE)


def agent_disclosure(body: str | None) -> str:
    """Read the agent boxes and the "LLM Use" section of the PR template.

    `authored`: the "created by an Agent" box is checked. `assisted`: only the description box is
    checked, or the LLM section describes a use. `none`: the boxes are visible and not checked, or
    the LLM section says that no LLM was used. `unknown`: no boxes and no LLM section text.
    """
    text = re.sub(r"<!--.*?-->", "", body or "", flags=re.DOTALL)
    created = AGENT_CREATED.search(text)
    described = AGENT_DESCRIBED.search(text)
    if created and created[1] != " ":
        return "authored"
    if described and described[1] != " ":
        return "assisted"
    if created or described:
        return "none"
    section = LLM_SECTION.search(text)
    if not section:
        return "unknown"
    # Drop the italic placeholder of the template, which can span lines.
    answer = " ".join(ITALIC.sub("", section[1]).split())
    if not answer:
        return "unknown"
    return "none" if NO_LLM.match(answer) else "assisted"


FIRST_TIME = ("FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER")
"""The author associations of GitHub that can be of a `first_timer`."""


def author_association(node: dict) -> str:
    """Return the author association in lower case.

    GitHub can give `FIRST_TIME_CONTRIBUTOR` to an author whose first pull request on GitHub this
    is. An author with at most one pull request on GitHub is a `first_timer`.
    """
    association = node["authorAssociation"]
    total = ((node["author"] or {}).get("pullRequests") or {}).get("totalCount")
    first = association in FIRST_TIME
    return "first_timer" if first and total is not None and total <= 1 else association.lower()


def build(repo: Repo, node: dict) -> dict:
    """Return the facts of a PR: the Row fields that sync owns."""
    evs = events(repo, node)
    files = node["files"]["nodes"]
    author = node["author"]
    # `latestOpinionatedReviews` omits reviewers without write access; `latestReviews` has them.
    by_login = {login_of(r["author"]): r for r in node["latestReviews"]["nodes"]}
    by_login |= {login_of(r["author"]): r for r in node["latestOpinionatedReviews"]["nodes"]}
    reviews = list(by_login.values())
    labels = [n["name"] for n in node["labels"]["nodes"]]
    return {
        "url": node["url"],
        "title": node["title"],
        "author": login_of(author) or "ghost",
        "author_is_bot": is_bot(repo, author),
        "author_is_maintainer": is_maintainer(repo, login_of(author), node["authorAssociation"]),
        "author_association": author_association(node),
        "author_avatar_url": author["avatarUrl"] if author else None,
        "author_permission": repo.permissions.get(login_of(author)),
        "state": node["state"].lower(),
        "is_draft": node["isDraft"],
        "merge_queue": repo.queue_label is not None and repo.queue_label in labels,
        "created_at": node["createdAt"],
        "updated_at": node["updatedAt"],
        "closed_at": node["closedAt"],
        "last_human_activity_at": last_human_activity(evs),
        "last_conversation_at": last_conversation(repo, evs),
        "last_push_at": last_push(evs),
        "head_sha": node["headRefOid"],
        "base_ref": node["baseRefName"],
        "base_sha": node["baseRef"]["target"]["oid"] if node["baseRef"] else None,
        "labels": labels,
        "label_colors": {n["name"]: n["color"] for n in node["labels"]["nodes"]},
        "areas": areas(repo, files),
        "assignees": [n["login"] for n in node["assignees"]["nodes"]],
        "review_requests": [
            r["login"] if "login" in r else r.get("slug")
            for n in node["reviewRequests"]["nodes"]
            if (r := n["requestedReviewer"])
        ],
        "approvals": [
            approval(
                repo, login_of(r["author"]), r["authorAssociation"], (r["commit"] or {}).get("oid")
            )
            for r in reviews
            if r["state"] == "APPROVED"
        ],
        "changes_requested": [
            login_of(r["author"]) for r in reviews if r["state"] == "CHANGES_REQUESTED"
        ],
        "review_decision": node["reviewDecision"],
        "loc": loc(repo, files),
        "files_changed": node["changedFiles"],
        "mergeable": node["mergeable"].lower(),
        "ci": head_ci(node),
        "agent_disclosure": agent_disclosure(node["body"]),
        **wait(repo, node, evs),
    }
