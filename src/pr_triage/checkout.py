"""Use of the local checkout: fetches into `refs/triage/*`, conflict checks and diff ids.

Nothing here writes a ref outside `refs/triage/*`, the index or the working tree.
`git merge-tree --write-tree` adds loose objects to the object store and nothing else.
"""

import os
import re
import subprocess
import threading
from pathlib import Path

from .config import Repo
from .facts import matches

# Two fetches at the same time fail on the lock of a ref.
FETCH_LOCK = threading.Lock()

# Each git process can hold one file descriptor for each pack, so few run at the same time.
GIT_SLOTS = threading.BoundedSemaphore(4)


def run_git(checkout: Path, *args: str, lazy_fetch: bool = False, **kwargs):
    """Run `subprocess.run` for git in `checkout`, with no automatic gc or maintenance.

    Without `lazy_fetch`, a missing object in a partial clone is an error and not a fetch. Use
    `lazy_fetch` only for `fetch` and to read blobs of commits that the checkout has: a lazy fetch
    of a commit gets all of its history.
    """
    env = os.environ | ({} if lazy_fetch else {"GIT_NO_LAZY_FETCH": "1"})
    cmd = ["git", "-C", str(checkout), "-c", "maintenance.auto=false", "-c", "gc.auto=0", *args]
    with GIT_SLOTS:
        return subprocess.run(cmd, env=env, **kwargs)


def base_ref(name: str) -> str:
    """Return a flat ref name so that branch names cannot collide with ref directories."""
    return "refs/triage/bases/" + name.replace("%", "%25").replace("/", "%2F")


def fetch(repo: Repo, bases: dict[int, str]) -> None:
    """Fetch the head of each PR in `bases` and its base branch into `refs/triage/*`.

    Raises `subprocess.CalledProcessError` if git fails.
    """
    specs = [f"+refs/pull/{n}/head:refs/triage/pr-{n}" for n in bases]
    specs += [f"+refs/heads/{b}:{base_ref(b)}" for b in sorted(set(bases.values()))]
    # No tags, no FETCH_HEAD, and an empty refmap so that git does not also update the
    # remote-tracking branches.
    flags = ["--no-tags", "--no-write-fetch-head", "--refmap=", "--quiet"]
    args = ["fetch", *flags, "--", repo.remote, *specs]
    with FETCH_LOCK:
        run_git(repo.checkout, *args, lazy_fetch=True, check=True, capture_output=True, text=True)


def parse_merge_tree(returncode: int, stdout: str) -> list[str] | None:
    """Return the conflicted files from `git merge-tree --write-tree --name-only --no-messages -z`.

    The output is the tree OID and then each conflicted path, each followed by NUL. Exit code 0
    means a clean merge and 1 a conflict. Git also exits with 1 for a commit that it cannot read,
    but then it prints no tree OID. An error gives None.
    """
    fields = stdout.split("\0")
    if returncode not in (0, 1) or not re.fullmatch(r"[0-9a-f]{40,64}", fields[0]):
        return None
    return [p for p in fields[1:] if p]


def conflicted_files(checkout: Path, base_sha: str, head_sha: str) -> list[str] | None:
    """Return the files that conflict when `head_sha` merges into `base_sha`, or None on error."""
    if None in resolve(checkout, [base_sha, head_sha]).values():
        return None
    out = run_git(
        checkout,
        *["merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", base_sha, head_sha],
        lazy_fetch=True,
        capture_output=True,
        text=True,
    )
    return parse_merge_tree(out.returncode, out.stdout)


def resolve(checkout: Path, revs: list[str]) -> dict[str, str | None]:
    """Return the commit id of each rev in `revs`, or None if the checkout does not have it."""
    out = run_git(
        checkout,
        "cat-file",
        "--batch-check=%(objectname)",
        input="".join(f"{r}^{{commit}}\n" for r in revs),
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    # One line for each rev. A rev that git cannot find gives `REV missing` or `REV ambiguous`.
    found = zip(revs, out.splitlines(), strict=True)
    return {r: o if re.fullmatch(r"[0-9a-f]{40,64}", o) else None for r, o in found}


# No context lines, so that a change of the lines next to a hunk does not change the id. The
# full index gives binary files a stable id. The other flags undo user settings.
DIFF_ID_ARGS = ["-U0", "--inter-hunk-context=0", "--diff-algorithm=myers", "-M", "--full-index"]
DIFF_ID_ARGS += ["--no-color", "--no-ext-diff", "--no-textconv", "--submodule=short"]
DIFF_ID_ARGS += ["--src-prefix=a/", "--dst-prefix=b/"]


def diff_id(checkout: Path, base: str, head: str) -> str | None:
    """Return the diff id of the PR at `head` with the base branch at `base` (see DESIGN.md).

    An empty diff, or a failure of git with both commits in the checkout, gives the empty id.
    None if the checkout lacks a commit.
    """
    if None in resolve(checkout, [base, head]).values():
        return None
    try:
        args = ["diff", *DIFF_ID_ARGS, f"{base}...{head}"]
        patch = run_git(checkout, *args, lazy_fetch=True, check=True, capture_output=True).stdout
        out = run_git(
            checkout, "patch-id", "--verbatim", input=patch, check=True, capture_output=True
        ).stdout.split()
    except subprocess.CalledProcessError:
        # Two commits with no merge base give a failure that does not change.
        return ""
    return out[0].decode() if out else ""


def conflict_kind(files: list[str] | None, trivial_paths: list[str]) -> str | None:
    """Return `trivial` if every conflicted file matches `trivial_paths`, else `code`.

    No files, or None, gives None: the conflict is not known.
    """
    if not files:
        return None
    return "trivial" if all(matches(f, trivial_paths) for f in files) else "code"
