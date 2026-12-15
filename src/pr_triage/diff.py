"""The diff of a PR from the local checkout, with syntax classes for each line.

The diff runs from the merge base of the base branch and the PR head to the PR head, which is the
diff that GitHub shows. Pygments lexes the full old and new text of each file, so a hunk that starts
in a block comment or a string has the correct classes.
"""

import functools
import re
from pathlib import Path

from pygments.lexers import get_lexer_by_name, get_lexer_for_filename
from pygments.token import Comment, Keyword, Literal, Name, Number, String, Token
from pygments.util import ClassNotFound

from . import checkout
from .config import Repo
from .facts import file_class

HIGHLIGHT_LIMIT = 1_000_000
"""Size in characters above which a file gets no syntax classes."""

# The most specific entry that holds a token type gives its class.
FAMILIES = {
    Comment: "c",
    Keyword: "k",
    Keyword.Type: "t",
    Keyword.Constant: "n",
    String: "s",
    Number: "n",
    Literal: "n",
    Name.Function: "f",
    Name.Decorator: "f",
    Name.Class: "t",
    Name.Builtin: "t",
    Name.Attribute: "t",
    Name.Constant: "n",
    Name.Tag: "k",
}

# Lexers for file name endings that Pygments does not know.
EXTRA_LEXERS = {".glsl": "glsl", ".metal": "cpp"}

STATUS = {"A": "added", "D": "deleted", "M": "modified", "R": "renamed", "T": "modified"}

HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@functools.cache
def family(ttype) -> str:
    """Return the syntax class of a Pygments token type, or '' for plain text."""
    while ttype is not Token:
        if ttype in FAMILIES:
            return FAMILIES[ttype]
        ttype = ttype.parent
    return ""


def highlight(path: str, text: str) -> list[list] | None:
    """Return the tokens of each line of `text` as `[class, text]` pairs, or None for no lexer."""
    if len(text) > HIGHLIGHT_LIMIT:
        return None
    options = {"stripnl": False, "ensurenl": False}
    try:
        if name := EXTRA_LEXERS.get(Path(path).suffix):
            lexer = get_lexer_by_name(name, **options)
        else:
            lexer = get_lexer_for_filename(path, **options)
    except ClassNotFound:
        return None
    lines: list[list] = [[]]
    for ttype, value in lexer.get_tokens(text):
        cls = family(ttype)
        for i, part in enumerate(value.split("\n")):
            if i:
                lines.append([])
            if not part:
                continue
            line = lines[-1]
            if line and line[-1][0] == cls:
                line[-1][1] += part
            else:
                line.append([cls, part])
    return lines


def parse_raw(raw: str) -> list[dict]:
    """Return the files of `git diff --raw -z` output: status, paths, modes and blob ids."""
    fields = raw.split("\0")
    files = []
    i = 0
    while i < len(fields) and fields[i]:
        old_mode, new_mode, old_blob, new_blob, status = fields[i].lstrip(":").split(" ")
        n = 2 if status[0] in "RC" else 1
        paths = fields[i + 1 : i + 1 + n]
        files.append(
            {
                "path": paths[-1],
                "old_path": paths[0] if n == 2 else None,
                "status": STATUS.get(status[0], "modified"),
                "old_mode": old_mode,
                "new_mode": new_mode,
                "old_blob": old_blob,
                "new_blob": new_blob,
            }
        )
        i += 1 + n
    return files


def parse_patch(patch: str) -> list[dict]:
    """Return `{binary, hunks}` for each file of a `git diff` patch, in the order of the patch.

    A hunk is `{header, lines}`. A line is `[kind, old line, new line, text]`, and the kind is
    ' ', '+', '-' or '\\' (the "no newline at end of file" mark, which has no line numbers).
    """
    files = []
    old = new = 0
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            files.append({"binary": False, "hunks": []})
        elif not files:
            continue
        elif m := HUNK.match(line):
            old, new = int(m[1]), int(m[3])
            files[-1]["hunks"].append({"header": line, "lines": []})
        elif not files[-1]["hunks"]:
            if line.startswith(("Binary files ", "GIT binary patch")):
                files[-1]["binary"] = True
        elif line[:1] == " ":
            files[-1]["hunks"][-1]["lines"].append([" ", old, new, line[1:]])
            old, new = old + 1, new + 1
        elif line[:1] == "+":
            files[-1]["hunks"][-1]["lines"].append(["+", None, new, line[1:]])
            new += 1
        elif line[:1] == "-":
            files[-1]["hunks"][-1]["lines"].append(["-", old, None, line[1:]])
            old += 1
        elif line[:1] == "\\":
            files[-1]["hunks"][-1]["lines"].append(["\\", None, None, line[2:]])
    return files


