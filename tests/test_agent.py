"""Exercise the review API using a local Git repository and a substitute Codex process."""

import gzip
import json
import shutil
import subprocess
import threading
import time

import pytest
from starlette.testclient import TestClient

from pr_triage import agent, codex, db, diff, server
from pr_triage.config import Config

URL = "/api/agent/o/r/1"
RESULT = {
    "summary": "The test misses a boundary.",
    "findings": [
        {
            "path": "a.txt",
            "line": 1,
            "text": "Empty input.",
            "title": "Test empty input",
            "severity": "low",
        }
    ],
}

DISCUSSION = {
    "body": "PR description",
    "items": [
        {"kind": "event", "at": "1", "author": "a", "role": "other", "text": "committed abc"},
        {"kind": "comment", "at": "2", "author": "ci-bot", "role": "bot", "html": "x" * 2000},
        {
            "kind": "review",
            "at": "3",
            "author": "m",
            "role": "maintainer",
            "state": "changes_requested",
            "html": "<p>Fix it</p>",
            "url": "u",
        },
        {
            "kind": "thread",
            "path": "b.txt",
            "line": 1,
            "resolved": True,
            "outdated": False,
            "comments": [{"author": "m", "role": "maintainer", "html": "y" * 500, "url": "u"}],
        },
    ],
}


@pytest.fixture
def api(tmp_path, repo, monkeypatch):
    src = repo.checkout = tmp_path / "source"
    src.mkdir()

    def git(*args):
        return diff.git(
            src,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        )

    git("init", "--template=", "-q")
    for text in ("before", "after"):
        (src / "a.txt").write_text(text)
        git("add", "a.txt")
        git("commit", "-qm", text)
    (src / "a.txt").write_text("unrelated working copy")
    head, base = (git("rev-parse", rev).strip() for rev in ("HEAD", "HEAD^"))
    cfg = Config("me", tmp_path, 30, [repo])
    facts = dict(
        title="Change",
        head_sha=head,
        base_sha=base,
        base_ref="trunk",
        updated_at="t",
        last_human_activity_at=None,
        last_push_at=None,
        ci={"state": "red", "failed": 2},
    )
    conn = db.connect(cfg.db_path)
    with conn:
        conn.execute("INSERT INTO prs VALUES ('o/r',1,'id','open',NULL,?)", (json.dumps(facts),))
        conn.execute(
            "INSERT INTO panel_cache VALUES ('discussion','o/r',1,'5 t',?)",
            (gzip.compress(json.dumps(DISCUSSION).encode()),),
        )
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: pytest.fail("unexpected agent call"))
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as client:
        yield client, dict(action="start", head=head, merge_base=base, turn=None), cfg
    conn.close()


def wait(client):
    for _ in range(200):
        last = client.get(URL).json()["turns"][-1]
        if last["status"] != "running":
            return last
        time.sleep(0.01)
    pytest.fail("The worker did not finish")


def test_conversation(api, monkeypatch):
    client, body, cfg = api

    def run(path, prompt, emit, cancel, model, effort, session_id, work):
        assert work == cfg.root / "var" / "review" / "o-r"
        assert diff.git(path, "show", "HEAD:a.txt") == "after"
        assert (path / "a.txt").read_text() == "after"
        assert diff.git(path, "show", body["merge_base"] + ":a.txt") == "before"
        if not session_id:
            assert "PR description" in prompt
            assert "CI of the PR head: red, 2 failed checks" in prompt
            assert "committed abc" not in prompt and '"url"' not in prompt
            assert '"state": "changes_requested", "text": "<p>Fix it</p>"' in prompt
            assert "x" * 1500 + "\\n[... 500 chars cut]" in prompt
            assert '"resolved": true' in prompt and "y" * 400 + "\\n[... 100" in prompt
        emit({"kind": "tool", "title": "Command", "text": "git diff base HEAD"})
        if "Check again" in prompt:
            assert "Empty input." in prompt
            assert session_id is None
            return {"summary": "Second opinion", "findings": [], "session_id": "adopted"}
        if "One more" in prompt:
            assert session_id == "adopted"
            assert "Empty input." not in prompt
            return RESULT | {"session_id": session_id}
        return RESULT

    monkeypatch.setattr(codex, "run", run)
    assert client.get(URL).json() == {"turns": []}
    assert client.post(URL, json=body).is_success
    turn = wait(client)
    assert turn["status"] == "done", turn["error"]
    assert turn["findings"] == RESULT["findings"]
    assert "git diff" in turn["events"][0]["text"]
    assert client.post(URL, json=body).status_code == 409
    body.update(action="reply", turn=turn["id"], message="Check again")
    assert client.post(URL, json=body).is_success
    reply = wait(client)
    assert reply["summary"] == "Second opinion"
    assert reply["prompt"].count("Check again") == 1
    assert (cfg.repos[0].checkout / "a.txt").read_text() == "unrelated working copy"
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as reopened:
        assert reopened.get(URL).json()["turns"] == [turn, reply]
        body.update(turn=reply["id"], message="One more")
        assert reopened.post(URL, json=body).is_success
        assert wait(reopened)["session_id"] == "adopted"


