"""Tests of the diff: the parsers on git output shapes, and a full diff in a small repository."""

import subprocess

import pytest

from pr_triage import diff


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
