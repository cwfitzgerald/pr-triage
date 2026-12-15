"""Tests of the triage pass with a git checkout, a fake GitHub client and a fake model process."""

import json
import subprocess
import threading

import pytest
from test_checkout import git, rev
from test_sync import pr, store_pr

from pr_triage import codex, db, facts, triage_pass
from pr_triage.config import Config

OUTPUT = {
    "waiting_on": {"need": "review", "who": [], "why": "No review yet."},
    "findings": [],
    "injection": {"verdict": False, "quote": ""},
    "trivial": {"verdict": True, "reason": "One line."},
    "serious_fix": {"verdict": False, "reason": "No listed problem."},
    "close": {"kind": "none", "by": None, "reason": ""},
    "summary": "Fixes a typo.",
}


def connection(nodes=()):
    return {"totalCount": len(nodes), "nodes": list(nodes)}


def read(number, **over):
    """A PR in the shape of `context.QUERY_PR`, as the fake client returns it."""
    return {
        "headRefOid": over.pop("head", None),
        "baseRefName": "trunk",
        "updatedAt": "2026-01-02T00:00:00Z",
        "body": "Fix.<!-- template help -->",
        "reviews": connection(),
        "comments": connection(),
        "reviewThreads": connection(),
        "commits": {"nodes": []},
    } | over


class Client:
    """Answers the conversation reads of `context.build`."""

    def __init__(self, reads):
        self.reads = reads
        self.queries = 0

    def query(self, query, **v):
        self.queries += 1
        return {"repository": {f"p{n}": self.reads.get(n) for n in self.reads}}


