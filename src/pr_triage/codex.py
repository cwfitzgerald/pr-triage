"""Run review models with read-only tools and retain their public output.

Also run the triage pass: one Claude process for each PR, with no tools.
"""

import contextlib
import json
import os
import selectors
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

import jsonschema

# On macOS /usr/bin/git calls xcrun, which needs a writable cache.
SHELL_PATH = (
    "/Library/Developer/CommandLineTools/usr/bin:/Applications/Xcode.app/Contents/Developer/usr/bin:"
    "/usr/bin:/bin:/usr/sbin:/sbin"
)
CLAUDE_MODELS = ("opus", "fable")
TIMEOUT = 20 * 60
# A command that the CLI starts can keep its pipes open after the CLI exits.
EXIT_GRACE = 2
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
# Credentials that sandboxed commands must not read. The keychain holds the git token of github.com.
SECRETS = (
    "~/.ssh",
    "~/.config/gh",
    "~/.config/op",
    "~/.codex/auth.json",
    "~/.aws",
    "~/.cargo/credentials.toml",
    "~/.docker/config.json",
    "~/Library/Keychains",
)
ASSESS_TIMEOUT = 5 * 60
# The environment of a pass process: the variables that the CLI login needs, and no tokens.
ASSESS_ENV = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "TMPDIR", "CLAUDE_CONFIG_DIR")
# The model processes that run at the same time in this process. `configure` sets the size.
SLOTS = threading.BoundedSemaphore(2)
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "findings"],
    "properties": {
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "text", "path", "line", "severity"],
                "properties": {
                    "title": {"type": "string"},
                    "text": {"type": "string"},
                    "path": {"type": ["string", "null"]},
                    "line": {"type": ["integer", "null"], "minimum": 1},
                    "severity": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                    },
                },
            },
        },
    },
}


class CodexError(RuntimeError):
    """The review process failed or its response was invalid."""


class Cancelled(CodexError):
    """The caller cancelled the review."""


class TaskError(CodexError):
    """The process failed on this input, such as by a timeout. The CLI itself works."""


# The line before the text of the user's `CLAUDE.md` in the system prompt.
PERSONAL_HEAD = (
    "Personal guidance of the user. Apply it only where it fits a read-only review;"
    " the review rules come first.\n\n"
)


def _personal() -> list[str]:
    """Flags that give Claude the user's own `CLAUDE.md`, which `--safe-mode` does not load."""
    path = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "CLAUDE.md"
    try:
        return ["--append-system-prompt", PERSONAL_HEAD + path.read_text()]
    except OSError:
        return []


def _command(
    checkout: Path,
    schema: Path,
    model: str = "gpt-6-astra",
    effort: str = "medium",
    session_id: str | None = None,
    output_schema: dict | None = None,
) -> list[str]:
    if model in CLAUDE_MODELS:
        settings = {
            "disableAllHooks": True,
            "sandbox": {
                "enabled": True,
                "failIfUnavailable": True,
                "allowUnsandboxedCommands": False,
                # Claude uses // for an absolute path.
                "filesystem": {"denyWrite": ["/" + str(checkout)], "denyRead": list(SECRETS)},
                # Without strictAllowlist, auto mode approves the domains that the model asks for.
                "network": {"allowedDomains": [], "strictAllowlist": True},
            },
        }
        return [
            "claude",
            "--print",
            "--model",
            model,
            "--effort",
            effort,
            "--output-format",
            "stream-json",
            "--verbose",
            "--json-schema",
            json.dumps(output_schema or SCHEMA),
            "--safe-mode",
            "--restricted",
            "--settings",
            json.dumps(settings),
            "--strict-mcp-config",
            *_personal(),
            *(["--resume", session_id] if session_id else []),
            "--permission-mode",
            "auto",
            "--permission-prompts",
            "none",
            "--tools",
            "Bash,Read,Grep,Glob",
            "--allowedTools",
            "Read",
            "Grep",
            "Glob",
            "Bash(git diff *)",
            "Bash(git show *)",
            "Bash(git grep *)",
            "Bash(git ls-tree *)",
        ]
    config = [
        f"model_reasoning_effort={json.dumps(effort)}",
        'approval_policy="never"',
        'web_search="disabled"',
        "orchestrator.mcp.enabled=false",
        "apps._default.enabled=false",
        "cloud.skills.enabled=false",
        "skills.bundled.enabled=false",
        "skills.include_instructions=false",
        "agents.enabled=false",
        "project_doc_max_bytes=0",
        "allow_login_shell=false",
        'shell_environment_policy.inherit="none"',
        f'shell_environment_policy.set={{PATH="{SHELL_PATH}"}}',
        "hide_agent_reasoning=true",
        "show_raw_agent_reasoning=false",
        # Codex splits a dotted key at each dot, also in quotes, so the path goes in a table.
        f'projects={{{json.dumps(str(checkout))}={{trust_level="untrusted"}}}}',
    ]
    disabled = [
        "plugins",
        "apps",
        "hooks",
        "plugin_hooks",
        "memories",
        "multi_agent",
        "multi_agent_v2",
        "request_permissions_tool",
        "image_generation",
        "shell_snapshot",
    ]
    return [
        "codex",
        "exec",
        "--model",
        model,
        "--json",
        "--ignore-user-config",
        "--ignore-rules",
        "--strict-config",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--color",
        "never",
        "--cd",
        str(checkout),
        "--output-schema",
        str(schema),
        *(arg for setting in config for arg in ("-c", setting)),
        *(arg for feature in disabled for arg in ("--disable", feature)),
        *(["resume", session_id] if session_id else []),
        "-",
    ]


