"""Tests of the checkout: the conflict check and its reuse of results, and the diff id."""

import json
import subprocess

from conftest import node

from pr_triage import checkout, sync
from pr_triage.config import Repo


def test_parse_merge_tree():
    tree = "544f75cf88365dbc346cdc1c80d1f152f1360fca"
    assert checkout.parse_merge_tree(0, tree + "\0") == []
    assert checkout.parse_merge_tree(1, f"{tree}\0CHANGELOG.md\0a b.rs\0") == [
        "CHANGELOG.md",
        "a b.rs",
    ]
    assert checkout.parse_merge_tree(128, "") is None
    assert checkout.parse_merge_tree(1, "") is None


def test_conflict_kind():
    trivial = ["CHANGELOG.md"]
    assert checkout.conflict_kind(["CHANGELOG.md"], trivial) == "trivial"
    assert checkout.conflict_kind(["CHANGELOG.md", "src/a.rs"], trivial) == "code"
    assert checkout.conflict_kind(["docs/CHANGELOG.md"], trivial) == "code"
    assert checkout.conflict_kind([], trivial) is None
    assert checkout.conflict_kind(None, trivial) is None


def git(cwd, *args):
    # The user's global config can require signed commits. The test repository does not.
    cmd = ["git", "-C", str(cwd), "-c", "commit.gpgsign=false", *args]
    subprocess.run(cmd, check=True, capture_output=True)