def test_tool_text_is_cut_and_sent_on_request(api, monkeypatch):
    client, body, _ = api

    def run(path, prompt, emit, cancel, model, effort, session_id, work):
        emit({"kind": "tool", "title": "Command", "text": "git show\n" + "x" * 100_000})
        emit({"kind": "assistant", "text": "Checking.\nMore."})
        return RESULT

    monkeypatch.setattr(codex, "run", run)
    assert client.post(URL, json=body).is_success
    turn = wait(client)
    assert turn["events"] == [
        {"kind": "tool", "title": "Command", "text": "git show"},
        {"kind": "assistant", "text": "Checking.\nMore."},
    ]
    (full,) = client.get(URL, params={"events": f"0,{turn['id']}"}).json()["turns"]
    text = full["events"][0]["text"]
    assert text == ("git show\n" + "x" * 100_000)[: agent.TOOL_TEXT_LIMIT] + agent.TOOL_TEXT_CUT


def test_guidance_reads_agents_md_then_claude_md(api, monkeypatch):
    client, body, cfg = api
    source = cfg.repos[0].checkout

    def commit(name, text):
        if text is not None:
            (source / name).write_text(text)
        diff.git(source, "add", name)
        user = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        diff.git(source, *user, "-c", "commit.gpgsign=false", "commit", "-qm", name)
        return diff.git(source, "rev-parse", "HEAD").strip()

    assert agent.guidance(source, body["merge_base"]) == ""
    found = agent.guidance(source, commit("CLAUDE.md", "Claude rules\n"))
    assert "CLAUDE.md of the base branch" in found and "Claude rules" in found
    (source / "AGENTS.md").symlink_to("CLAUDE.md")
    found = agent.guidance(source, commit("AGENTS.md", None))
    assert "AGENTS.md of the base branch" in found and "Claude rules" in found
    (source / "AGENTS.md").unlink()
    found = agent.guidance(source, commit("AGENTS.md", "x" * (agent.GUIDANCE_LIMIT + 1)))
    assert "AGENTS.md of the base branch" in found and "[The file is cut here.]" in found
    monkeypatch.setattr(agent, "guidance", lambda checkout, base: f"Guidance at {base}\n")
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    assert f"Guidance at {body['merge_base']}" in wait(client)["prompt"]


def test_cancel(api, monkeypatch):
    client, body, _ = api
    entered = threading.Event()

    def run(path, prompt, emit, cancel, model, effort, session_id, work):
        emit({"kind": "status", "text": "Reading"})
        entered.set()
        assert cancel.wait(3)
        return RESULT

    monkeypatch.setattr(codex, "run", run)
    assert client.post(URL, json=body).is_success
    assert entered.wait(2)
    current = client.get(URL).json()["turns"][0]
    assert current["events"][0]["text"] == "Reading"
    body["turn"] = current["id"]
    assert client.post(URL, json=body).status_code == 409
    assert client.post(URL, json=body | {"action": "cancel"}).is_success
    turn = wait(client)
    assert turn["status"] == "cancelled" and not turn["findings"]


def test_reject_invalid_and_stale(api):
    client, body, _ = api
    for patch in ({"action": "push"}, {"head": "bad"}, {"action": "reply", "message": " "}):
        assert client.post(URL, json=body | patch).status_code == 400
    for patch in (
        {"head": "0" * 40},
        {"merge_base": "1" * 40},
        {"action": "reply", "message": "?"},
    ):
        assert client.post(URL, json=body | patch).status_code == 409
    assert client.post(URL, content=json.dumps(body)).status_code == 415
    assert client.get(URL).json()["turns"] == []