@pytest.fixture
def setup(repo, conn, tmp_path, monkeypatch):
    """A checkout with one PR commit, two stored PRs on it, and the guidance file."""
    work = tmp_path / "checkout"
    work.mkdir()
    git(work, "init", "-q", "-b", "trunk")
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "user.name", "t")
    (work / "a.rs").write_text("fn a() {}\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "base")
    base = rev(work, "HEAD")
    (work / "a.rs").write_text("fn a() { b() }\n")
    git(work, "commit", "-qam", "pr")
    head = rev(work, "HEAD")
    repo.checkout = work
    repo.guidance = "o-r.md"
    (tmp_path / "guidance").mkdir()
    (tmp_path / "guidance" / "o-r.md").write_text("Repo rules.")
    cfg = Config(me="me", root=tmp_path, closed_retention_days=30, repos=[repo])
    for number in (1, 2):
        n = pr(number)
        store_pr(conn, n, facts.build(repo, n) | {"head_sha": head, "base_sha": base})
    db.update_user_state(conn, "o/r", 2, {"note": "Look at the API."})
    fetched = []
    monkeypatch.setattr(triage_pass.checkout, "fetch", lambda r, bases: fetched.append(bases))
    client = Client({n: read(n, head=head) for n in (1, 2)})
    return cfg, client, head, fetched


def fake_model(monkeypatch, answers):
    """Replace the model process. `answers[number]` is a list of outputs or exceptions.

    The answer `wait` waits for the cancel of the run.
    """
    calls = []

    def assess(system, document, schema, model, effort, cancel, started):
        number = document["pr"]["number"]
        calls.append((number, system, document))
        answer = answers[number].pop(0)
        started()
        if answer == "wait":
            cancel.wait(5)
            raise codex.Cancelled("stopped")
        if isinstance(answer, Exception):
            raise answer
        return answer, {"input_tokens": 10, "output_tokens": 2}, model, 0.25, 900

    monkeypatch.setattr(triage_pass.codex, "assess", assess)
    return calls


def test_run_assesses_stores_and_reports(setup, conn, monkeypatch):
    cfg, client, head, fetched = setup
    calls = fake_model(monkeypatch, {1: [OUTPUT], 2: [{"bad": 1}, OUTPUT | {"summary": "x" * 200}]})
    seen = []
    report = triage_pass.run(cfg, conn, client, {}, threading.Event(), seen.append, "m")
    assert report["assessed"] == 2 and report["failed"] == [] and report["retried"] == 1
    assert report["cut"] == 1 and report["usage"] == {"input_tokens": 30, "output_tokens": 6}
    assert report["cost_usd"] == 0.75 and report["finished_at"] >= report["started_at"]
    assert sorted(f["number"] for f in report["flags"]) == [1, 2]
    assert report["flags"][0]["flags"] == ["trivial"]
    assert [s["phase"] for s in seen[:2]] == ["fetch", "read"] and seen[-1]["phase"] == "assess"
    assert seen[0]["total"] == 2 and {i["state"] for i in seen[0]["items"]} == {"queued"}
    assert any(i["state"] == "running" for s in seen for i in s["items"])
    last = seen[-1]
    assert (last["done"], last["total"], last["failed"], last["cost_usd"]) == (2, 2, 0, 0.75)
    assert [(i["number"], i["state"]) for i in last["items"]] == [(1, "done"), (2, "done")]
    assert all(i["started_at"] and i["finished_at"] for i in last["items"])
    assert fetched == [{1: "trunk", 2: "trunk"}]
    by_number = {number: (system, document) for number, system, document in calls}
    system, document = by_number[1]
    assert (
        system.startswith(triage_pass.PROMPT) and "## Repository guidance\n\nRepo rules." in system
    )
    assert "Note from the maintainer" not in system
    assert (
        "Note from the maintainer about this PR. Follow it.\n\nLook at the API." in by_number[2][0]
    )
    assert document["body"] == "Fix."
    assert document["pr"]["author_role"] == "other"
    assert document["pr"]["events_wait"] == {
        "kind": "maintainer",
        "rule": "opened",
        "since": "2026-01-01T00:00:00Z",
    }
    [file] = document["diff"]["files"]
    assert file["path"] == "a.rs" and "+fn a() { b() }" in file["patch"]
    assert document["diff"]["complete"] is True
    row = db.row(conn, "o/r", 2)
    a = row["assessment"]
    assert row["stale"] == "fresh" and a["head_sha"] == head and a["model"] == "m"
    assert a["summary"].endswith("…") and a["waiting_on"]["kind"] == "maintainer"
    assert a["meta"]["retried"] is True and a["meta"]["cuts"] == ["summary"]
    assert a["meta"]["diff_complete"] is True and a["meta"]["diff_error"] is None
    assert a["meta"]["cost_usd"] == 0.25 and a["meta"]["duration_ms"] == 900
    assert len(a["meta"]["prompt"]) == 12
    # The fresh PRs are no candidates now; --all and named PRs are.
    assert db.candidates(conn, "o/r") == []
    fake_model(monkeypatch, {2: [OUTPUT]})
    report = triage_pass.run(cfg, conn, client, {"numbers": [2]}, threading.Event())
    assert report["assessed"] == 1


def test_run_failures(setup, conn, monkeypatch):
    cfg, client, head, _ = setup
    client.reads[2] = read(2, head="c" * 40)
    fake_model(monkeypatch, {1: [{"bad": 1}, {"x" * 1000: 2}]})
    report = triage_pass.run(cfg, conn, client, {}, threading.Event())
    reasons = {f["number"]: f["reason"] for f in report["failed"]}
    assert report["skipped"] == [{"repo": "o/r", "number": 2}]
    assert reasons[1].startswith("invalid output: ")
    assert len(reasons[1]) == len("invalid output: ") + triage_pass.ERRORS_LIMIT
    assert report["assessed"] == 0 and db.history(conn, "o/r", 1) == []


def test_run_stops_after_cli_errors_in_a_row(setup, conn, monkeypatch, repo):
    cfg, client, head, _ = setup
    for number in (3, 4, 5):
        n = pr(number)
        store_pr(conn, n, facts.build(repo, n) | {"head_sha": head})
        client.reads[number] = read(number, head=head)
    cfg.model_processes = 1
    error = codex.CodexError("usage limit")
    fake_model(monkeypatch, {n: [error] for n in (1, 2, 3)} | {4: ["wait"], 5: ["wait"]})
    report = triage_pass.run(cfg, conn, client, {}, threading.Event())
    assert report["stopped"] == "3 CLI errors in a row"
    assert [f["number"] for f in report["failed"]] == [1, 2, 3]
    assert report["assessed"] == 0


def test_task_errors_do_not_stop_the_run(setup, conn, monkeypatch, repo):
    cfg, client, head, _ = setup
    for number in (3, 4):
        n = pr(number)
        store_pr(conn, n, facts.build(repo, n) | {"head_sha": head})
        client.reads[number] = read(number, head=head)
    cfg.model_processes = 1
    error = codex.TaskError("Claude process timed out")
    fake_model(monkeypatch, {n: [error] for n in (1, 2, 3)} | {4: [OUTPUT]})
    report = triage_pass.run(cfg, conn, client, {}, threading.Event())
    assert report["stopped"] is None and report["assessed"] == 1
    assert [f["number"] for f in report["failed"]] == [1, 2, 3]
    # A task error resets the count of CLI errors in a row.
    cli = codex.CodexError("exit code 1")
    fake_model(monkeypatch, {1: [cli], 2: [cli], 3: [error], 4: [cli]})
    report = triage_pass.run(cfg, conn, client, {"all": True}, threading.Event())
    assert report["stopped"] is None and len(report["failed"]) == 4


def test_missing_claude_stops_the_run(setup, conn, monkeypatch):
    cfg, client, _, _ = setup
    cfg.model_processes = 1
    fake_model(monkeypatch, {n: [FileNotFoundError("claude")] for n in (1, 2)})
    report = triage_pass.run(cfg, conn, client, {}, threading.Event())
    assert report["stopped"] == "claude is not installed or not on PATH"
    assert report["failed"] == [] and report["assessed"] == 0


def test_cancel_stops_the_run(setup, conn, monkeypatch):
    cfg, client, _, fetched = setup
    calls = fake_model(monkeypatch, {1: ["wait"], 2: ["wait"]})
    cancel = threading.Event()
    timer = threading.Timer(0.2, cancel.set)
    timer.start()
    report = triage_pass.run(cfg, conn, client, {}, cancel)
    assert report["stopped"] == "cancelled" and report["assessed"] == 0 and report["failed"] == []
    assert len(calls) == 2 and db.history(conn, "o/r", 1) == []
    # A cancel before the reads stops the run before the model processes.
    calls.clear()
    fetched.clear()
    report = triage_pass.run(cfg, conn, client, {}, cancel)
    assert report["stopped"] == "cancelled" and calls == [] and client.queries == 1
    assert fetched == []


def test_dry_run_and_no_checkout(setup, conn, monkeypatch):
    cfg, client, _, _ = setup
    fake_model(monkeypatch, {})
    report = triage_pass.run(cfg, conn, client, {}, threading.Event(), dry_run=True)
    assert [(d["number"], d["diff_complete"]) for d in report["documents"]] == [
        (1, True),
        (2, True),
    ]
    cfg.repos[0].checkout = None
    report = triage_pass.run(cfg, conn, client, {}, threading.Event(), dry_run=True)
    assert report["documents"][0]["error"] == "no checkout in triage.toml"
    # Both PRs are new.
    report = triage_pass.run(
        cfg, conn, client, {"stale": ["code"]}, threading.Event(), dry_run=True
    )
    assert report["documents"] == []
    exclude = {"exclude": [{"slug": "o/r", "number": 1}, {"slug": "x/y", "number": 2}]}
    report = triage_pass.run(cfg, conn, client, exclude, threading.Event(), dry_run=True)
    assert [d["number"] for d in report["documents"]] == [2]


def test_build_diff_budget_order_and_binary(repo, tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "trunk")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    base = rev(tmp_path, "HEAD")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.rs").write_text("test\n")
    (tmp_path / "big.rs").write_text("x\n" * 400)
    (tmp_path / "small.rs").write_text("y\n")
    (tmp_path / "a b.rs").write_text("z\n")
    (tmp_path / "Cargo.lock").write_text("lock\n")
    (tmp_path / "img.png").write_bytes(b"\0\1\2")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "pr")
    repo.checkout = tmp_path
    monkeypatch.setattr(triage_pass, "DIFF_BUDGET", 600)
    diff = triage_pass.build_diff(repo, base, rev(tmp_path, "HEAD"))
    assert [(f["path"], f["class"]) for f in diff["files"]] == [
        ("a b.rs", "source"),
        ("small.rs", "source"),
        ("tests/t.rs", "test"),
        ("Cargo.lock", "generated"),
    ]
    assert diff["omitted"] == [
        {"path": "big.rs", "class": "source", "add": 400, "del": 0, "why": "budget"},
        {"path": "img.png", "class": "source", "add": 0, "del": 0, "why": "binary"},
    ]
    assert diff["complete"] is False
    missing = triage_pass.build_diff(repo, base, "d" * 40)
    assert missing == {"complete": False, "error": "the checkout lacks the synced commits"}


