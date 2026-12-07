"""Tests of the `triage.md` import."""

import json

import pytest

from pr_triage import db, importmd

TRIAGE = """# wgpu PR triage

Last update: 2026-12-04. All dates are UTC.

## Quick wins (1)

| PR | Title | Whose | Waiting (days) | Action |
|---|---|---|---|---|
| [#30](https://github.com/o/r/issues/30) | Thirty | others | 3 | Approve. |

# Yours (2)

### Waiting on you (1)

| PR | Title | Opened | Waiting (days) | Verdict | Next step |
|---|---|---|---|---|---|
| [#10](https://github.com/o/r/issues/10) | Ten | 2026-11-01 | 5 | Land as is | Approve. |

### Waiting on a different maintainer (1)

| PR | Title | Opened | Waiting (days) | Verdict | Next step |
|---|---|---|---|---|---|
| [#20](https://github.com/o/r/issues/20) | Twenty | 2026-11-01 | 5 | Close | Ping. |

# By other people (2)

### Waiting on the author (1)

| PR | Title | Opened | Waiting (days) | Assignee | Verdict | Next step |
|---|---|---|---|---|---|---|
| [#30](https://github.com/o/r/issues/30) | Thirty | 2026-11-01 | 3 | none | A bit | Ping. |

### Drafts (1)

| PR | Title | Author | State | Next step |
|---|---|---|---|---|
| [#40](https://github.com/o/r/issues/40) | Forty | dora | has conflicts | Nothing. |

# Details

## naga

#### [#10](https://github.com/o/r/issues/10): Ten ([@alice](https://github.com/alice))
- **Reviewed:** 2026-11-30
- **State (2026-12-04):** ready; mergeable; CI green; last update 2026-11-20.
- **Verdict:** Land as is (after a sign-off)
- **Effort:** low; A small diff.
- **Attention:** It fixes a panic on untrusted input.
- **Waiting on:** maintainer (you), for an approval.
- **Approvals:** none
- **Summary:** It fixes
  a panic.
- **Findings:**
  1. [high, from code] `naga/src/valid/mod.rs:876` The check is late.
     It continues here.
  2. [info] No snapshot.
  3. A finding without a tag.
- **To land:** approve.
- **Move-along action:** Approve and queue.
- **Depth:** full

**Follow-up check:**

> All checks pass.

#### [#20](https://github.com/o/r/issues/20): Twenty ([@carol](https://github.com/carol))
- **Reviewed:** 2026-11-06
- **Verdict:** Close
- **Effort:** high
- **Waiting on:** bob must say if the design is acceptable.
- **Summary:** Twenty.
- **Findings:**
  None. Status only.
- **Move-along action:** Ping bob.
- **Depth:** targeted (skipped the tests)

#### [#30](https://github.com/o/r/issues/30): Thirty ([@erin](https://github.com/erin))
- **Reviewed:** 2026-12-04
- **Verdict:** Needs a bit of work
- **Effort:** ; no level given.
- **Waiting on:** author (erin).
- **Summary:** Thirty.
- **Move-along action:** Ping.
- **Depth:** status only

## Drafts

#### [#40](https://github.com/o/r/issues/40): Forty ([@dora](https://github.com/dora)) [draft]
- **Reviewed:** 2026-11-06
- **State:** stalled
- **Waiting on:** author
- **Summary:** Forty.
- **Move-along action:** Nothing.

#### [#50](https://github.com/o/r/issues/50): Fifty ([@zed](https://github.com/zed))
- **Reviewed:** 2026-11-06
- **Verdict:** Close
- **Summary:** Gone.
- **Move-along action:** None.

## Issues

#### [#60](https://github.com/o/r/issues/60): An issue ([@me](https://github.com/me)) [issue]
- **Status:** Open.
"""


def put_pr(conn, number, author, draft=False, review_requests=(), assignees=()):
    f = {
        "head_sha": "a" * 40,
        "last_human_activity_at": None,
        "last_push_at": None,
        "author": author,
        "is_draft": draft,
        "review_requests": list(review_requests),
        "assignees": list(assignees),
    }
    conn.execute(
        "INSERT INTO prs VALUES ('o/r', ?, 'id', 'open', NULL, ?)", (number, json.dumps(f))
    )