def test_failure_and_restart(api, monkeypatch):
    client, body, cfg = api

    def run(*args, **kwargs):
        raise RuntimeError("Unavailable")

    monkeypatch.setattr(codex, "run", run)
    assert client.post(URL, json=body).is_success
    turn = wait(client)
    assert turn["status"] == "failed" and turn["error"] == "Unavailable"
    conn = db.connect(cfg.db_path)
    with conn:
        conn.execute("UPDATE agent_turns SET status='running'")
    agent.Reviews(cfg.db_path)
    assert "interrupted" in wait(client)["error"]
    conn.close()


def test_failed_save_does_not_leave_the_turn_running(api, monkeypatch):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: {"summary": {}, "findings": []})
    assert client.post(URL, json=body).is_success
    turn = wait(client)
    assert turn["status"] == "failed" and "not saved" in turn["error"]
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body | {"turn": turn["id"]}).is_success
    assert wait(client)["status"] == "done"


def test_shutdown_stops_worker(api, monkeypatch):
    _, body, cfg = api
    entered = threading.Event()
    stopped = threading.Event()

    def run(path, prompt, emit, cancel, model, effort, session_id, work):
        entered.set()
        if cancel.wait(3):
            stopped.set()
        return RESULT

    monkeypatch.setattr(codex, "run", run)
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as client:
        assert client.post(URL, json=body).is_success
        assert entered.wait(2)
    assert stopped.is_set()


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_failed_rerun_keeps_review(api, monkeypatch, status):
    client, body, cfg = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    assert client.post(URL, json=body | {"turn": first["id"]}).is_success
    rerun = wait(client)
    with db.connect(cfg.db_path) as conn:
        conn.execute(
            "UPDATE agent_turns SET status=?,error='rerun stopped' WHERE id=?",
            (status, rerun["id"]),
        )
    assert client.get("/api/rows?after=0").json()["agents"]["o/r#1"]["status"] == "done"
    assert client.get(URL).json()["turns"][-1]["error"] == "rerun stopped"
    assert client.post(
        URL, json=body | {"action": "reply", "turn": rerun["id"], "message": "Explain"}
    ).is_success
    reply = wait(client)
    assert reply["review_id"] == first["id"]
    assert reply["prompt"].count(RESULT["summary"]) == 1


def test_reply_selects_review_and_its_history(api, monkeypatch):
    client, body, _ = api
    results = iter(
        [
            RESULT,
            {"summary": "First reply", "findings": []},
            {"summary": "Other review", "findings": []},
            {"summary": "Other reply", "findings": []},
            {"summary": "Selected reply", "findings": []},
        ]
    )
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: next(results))
    assert client.post(URL, json=body).is_success
    first = wait(client)
    body.update(action="reply", turn=first["id"], message="First question")
    assert client.post(URL, json=body).is_success
    reply = wait(client)
    assert client.post(URL, json=body | {"action": "start", "turn": reply["id"]}).is_success
    second = wait(client)
    assert client.post(URL, json=body | {"turn": second["id"]}).is_success
    other_reply = wait(client)
    assert client.post(
        URL, json=body | {"turn": other_reply["id"], "review_id": first["id"]}
    ).is_success
    selected = wait(client)
    assert selected["review_id"] == first["id"]
    assert "First reply" in selected["prompt"]
    assert "Other review" not in selected["prompt"]
    assert "Other reply" not in selected["prompt"]
    for review_id in (other_reply["id"], 9999):
        assert (
            client.post(
                URL, json=body | {"turn": selected["id"], "review_id": review_id}
            ).status_code
            == 409
        )
    assert (
        client.post(
            URL, json=body | {"review_id": first["id"], "turn": other_reply["id"]}
        ).status_code
        == 409
    )


def test_standalone_questions_exclude_reviews(api, monkeypatch):
    client, body, _ = api
    monkeypatch.setattr(
        codex, "run", lambda *args, **kwargs: {"summary": "Standalone answer", "findings": []}
    )
    body.update(action="ask", message="What changed?")
    assert client.post(URL, json=body).is_success
    first = wait(client)
    assert first["status"] == "done" and first["review_id"] is None
    assert agent.REVIEW not in first["prompt"]
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body | {"action": "start", "turn": first["id"]}).is_success
    review = wait(client)
    assert "Standalone answer" not in review["prompt"]
    assert client.post(URL, json=body | {"turn": review["id"]}).is_success
    question = wait(client)
    assert "Standalone answer" in question["prompt"]
    assert RESULT["summary"] not in question["prompt"]
    assert client.post(URL, json=body | {"turn": question["id"], "message": " "}).status_code == 400
    assert (
        client.post(
            URL, json=body | {"turn": question["id"], "review_id": review["id"]}
        ).status_code
        == 400
    )


