"""Tests of the discussion shape that the frontend gets."""

from conftest import user

from pr_triage import discussion


def page(*nodes, total=None):
    return {"totalCount": len(nodes) if total is None else total, "nodes": list(nodes)}


def test_build_orders_items_and_drops_noise(repo):
    def comment(at, minimized=False):
        return {
            "author": user("a"),
            "authorAssociation": "NONE",
            "bodyHTML": "<p>hi</p>",
            "createdAt": at,
            "isMinimized": minimized,
            "url": "u",
        }

    def review(at, state, body):
        return {
            "author": user("m"),
            "authorAssociation": "MEMBER",
            "state": state,
            "bodyHTML": body,
            "submittedAt": at,
            "url": "u",
        }

    thread = {
        "isResolved": True,
        "isOutdated": False,
        "path": "a.rs",
        "line": None,
        "originalLine": 7,
        "diffSide": "RIGHT",
        "comments": page(
            {**comment("2026-01-03T00:00:00Z"), "diffHunk": "@@\n" + "x\n" * 9 + "+y"}, total=3
        ),
    }
    label = {
        "__typename": "LabeledEvent",
        "createdAt": "2026-01-01T12:00:00Z",
        "actor": None,
        "label": {"name": "bug"},
    }
    pr = {
        "bodyHTML": "<p>body</p>",
        "createdAt": "2026-01-01T00:00:00Z",
        "author": user("a"),
        "authorAssociation": "NONE",
        "comments": page(
            comment("2026-01-04T00:00:00Z"), comment("2026-01-05T00:00:00Z", True), total=5
        ),
        "reviews": page(
            review("2026-01-02T00:00:00Z", "APPROVED", ""),
            review("2026-01-02T01:00:00Z", "COMMENTED", ""),
        ),
        "reviewThreads": page(thread),
        "timelineItems": page(label),
    }
    out = discussion.build(repo, pr)
    assert [(i["kind"], i["at"][8:10]) for i in out["items"]] == [
        ("event", "01"),
        ("review", "02"),
        ("thread", "03"),
        ("comment", "04"),
    ]
    event, review_item, thread_item, _ = out["items"]
    assert (event["author"], event["text"]) == ("ghost", "added the label bug")
    assert (review_item["state"], review_item["role"]) == ("approved", "maintainer")
    assert thread_item["line"] == 7 and thread_item["more_comments"] == 2
    assert thread_item["hunk"].count("\n") == discussion.HUNK_LINES - 1
    assert out["older"] == {"comments": 3}
