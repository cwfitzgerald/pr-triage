"""Tests of the derived facts: wait rules, LOC classes, areas, merge queue, CI, agent disclosure."""

from conftest import comment, commit, force_push, node, ready, review

from pr_triage import facts


def wait(repo, n):
    f = facts.wait(repo, n, facts.events(repo, n))
    return f["wait_since"], f["wait_rule"], f["mech_waiting"]


def test_draft_has_no_wait(repo):
    assert wait(repo, node(draft=True)) == (None, None, "none")


def test_no_contact_starts_at_open(repo):
    n = node([comment("2026-01-05T00:00:00Z", "alice")])
    assert wait(repo, n) == ("2026-01-01T00:00:00Z", "opened", "maintainer")


def test_no_contact_starts_at_last_ready(repo):
    n = node([ready("2026-01-03T00:00:00Z", "alice"), ready("2026-01-04T00:00:00Z", "alice")])
    assert wait(repo, n) == ("2026-01-04T00:00:00Z", "ready", "maintainer")


def test_contact_without_author_action(repo):
    n = node(
        [commit("2026-01-02T00:00:00Z", "alice")],
        [review("2026-01-03T00:00:00Z", "bob", state="CHANGES_REQUESTED")],
    )
    assert wait(repo, n) == ("2026-01-03T00:00:00Z", "contact", "author")


def test_author_acted_starts_at_first_action(repo):
    n = node(
        [
            comment("2026-01-02T00:00:00Z", "bob", "MEMBER"),
            commit("2026-01-03T00:00:00Z", "alice"),
            comment("2026-01-04T00:00:00Z", "alice"),
        ]
    )
    assert wait(repo, n) == ("2026-01-03T00:00:00Z", "author_acted", "maintainer")


def test_approved_waits_on_maintainer(repo):
    n = node([], [review("2026-01-03T00:00:00Z", "bob", state="APPROVED")])
    assert wait(repo, n | {"reviewDecision": "APPROVED"}) == (
        "2026-01-01T00:00:00Z",
        "opened",
        "maintainer",
    )


def test_another_reviewers_approval_does_not_hide_the_author_response(repo):
    n = node(
        [commit("2026-01-04T00:00:00Z", "alice")],
        [
            review("2026-01-02T00:00:00Z", "bob", state="CHANGES_REQUESTED"),
            review("2026-01-03T00:00:00Z", "carol", state="APPROVED"),
        ],
    )
    assert wait(repo, n) == ("2026-01-04T00:00:00Z", "author_acted", "maintainer")


def test_follow_up_does_not_restart_author_wait(repo):
    n = node(
        [comment("2026-01-04T00:00:00Z", "bob", "MEMBER")],
        [review("2026-01-02T00:00:00Z", "bob", state="CHANGES_REQUESTED")],
    )
    assert wait(repo, n) == ("2026-01-02T00:00:00Z", "contact", "author")


def test_maintainer_handoff_after_changes(repo):
    n = node(
        [
            commit("2026-01-03T00:00:00Z", "alice"),
            comment("2026-01-05T00:00:00Z", "bob", "MEMBER", "@carol please review"),
        ],
        [review("2026-01-02T00:00:00Z", "bob", state="CHANGES_REQUESTED")],
    )
    starts = facts.build(repo, n)["wait_starts"]
    assert starts["maintainer"] == {"since": "2026-01-03T00:00:00Z", "rule": "author_acted"}


def test_last_push_skips_merges(repo):
    evs = facts.events(
        repo,
        node([commit("2026-01-02T00:00:00Z", "alice"), commit("2026-01-03T00:00:00Z", "x", True)]),
    )
    assert facts.last_push(evs) == "2026-01-02T00:00:00Z"


def test_last_contact_counts(repo):
    n = node(
        [commit("2026-01-03T00:00:00Z", "alice")],
        [review("2026-01-02T00:00:00Z", "bob"), review("2026-01-04T00:00:00Z", "bob")],
    )
    assert wait(repo, n) == ("2026-01-04T00:00:00Z", "contact", "author")


