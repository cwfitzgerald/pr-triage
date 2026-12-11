"""Tests of the diff: the parsers on git output shapes, and a full diff in a small repository."""

import subprocess

import pytest

from pr_triage import diff
from pr_triage.config import Repo


def test_parse_raw_rename_and_add():
    raw = ":100644 100644 aaa bbb R090\0old.rs\0new.rs\0:000000 100644 000 ccc A\0a b.txt\0"
    assert diff.parse_raw(raw) == [
        {
            "path": "new.rs",
            "old_path": "old.rs",
            "status": "renamed",
            "old_mode": "100644",
            "new_mode": "100644",
            "old_blob": "aaa",
            "new_blob": "bbb",
        },
        {
            "path": "a b.txt",
            "old_path": None,
            "status": "added",
            "old_mode": "000000",
            "new_mode": "100644",
            "old_blob": "000",
            "new_blob": "ccc",
        },
    ]


def test_parse_patch_numbers_lines():
    patch = (
        "diff --git a/f b/f\nindex 1..2 100644\n--- a/f\n+++ b/f\n"
        "@@ -3,3 +3,3 @@ fn x()\n a\n-b\n+c\n d\n\\ No newline at end of file\n"
        "diff --git a/img b/img\nBinary files a/img and b/img differ\n"
    )
    text, binary = diff.parse_patch(patch)
    assert text["hunks"][0]["header"] == "@@ -3,3 +3,3 @@ fn x()"
    assert text["hunks"][0]["lines"] == [
        [" ", 3, 3, "a"],
        ["-", 4, None, "b"],
        ["+", None, 4, "c"],
        [" ", 5, 5, "d"],
        ["\\", None, None, "No newline at end of file"],
    ]
    assert binary == {"binary": True, "hunks": []}


def test_highlight_keeps_block_comment_state():
    lines = diff.highlight("a.rs", "/* one\ntwo */\nfn f() {}\n")
    assert lines[1] == [["c", "two */"]]
    assert ["k", "fn"] in lines[2]
    assert diff.highlight("a.unknown-ending", "x") is None


@pytest.fixture
def checkout(tmp_path):
    def git(*args):
        cmd = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*cmd, "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    git("init", "-q")
    git("config", "diff.suppressBlankEmpty", "true")
    (tmp_path / "a.rs").write_text("fn a() {}\n\n/* start\n")
    (tmp_path / "gone.txt").write_text("x\n")
    (tmp_path / "link").write_text("file\n")
    git("add", ".")
    git("commit", "-qm", "base")
    (tmp_path / "a.rs").write_text("fn a() {}\n\n/* start\nend */\n")
    (tmp_path / "cr.txt").write_bytes(b"one\r-two\n")
    (tmp_path / "gone.txt").unlink()
    (tmp_path / "link").unlink()
    (tmp_path / "link").symlink_to("a.rs")
    git("add", ".")
    git("commit", "-qm", "head")
    return tmp_path


def test_build_classes_follow_the_full_file(checkout):
    files = {f["path"]: f for f in diff.build(checkout, "HEAD~1", "HEAD")}
    assert {p: f["status"] for p, f in files.items()} == {
        "a.rs": "modified",
        "cr.txt": "added",
        "gone.txt": "deleted",
        "link": "modified",
    }
    # The empty context line keeps its place, and the comment state comes from the full file.
    assert files["a.rs"]["hunks"][0]["lines"][1:] == [
        [" ", 2, 2, []],
        [" ", 3, 3, [["c", "/* start"]]],
        ["+", None, 4, [["c", "end */"]]],
    ]
    assert [line[:3] for line in files["cr.txt"]["hunks"][0]["lines"]] == [["+", None, 1]]
    # A change of file type is two patches for one file.
    assert [h["lines"][0][0] for h in files["link"]["hunks"]] == ["-", "+"]
    keys = {"path", "old_path", "status", "binary", "hunks", "new_lines"}
    assert files["gone.txt"].keys() == keys
    assert {p: f["new_lines"] for p, f in files.items()} == {
        "a.rs": 4,
        "cr.txt": 1,
        "gone.txt": None,
        "link": None,
    }
    # Each line of the new file, for the context that the diff hides.
    lines = diff.file_lines(checkout, "HEAD", "a.rs")
    assert lines[2:4] == [[["c", "/* start"]], [["c", "end */"]]]