def test_document_caps_path_lists(setup, conn, monkeypatch):
    cfg, client, _, _ = setup
    paths = [f"f{i}.rs" for i in range(60)]
    conn.execute(
        "UPDATE prs SET facts = json_set(facts, '$.conflict_files', json(?)) WHERE number = 1",
        (json.dumps(paths),),
    )
    omitted = [{"path": p, "class": "source", "add": 1, "del": 0, "why": "budget"} for p in paths]
    diff = {"complete": False, "files": [], "omitted": omitted}
    monkeypatch.setattr(triage_pass, "build_diff", lambda *a: diff)
    calls = fake_model(monkeypatch, {1: [OUTPUT], 2: [OUTPUT]})
    report = triage_pass.run(cfg, conn, client, {"numbers": [1]}, threading.Event())
    assert report["assessed"] == 1
    assert len(db.row(conn, "o/r", 1)["assessment"]["meta"]["omitted"]) == 60
    document = calls[0][2]
    assert document["pr"]["merge"]["conflict_files"] == paths[:50]
    assert document["pr"]["merge"]["conflict_file_count"] == 60
    assert document["diff"]["omitted"] == omitted[:50]
    assert document["diff"]["omitted_count"] == 60


@pytest.mark.parametrize("quote_path", ["true", "false"])
def test_split_diff_quoted_paths(tmp_path, quote_path):
    git(tmp_path, "init", "-q", "-b", "trunk")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    names = ['q"uote.rs', "tab\tname.rs", "naïve.rs", "back\\slash.rs", "a b.rs", "z b/c.rs"]
    (tmp_path / "z b").mkdir()
    for name in names:
        (tmp_path / name).write_text("old\n")
    (tmp_path / "gone.rs").write_text("x\n")
    (tmp_path / 'old"name.rs').write_text("same\n" * 20)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = rev(tmp_path, "HEAD")
    for name in names:
        (tmp_path / name).write_text("new\n")
    (tmp_path / "gone.rs").unlink()
    (tmp_path / 'old"name.rs').rename(tmp_path / 'new"name.rs')
    (tmp_path / "z b" / "empty b").write_text("")
    (tmp_path / 'b"in.png').write_bytes(b"\0\1")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "pr")
    args = ["-c", f"core.quotePath={quote_path}", "diff", *triage_pass.DIFF_ARGS]
    out = subprocess.run(["git", "-C", tmp_path, *args, f"{base}...HEAD"], capture_output=True)
    files = {f["path"]: f for f in triage_pass.split_diff(out.stdout.decode())}
    assert set(files) == {*names, "gone.rs", 'b"in.png', 'new"name.rs', "z b/empty b"}
    assert files['b"in.png']["why"] == "binary"
    assert files["naïve.rs"]["why"] is None and files["naïve.rs"]["add"] == 1