def test_review_links_migrate(tmp_path):
    path = tmp_path / "legacy.db"
    conn = db.connect(path)
    for column in ("review_id", "model", "effort", "session_id", "drafts", "threads", "responses"):
        conn.execute(f"ALTER TABLE agent_turns DROP COLUMN {column}")
    for repo, number, action in [("o/r", 1, "start"), ("o/r", 2, "start"), ("o/r", 1, "reply")]:
        conn.execute(
            "INSERT INTO agent_turns"
            " (repo,number,head,merge_base,created_at,action,message,prompt,status)"
            " VALUES (?,?,'head','base','now',?,'','','done')",
            (repo, number, action),
        )
    conn.commit()
    conn.close()
    conn = db.connect(path)
    assert [t["review_id"] for t in agent.turns(conn, ("o/r", 1))] == [None, 1]
    assert all(
        t[field] == []
        for t in agent.turns(conn, ("o/r", 1))
        for field in ("drafts", "threads", "responses")
    )
    conn.close()


@pytest.mark.parametrize("field", ["head", "merge_base"])
def test_reply_rejects_other_revision(api, monkeypatch, field):
    client, body, cfg = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    review = wait(client)
    with db.connect(cfg.db_path) as conn:
        conn.execute(f"UPDATE agent_turns SET {field}=? WHERE id=?", ("0" * 40, review["id"]))
    body.update(action="reply", turn=review["id"], message="Explain")
    assert client.post(URL, json=body).status_code == 409
    assert client.post(URL, json=body | {"review_id": review["id"]}).status_code == 409


@pytest.mark.parametrize("model", ["gpt-6-sol", "opus", "fable"])
def test_review_model_and_effort(api, monkeypatch, model):
    client, body, _ = api
    calls = []

    def run(path, prompt, emit, cancel, model, effort, session_id, work):
        assert diff.git(path, "show", "HEAD:a.txt") == "after"
        assert (path / "a.txt").read_text() == "after"
        assert diff.git(path, "show", body["merge_base"] + ":a.txt") == "before"
        calls.append((model, effort))
        return RESULT

    monkeypatch.setattr(codex, "run", run)
    for bad in ({"model": "unknown"}, {"effort": "unknown"}):
        assert client.post(URL, json=body | bad).status_code == 400
    assert client.post(URL, json=body | {"model": model, "effort": "high"}).is_success
    first = wait(client)
    assert first["model"] == model and first["effort"] == "high"
    assert "git diff --no-ext-diff" in first["prompt"]
    assert client.post(URL, json=body | {"turn": first["id"]}).is_success
    second = wait(client)
    assert second["model"] == "gpt-6-astra" and second["effort"] == "medium"
    reply = body | {
        "action": "reply",
        "turn": second["id"],
        "message": "Check",
        "review_id": first["id"],
    }
    assert client.post(URL, json=reply | {"model": "gpt-6-astra"}).status_code == 400
    assert client.post(URL, json=reply).is_success
    assert wait(client)["model"] == model
    assert calls == [(model, "high"), ("gpt-6-astra", "medium"), (model, "high")]


@pytest.mark.parametrize("colocate", [False, True])
def test_workspace_reuse_and_head_update(api, colocate):
    _, body, cfg = api
    source = cfg.repos[0].checkout
    head, base = body["head"], body["merge_base"]
    if colocate:
        if not shutil.which("jj"):
            pytest.skip("jj is not installed")
        subprocess.run(["jj", "--no-pager", "git", "init", "--colocate"], cwd=source, check=True)
    path = agent.workspace(source, 1, head)
    assert path == source / ".worktrees/triage-pr-1"
    assert (path / ".jj").is_dir() == colocate
    assert (path / "a.txt").read_text() == "after"
    assert agent.workspace(source, 1, head) == path
    assert agent.workspace(source, 1, base) == path
    assert (path / "a.txt").read_text() == "before"
    assert diff.git(path, "rev-parse", "HEAD").strip() == base
    assert diff.git(source, "rev-parse", "HEAD").strip() == head
    assert (source / "a.txt").read_text() == "unrelated working copy"
    (path / "a.txt").write_text("local edit")
    (path / "new.txt").write_text("untracked")
    assert agent.workspace(source, 1, head) == path
    assert (path / "a.txt").read_text() == "after"
    assert not (path / "new.txt").exists()