def _event(event: dict, emit: Callable[[dict], None]) -> str | None:
    """Emit public event fields and return complete assistant messages."""
    kind = event.get("type")
    if kind in ("error", "turn.failed"):
        error = event.get("error", {})
        raise CodexError(event.get("message") or error.get("message") or "Codex turn failed")
    if kind in ("thread.started", "turn.started", "turn.completed"):
        emit({"kind": "status", "text": kind.replace(".", " ")})
    item = event.get("item", {})
    if not isinstance(item, dict):
        raise CodexError("Invalid Codex item")
    item_kind = item.get("type")
    if kind == "item.completed" and item_kind == "agent_message":
        text = item.get("text")
        if not isinstance(text, str):
            raise CodexError("Invalid Codex assistant message")
        emit({"kind": "assistant", "text": text})
        return text
    if kind in ("item.started", "item.updated", "item.completed"):
        if item_kind == "command_execution" and kind == "item.completed":
            parts = [item.get("command", ""), item.get("aggregated_output", "")]
            if item.get("exit_code") is not None:
                parts.append(f"Exit code: {item['exit_code']}")
            emit({"kind": "tool", "title": "Command", "text": "\n".join(parts)})
        elif item_kind == "todo_list":
            text = "\n".join(
                f"{'[x]' if step.get('completed') else '[ ]'} {step['text']}"
                for step in item.get("items", [])
            )
            emit({"kind": "status", "text": text})
        elif item_kind == "error":
            emit({"kind": "status", "text": item.get("message", "Codex tool error")})
    return None


def _claude_event(event: dict, emit: Callable[[dict], None], commands: dict) -> str | None:
    """Emit text and tool records without exposing thinking blocks."""
    kind = event.get("type")
    if kind == "result":
        if event.get("is_error") or event.get("subtype") != "success":
            detail = " ".join(str(event.get(k)) for k in ("errors", "result") if event.get(k))
            # An error result with the subtype `success`, such as a lost login, is a CLI error. A
            # prompt that is too long is not.
            task = event.get("subtype") != "success" or "prompt is too long" in detail.lower()
            raise (TaskError if task else CodexError)("Claude review failed: " + detail)
        result = event.get("structured_output")
        if result is None:
            raise TaskError("Claude did not return a structured review")
        text = json.dumps(result)
        emit({"kind": "assistant", "text": text})
        return text
    if kind == "system" and event.get("subtype") == "init":
        emit({"kind": "status", "text": "Claude review started"})
    if kind in ("assistant", "user"):
        message = event.get("message", {})
        if not isinstance(message, dict) or not isinstance(message.get("content"), list):
            raise CodexError("Invalid Claude message")
        for block in message["content"]:
            if not isinstance(block, dict):
                raise CodexError("Invalid Claude content block")
            if block.get("type") == "text" and kind == "assistant":
                emit({"kind": "assistant", "text": str(block.get("text", ""))})
            elif block.get("type") == "tool_use" and block.get("name") != "StructuredOutput":
                name, args = block["name"], block["input"]
                commands[block["id"]] = (
                    args["command"] if name == "Bash" else f"{name} {json.dumps(args)}"
                )
            elif block.get("type") == "tool_result":
                command = commands.pop(block.get("tool_use_id"), None)
                if command:
                    content = block.get("content", "")
                    text = content if isinstance(content, str) else json.dumps(content)
                    emit({"kind": "tool", "title": "Command", "text": f"{command}\n{text}"})
    return None