def test_not_contact(repo):
    """Bots, Mergify commands, non-maintainers and the author are not review contact."""
    n = node(
        [
            comment("2026-01-02T00:00:00Z", "renovate", "MEMBER", bot=True),
            comment("2026-01-03T00:00:00Z", "bob", "MEMBER", body="@mergifyio queue"),
            comment("2026-01-04T00:00:00Z", "carol", "CONTRIBUTOR"),
            comment("2026-01-05T00:00:00Z", "alice", "MEMBER"),
        ]
    )
    assert wait(repo, n)[1] == "opened"


def test_extra_maintainer_is_contact(repo):
    n = node([comment("2026-01-02T00:00:00Z", "privmember", "CONTRIBUTOR")])
    assert wait(repo, n) == ("2026-01-02T00:00:00Z", "contact", "author")


def test_merge_commit_is_not_action(repo):
    n = node(
        [
            comment("2026-01-02T00:00:00Z", "bob", "COLLABORATOR"),
            commit("2026-01-03T00:00:00Z", "alice", merge=True),
        ]
    )
    assert wait(repo, n)[1] == "contact"


def test_force_push_and_ready_are_actions(repo):
    contact = comment("2026-01-02T00:00:00Z", "bob", "OWNER")
    n = node([contact, force_push("2026-01-03T00:00:00Z", "alice")])
    assert wait(repo, n) == ("2026-01-03T00:00:00Z", "author_acted", "maintainer")
    n = node([contact, ready("2026-01-04T00:00:00Z", "bob")])
    assert wait(repo, n) == ("2026-01-04T00:00:00Z", "ready", "maintainer")


def test_push_by_other_user_is_not_action(repo):
    contact = comment("2026-01-02T00:00:00Z", "bob", "MEMBER")
    n = node([contact, force_push("2026-01-03T00:00:00Z", "bob")])
    assert wait(repo, n)[1] == "contact"


def test_loc_classes_and_area(repo):
    files = [
        {"path": "naga/src/a.rs", "additions": 10, "deletions": 2},
        {"path": "naga/tests/out/x.spvasm", "additions": 400, "deletions": 12},
        {"path": "Cargo.lock", "additions": 5, "deletions": 5},
        {"path": "tests/foo.rs", "additions": 30, "deletions": 0},
        {"path": "wgpu-core/tests/b.rs", "additions": 1, "deletions": 1},
        {"path": "wgpu-core/src/c.rs", "additions": 20, "deletions": 0},
    ]
    assert facts.loc(repo, files) == {
        "source": {"add": 30, "del": 2},
        "test": {"add": 31, "del": 1},
        "generated": {"add": 405, "del": 17},
    }
    # Only source files count: 20 lines in core against 12 in naga.
    assert facts.areas(repo, files) == ["core", "naga"]


def lines(path, n):
    return {"path": path, "additions": n, "deletions": 0}


def test_areas_threshold_and_order(repo):
    assert facts.areas(repo, [lines("naga/src/a.rs", 5)]) == ["naga"]
    two = [lines("naga/src/a.rs", 30), lines("wgpu-core/src/b.rs", 70)]
    assert facts.areas(repo, two) == ["core", "naga"]
    # 9 of 100 lines is under 10%, so naga drops out; 10 of 100 is not.
    assert facts.areas(repo, [lines("naga/src/a.rs", 9), lines("wgpu-core/src/b.rs", 91)]) == [
        "core"
    ]
    tie = [lines("wgpu-core/src/b.rs", 10), lines("naga/src/a.rs", 10)]
    assert facts.areas(repo, tie) == ["naga", "core"]


def test_areas_count_source_then_test_then_all(repo):
    big_test = lines("wgpu-core/tests/b.rs", 500)
    big_gen = lines("naga/tests/out/x.spvasm", 900)
    src = lines("wgpu-core/src/a.rs", 1)
    assert facts.areas(repo, [big_gen, big_test, src]) == ["core"]
    assert facts.areas(repo, [big_gen, big_test]) == ["core"]
    assert facts.areas(repo, [big_gen]) == ["naga"]
    assert facts.areas(repo, [lines("README.md", 1)]) == []


def test_merge_queue_label(repo):
    queued = node(labels={"nodes": [{"name": "queue: queued", "color": "0e8a16"}]})
    assert facts.build(repo, queued)["merge_queue"] is False
    repo.queue_label = "queue: queued"
    assert facts.build(repo, queued)["merge_queue"] is True
    assert facts.build(repo, node())["merge_queue"] is False