def git(checkout_dir: Path, *args: str, lazy_fetch: bool = False) -> str:
    """Run git in the checkout and return its output. Bytes that are not UTF-8 are replaced.

    `lazy_fetch` is as in `checkout.run_git`.
    """
    # Text mode would turn a lone carriage return in a line into a line end.
    out = checkout.run_git(
        checkout_dir, *args, lazy_fetch=lazy_fetch, check=True, capture_output=True
    )
    return out.stdout.decode("utf-8", errors="replace")


def blobs(checkout_dir: Path, ids: list[str]) -> dict[str, str]:
    """Return the text of each blob in `ids` that git has, read with one `git cat-file --batch`."""
    out = checkout.run_git(
        checkout_dir,
        "cat-file",
        "--batch",
        lazy_fetch=True,
        input="".join(f"{i}\n" for i in ids).encode(),
        check=True,
        capture_output=True,
    ).stdout
    texts = {}
    pos = 0
    for blob in ids:
        end = out.index(b"\n", pos)
        if out[pos:end].endswith(b" missing"):
            pos = end + 1
            continue
        size = int(out[pos:end].split()[2])
        texts[blob] = out[end + 1 : end + 1 + size].decode("utf-8", errors="replace")
        pos = end + 1 + size + 1
    return texts


def add_classes(files: list[dict], texts: dict[str, str]) -> None:
    """Replace the text of each diff line by its tokens where the lexer output agrees with it."""
    for f in files:
        if f["binary"] or not f["hunks"]:
            continue
        sides = {
            "-": highlight(f["old_path"] or f["path"], texts.get(f["old_blob"], "")),
            "+": highlight(f["path"], texts.get(f["new_blob"], "")),
        }
        for hunk in f["hunks"]:
            for line in hunk["lines"]:
                kind, old, new, text = line
                tokens = sides["-" if kind == "-" else "+"]
                n = old if kind == "-" else new
                if tokens is None or n is None or n > len(tokens):
                    continue
                if "".join(t for _, t in tokens[n - 1]) == text:
                    line[3] = tokens[n - 1]


def line_count(text: str) -> int:
    """Return the number of lines of `text`. A last line with no line end counts."""
    return text.count("\n") + (not text.endswith("\n") and text != "")


def file_lines(checkout_dir: Path, commit: str, path: str) -> list:
    """Return each line of the file at `commit` as tokens, or as a string for no lexer.

    A file that ends with a line end gives one more, empty line.
    """
    text = git(checkout_dir, "cat-file", "blob", f"{commit}:{path}")
    plain = text.split("\n")
    tokens = highlight(path, text)
    # Pygments makes a line end of a lone carriage return, which moves the lines after it.
    return tokens if tokens and len(tokens) == len(plain) else plain


def file_type(mode: str) -> str:
    """Return the type digits of a git mode: `100` file, `120` symlink, `160` submodule."""
    return mode[:3]


def changes(checkout_dir: Path, base: str, head: str, *flags: str) -> list[dict]:
    """Return the files of the diff from `base` to `head` as `parse_raw` gives them, with hunks.

    `flags` go to the patch command. The checkout must have both commits.
    """
    # The two config values and `--submodule` undo user settings that change the output shape.
    args = ["-c", "core.quotePath=false", "-c", "diff.suppressBlankEmpty=false", "diff"]
    args += ["--no-color", "--no-ext-diff", "--no-textconv", "--submodule=short", "-M"]
    raw = git(checkout_dir, *args, "--raw", "-z", "--no-abbrev", base, head, lazy_fetch=True)
    files = parse_raw(raw)
    patch = git(checkout_dir, *args, "--patch", *flags, base, head, lazy_fetch=True)
    patches = iter(parse_patch(patch))
    for f in files:
        f.update(next(patches))
        # The patch shows a change of file type as a deletion and then an addition.
        if "000" != file_type(f["old_mode"]) != file_type(f["new_mode"]) != "000":
            added = next(patches)
            f["binary"] |= added["binary"]
            f["hunks"] += added["hunks"]
    if next(patches, None) is not None:
        raise RuntimeError("git gave more patches than files")
    return files


def build(checkout_dir: Path, base: str, head: str) -> list[dict]:
    """Return the files of the diff from `base` to `head`, with hunks and syntax classes.

    `new_lines` is the line count of the new file, or None if the diff has no text of it.
    """
    files = changes(checkout_dir, base, head)
    ids = {
        f[k + "_blob"]
        for f in files
        if not f["binary"] and f["hunks"]
        for k in ("old", "new")
        if file_type(f[k + "_mode"]) == "100"
    }
    texts = blobs(checkout_dir, sorted(ids))
    add_classes(files, texts)
    for f in files:
        # The context that the diff hides comes from the new file, so only a regular file has it.
        new = texts.get(f["new_blob"]) if file_type(f["new_mode"]) == "100" else None
        f["new_lines"] = None if new is None else line_count(new)
        for k in ("old_blob", "new_blob", "old_mode", "new_mode"):
            del f[k]
    return files