def test_workspace_keeps_existing_directory(api):
    _, body, cfg = api
    source = cfg.repos[0].checkout
    path = source / ".worktrees/triage-pr-1"
    path.mkdir(parents=True)
    (path / "a.txt").write_text("mine")
    with pytest.raises(agent.Conflict, match="Another directory"):
        agent.workspace(source, 1, body["head"])
    assert (path / "a.txt").read_text() == "mine"


def test_review_workspace_has_full_tree(api):
    _, _, cfg = api
    source = cfg.repos[0].checkout
    (source / "other").mkdir()
    (source / "other/file").write_text("outside the sparse checkout")
    diff.git(source, "add", "other/file")
    diff.git(
        source,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "add file",
    )
    head = diff.git(source, "rev-parse", "HEAD").strip()
    diff.git(source, "sparse-checkout", "set", "src")
    path = agent.workspace(source, 1, head)
    assert (path / "other/file").is_file()
    assert not (source / "other/file").exists()


def test_review_workspace_does_not_run_lfs(api, tmp_path):
    _, _, cfg = api
    source = cfg.repos[0].checkout
    marker = tmp_path / "lfs-ran"
    # The file is in the index before the attribute, so the add runs no filter.
    (source / "b.bin").write_text("pointer\n")
    diff.git(source, "add", "b.bin")
    (source / ".gitattributes").write_text("*.bin filter=lfs\n")
    diff.git(source, "add", ".gitattributes")
    diff.git(
        source,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "add lfs file",
    )
    head = diff.git(source, "rev-parse", "HEAD").strip()
    filter = f"sh -c 'touch {marker}; cat'"
    for key in ("process", "smudge", "clean"):
        diff.git(source, "config", f"filter.lfs.{key}", filter)
    diff.git(source, "config", "filter.lfs.required", "true")
    path = agent.workspace(source, 1, head)
    assert (path / "b.bin").read_text() == "pointer\n"
    assert agent.workspace(source, 1, head) == path
    assert not marker.exists()


def test_native_session_per_review_and_revision(api, monkeypatch):
    client, body, cfg = api
    sessions = iter(["review-1", "review-2", "questions"])
    calls = []

    def run(path, prompt, emit, cancel, model, effort, session_id, work):
        calls.append((session_id, prompt))
        return RESULT | {"session_id": session_id or next(sessions)}

    monkeypatch.setattr(codex, "run", run)

    def send(client, action, **extra):
        assert client.post(URL, json=body | {"action": action, **extra}).is_success
        turn = wait(client)
        assert turn["status"] == "done", turn["error"]
        body["turn"] = turn["id"]
        return turn

    first = send(client, "start")
    second = send(client, "start", model="opus")
    send(client, "ask", message="Question")
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as reopened:
        send(reopened, "reply", review_id=first["id"], message="Shorten it")
        send(reopened, "reply", review_id=second["id"], message="Explain it")
        send(reopened, "ask", message="More")
    assert [sid for sid, _ in calls] == [None, None, None, "review-1", "review-2", "questions"]
    assert calls[3][1] == agent.FOLLOW_UP + "Shorten it"


@pytest.mark.parametrize("session", [None, "review-session"])
def test_draft_uses_selected_review_and_survives_restart(api, monkeypatch, session):
    client, body, cfg = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT | {"session_id": session})
    assert client.post(URL, json=body | {"model": "opus", "effort": "high"}).is_success
    first = wait(client)
    monkeypatch.setattr(
        codex,
        "run",
        lambda *args, **kwargs: {
            "summary": "Private correction",
            "findings": [],
            "session_id": session,
        },
    )
    assert client.post(
        URL,
        json=body
        | {
            "action": "reply",
            "turn": first["id"],
            "message": "Private question",
        },
    ).is_success
    reply = wait(client)
    calls = []
    drafts = [{"finding": 1, "body": "Please add an empty-input test."}]

    def run(path, prompt, emit, cancel, model, effort, session_id, output_schema, work):
        calls.append(prompt)
        assert (model, effort, session_id) == ("opus", "high", session)
        assert output_schema == agent.DRAFT_SCHEMA
        assert "Selected finding numbers (JSON)\n[1]" in prompt
        assert prompt.count('"path": "a.txt"') == (0 if session else 1)
        assert "Use a question" in prompt
        assert ("Private correction" in prompt) == (session is None)
        emit({"kind": "assistant", "text": json.dumps(drafts)})
        return {"drafts": drafts, "session_id": session}

    monkeypatch.setattr(codex, "run", run)
    request = body | {
        "action": "draft",
        "turn": reply["id"],
        "review_id": first["id"],
        "finding_numbers": [1],
        "message": "Use a question",
    }
    assert client.post(URL, json=request).is_success
    draft = wait(client)
    assert draft["status"] == "done", draft["error"]
    assert draft["drafts"] == drafts
    assert draft["review_id"] == first["id"]
    assert draft["findings"] == [] and draft["summary"] == "" and draft["events"] == []
    assert len(calls) == 1
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as reopened:
        assert reopened.get(URL).json()["turns"][-1] == draft
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(
        URL,
        json=body
        | {
            "action": "reply",
            "turn": draft["id"],
            "review_id": first["id"],
            "message": "Explain",
        },
    ).is_success
    followup = wait(client)
    assert (drafts[0]["body"] in followup["prompt"]) == (session is None)