def test_ci():
    assert facts.ci(None) == {"state": "none", "failed": 0}
    rollup = {
        "state": "FAILURE",
        "contexts": {
            "checkRunCountsByState": [
                {"state": "SUCCESS", "count": 60},
                {"state": "FAILURE", "count": 2},
                {"state": "CANCELLED", "count": 1},
            ],
            "statusContextCountsByState": [{"state": "ERROR", "count": 1}],
        },
    }
    assert facts.ci(rollup) == {"state": "red", "failed": 3}


def test_last_human_activity_skips_bots(repo):
    n = node(
        [
            commit("2026-01-02T00:00:00Z", "alice"),
            comment("2026-01-05T00:00:00Z", "mergify", bot=True),
        ],
        [review("2026-01-03T00:00:00Z", "bob")],
    )
    assert facts.last_human_activity(facts.events(repo, n)) == "2026-01-03T00:00:00Z"


def test_last_conversation_skips_pushes_bots_and_commands(repo):
    repo.queue_command = "/queue"
    n = node(
        [
            comment("2026-01-02T00:00:00Z", "carol"),
            commit("2026-01-04T00:00:00Z", "alice"),
            force_push("2026-01-05T00:00:00Z", "alice"),
            comment("2026-01-06T00:00:00Z", "mergify", bot=True),
            comment("2026-01-07T00:00:00Z", "bob", body="@mergifyio rebase"),
            comment("2026-01-08T00:00:00Z", "bob", "MEMBER", body="/queue\n"),
        ],
        [review("2026-01-03T00:00:00Z", "bob")],
    )
    evs = facts.events(repo, n)
    assert facts.last_conversation(repo, evs) == "2026-01-03T00:00:00Z"
    # The queue command is no review contact either, so the push of the author is the last action.
    assert wait(repo, n)[:2] == ("2026-01-04T00:00:00Z", "author_acted")


BOXES = """## Checklist
- [x] I self-reviewed.
- [{a}] This PR was automatically created by an Agent.
- [{b}] The description was automatically written by an Agent.
"""


def test_agent_disclosure_boxes():
    assert facts.agent_disclosure(BOXES.format(a="x", b="x")) == "authored"
    assert facts.agent_disclosure(BOXES.format(a=" ", b="x")) == "assisted"
    assert facts.agent_disclosure(BOXES.format(a=" ", b=" ")) == "none"
    # The template keeps the boxes in an HTML comment. Boxes there do not count.
    assert facts.agent_disclosure("<!--" + BOXES.format(a="x", b="x") + "-->") == "unknown"


def test_agent_disclosure_llm_section():
    template = "## LLM Use?\n\n_Let us know how you used LLMs._\n\n{answer}\n\n## Checklist\n"
    assert facts.agent_disclosure(template.format(answer="")) == "unknown"
    assert facts.agent_disclosure(template.format(answer="None.")) == "none"
    assert facts.agent_disclosure(template.format(answer="No LLMs were used.")) == "none"
    assert facts.agent_disclosure(template.format(answer="Claude wrote tests.")) == "assisted"
    assert facts.agent_disclosure("Fixes a bug.") == "unknown"


# The "LLM Use?" section of the wgpu PR template, unchanged.
WGPU_TEMPLATE = """## Testing

_Explain what you have done to ensure this change is adequately tested
(e.g. adding test cases, running tests on an unusual platform, or
manually checking visual results)._

## LLM Use?

_Let us know how you used LLMs for this PR. This helps us understand
the classes of issues we should look for. LLM use is allowed, but we
ask that you understand all the code you submit and treat it as your own.
We do ask that any significant descriptions be written by hand._

<!--
Thanks for filing!
-->

## Checklist

- [ ] I self-reviewed and fully understand this PR.

<!-- Agentic agents creating a PR, please add the following to the list and fill it out accurately.
- [ ] This PR was automatically created by an Agent.
- [ ] The description was automatically written by an Agent.
      -->
"""


def test_agent_disclosure_multiline_placeholder():
    assert facts.agent_disclosure(WGPU_TEMPLATE) == "unknown"
    answered = WGPU_TEMPLATE.replace("by hand._\n", "by hand._\n\nNo LLMs.\n")
    assert facts.agent_disclosure(answered) == "none"
    snake = WGPU_TEMPLATE.replace("by hand._\n", "by hand._\n\nClaude wrote `snake_case_fn`.\n")
    assert facts.agent_disclosure(snake) == "assisted"


