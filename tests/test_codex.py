import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from pr_triage import codex

SESSION = "01234567-89ab-cdef-8123-456789abcdef"
RESULT = {
    "summary": "One issue.",
    "findings": [
        {
            "title": "Check the input",
            "text": "An empty value raises an error.",
            "path": "src/main.py",
            "line": 2,
            "severity": "medium",
        }
    ],
}


def event(kind, **fields):
    return json.dumps({"type": kind, **fields}) + "\n"


def answer(result=RESULT):
    return event("item.completed", item={"type": "agent_message", "text": json.dumps(result)})


@pytest.fixture
def fake_cli(monkeypatch):
    popen = subprocess.Popen
    calls = []

    def install(script):
        def launch(args, **kwargs):
            calls.append((args, kwargs))
            return popen([sys.executable, "-c", script], **kwargs)

        monkeypatch.setattr(codex.subprocess, "Popen", launch)
        return calls

    return install


def test_stream_preserves_public_output_and_excludes_reasoning(tmp_path, fake_cli):
    text = (
        event("thread.started", thread_id=SESSION)
        + event("item.completed", item={"type": "reasoning", "text": "PRIVATE"})
        + event("item.completed", item={"type": "agent_message", "text": "Checking the diff."})
        + event("item.started", item={"type": "command_execution", "command": "git diff"})
        + event(
            "item.completed",
            item={
                "type": "command_execution",
                "command": "git diff",
                "aggregated_output": "full output",
                "exit_code": 0,
            },
        )
        + answer()
        + event("turn.completed").rstrip()
    )
    fake_cli(f"import sys; assert sys.stdin.read() == 'full prompt'; print({text!r}, end='')")
    messages = []
    assert codex.run(
        tmp_path, "full prompt", messages.append, threading.Event(), work=tmp_path
    ) == RESULT | {"session_id": SESSION}
    assert {"kind": "assistant", "text": json.dumps(RESULT)} in messages
    assert {"kind": "assistant", "text": "Checking the diff."} in messages
    assert {
        "kind": "tool",
        "title": "Command",
        "text": "git diff\nfull output\nExit code: 0",
    } in messages
    assert "PRIVATE" not in json.dumps(messages)


def test_cli_gets_no_github_credentials(tmp_path, fake_cli, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    monkeypatch.setenv("CARGO_REGISTRY_TOKEN", "secret")
    monkeypatch.setenv("CODEX_HOME", "kept")
    output = event("thread.started", thread_id=SESSION) + answer() + event("turn.completed")
    calls = fake_cli(f"print({output!r})")
    codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path)
    env = calls[0][1]["env"]
    assert not {"GH_TOKEN", "GITHUB_TOKEN", "CARGO_REGISTRY_TOKEN"} & set(env)
    assert env["CODEX_HOME"] == "kept"


def test_codex_command_disables_external_tools(tmp_path):
    args = codex._command(tmp_path, tmp_path / "schema.json", target=tmp_path / "target")
    config = [args[i + 1] for i, arg in enumerate(args) if arg == "-c"]
    assert "--approve-for-me" in args and "--sandbox" not in args
    assert "sandbox_workspace_write.network_access=true" in config
    dirs = [args[i + 1] for i, arg in enumerate(args) if arg == "--add-dir"]
    assert dirs == [str(tmp_path / "target"), str(Path.home() / ".cargo")]
    assert {"--ignore-user-config", "--ignore-rules", "--strict-config"} <= set(args)
    assert "--ephemeral" not in args
    assert not any(c.startswith("approval_policy") for c in config)
    assert "orchestrator.mcp.enabled=false" in config
    assert "skills.include_instructions=false" in config
    assert not any(c.startswith(("shell_environment_policy", "web_search")) for c in config)
    assert "allow_login_shell=false" in config
    assert f'projects={{{json.dumps(str(tmp_path))}={{trust_level="untrusted"}}}}' in config
    assert args[-1] == "-"


@pytest.mark.parametrize(
    "output,match",
    [
        ("broken\n", "Invalid JSON"),
        ("[]\n", "Invalid Codex event"),
        (answer(), "complete review"),
        (event("turn.completed"), "complete review"),
        (
            answer({"summary": "Missing findings"}) + event("turn.completed"),
            "invalid review result",
        ),
        (event("turn.failed", error={"message": "Service failed"}), "Service failed"),
    ],
)
def test_bad_output_fails_closed(tmp_path, fake_cli, output, match):
    fake_cli(f"print({output!r})")
    with pytest.raises(codex.CodexError, match=match):
        codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path)


def test_nonzero_exit_preserves_diagnostics(tmp_path, fake_cli):
    fake_cli("import sys; print('not signed in', file=sys.stderr); sys.exit(3)")
    with pytest.raises(codex.CodexError, match="code 3: not signed in"):
        codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path)