def test_line_map_follows_offsets_and_skips_changed_lines():
    # Line 3 changes, two lines go in after line 5, and line 9 goes away.
    headers = ["@@ -3 +3 @@", "@@ -5,0 +6,2 @@", "@@ -9 +10,0 @@"]
    assert [diff.line_map(headers, n) for n in range(1, 12)] == [
        1,
        2,
        None,
        4,
        5,
        8,
        9,
        10,
        None,
        11,
        12,
    ]
    assert diff.line_map([], 7) == 7


def test_commit_diff_maps_lines_to_the_pr_diff(tmp_path):
    def git(*args):
        cmd = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        cmd += ["-c", "commit.gpgsign=false", *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()

    def commit(message, **files):
        for name, lines in files.items():
            (tmp_path / name).write_text("".join(f"{x}\n" for x in lines))
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    a = [f"a{i}" for i in range(1, 11)]
    r = [f"r{i}" for i in range(1, 21)]
    git("init", "-q", "-b", "trunk")
    commit("base", **{"a.txt": a, "b.txt": ["b1", "b2", "b3"], "r.txt": r})
    git("switch", "-qc", "pr")
    c1 = commit("one\n\nbody", **{"a.txt": [*a[:2], "x3", *a[3:5], "new", *a[5:]]})
    c2 = commit("two", **{"a.txt": ["t1", "t2", *a[:2], "x3", *a[3:5], "new2", *a[5:]]})
    c3 = commit("three", **{"r.txt": [*r[:19], "r20!"]})
    (tmp_path / "r.txt").rename(tmp_path / "s.txt")
    commit("rename")
    git("switch", "-q", "trunk")
    trunk = commit("trunk", **{"b.txt": ["b1", "bb2", "b3"]})
    git("switch", "-q", "pr")
    git("merge", "-q", "--no-edit", "trunk")
    head = git("rev-parse", "HEAD")
    git("update-ref", "refs/triage/bases/trunk", trunk)
    repo = Repo(slug="o/r", checkout=tmp_path)

    full = diff.pr_diff(repo, 1, "trunk", head)
    assert full["merge_base"] == trunk
    assert [c["message"] for c in full["commits"]][:3] == ["one\n\nbody", "two", "three"]
    assert full["commits"][-1]["message"].startswith("Merge branch")
    # The PR diff does not hold the change of trunk.
    assert {f["path"] for f in full["files"]} == {"a.txt", "s.txt"}

    def maps(sha):
        out = diff.commit_diff(repo, 1, "trunk", head, sha)
        return {f["path"]: f["map"] for f in out["files"]}

    one = maps(c1)["a.txt"]
    # A kept line moves by the two lines that `two` adds; a line that `two` changes has no map.
    assert one["RIGHT"] == ["a.txt", {1: 3, 2: 4, 3: 5, 4: 6, 5: 7, 7: 9, 8: 10, 9: 11}]
    assert one["LEFT"] == ["a.txt", {n: n for n in range(1, 9)}]
    two = maps(c2)["a.txt"]
    # The old side of `two` has the line that `one` added, which the merge base does not have.
    assert 6 not in two["LEFT"][1] and two["LEFT"][1][4] == 4
    assert two["RIGHT"][1][8] == 8
    # The file has a new name at the head.
    assert maps(c3)["r.txt"]["RIGHT"] == ["s.txt", {17: 17, 18: 18, 19: 19, 20: 20}]
    renamed = maps(git("rev-parse", "HEAD^1"))["s.txt"]
    assert renamed["LEFT"][0] == "r.txt" and renamed["RIGHT"][0] == "s.txt"
    # The merge brings the change of trunk: its lines map to no file of the PR diff.
    merge = maps(head)
    assert merge.keys() == {"b.txt"}
    assert merge["b.txt"]["LEFT"] == ["b.txt", {1: 1, 3: 3}]
    # A commit that is not in the PR.
    assert diff.commit_diff(repo, 1, "trunk", head, trunk) is None
