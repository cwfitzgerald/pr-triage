"""Tests of the discussion shape that the frontend gets."""

from conftest import user

from pr_triage import discussion


def page(*nodes, total=None):
    return {"totalCount": len(nodes) if total is None else total, "nodes": list(nodes)}


def group(content, count, logins, mine=False):
    """A reaction group as GitHub gives it."""
    reactors = {"totalCount": count, "nodes": [{"login": name} for name in logins]}
    return {"content": content, "viewerHasReacted": mine, "reactors": reactors}


def test_build_orders_items_and_drops_noise(repo):
    def comment(at, minimized=False):
        return {
            "author": user("a"),
            "authorAssociation": "NONE",
            "body": "hi",
            "bodyHTML": "<p>hi</p>",
            "viewerCanUpdate": False,
            "createdAt": at,
            "isMinimized": minimized,
            "url": "u",
            "id": f"IC{at}",
            "reactionGroups": [
                group("THUMBS_UP", 2, ["mergify", "x"], mine=True),
                group("EYES", 0, []),
            ],
        }

    def review(at, state, body, rid="R1", mine=False):
        return {
            "id": rid,
            "author": user("m"),
            "authorAssociation": "MEMBER",
            "state": state,
            "body": body,
            "bodyHTML": body,
            "viewerCanUpdate": mine,
            "createdAt": at,
            "submittedAt": None if state == "PENDING" else at,
            "url": "u",
            "viewerDidAuthor": mine,
            "commit": {"oid": "c" * 40},
            # All inline comments of the review, also those that the threads do not hold.
            "comments": {"totalCount": 3},
            "reactionGroups": [],
        }

    def inline(at, rid, state="SUBMITTED", mine=False):
        return {
            **comment(at),
            "id": f"C{at}",
            "body": "raw",
            "viewerCanUpdate": mine,
            "diffHunk": "@@\n" + "x\n" * 9 + "+y",
            "state": state,
            "viewerDidAuthor": mine,
            "pullRequestReview": {"id": rid},
        }

    thread = {
        "id": "T1",
        "isResolved": True,
        "isOutdated": True,
        "path": "a.rs",
        "line": None,
        "originalLine": 7,
        "startLine": None,
        "originalStartLine": 5,
        "diffSide": "RIGHT",
        "startDiffSide": "RIGHT",
        "viewerCanReply": True,
        "comments": page(
            inline("2026-01-03T00:00:00Z", "R2"),
            inline("2026-01-06T00:00:00Z", "R3"),
            inline("2026-01-07T00:00:00Z", "RP", "PENDING", mine=True),
            total=4,
        ),
    }
    label = {
        "__typename": "LabeledEvent",
        "createdAt": "2026-01-01T12:00:00Z",
        "actor": None,
        "label": {"name": "bug"},
    }
    pr = {
        "id": "PR_1",
        "reactionGroups": [],
        "body": "body\r\n",
        "bodyHTML": "<p>body</p>",
        "viewerCanUpdate": True,
        "createdAt": "2026-01-01T00:00:00Z",
        "author": user("a"),
        "authorAssociation": "NONE",
        "comments": page(
            comment("2026-01-04T00:00:00Z"), comment("2026-01-05T00:00:00Z", True), total=5
        ),
        "reviews": page(
            review("2026-01-02T00:00:00Z", "APPROVED", ""),
            # Starts the thread: it shows with no body.
            review("2026-01-02T01:00:00Z", "COMMENTED", "", "R2"),
            # Only a reply: the thread shows it.
            review("2026-01-06T00:00:00Z", "COMMENTED", "", "R3"),
            # The pending review of another user does not show; GitHub does not give it.
            review("2026-01-08T00:00:00Z", "PENDING", "", "RX"),
            review("2026-01-09T00:00:00Z", "PENDING", "", "RP", mine=True),
        ),
        "reviewThreads": page(thread),
        "timelineItems": page(label),
    }
    out = discussion.build(repo, pr)
    assert [(i["kind"], i["at"][8:10]) for i in out["items"]] == [
        ("event", "01"),
        ("review", "02"),
        ("review", "02"),
        ("thread", "03"),
        ("comment", "04"),
        ("review", "09"),
    ]
    event, approval, starter, thread_item, shown, pending = out["items"]
    # Empty groups do not show.
    assert shown["reactions"] == [
        {"content": "thumbs_up", "count": 2, "mine": True, "who": ["mergify", "x"]}
    ]
    assert (out["id"], shown["id"], approval["id"]) == ("PR_1", "IC2026-01-04T00:00:00Z", "R1")
    assert (event["author"], event["text"]) == ("ghost", "added the label bug")
    assert (approval["state"], approval["role"]) == ("approved", "maintainer")
    assert (starter["state"], starter["comments"]) == ("commented", 1)
    assert (pending["state"], pending["comments"]) == ("pending", 1)
    assert out["pending"] == {"id": "RP", "comments": 3, "commit": "c" * 40, "snapshot": None}
    # Only a text that the user can edit has its markdown.
    assert (out["body"], pending["body"]) == ("body\r\n", "")
    assert "body" not in shown and "body" not in approval
    # A thread names the review of its first comment.
    assert thread_item["review"] == "R2"
    # An outdated thread names the original lines.
    assert (thread_item["start_line"], thread_item["line"]) == (5, 7)
    assert thread_item["more_comments"] == 1 and thread_item["pending"]
    assert [(c["pending"], c.get("body")) for c in thread_item["comments"]] == [
        (False, None),
        (False, None),
        (True, "raw"),
    ]
    assert thread_item["hunk"].count("\n") == discussion.HUNK_LINES - 1
    assert out["older"] == {"comments": 3}
    pr["reviews"]["nodes"][-1]["comments"]["totalCount"] = 1
    complete = discussion.build(repo, pr)["pending"]
    assert complete["snapshot"] == discussion.comment_snapshot(1, [thread["comments"]["nodes"][-1]])


def test_thread_on_one_line_has_no_start(repo):
    c = {
        "reactionGroups": [],
        "id": "C",
        "author": user("a"),
        "authorAssociation": "NONE",
        "body": "b",
        "bodyHTML": "b",
        "viewerCanUpdate": False,
        "createdAt": "t",
        "url": "u",
        "diffHunk": "@@",
        "state": "SUBMITTED",
        "viewerDidAuthor": False,
        "pullRequestReview": None,
    }
    t = {
        "id": "T",
        "isResolved": False,
        "isOutdated": False,
        "path": "a.rs",
        "line": 9,
        "originalLine": 9,
        "startLine": 9,
        "originalStartLine": 9,
        "diffSide": "LEFT",
        "startDiffSide": None,
        "viewerCanReply": True,
        "comments": page(c),
    }
    item = discussion.thread(repo, t)
    assert (item["start_line"], item["line"], item["side"]) == (None, 9, "LEFT")