def test_draft_rejects_invalid_selection(api, monkeypatch):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    body |= {"action": "draft", "turn": first["id"], "review_id": first["id"]}
    for numbers in (None, [], [0], [True], [1.0], [1, 1], ["1"]):
        request = body if numbers is None else body | {"finding_numbers": numbers}
        assert client.post(URL, json=request).status_code == 400
    assert client.post(URL, json=body | {"finding_numbers": [2]}).status_code == 409
    del body["review_id"]
    assert client.post(URL, json=body | {"finding_numbers": [1]}).status_code == 400


@pytest.mark.parametrize(
    "drafts",
    [
        [],
        [{"finding": 2, "body": "Wrong"}],
        [{"finding": 1, "body": " "}],
        [{"finding": 1, "body": "A"}, {"finding": 1, "body": "B"}],
    ],
)
def test_draft_bad_result_saves_no_drafts(api, monkeypatch, drafts):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: {"drafts": drafts})
    assert client.post(
        URL,
        json=body
        | {
            "action": "draft",
            "turn": first["id"],
            "review_id": first["id"],
            "finding_numbers": [1],
        },
    ).is_success
    result = wait(client)
    assert result["status"] == "failed"
    assert result["drafts"] == []


def test_reply_after_a_cancel_ignores_the_cancelled_request(api, monkeypatch):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT | {"session_id": "s"})
    assert client.post(URL, json=body).is_success
    first = wait(client)

    def run(path, prompt, emit, cancel, model, effort, session_id, work):
        assert cancel.wait(3)
        return RESULT | {"session_id": "s"}

    monkeypatch.setattr(codex, "run", run)
    body |= {"action": "reply", "message": "First", "turn": first["id"]}
    assert client.post(URL, json=body).is_success
    current = client.get(URL).json()["turns"][-1]
    assert not current["prompt"].startswith(agent.STOPPED)
    assert client.post(URL, json=body | {"action": "cancel", "turn": current["id"]}).is_success
    wait(client)
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT | {"session_id": "s"})
    assert client.post(URL, json=body | {"message": "Second", "turn": current["id"]}).is_success
    assert wait(client)["prompt"].startswith(agent.STOPPED)


def test_cancel_draft_keeps_review(api, monkeypatch):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    entered = threading.Event()

    def run(path, prompt, emit, cancel, *args, **kwargs):
        entered.set()
        assert cancel.wait(3)
        return {"drafts": [{"finding": 1, "body": "Do not retain this."}]}

    monkeypatch.setattr(codex, "run", run)
    assert client.post(
        URL,
        json=body
        | {
            "action": "draft",
            "turn": first["id"],
            "review_id": first["id"],
            "finding_numbers": [1],
        },
    ).is_success
    assert entered.wait(2)
    current = client.get(URL).json()["turns"][-1]
    assert client.post(URL, json=body | {"action": "cancel", "turn": current["id"]}).is_success
    cancelled = wait(client)
    assert cancelled["status"] == "cancelled" and cancelled["drafts"] == []
    assert client.get(URL).json()["turns"][0]["findings"] == RESULT["findings"]


