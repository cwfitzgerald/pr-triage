"""Tests of assessment identity and pinned code reads."""

import json
import sqlite3
from types import SimpleNamespace

import pytest
from conftest import node
from test_assess import valid
from test_sync import pr, store_pr, stored_facts

from pr_triage import assess, checkout, cli, context, db, facts, sync
from pr_triage.config import Repo


def test_retarget_stales_assessment_with_same_head(conn, repo):
    original = pr(1)
    store_pr(conn, original, facts.build(repo, original))
    assess.submit(conn, [valid()])
    changed = original | {"baseRefName": "release"}
    sync.store(conn, repo, [changed], [], {1: facts.build(repo, original)})
    assert db.row(conn, repo.slug, 1)["stale"] == "code"
    assert db.row(conn, repo.slug, 1)["assessment"]["base_ref"] == "trunk"


def test_diff_ids_are_separate_for_each_base(conn):
    conn.executemany(
        "INSERT INTO diff_ids VALUES ('o/r', ?, ?, ?)",
        [("trunk", "head", "one"), ("release", "head", "two")],
    )
    assert db.diff_ids(conn, "o/r", "trunk") == {"head": "one"}
    assert db.diff_ids(conn, "o/r", "release") == {"head": "two"}


def test_old_database_keeps_assessments_and_invalidates_unscoped_diff_ids(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    old_schema = db.SCHEMA.replace("    base_ref TEXT NOT NULL,\n", "").replace(
        "PRIMARY KEY (repo, base_ref, head_sha)", "PRIMARY KEY (repo, head_sha)"
    )
    conn.executescript(old_schema)
    conn.execute(
        "INSERT INTO prs VALUES ('o/r', 1, 'id', 'open', NULL, ?)",
        (json.dumps({"head_sha": "head", "base_ref": "trunk"}),),
    )
    conn.execute("INSERT INTO diff_ids VALUES ('o/r', 'head', 'patch')")
    conn.execute(
        "INSERT INTO assessments (repo, number, assessed_at, head_sha, data) "
        "VALUES ('o/r', 1, '2026-01-01', 'head', '{}')"
    )
    conn.commit()
    conn.close()
    with db.connect(path) as conn:
        assert db.row(conn, "o/r", 1)["stale"] == "fresh"
        assert db.diff_ids(conn, "o/r", "trunk") == {}
    with db.connect(path) as conn:
        assert db.row(conn, "o/r", 1)["assessment"]["base_ref"] == "trunk"


@pytest.mark.parametrize("change", [{"head_sha": "c" * 40}, {"base_ref": "release"}])
def test_stale_deep_result_keeps_request(conn, repo, change):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n))
    db.update_user_state(conn, repo.slug, 1, {"deep_requested": True})
    assess.submit(conn, [valid(**change)])
    assert db.row(conn, repo.slug, 1)["user"]["deep_requested"]


def test_old_conversation_keeps_deep_request(conn, repo):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n) | {"last_conversation_at": "2026-02-01T00:00:00Z"})
    db.update_user_state(conn, repo.slug, 1, {"deep_requested": True})
    assess.submit(conn, [valid(read_at="2026-01-01T00:00:00Z")])
    assert db.row(conn, repo.slug, 1)["user"]["deep_requested"]


def test_fresh_deep_request_is_work(conn, repo):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n))
    assess.submit(conn, [valid()])
    assert db.worklist(conn, repo.slug) == []
    db.update_user_state(conn, repo.slug, 1, {"deep_requested": True})
    [item] = db.worklist(conn, repo.slug)
    assert item["tier"] == "deep" and not item["conversation_only"]


@pytest.mark.parametrize("change", [{"baseRefName": "release"}, {"headRefOid": "c" * 40}])
def test_context_rejects_changed_revision(conn, repo, change):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n))
    client = SimpleNamespace(query=lambda *a, **kw: {"repository": {"p1": n | change}})
    with pytest.raises(SystemExit, match="changed since sync"):
        context.build(client, conn, repo, [1])


def test_sync_git_does_not_patch_retargeted_pr(conn, repo, monkeypatch):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n) | {"base_ref": "release", "head_before": "old"})
    monkeypatch.setattr(sync, "find_conflicts", lambda *a: ({1: ["a.rs"]}, [], None))
    sync.sync_git(conn, repo, [n])
    result = json.loads(stored_facts(conn))
    assert result["head_before"] == "old"
    assert "conflict_files" not in result


def test_close_clears_merge_queue():
    assert sync.closed({"merge_queue": True}, None)[2]["merge_queue"] is False


def test_base_ref_names_cannot_conflict():
    refs = [checkout.base_ref(name) for name in ("release", "release/1", "release%2F1")]
    assert len(set(refs)) == 3
    assert not any(a.startswith(b + "/") for a in refs for b in refs)
    assert checkout.base_ref("trunk") == "refs/triage/bases/trunk"


def test_fetch_prints_pinned_commits(conn, tmp_path, monkeypatch, capsys):
    repo = Repo(slug="o/r", checkout=tmp_path)
    n = node()
    store_pr(conn, n, facts.build(repo, n))
    cfg = SimpleNamespace(repo=lambda slug: repo, db_path=tmp_path / "db")
    monkeypatch.setattr(cli.db, "connect", lambda path: conn)
    monkeypatch.setattr(checkout, "fetch", lambda *a: None)
    monkeypatch.setattr(checkout, "resolve", lambda path, refs: dict.fromkeys(refs, "found"))
    args = SimpleNamespace(slug="o/r", numbers=[1])
    cli.cmd_fetch(cfg, args)
    assert f"{'b' * 40}...{'a' * 40}" in capsys.readouterr().out
    monkeypatch.setattr(checkout, "resolve", lambda path, refs: dict.fromkeys(refs, None))
    with pytest.raises(SystemExit, match="unavailable"):
        cli.cmd_fetch(cfg, args)


def test_sync_rejects_pages_from_another_revision(repo):
    n = pr(1)
    n["files"]["pageInfo"] = {"hasNextPage": True, "endCursor": "next"}
    client = SimpleNamespace(query=lambda *a, **kw: {"a0_files": n | {"headRefOid": "c" * 40}})
    with pytest.raises(RuntimeError, match="changed during sync"):
        sync.complete_pages(client, [n])


def test_base_tip_advance_preserves_assessment(conn, repo):
    n = pr(1)
    store_pr(conn, n, facts.build(repo, n))
    assess.submit(conn, [valid()])
    changed = n | {"baseRef": {"target": {"oid": "d" * 40}}}
    sync.store(conn, repo, [], [changed], {1: facts.build(repo, n)})
    row = db.row(conn, repo.slug, 1)
    assert row["base_sha"] == "d" * 40
    assert row["stale"] == "fresh"