def test_conflicted_files_in_a_repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "trunk")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    for name in ("CHANGELOG.md", "a.rs"):
        (tmp_path / name).write_text("base\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "switch", "-qc", "pr")
    (tmp_path / "CHANGELOG.md").write_text("pr\n")
    git(tmp_path, "commit", "-qam", "pr")
    git(tmp_path, "switch", "-q", "trunk")
    (tmp_path / "CHANGELOG.md").write_text("trunk\n")
    git(tmp_path, "commit", "-qam", "trunk")
    assert checkout.conflicted_files(tmp_path, "trunk", "pr") == ["CHANGELOG.md"]
    assert checkout.conflicted_files(tmp_path, "trunk", "trunk") == []
    assert checkout.conflicted_files(tmp_path, "trunk", "nosuchref") is None


def conflicting(number, head, base="b1"):
    return node(
        number=number,
        mergeable="CONFLICTING",
        headRefOid=head,
        baseRefName="trunk",
        baseRef={"target": {"oid": base}},
    )


def test_find_conflicts_reuses_results(conn, monkeypatch, tmp_path):
    repo = Repo(slug="o/r", checkout=tmp_path)
    conn.execute(
        "INSERT INTO conflicts VALUES ('o/r', 1, 'h1', 'b1', ?)", (json.dumps(["CHANGELOG.md"]),)
    )
    fetched, merged = [], []
    monkeypatch.setattr(checkout, "fetch", lambda repo, bases: fetched.append(bases))

    def merge(path, base, head):
        merged.append(head)
        return None if head == "bad" else ["src/a.rs"]

    monkeypatch.setattr(checkout, "conflicted_files", merge)
    nodes = [conflicting(1, "h1"), conflicting(2, "h2"), conflicting(3, "bad"), node(number=4)]
    steps = []
    files, new, error = sync.find_conflicts(
        conn, repo, nodes, {9: "trunk"}, lambda *a: steps.append(a)
    )
    assert files == {1: ["CHANGELOG.md"], 2: ["src/a.rs"], 3: None}
    assert steps == [("Git fetch",), ("Conflicts", 0, 2), ("Conflicts", 1, 2)]
    assert fetched == [{2: "trunk", 3: "trunk", 9: "trunk"}]
    assert merged == ["h2", "bad"]
    # Only successful results are stored, so a failed check runs again at the next sync.
    assert [row[1] for row in new] == [2]
    assert error is None


def test_find_conflicts_fetch_failure(conn, monkeypatch, tmp_path):
    def fail(repo, bases):
        raise subprocess.CalledProcessError(1, "git", stderr="no network")

    monkeypatch.setattr(checkout, "fetch", fail)
    files, new, error = sync.find_conflicts(
        conn, Repo(slug="o/r", checkout=tmp_path), [conflicting(1, "h1")], {}
    )
    assert files == {1: None} and new == []
    assert "no network" in error
    no_checkout = sync.find_conflicts(conn, Repo(slug="o/r"), [conflicting(1, "h1")], {})
    assert no_checkout == ({}, [], None)


def rev(cwd, ref):
    out = subprocess.run(["git", "-C", str(cwd), "rev-parse", ref], capture_output=True, text=True)
    return out.stdout.strip()


def test_diff_id(tmp_path):
    git(tmp_path, "init", "-q", "-b", "trunk")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    f = tmp_path / "a.rs"
    f.write_text("fn a() {\n1\n2\n3\n4\n5\n}\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "switch", "-qc", "pr")
    f.write_text(f.read_text().replace("4\n", "four\n"))
    git(tmp_path, "commit", "-qam", "pr")
    pr = checkout.diff_id(tmp_path, "trunk", "pr")
    assert pr is not None
    # The base changes a context line next to the hunk and moves the lines of the hunk.
    git(tmp_path, "switch", "-q", "trunk")
    f.write_text("fn z() {\n}\n" + f.read_text().replace("2\n", "two\n"))
    git(tmp_path, "commit", "-qam", "trunk")
    git(tmp_path, "switch", "-qc", "rebased", "pr")
    git(tmp_path, "rebase", "-q", "trunk")
    git(tmp_path, "switch", "-qc", "merged", "pr")
    git(tmp_path, "merge", "-q", "--no-edit", "trunk")
    assert checkout.diff_id(tmp_path, "trunk", "rebased") == pr
    assert checkout.diff_id(tmp_path, "trunk", "merged") == pr
    # The id of a head does not depend on how far the base moved.
    assert checkout.diff_id(tmp_path, "trunk~1", "pr") == pr
    f.write_text(f.read_text().replace("four\n", "FOUR\n"))
    git(tmp_path, "commit", "-qam", "change")
    assert checkout.diff_id(tmp_path, "trunk", "merged") != pr
    assert checkout.diff_id(tmp_path, "trunk", "trunk") is None
    assert checkout.diff_id(tmp_path, "trunk", "nosuchref") is None
    assert checkout.missing(tmp_path, [rev(tmp_path, "pr"), "b" * 40]) == {"b" * 40}


def test_diff_id_todo(conn, monkeypatch, tmp_path):
    repo = Repo(slug="o/r", checkout=tmp_path)
    nodes = [conflicting(1, "h1"), conflicting(2, "h2"), conflicting(3, "h3")]
    for i, n in enumerate(nodes):
        n["number"] = i + 1
        conn.execute(
            "INSERT INTO prs VALUES ('o/r', ?, 'id', 'open', NULL, ?)",
            (i + 1, json.dumps({"head_sha": n["headRefOid"], "last_human_activity_at": None})),
        )
    conn.execute("INSERT INTO diff_ids VALUES ('o/r', 'h1', 'x')")
    conn.execute(
        "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
        "VALUES ('o/r', 2, '2026-01-01T00:00:00Z', 'old2', '{}')"
    )
    monkeypatch.setattr(checkout, "missing", lambda path, oids: {"h3", "old2"})
    todo, fetch = sync.diff_id_todo(conn, repo, nodes)
    # PR 1 has its id. The checkout lacks the head of PR 3, and GitHub has only current heads.
    assert todo == [("b1", "h2"), ("b1", "old2"), ("b1", "h3")]
    assert fetch == {3: "trunk"}
    assert sync.diff_id_todo(conn, Repo(slug="o/r"), nodes) == ([], {})