def configure(model_processes: int) -> None:
    """Set the count of model processes that can run at the same time."""
    global SLOTS
    SLOTS = threading.BoundedSemaphore(model_processes)


def _quiet(message: dict) -> None:
    """Drop a status message."""


@contextlib.contextmanager
def _slot(cancel: threading.Event, emit: Callable[[dict], None]):
    """Hold a model slot. Wait for a free one until `cancel` is set."""
    slots = SLOTS
    if not slots.acquire(blocking=False):
        emit({"kind": "status", "text": "Waiting for a model slot"})
        while not slots.acquire(timeout=0.1):
            if cancel.is_set():
                raise Cancelled("Cancelled")
    try:
        yield
    finally:
        slots.release()


def _stop(process: subprocess.Popen) -> None:
    """Stop the process group, including commands that still hold its pipes open."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=2)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run(
    checkout: Path,
    prompt: str,
    emit: Callable[[dict], None],
    cancel: threading.Event,
    model: str = "gpt-6-astra",
    effort: str = "medium",
    session_id: str | None = None,
    output_schema: dict | None = None,
) -> dict:
    """Review the PR in its workspace.

    Each CLI uses its own sandbox and authentication. Both can read outside the repository.
    """
    if cancel.is_set():
        raise Cancelled("Review cancelled")
    with _slot(cancel, emit), tempfile.TemporaryDirectory(prefix="triage-codex-") as directory:
        schema = Path(directory) / "schema.json"
        schema.write_text(json.dumps(output_schema or SCHEMA))
        # The CLIs get no GitHub tokens in the environment. Their own logins use other variables.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_"))}
        env["PATH"] = SHELL_PATH + os.pathsep + os.environ["PATH"]
        with tempfile.TemporaryFile() as stdin:
            stdin.write(prompt.encode())
            stdin.seek(0)
            process = subprocess.Popen(
                _command(checkout.resolve(), schema, model, effort, session_id, output_schema),
                cwd=checkout if model in CLAUDE_MODELS else directory,
                env=env,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                claude = model in CLAUDE_MODELS
                return _read(process, emit, cancel, claude, session_id, output_schema, TIMEOUT)
            finally:
                _stop(process)
                process.stdout.close()
                process.stderr.close()


def _read(
    process: subprocess.Popen,
    emit: Callable[[dict], None],
    cancel: threading.Event,
    claude: bool,
    expected_session: str | None,
    output_schema: dict | None,
    timeout: float,
    check: Callable[[dict], None] = lambda event: None,
) -> dict:
    """Read the events of the CLI and return its result. `check` sees each event first."""
    provider = "Claude" if claude else "Codex"
    commands = {}
    deadline = time.monotonic() + timeout
    buffer = b""
    stderr = b""
    total = 0
    session_id = None
    final = None
    completed = False
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        selector.register(process.stderr, selectors.EVENT_READ)
        exited = None
        while selector.get_map() or process.poll() is None:
            if cancel.is_set():
                raise Cancelled("Review cancelled")
            if time.monotonic() >= deadline:
                raise TaskError(f"{provider} process timed out")
            if exited is None and process.poll() is not None:
                exited = time.monotonic()
            ready = selector.select(timeout=0.1)
            if not ready and exited is not None and time.monotonic() >= exited + EXIT_GRACE:
                break
            for key, _ in ready:
                data = os.read(key.fd, 65536)
                total += len(data)
                if total > MAX_OUTPUT_BYTES:
                    raise TaskError(f"{provider} output exceeded the size limit")
                if key.fileobj is process.stderr:
                    stderr = (stderr + data)[-16000:]
                else:
                    buffer += data
                    if not data and buffer and not buffer.endswith(b"\n"):
                        buffer += b"\n"
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            event = json.loads(line)
                        except (ValueError, UnicodeDecodeError) as error:
                            raise CodexError(f"Invalid JSON from {provider}") from error
                        if not isinstance(event, dict):
                            raise CodexError(f"Invalid {provider} event")
                        check(event)
                        kind = event.get("type")
                        if claude:
                            text = _claude_event(event, emit, commands)
                            if kind == "result":
                                session_id = event.get("session_id")
                        else:
                            text = _event(event, emit)
                            if kind == "thread.started":
                                session_id = event.get("thread_id")
                        if text is not None:
                            final = text
                        completed |= event.get("type") == ("result" if claude else "turn.completed")
                if not data:
                    selector.unregister(key.fileobj)
    if process.wait() != 0:
        detail = stderr.decode(errors="replace").strip()
        raise CodexError(f"{provider} exited with code {process.returncode}: {detail}")
    if not completed or final is None:
        raise CodexError(f"{provider} did not return a complete review")
    try:
        result = json.loads(final)
        jsonschema.validate(result, output_schema or SCHEMA)
    except (ValueError, jsonschema.ValidationError) as error:
        raise CodexError(f"{provider} returned an invalid review result") from error
    try:
        session_id = str(UUID(str(session_id)))
    except ValueError as exc:
        raise CodexError(f"{provider} did not return a valid session ID") from exc
    if expected_session and session_id != expected_session:
        raise CodexError(f"{provider} did not resume this review. Start a new review.")
    return result | {"session_id": session_id}


def _assess_command(system: str, schema: dict, model: str, effort: str) -> list[str]:
    """The `claude -p` command of the triage pass: no tools, MCP servers, settings or session."""
    return [
        "claude",
        "--print",
        "--model",
        model,
        "--effort",
        effort,
        "--output-format",
        "stream-json",
        "--verbose",
        "--json-schema",
        json.dumps(schema),
        "--system-prompt",
        system,
        "--tools",
        "",
        "--strict-mcp-config",
        "--safe-mode",
        "--restricted",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
    ]


def _isolated(event: dict, seen: dict) -> None:
    """Raise if the CLI offers a tool other than `StructuredOutput` or an MCP server, or calls one.

    Keep the `init` and `result` events in `seen`.
    """
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "init":
        tools, servers = event.get("tools"), event.get("mcp_servers")
        if tools != ["StructuredOutput"] or servers:
            raise CodexError(f"Claude started with tools {tools} and MCP servers {servers}")
        seen["init"] = event
    elif kind == "assistant":
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        for block in blocks if isinstance(blocks, list) else []:
            tool = block.get("name") if isinstance(block, dict) else None
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and tool != "StructuredOutput"
            ):
                raise CodexError(f"Claude called the tool {tool}")
    elif kind == "result":
        if "init" not in seen:
            raise CodexError("Claude gave no init event")
        seen["result"] = event


def assess(
    system: str, document: dict, schema: dict, model: str, effort: str, cancel: threading.Event
) -> tuple[object, dict, str]:
    """Run one triage pass process on `document`. Return `(raw, usage, model_used)`.

    `raw` is the structured output, which the caller validates. The process runs in an empty
    directory with the environment `ASSESS_ENV`. Raise `CodexError` if the CLI fails, and
    `TaskError` if it fails only on this input.
    """
    if cancel.is_set():
        raise Cancelled("Assessment cancelled")
    seen = {}
    env = {k: os.environ[k] for k in ASSESS_ENV if k in os.environ}
    with (
        _slot(cancel, _quiet),
        tempfile.TemporaryDirectory(prefix="triage-pass-") as directory,
        tempfile.TemporaryFile() as stdin,
    ):
        stdin.write(json.dumps(document, ensure_ascii=False).encode())
        stdin.seek(0)
        process = subprocess.Popen(
            _assess_command(system, schema, model, effort),
            cwd=directory,
            env=env,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            _read(
                process,
                _quiet,
                cancel,
                True,
                None,
                {"type": "object"},
                ASSESS_TIMEOUT,
                lambda event: _isolated(event, seen),
            )
        finally:
            _stop(process)
            process.stdout.close()
            process.stderr.close()
    result = seen["result"]
    usage = {k: v for k, v in result.get("usage", {}).items() if isinstance(v, int)}
    return result["structured_output"], usage, next(iter(result.get("modelUsage") or {}), model)