def test_split_diff_unparsed():
    [f] = triage_pass.split_diff("diff --git odd\nindex 1..2\n")
    assert f == {
        "path": "diff --git odd",
        "patch": f["patch"],
        "why": "unparsed",
        "add": 0,
        "del": 0,
    }


def test_cut_conversation(monkeypatch):
    def item(at, role="other", body="b"):
        return {"kind": "comment", "at": at, "author": "x", "role": role, "body": body}

    conv = {
        "timeline": [item("1", body="h" * 3000), item("2", role="bot", body="b" * 400), item("3")],
        "threads": [
            {
                "path": "a.rs",
                "line": 1,
                "resolved": True,
                "outdated": False,
                "comments": [{"at": "1", "author": "y", "role": "other", "body": "z"}],
                "more_comments": 2,
            }
        ],
        "omitted": {},
    }
    out = triage_pass.cut_conversation(json.loads(json.dumps(conv)))
    assert out["timeline"][0]["body"].startswith("h" * 2000 + "\n[... 1000 chars cut]")
    assert out["timeline"][1]["body"].startswith("b" * 300 + "\n[")
    assert out["threads"] == [
        {
            "path": "a.rs",
            "resolved": True,
            "outdated": False,
            "comment_count": 3,
            "last_author": "y",
        }
    ]
    monkeypatch.setattr(triage_pass, "CONVERSATION_LIMIT", 600)
    out = triage_pass.cut_conversation(json.loads(json.dumps(conv)))
    assert [i["at"] for i in out["timeline"]] == ["3"]
    assert out["omitted"] == {"dropped_timeline_items": 2}