@pytest.fixture
def imported(conn):
    put_pr(conn, 10, "alice", review_requests=["me"])
    put_pr(conn, 20, "carol", review_requests=["me", "bob"])
    put_pr(conn, 30, "erin")
    put_pr(conn, 40, "dora", draft=True)
    report = importmd.run(conn, "o/r", "me", TRIAGE)
    return report, {n: db.row(conn, "o/r", n)["assessment"] for n in (10, 20, 30, 40)}


def test_parse_sections():
    update, sections, entries = importmd.parse(TRIAGE)
    assert update == "2026-12-04"
    # Quick wins is not a section that gives the waiting-on kind.
    assert sections == {
        10: "waiting on you",
        20: "waiting on a different maintainer",
        30: "waiting on the author",
        40: "drafts",
    }
    assert [(e.number, e.kind) for e in entries] == [
        (10, None),
        (20, None),
        (30, None),
        (40, "draft"),
        (50, None),
        (60, "issue"),
    ]


def test_report(imported):
    report, _ = imported
    assert report["imported"] == 4
    assert report["skipped"] == [(50, "not in the database"), (60, "issue")]
    assert report["defaults"] == {
        "finding without severity (stored as low)": 1,
        "no depth (stored as status)": 1,
        "verdict '(none)' (stored as status_only)": 1,
    }


def test_full_entry(imported):
    _, a = imported
    a10 = a[10]
    assert a10["classification"] == "ready"
    assert a10["depth"] == "deep"
    assert a10["review_effort"] == "small"
    assert a10["serious_fix"] is True
    assert a10["impact"] == "high"
    assert a10["waiting_on"] == {
        "kind": "maintainer",
        "who": ["me"],
        "why": "maintainer (you), for an approval.",
    }
    assert a10["summary"] == "It fixes\n  a panic."
    assert a10["next_action"] == "Approve and queue."
    assert a10["assessed_at"] == "2026-12-04T23:59:59Z"
    assert a10["head_sha"] is None
    assert a10["imported"] is True
    assert a10["findings"] == [
        {
            "severity": "high",
            "path": "naga/src/valid/mod.rs",
            "line": 876,
            "text": "(from code) The check is late. It continues here.",
            "basis": "code",
        },
        {
            "severity": "low",
            "path": None,
            "line": None,
            "text": "(info) No snapshot.",
            "basis": "code",
        },
        {
            "severity": "low",
            "path": None,
            "line": None,
            "text": "A finding without a tag.",
            "basis": "code",
        },
    ]
    d = a10["discussion"]
    assert "- **Attention:** It fixes a panic on untrusted input." in d
    assert "- **To land:** approve." in d
    assert "- **Approvals:** none" in d
    assert "**Follow-up check:**\n\n> All checks pass." in d
    assert "- **Reviewed:** 2026-11-30" in d
    assert "Summary" not in d and "Move-along" not in d


def test_other_entries(imported):
    _, a = imported
    assert a[20]["classification"] == "close"
    assert a[20]["depth"] == "light"
    assert a[20]["review_effort"] == "large"
    assert a[20]["waiting_on"]["kind"] == "maintainer"
    assert a[20]["waiting_on"]["who"] == ["bob"]
    assert a[20]["findings"] == []
    assert "targeted (skipped the tests)" in a[20]["discussion"]
    assert a[30]["waiting_on"] == {"kind": "author", "who": ["erin"], "why": "author (erin)."}
    assert a[30]["depth"] == "status"
    assert a[30]["review_effort"] is None
    assert a[40]["classification"] == "status_only"
    assert a[40]["depth"] == "status"
    assert a[40]["waiting_on"]["kind"] == "nobody"


def test_import_replaces_earlier_import(conn, imported):
    importmd.run(conn, "o/r", "me", TRIAGE)
    assert len(db.history(conn, "o/r", 10)) == 1