def test_build_skips_pending_reviews_and_counts_approvals(repo):
    n = node(
        reviews=[review("2026-01-03T00:00:00Z", "bob", state="PENDING")],
        latestOpinionatedReviews={
            "nodes": [
                {
                    "author": {"login": "bob"},
                    "authorAssociation": "MEMBER",
                    "state": "APPROVED",
                    "commit": {"oid": "b1"},
                },
                {
                    "author": {"login": "c"},
                    "authorAssociation": "COLLABORATOR",
                    "state": "APPROVED",
                    "commit": None,
                },
                {
                    "author": {"login": "d"},
                    "authorAssociation": "MEMBER",
                    "state": "CHANGES_REQUESTED",
                    "commit": {"oid": "d1"},
                },
            ]
        },
    )
    f = facts.build(repo, n)
    assert f["wait_rule"] == "opened"
    assert f["approvals"] == [
        {"login": "bob", "counts": True, "commit": "b1"},
        {"login": "c", "counts": False, "commit": None},
    ]
    assert f["changes_requested"] == ["d"]


def test_build_lists_approval_without_write_access(repo):
    approval = {"author": {"login": "c"}, "authorAssociation": "COLLABORATOR", "state": "APPROVED"}
    n = node(latestReviews={"nodes": [approval | {"commit": {"oid": "c1"}}]})
    assert facts.build(repo, n)["approvals"] == [{"login": "c", "counts": False, "commit": "c1"}]


def test_permissions_decide_reviewers(repo):
    repo.permissions = {"tri": "triage", "wri": "write", "privmember": "read"}
    # Triage permission or more makes review contact, whatever the association.
    n = node([comment("2026-01-02T00:00:00Z", "tri", "NONE")])
    assert wait(repo, n)[1] == "contact"
    n = node([comment("2026-01-02T00:00:00Z", "wri", "NONE")])
    assert wait(repo, n)[1] == "contact"
    # The map wins over `extra_maintainers`; a login not in the map uses the association.
    n = node([comment("2026-01-02T00:00:00Z", "privmember", "CONTRIBUTOR")])
    assert wait(repo, n)[1] == "opened"
    n = node([comment("2026-01-02T00:00:00Z", "other", "MEMBER")])
    assert wait(repo, n)[1] == "contact"


def test_permissions_in_build(repo):
    repo.permissions = {"tri": "triage", "wri": "write", "alice": "maintain"}
    # Approvals count only with write permission; a triage reviewer's approval does not.

    def approval(login):
        return {
            "author": {"login": login},
            "authorAssociation": "COLLABORATOR",
            "state": "APPROVED",
            "commit": {"oid": "h"},
        }

    n = node(latestOpinionatedReviews={"nodes": [approval("tri"), approval("wri"), approval("x")]})
    f = facts.build(repo, n)
    assert f["approvals"] == [
        {"login": "tri", "counts": False, "commit": "h"},
        {"login": "wri", "counts": True, "commit": "h"},
        {"login": "x", "counts": False, "commit": "h"},
    ]
    assert f["author_association"] == "contributor"
    assert f["author_permission"] == "maintain"
    assert f["author_is_maintainer"] is True


def test_author_association_first_timer(repo):
    def assoc(association, total):
        author = {"login": "a", "__typename": "User", "avatarUrl": "https://x/a.png"}
        if total is not None:
            author["pullRequests"] = {"totalCount": total}
        return facts.build(repo, node() | {"author": author, "authorAssociation": association})

    assert assoc("FIRST_TIME_CONTRIBUTOR", 1)["author_association"] == "first_timer"
    assert assoc("FIRST_TIMER", 0)["author_association"] == "first_timer"
    assert assoc("FIRST_TIME_CONTRIBUTOR", 5)["author_association"] == "first_time_contributor"
    assert assoc("FIRST_TIME_CONTRIBUTOR", None)["author_association"] == "first_time_contributor"
    assert assoc("CONTRIBUTOR", 1)["author_association"] == "contributor"
    assert assoc("NONE", 1)["author_avatar_url"] == "https://x/a.png"