@pytest.mark.parametrize("model", ["gpt-6-astra", "opus"])
def test_cancel_stops_a_silent_process(tmp_path, fake_cli, model):
    fake_cli("import time; time.sleep(60)")
    cancel = threading.Event()
    timer = threading.Timer(0.2, cancel.set)
    timer.start()
    try:
        with pytest.raises(codex.Cancelled):
            codex.run(tmp_path, "prompt", lambda _: None, cancel, model, work=tmp_path)
    finally:
        timer.cancel()


def test_timeout_stops_a_silent_process(tmp_path, fake_cli, monkeypatch):
    fake_cli("import time; time.sleep(60)")
    monkeypatch.setattr(codex, "TIMEOUT", 0.1)
    with pytest.raises(codex.TaskError, match="timed out"):
        codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path)


def test_large_stderr_does_not_block_stdout(tmp_path, fake_cli):
    output = event("thread.started", thread_id=SESSION) + answer() + event("turn.completed")
    fake_cli(f"import sys; sys.stderr.write('x' * 200000); print({output!r})")
    assert codex.run(
        tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path
    ) == RESULT | {"session_id": SESSION}


def test_exit_does_not_wait_for_a_command_that_holds_stdout(tmp_path, fake_cli, monkeypatch):
    output = event("thread.started", thread_id=SESSION) + answer() + event("turn.completed")
    pid = tmp_path / "pid"
    fake_cli(
        "import subprocess, sys;"
        f"print({output!r}, flush=True);"
        f"open({str(pid)!r}, 'w').write(str(subprocess.Popen(['sleep', '30']).pid))"
    )
    monkeypatch.setattr(codex, "EXIT_GRACE", 0.2)
    monkeypatch.setattr(codex, "TIMEOUT", 10)
    start = time.monotonic()
    assert codex.run(
        tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path
    ) == RESULT | {"session_id": SESSION}
    assert time.monotonic() - start < 5
    # The stop of the process group also stops the command.
    with pytest.raises(ProcessLookupError):
        for _ in range(50):
            os.kill(int(pid.read_text()), 0)
            time.sleep(0.1)


def test_timeout_after_exit_reports_the_timeout(tmp_path, fake_cli, monkeypatch):
    # On macOS, the stop of a group whose leader has exited can give EPERM.
    fake_cli("import subprocess; print(flush=True); subprocess.Popen(['sleep', '30'])")
    monkeypatch.setattr(codex, "EXIT_GRACE", 60)
    monkeypatch.setattr(codex, "TIMEOUT", 1)
    with pytest.raises(codex.TaskError, match="timed out"):
        codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path)


def test_output_limit_fails_without_truncating_result(tmp_path, fake_cli, monkeypatch):
    fake_cli("print('x' * 1000)")
    monkeypatch.setattr(codex, "MAX_OUTPUT_BYTES", 100)
    with pytest.raises(codex.TaskError, match="size limit"):
        codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), work=tmp_path)


def test_already_cancelled_does_not_start_process(tmp_path, fake_cli):
    calls = fake_cli("raise AssertionError('Must not run')")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(codex.Cancelled):
        codex.run(tmp_path, "prompt", lambda _: None, cancel, work=tmp_path)
    assert not calls


@pytest.mark.parametrize("model", ["gpt-6-astra", "gpt-6-sol"])
def test_explicit_model_and_effort(tmp_path, model):
    args = codex._command(tmp_path, tmp_path / "schema.json", model, "high")
    assert args[args.index("--model") + 1] == model
    assert 'model_reasoning_effort="high"' in args


@pytest.mark.parametrize("model", ["opus", "fable"])
def test_claude_command_has_full_access(tmp_path, model):
    args = codex._command(tmp_path, tmp_path / "schema.json", model, "high")
    assert args[0] == "claude"
    assert "--no-session-persistence" not in args
    assert args[args.index("--model") + 1] == model
    assert args[args.index("--effort") + 1] == "high"
    assert args[args.index("--permission-mode") + 1] == "auto"
    assert args[args.index("--permission-prompts") + 1] == "none"
    assert {"--safe-mode", "--strict-mcp-config"} <= set(args)
    assert not {"--restricted", "--settings", "--tools", "--allowedTools"} & set(args)
    assert json.loads(args[args.index("--json-schema") + 1]) == codex.SCHEMA


@pytest.mark.parametrize("model", ["gpt-6-astra", "opus"])
def test_builds_use_the_target_directory(tmp_path, fake_cli, model):
    output = (
        event("result", subtype="success", session_id=SESSION, structured_output=RESULT)
        if model == "opus"
        else event("thread.started", thread_id=SESSION) + answer() + event("turn.completed")
    )
    calls = fake_cli(f"print({output!r})")
    work = tmp_path / "work"
    codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), model, work=work)
    assert calls[0][1]["env"]["CARGO_TARGET_DIR"] == str(work / "target")