def test_delete_review_keeps_other_conversations(api, monkeypatch):
    client, body, cfg = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)

    def send(action, **extra):
        response = client.post(URL, json=body | {"action": action, **extra})
        assert response.is_success, response.text
        turn = wait(client)
        body["turn"] = turn["id"]
        return turn

    first = send("start")
    send("reply", review_id=first["id"], message="Explain")
    second = send("start")
    question = send("ask", message="How does it work?")
    monkeypatch.setattr(
        codex, "run", lambda *args, **kwargs: {"drafts": [{"finding": 1, "body": "Add a test."}]}
    )
    draft = send("draft", review_id=first["id"], finding_numbers=[1])
    assert draft["status"] == "done"
    with db.connect(cfg.db_path) as conn:
        conn.execute(
            "INSERT INTO agent_turns"
            " (repo,number,head,merge_base,created_at,action,message,prompt,status,review_id)"
            " VALUES ('other/repo',1,'head','base','now','reply','','','done',?)",
            (first["id"],),
        )
        other = agent.turns(conn, ("other/repo", 1))
    path = cfg.repos[0].checkout / ".worktrees/triage-pr-1/a.txt"
    path.write_text("Keep workspace edits")
    response = client.post(URL, json=body | {"action": "delete", "review_id": first["id"]})
    assert response.is_success, response.text
    assert response.json()["turns"] == [second, question]
    assert path.read_text() == "Keep workspace edits"
    with db.connect(cfg.db_path) as conn:
        assert agent.turns(conn, ("other/repo", 1)) == other
        deleted = conn.execute("SELECT * FROM deleted_reviews").fetchall()
        assert [tuple(r) for r in deleted] == [(first["uid"], "o/r", 1)]
    assert client.get("/api/rows?after=0").json()["agents"]["o/r#1"]["status"] == "done"


def test_delete_latest_review_does_not_reuse_ids(api, monkeypatch):
    client, body, cfg = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    assert client.post(URL, json=body | {"turn": first["id"]}).is_success
    second = wait(client)
    delete = body | {"action": "delete", "review_id": second["id"], "turn": second["id"]}
    assert client.post(URL, json=delete).json()["turns"] == [first]
    delete.update(review_id=first["id"], turn=first["id"])
    assert client.post(URL, json=delete).json()["turns"] == []
    assert "o/r#1" not in client.get("/api/rows?after=0").json()["agents"]
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as reopened:
        assert reopened.post(URL, json=body).is_success
        third = wait(reopened)
        assert third["id"] > second["id"]
        assert reopened.post(URL, json=delete).status_code == 409


def test_delete_old_review_without_checkout(api, monkeypatch):
    client, body, cfg = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    with db.connect(cfg.db_path) as conn:
        conn.execute("UPDATE agent_turns SET head=?,merge_base=?", ("0" * 40, "1" * 40))
    cfg.repos[0].checkout = None
    request = body | {"action": "delete", "review_id": first["id"], "turn": first["id"]}
    assert client.post(URL, json=request).json()["turns"] == []


def test_delete_rejects_invalid_and_stale_selection(api, monkeypatch):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    assert client.post(
        URL, json=body | {"action": "ask", "turn": first["id"], "message": "Why?"}
    ).is_success
    question = wait(client)
    request = body | {"action": "delete", "turn": question["id"]}
    assert client.post(URL, json=request).status_code == 400
    for review_id in (question["id"], 999):
        assert client.post(URL, json=request | {"review_id": review_id}).status_code == 409
    assert (
        client.post(URL, json=request | {"review_id": first["id"], "turn": first["id"]}).status_code
        == 409
    )
    assert client.get(URL).json()["turns"] == [first, question]


def test_delete_rejects_running_turn(api, monkeypatch):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT)
    assert client.post(URL, json=body).is_success
    first = wait(client)
    entered = threading.Event()

    def run(path, prompt, emit, cancel, *args, **kwargs):
        entered.set()
        assert cancel.wait(3)
        return RESULT

    monkeypatch.setattr(codex, "run", run)
    assert client.post(URL, json=body | {"turn": first["id"]}).is_success
    assert entered.wait(2)
    current = client.get(URL).json()["turns"][-1]
    request = body | {"action": "delete", "turn": current["id"], "review_id": first["id"]}
    assert client.post(URL, json=request).status_code == 409
    assert len(client.get(URL).json()["turns"]) == 2
    assert client.post(URL, json=body | {"action": "cancel", "turn": current["id"]}).is_success
    wait(client)