@functools.lru_cache(maxsize=2048)
def merge_base(directory: Path, base: str, head: str) -> str:
    """Find the common ancestor of two immutable commit IDs."""
    return git(directory, "merge-base", base, head).strip()


def pr_range(
    repo: Repo, number: int, base_ref: str, head_sha: str, base_sha: str | None = None
) -> tuple[str, str]:
    """Fetch missing objects and show only the revision recorded by the sync."""
    base = base_sha or checkout.base_ref(base_ref)
    if None in checkout.resolve(repo.checkout, [head_sha, base]).values():
        checkout.fetch(repo, {number: base_ref})
    if not base_sha:
        base_sha = git(repo.checkout, "rev-parse", "--verify", base).strip()
    return merge_base(repo.checkout, base_sha, head_sha), head_sha


def commits(checkout_dir: Path, merge_base: str, head: str) -> list[dict]:
    """Return the commits from `merge_base` to `head`, oldest first.

    A commit is `{sha, author, at, message}`, with the author name and date.
    """
    fmt = "--format=%H%x00%an%x00%aI%x00%B"
    args = ["-z", "--no-show-signature", "--topo-order", "--reverse", fmt, f"{merge_base}..{head}"]
    out = git(checkout_dir, "log", *args)
    # Four fields for each commit, each ended by NUL.
    fields = out.split("\0")[:-1]
    return [
        {"sha": sha, "author": author, "at": at, "message": message.rstrip()}
        for sha, author, at, message in zip(*[iter(fields)] * 4, strict=True)
    ]


def line_map(headers: list[str], n: int) -> int | None:
    """Return the new line of the old line `n`, or None if the diff changes it.

    `headers` are the hunk headers of one file of a diff with no context lines, in order.
    """
    shift = 0
    for header in headers:
        old, old_count, new, new_count = (int(g or 1) for g in HUNK.match(header).groups())
        # A side with no lines names the line before the hunk.
        old += old_count == 0
        new += new_count == 0
        if n < old:
            break
        if n < old + old_count:
            return None
        shift = new + new_count - old - old_count
    return n + shift


def side_map(files: list[dict], path: str, lines: set[int]) -> list | None:
    """Return `[path, {n: m}]`: the new path of the old file `path`, and the new line `m` of each
    line `n` of `lines` that the diff `files` does not change.

    None if the diff deletes the file or changes its file type.
    """
    for f in files:
        if f["status"] == "added" or (f["old_path"] or f["path"]) != path:
            continue
        if f["status"] == "deleted" or file_type(f["old_mode"]) != file_type(f["new_mode"]):
            return None
        headers = [h["header"] for h in f["hunks"]]
        return [f["path"], {n: m for n in lines if (m := line_map(headers, n)) is not None}]
    return [path, {n: n for n in lines}]


def commit_diff(
    repo: Repo, number: int, base_ref: str, head_sha: str, commit: str, base_sha: str | None = None
) -> dict | None:
    """Return the diff of `commit` against its first parent, or None if the PR does not have it.

    Each file has `map`, with a `[path, {line: line}]` for each side, or null. `RIGHT` holds the
    new lines that stay the same up to the head, with their line at the head. `LEFT` holds the old
    lines that are the same at the merge base, with their line there.
    Raises `subprocess.CalledProcessError` if git fails.
    """
    merge_base, head = pr_range(repo, number, base_ref, head_sha, base_sha)
    if commit not in {c["sha"] for c in commits(repo.checkout, merge_base, head)}:
        return None
    parent = f"{commit}^"
    to_head = changes(repo.checkout, commit, head, "-U0")
    to_base = changes(repo.checkout, parent, merge_base, "-U0")
    files = []
    for f in build(repo.checkout, parent, commit):
        lines = [line for h in f["hunks"] for line in h["lines"]]
        right = {line[2] for line in lines if line[0] in " +"}
        left = {line[1] for line in lines if line[0] in " -"}
        sides = {
            "RIGHT": f["status"] != "deleted" and side_map(to_head, f["path"], right),
            "LEFT": f["status"] != "added" and side_map(to_base, f["old_path"] or f["path"], left),
        }
        f["class"] = file_class(repo, f["path"])
        f["map"] = {k: v or None for k, v in sides.items()}
        files.append(f)
    return {"head": head, "merge_base": merge_base, "commit": commit, "files": files}


def pr_diff(
    repo: Repo, number: int, base_ref: str, head_sha: str, base_sha: str | None = None
) -> dict:
    """Return the diff of a PR at `head_sha` against the branch `base_ref`.

    Raises `subprocess.CalledProcessError` if git fails.
    """
    merge_base, head_sha = pr_range(repo, number, base_ref, head_sha, base_sha)
    files = [
        {**f, "class": file_class(repo, f["path"])}
        for f in build(repo.checkout, merge_base, head_sha)
    ]
    found = commits(repo.checkout, merge_base, head_sha)
    return {"head": head_sha, "merge_base": merge_base, "commits": found, "files": files}