def test_claude_gets_the_personal_claude_md(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert "--append-system-prompt" not in codex._command(tmp_path, tmp_path / "s.json", "opus")
    (tmp_path / "CLAUDE.md").write_text("Use jj.")
    args = codex._command(tmp_path, tmp_path / "s.json", "opus")
    assert args[args.index("--append-system-prompt") + 1] == codex.PERSONAL_HEAD + "Use jj."
    assert codex.PERSONAL_HEAD.startswith("Personal guidance of the user.")
    assert "--append-system-prompt" not in codex._command(tmp_path, tmp_path / "s.json")


@pytest.mark.parametrize("model", ["opus", "fable"])
def test_claude_result_and_public_stream(tmp_path, fake_cli, model):
    output = (
        event("system", subtype="init", session_id=SESSION)
        + event(
            "assistant",
            message={
                "content": [
                    {"type": "thinking", "thinking": "PRIVATE"},
                    {"type": "text", "text": "Checking the supplied diff."},
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "id": "cmd",
                        "input": {"command": "git diff base HEAD"},
                    },
                    {
                        "type": "tool_use",
                        "name": "Read",
                        "id": "r",
                        "input": {"file_path": "a.txt"},
                    },
                ]
            },
        )
        + event(
            "user",
            message={
                "content": [
                    {"type": "tool_result", "tool_use_id": "cmd", "content": "diff output"},
                    {"type": "tool_result", "tool_use_id": "r", "content": "file content"},
                ]
            },
        )
        + event("result", subtype="success", structured_output=RESULT, session_id=SESSION)
    )
    calls = fake_cli(f"print({output!r})")
    messages = []
    assert codex.run(
        tmp_path, "diff", messages.append, threading.Event(), model, "low", work=tmp_path
    ) == RESULT | {"session_id": SESSION}
    assert calls[0][0][0] == "claude"
    assert calls[0][1]["cwd"] == tmp_path
    assert any(m["text"] == 'Read {"file_path": "a.txt"}\nfile content' for m in messages)
    assert {"kind": "assistant", "text": "Checking the supplied diff."} in messages
    assert {
        "kind": "tool",
        "title": "Command",
        "text": "git diff base HEAD\ndiff output",
    } in messages
    assert "PRIVATE" not in json.dumps(messages)


@pytest.mark.parametrize(
    "output,match",
    [
        (event("result", subtype="error_max_turns", is_error=True), "Claude review failed"),
        (event("result", subtype="success"), "structured review"),
        (event("result", subtype="success", structured_output={}), "invalid review result"),
        (event("assistant", message={"content": "bad"}), "Invalid Claude message"),
        (event("system", subtype="init"), "complete review"),
    ],
)
def test_claude_bad_output_fails_closed(tmp_path, fake_cli, output, match):
    fake_cli(f"print({output!r})")
    with pytest.raises(codex.CodexError, match=match):
        codex.run(tmp_path, "prompt", lambda _: None, threading.Event(), "opus", work=tmp_path)


@pytest.mark.parametrize("model", ["gpt-6-astra", "gpt-6-sol", "opus", "fable"])
def test_resume_explicit_session(tmp_path, fake_cli, model):
    claude = model in codex.CLAUDE_MODELS
    output = (
        event("result", subtype="success", session_id=SESSION, structured_output=RESULT)
        if claude
        else event("thread.started", thread_id=SESSION) + answer() + event("turn.completed")
    )
    calls = fake_cli(f"print({output!r})")
    result = codex.run(
        tmp_path,
        "follow-up",
        lambda _: None,
        threading.Event(),
        model,
        "medium",
        SESSION,
        work=tmp_path,
    )
    assert result["session_id"] == SESSION
    args = calls[0][0]
    assert args[args.index("--resume" if claude else "resume") + 1] == SESSION
    assert "--last" not in args
    with pytest.raises(codex.CodexError, match="did not resume"):
        codex.run(
            tmp_path,
            "follow-up",
            lambda _: None,
            threading.Event(),
            model,
            "medium",
            "00000000-0000-0000-0000-000000000000",
            work=tmp_path,
        )


@pytest.mark.parametrize("model", ["gpt-6-astra", "opus"])
def test_draft_schema_for_native_session(tmp_path, fake_cli, model):
    from pr_triage.agent import DRAFT_SCHEMA

    result = {"drafts": [{"finding": 2, "body": "Please handle empty input."}]}
    if model == "opus":
        output = event("result", subtype="success", session_id=SESSION, structured_output=result)
    else:
        output = (
            event("thread.started", thread_id=SESSION) + answer(result) + event("turn.completed")
        )
    calls = fake_cli(f"print({output!r})")
    assert codex.run(
        tmp_path,
        "draft",
        lambda _: None,
        threading.Event(),
        model,
        session_id=SESSION,
        output_schema=DRAFT_SCHEMA,
        work=tmp_path,
    ) == result | {"session_id": SESSION}
    args = calls[0][0]
    if model == "opus":
        assert json.loads(args[args.index("--json-schema") + 1]) == DRAFT_SCHEMA
    else:
        assert args[-3:] == ["resume", SESSION, "-"]


