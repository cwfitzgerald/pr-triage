"""Run review models with read-only tools and retain their public output."""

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
            raise CodexError("Claude review failed: " + str(event.get("errors", [])))
        result = event.get("structured_output")
        if result is None:
            raise CodexError("Claude did not return a structured review")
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
    with tempfile.TemporaryDirectory(prefix="triage-codex-") as directory:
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
                return _read(process, emit, cancel, model, session_id, output_schema)
            finally:
                _stop(process)
                process.stdout.close()
                process.stderr.close()


def _read(
    process: subprocess.Popen,
    emit: Callable[[dict], None],
    cancel: threading.Event,
    model: str,
    expected_session: str | None,
    output_schema: dict | None = None,
) -> dict:
    provider = "Claude" if model in CLAUDE_MODELS else "Codex"
    commands = {}
    deadline = time.monotonic() + TIMEOUT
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
                raise CodexError(f"{provider} review timed out")
            if exited is None and process.poll() is not None:
                exited = time.monotonic()
            ready = selector.select(timeout=0.1)
            if not ready and exited is not None and time.monotonic() >= exited + EXIT_GRACE:
                break
            for key, _ in ready:
                data = os.read(key.fd, 65536)
                total += len(data)
                if total > MAX_OUTPUT_BYTES:
                    raise CodexError(f"{provider} output exceeded the size limit")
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
                        kind = event.get("type")
                        if model in CLAUDE_MODELS:
                            text = _claude_event(event, emit, commands)
                            if kind == "result":
                                session_id = event.get("session_id")
                        else:
                            text = _event(event, emit)
                            if kind == "thread.started":
                                session_id = event.get("thread_id")
                        if text is not None:
                            final = text
                        completed |= event.get("type") == (
                            "result" if model in CLAUDE_MODELS else "turn.completed"
                        )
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