def test_turn_sequence_migrates_existing_ids(tmp_path):
    path = tmp_path / "legacy.db"
    with db.connect(path) as conn:
        conn.execute("DROP TABLE agent_sequence")
        conn.execute(
            "INSERT INTO agent_turns"
            " (id,repo,number,head,merge_base,created_at,action,message,prompt,status)"
            " VALUES (42,'o/r',1,'head','base','now','start','','','done')"
        )
    with db.connect(path) as conn:
        assert conn.execute("SELECT value FROM agent_sequence").fetchone()[0] == 42
        conn.execute("DELETE FROM agent_turns")
    with db.connect(path) as conn:
        assert conn.execute("SELECT value FROM agent_sequence").fetchone()[0] == 42


@pytest.mark.parametrize("action", ["ask", "reply"])
@pytest.mark.parametrize("session", [None, "thread-session"])
def test_thread_responses_resume_and_persist(api, monkeypatch, action, session):
    client, body, cfg = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: RESULT | {"session_id": session})
    if action == "reply":
        assert client.post(URL, json=body).is_success
        body |= {"turn": wait(client)["id"]}
    threads = [
        {
            "id": "finding:1",
            "label": "Empty input",
            "text": "The old finding.",
            "question": "Draft a comment.",
            "target": {"path": "a.txt", "line": 1, "side": "RIGHT"},
        },
        {
            "id": "github:opaque",
            "label": "Author reply",
            "text": "This is intended.",
            "question": "Does this resolve it?",
            "thread": "github-thread",
        },
    ]
    responses = [
        {"id": "github:opaque", "body": "Yes.", "draft": None},
        {"id": "finding:1", "body": "Here is a comment.", "draft": "Please test empty input."},
    ]
    calls = []

    def run(path, prompt, emit, cancel, model, effort, session_id, output_schema, work):
        calls.append((prompt, session_id))
        assert output_schema == agent.RESPONSE_SCHEMA
        assert all(t["question"] in prompt for t in threads)
        emit({"kind": "assistant", "text": json.dumps(responses)})
        return {"summary": "", "responses": responses, "session_id": session}

    monkeypatch.setattr(codex, "run", run)
    body |= {"action": action, "threads": threads, "message": ""}
    assert client.post(URL, json=body).is_success
    turn = wait(client)
    assert turn["status"] == "done", turn["error"]
    assert turn["threads"] == threads and turn["responses"] == responses
    assert turn["summary"] == "" and turn["findings"] == [] and turn["events"] == []
    assert calls[0][1] == (session if action == "reply" else None)
    with TestClient(server.app(cfg), base_url="http://127.0.0.1") as reopened:
        assert reopened.get(URL).json()["turns"][-1] == turn
        body |= {"turn": turn["id"]}
        assert reopened.post(URL, json=body).is_success
        assert wait(reopened)["status"] == "done"
    assert calls[1][1] == session
    if session is None:
        assert "Here is a comment." in calls[1][0]


@pytest.mark.parametrize(
    "responses",
    [
        [],
        [{"id": "wrong", "body": "Answer", "draft": None}],
        [{"id": "a", "body": " ", "draft": None}],
        [{"id": "a", "body": "Answer", "draft": None}] * 2,
    ],
)
def test_thread_response_rejects_wrong_mapping(api, monkeypatch, responses):
    client, body, _ = api
    monkeypatch.setattr(codex, "run", lambda *args, **kwargs: {"responses": responses})
    body |= {
        "action": "ask",
        "threads": [{"id": "a", "label": "A", "text": "Context", "question": "Why?"}],
    }
    assert client.post(URL, json=body).is_success
    result = wait(client)
    assert result["status"] == "failed"
    assert result["responses"] == [] and result["summary"] == ""


def test_thread_request_validation(api, monkeypatch):
    client, body, _ = api
    thread = {"id": "opaque", "label": "A", "text": "Context", "question": ""}
    body |= {"action": "ask", "threads": [thread]}
    assert client.post(URL, json=body).status_code == 400
    for patch in (
        {"threads": [thread, thread], "message": "Explain both."},
        {"threads": [thread | {"id": " "}], "message": "Explain."},
        {"action": "start", "message": "Explain."},
    ):
        assert client.post(URL, json=body | patch).status_code == 400
    monkeypatch.setattr(
        codex,
        "run",
        lambda *args, **kwargs: {
            "summary": "",
            "responses": [{"id": "opaque", "body": "Explanation", "draft": None}],
        },
    )
    assert client.post(URL, json=body | {"message": "Explain this thread."}).is_success
    assert wait(client)["status"] == "done"