PASS_OUTPUT = {"need": "review"}
PASS_SCHEMA = {"type": "object"}


def init(tools=("StructuredOutput",), servers=()):
    return event("system", subtype="init", tools=list(tools), mcp_servers=list(servers))


def pass_result(**fields):
    return event(
        "result",
        subtype="success",
        structured_output=PASS_OUTPUT,
        session_id=SESSION,
        usage={"input_tokens": 5, "output_tokens": 7, "service_tier": "standard"},
        modelUsage={"claude-sonnet-5-5": {}},
        **fields,
    )


def test_assess_runs_claude_with_no_tools_in_an_empty_directory(fake_cli, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/config")
    output = init() + pass_result(total_cost_usd=0.5, duration_ms=1200)
    script = (
        "import json, os, sys\n"
        "assert os.listdir('.') == []\n"
        "assert json.load(sys.stdin) == {'pr': {'number': 1}}\n"
        f"print({output!r})"
    )
    calls = fake_cli(script)
    started = []
    raw, usage, model, cost, duration = codex.assess(
        "rules",
        {"pr": {"number": 1}},
        PASS_SCHEMA,
        "claude-sonnet-5-5",
        "medium",
        threading.Event(),
        lambda: started.append(True),
    )
    assert raw == PASS_OUTPUT and cost == 0.5 and duration == 1200 and started == [True]
    assert usage == {"input_tokens": 5, "output_tokens": 7}
    assert model == "claude-sonnet-5-5"
    args, kwargs = calls[0]
    assert args[args.index("--system-prompt") + 1] == "rules"
    assert args[args.index("--tools") + 1] == ""
    assert json.loads(args[args.index("--json-schema") + 1]) == PASS_SCHEMA
    assert {
        "--strict-mcp-config",
        "--safe-mode",
        "--restricted",
        "--no-session-persistence",
    } <= set(args)
    assert "--mcp-config" not in args and "--settings" not in args
    assert set(kwargs["env"]) <= set(codex.ASSESS_ENV)
    assert kwargs["env"]["CLAUDE_CONFIG_DIR"] == "/config"


@pytest.mark.parametrize(
    "output,match",
    [
        (init(tools=["StructuredOutput", "Bash"]) + pass_result(), "tools"),
        (init(servers=[{"name": "github"}]) + pass_result(), "MCP"),
        (pass_result(), "no init"),
        (
            init()
            + event("assistant", message={"content": [{"type": "tool_use", "name": "Read"}]})
            + pass_result(),
            "tool Read",
        ),
        (
            init() + event("result", subtype="success", is_error=True, result="Not logged in"),
            "Not logged in",
        ),
    ],
)
def test_assess_refuses_tools_and_cli_errors(fake_cli, output, match):
    fake_cli(f"print({output!r})")
    with pytest.raises(codex.CodexError, match=match) as error:
        codex.assess("s", {}, PASS_SCHEMA, "m", "medium", threading.Event())
    assert not isinstance(error.value, codex.TaskError)


@pytest.mark.parametrize(
    "output",
    [
        init() + event("result", subtype="error_max_turns", is_error=True),
        init() + event("result", subtype="success", is_error=True, result="Prompt is too long"),
    ],
)
def test_assess_task_errors(fake_cli, output):
    fake_cli(f"print({output!r})")
    with pytest.raises(codex.TaskError, match="failed"):
        codex.assess("s", {}, PASS_SCHEMA, "m", "medium", threading.Event())


def test_a_review_waits_for_a_model_slot_and_can_cancel(tmp_path, monkeypatch):
    monkeypatch.setattr(codex, "SLOTS", threading.BoundedSemaphore(1))
    monkeypatch.setattr(codex.subprocess, "Popen", lambda *a, **k: pytest.fail("no slot"))
    messages, cancel = [], threading.Event()
    failure = []

    def review():
        try:
            codex.run(tmp_path, "prompt", messages.append, cancel, work=tmp_path)
        except codex.Cancelled as e:
            failure.append(e)

    with codex.SLOTS:
        worker = threading.Thread(target=review)
        worker.start()
        deadline = time.monotonic() + 5
        while not messages and time.monotonic() < deadline:
            time.sleep(0.01)
        assert messages == [{"kind": "status", "text": "Waiting for a model slot"}]
        cancel.set()
        worker.join(5)
    assert failure
