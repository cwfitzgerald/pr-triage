"""HTTP server: the JSON API and the static files of `web/`."""

import functools
import gzip
import json
import re
import subprocess
import threading
import time
import traceback
from collections.abc import Sequence
from contextlib import asynccontextmanager, suppress

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import (
    agent,
    assess,
    assign,
    codex,
    db,
    diff,
    github,
    panel,
    review,
    store,
    sync,
    triage_pass,
)
from .config import Config


class NoCacheStatic(StaticFiles):
    """Static files that the browser revalidates at each load."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class BadRequest(Exception):
    """A request that the API rejects with `status` and a JSON error message."""

    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


async def json_body(request: Request):
    """Return the JSON body. Reject another Content-Type with 415 and invalid JSON with 400."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise BadRequest(415, "Content-Type must be application/json")
    try:
        return json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise BadRequest(400, f"invalid JSON: {e}") from e


async def bad_request(request: Request, exc: BadRequest) -> JSONResponse:
    return JSONResponse({"error": exc.message}, status_code=exc.status)


def error_text(e: BaseException) -> str:
    """Return the type and the first line of an error. httpx adds a line with a help URL."""
    first_line = str(e).partition("\n")[0]
    return f"{type(e).__name__}: {first_line}"


def git_error(e: subprocess.CalledProcessError) -> str:
    """Return the error text of a failed git command."""
    stderr = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else e.stderr
    return (stderr or "").strip() or str(e)


ASSIGNEE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["login", "assigned"],
    "properties": {
        # The form of a GitHub login.
        "login": {"type": "string", "pattern": "^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$"},
        "assigned": {"type": "boolean"},
    },
}


# The bodies of the review writes, by the last part of the path.
_ID = {"type": "string", "minLength": 1, "maxLength": 200}
_BODY = {"type": "string", "minLength": 1, "maxLength": 65536}
_TITLE = {"type": "string", "minLength": 1, "maxLength": 1024}
_SIDE = {"enum": ["LEFT", "RIGHT"]}
_LINE = {"type": "integer", "minimum": 1}


def _object(required: list[str], **properties) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


DRAFT_SCHEMA = _object(
    ["key", "draft"], key={"type": "string", "minLength": 1}, draft={"type": ["object", "null"]}
)
IMPORT_SCHEMA = _object(
    ["drafts"], drafts={"type": "object", "additionalProperties": {"type": "object"}}
)
# The key of a draft in the browser store of an earlier version: `<slug>#<number>:<editor key>`.
LEGACY_DRAFT = re.compile(r"([^#]+)#(\d+):((ai|agent):(\d+)((?::.*)?)|.+)", re.S)
ASSESS_SCHEMA = _object(
    [],
    slug={"type": "string"},
    numbers={"type": "array", "items": _LINE},
    stale={
        "type": "array",
        "items": {"enum": list(db.STALE)},
        "minItems": 1,
        "uniqueItems": True,
    },
    all={"type": "boolean"},
    exclude={
        "type": "array",
        "items": _object(["slug", "number"], slug={"type": "string"}, number=_LINE),
    },
)
_HEAD = {"type": "string", "pattern": "^[0-9a-f]{40,64}$"}
AGENT_SCHEMA = _object(
    ["action", "head", "merge_base", "turn"],
    action={"enum": ["start", "reply", "ask", "draft", "cancel", "delete"]},
    head=_HEAD,
    merge_base=_HEAD,
    message={"type": "string", "maxLength": 65536},
    threads={
        "type": "array",
        "maxItems": 100,
        "items": _object(
            ["id", "label", "text", "question"],
            id={"type": "string", "pattern": r"\S", "maxLength": 1024},
            label={"type": "string", "maxLength": 4096},
            text={"type": "string", "maxLength": 65536},
            question={"type": "string", "maxLength": 65536},
            thread={"type": "string", "maxLength": 1024},
            target={"type": "object"},
        ),
    },
    turn={"type": ["integer", "null"], "minimum": 1},
    review_id={"type": "integer", "minimum": 1},
    finding_numbers={
        "type": "array",
        "minItems": 1,
        "uniqueItems": True,
        "items": {"type": "integer", "minimum": 1},
    },
    model={"enum": list(agent.MODELS)},
    effort={"enum": ["low", "medium", "high", "xhigh", "max"]},
)

# The pending review that the UI showed, as `discussion.pending` gives it.
_PENDING = {
    "oneOf": [
        {"type": "null"},
        _object(
            ["id", "comments", "snapshot"],
            id=_ID,
            comments={"type": "integer", "minimum": 0},
            snapshot={"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"},
        ),
    ]
}


REVIEW_SCHEMAS = {
    "thread": _object(
        ["head", "base", "path", "line", "side", "body"],
        base=_HEAD,
        head=_HEAD,
        path={"type": "string", "minLength": 1},
        line=_LINE,
        side=_SIDE,
        start_line=_LINE,
        start_side=_SIDE,
        body=_BODY,
    )
    | {"dependentRequired": {"start_line": ["start_side"], "start_side": ["start_line"]}},
    "reply": _object(["thread", "body"], thread=_ID, body=_BODY),
    "edit": _object(["id", "base", "body"], id=_ID, base={"type": "string"}, body=_BODY),
    "title": _object(["base", "title"], base={"type": "string"}, title=_TITLE),
    "delete": _object(["comment"], comment=_ID),
    "discard": _object(["pending"], pending=_PENDING),
    "submit": _object(
        ["event", "body", "head", "pending"],
        event={"enum": ["COMMENT", "APPROVE", "REQUEST_CHANGES"]},
        body={"type": "string", "maxLength": 65536},
        head=_HEAD,
        pending=_PENDING,
        queue={"type": "boolean"},
    ),
    "queue": _object(["head"], head=_HEAD),
    "comment": _object(["body"], body=_BODY),
    "close": _object(["body"], body={"type": "string", "maxLength": 65536}),
    "draft": _object([]),
    "ready": _object([]),
    "react": _object(
        ["subject", "content", "on"],
        subject=_ID,
        content={"enum": review.CONTENTS},
        on={"type": "boolean"},
    ),
}

REVIEW_SCHEMAS["inline"] = {"oneOf": [REVIEW_SCHEMAS["thread"], REVIEW_SCHEMAS["reply"]]}


class Syncer:
    """Runs one sync and one triage pass at a time in background threads, and keeps their
    progress for `/api/meta`.

    A sync reads the facts of all repositories from GitHub, then runs the git steps. With `warm`,
    each sync then fills the panel store for the open PRs. A refresh of one PR runs only while no
    sync runs, and a sync waits for the refreshes that run. With a store, a cycle runs before and
    after each sync, and each 60 s. `turns_lock` guards the insert of AI turns.
    """

    def __init__(self, config: Config, warm: bool, turns_lock: threading.Lock | None = None):
        self.config = config
        self.warm = warm
        self.turns_lock = turns_lock
        self.lock = threading.Lock()
        self.warm_lock = threading.Lock()
        self.running: list[str] = []
        self.errors: dict[str, str] = {}
        # The `last_run` of each repository: `{seconds, cost, full}`.
        self.last_run: dict[str, dict] = {}
        # The current step: `{repo, full, phase, step, done, total, started_at}`, or None.
        self.progress: dict | None = None
        # Changes at each write of rows by a sync.
        self.rows_version = 0
        # The count of refreshes that run. `gate` guards it.
        self.refreshing = 0
        self.gate = threading.Condition()
        # The progress of the panel fill: `{done, total}`, or None.
        self.warm_progress: dict | None = None
        # `{core, graphql}` or `{error}`, or None before the first read.
        self.limits: dict | None = None
        self.limits_at = float("-inf")
        # One read of the rate limits at a time, with one client.
        self.limits_lock = threading.Lock()
        self.limits_client: github.Client | None = None
        # The status of the triage pass (see `triage_pass._Tracker`) with `started_at`, or None.
        self.assess_progress: dict | None = None
        # The report of the last pass of this server, or None. It persists in `last_assess_path`.
        self.last_assess_path = config.root / "var" / "last-assess.json"
        self.last_assess: dict | None = None
        with suppress(OSError, ValueError):
            self.last_assess = json.loads(self.last_assess_path.read_text())
        self.assess_cancel = threading.Event()
        # One pass at a time. A sync and a refresh can run during a pass.
        self.assess_lock = threading.Lock()
        # One cycle with the store at a time. A pass can run during a cycle.
        self.store_lock = threading.Lock()
        # `{at, error}` of the last cycle with the store, or None if there is no store.
        self.store_status: dict | None = config.store and {"at": None, "error": None}

    def start(self, slug: str | None, full: bool) -> bool:
        """Start a sync of `slug`, or of all repositories. Return False if one runs already.

        A sync that is not `full` is a quick sync, except for a repository with no full sync
        yet: the facts that a quick sync does not read need one.
        """
        repos = self.config.select(slug)
        if not self.lock.acquire(blocking=False):
            return False
        self.running = [r.slug for r in repos]
        threading.Thread(target=self.run, args=(repos, full), daemon=True).start()
        return True

    def run(self, repos, full: bool) -> None:
        started_at = db.now()

        def stepper(slug, phase, full):
            def step(name, done=None, total=None):
                self.progress = {
                    "repo": slug,
                    "full": full,
                    "phase": phase,
                    "step": name,
                    "done": done,
                    "total": total,
                    "started_at": started_at,
                }

            return step

        try:
            with self.gate:
                self.gate.wait_for(lambda: self.refreshing == 0)
            # Imports arrive before the sync clears snoozes and deletes old PRs.
            self.store_cycle()
            conn = db.connect(self.config.db_path)
            client = github.Client(github.token(self.config.root))
            git = []
            for repo in repos:
                start, cost = time.monotonic(), client.cost
                whole = full or not db.last_full_sync(conn, repo.slug)
                try:
                    step = stepper(repo.slug, "github", whole)
                    _, nodes = sync.sync_facts(client, conn, self.config, repo, step, not whole)
                    git.append((repo, nodes))
                    self.errors.pop(repo.slug, None)
                except Exception as e:
                    traceback.print_exc()
                    self.errors[repo.slug] = error_text(e)
                self.rows_version += 1
                self.last_run[repo.slug] = {
                    "seconds": round(time.monotonic() - start, 1),
                    "cost": client.cost - cost,
                    "full": whole,
                }
            # The table shows the new facts while the git steps run.
            for repo, nodes in git:
                start = time.monotonic()
                try:
                    step = stepper(repo.slug, "git", self.last_run[repo.slug]["full"])
                    result = sync.sync_git(conn, repo, nodes, step)
                    if result["git_error"]:
                        self.errors[repo.slug] = result["git_error"]
                except Exception as e:
                    traceback.print_exc()
                    self.errors[repo.slug] = error_text(e)
                self.rows_version += 1
                run = self.last_run[repo.slug]
                run["seconds"] = round(run["seconds"] + time.monotonic() - start, 1)
            conn.close()
            # The documents of the PRs that the sync added.
            self.store_cycle()
        except BaseException as e:
            for repo in repos:
                self.errors[repo.slug] = error_text(e)
        finally:
            self.start_warm(repos)
            self.progress = None
            self.running = []
            self.lock.release()
        self.read_limits()

    def store_cycle(self) -> None:
        """Run a cycle with the store (see `store.cycle`), if there is a store."""
        if self.store_status is None:
            return
        with self.store_lock:
            try:
                report = store.run(self.config, self.turns_lock)
                self.store_status = {"at": db.now(), "error": "; ".join(report["errors"]) or None}
                if report["changed"]:
                    self.rows_version += 1
            except Exception as e:
                traceback.print_exc()
                self.store_status = self.store_status | {"error": error_text(e)}

    def store_timer(self, stop: threading.Event) -> None:
        """Run a cycle each 60 s until `stop` is set."""
        while not stop.wait(60):
            self.store_cycle()

    def start_assess(self, selection: dict) -> bool:
        """Start a triage pass of `selection`. Return False if a pass runs."""
        if not self.assess_lock.acquire(blocking=False):
            return False
        self.assess_cancel = threading.Event()
        self.assess_progress = {
            "phase": None,
            "done": 0,
            "total": None,
            "failed": 0,
            "skipped": 0,
            "usage": {},
            "cost_usd": 0.0,
            "items": [],
            "started_at": db.now(),
        }
        threading.Thread(target=self.run_assess, args=(selection,), daemon=True).start()
        return True

    def stop_assess(self) -> None:
        """Stop a running triage pass, and wait up to 30 s for it to stop its model processes."""
        self.assess_cancel.set()
        if self.assess_lock.acquire(timeout=30):
            self.assess_lock.release()

    def run_assess(self, selection: dict) -> None:
        started_at = self.assess_progress["started_at"]

        def progress(status):
            self.assess_progress = status | {"started_at": started_at}

        try:
            conn = db.connect(self.config.db_path)
            try:
                client = github.Client(github.token(self.config.root))
                self.last_assess = triage_pass.run(
                    self.config, conn, client, selection, self.assess_cancel, progress
                )
            finally:
                conn.close()
        except BaseException as e:
            traceback.print_exc()
            self.last_assess = {"error": error_text(e), "started_at": started_at}
        finally:
            try:
                tmp = self.last_assess_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.last_assess))
                tmp.replace(self.last_assess_path)
            except OSError:
                traceback.print_exc()
            self.assess_progress = None
            self.assess_lock.release()

    def refresh(self, client: github.Client, repo, number: int) -> tuple[bool, str | None]:
        """Read one PR again (see `sync.refresh_pr`). Return False if a sync runs, else True and
        the error of the git fetch.

        The sync reads the PR too, and a refresh during it could write older facts after it.
        """
        with self.gate:
            if self.lock.locked():
                return False, None
            self.refreshing += 1
        try:
            conn = db.connect(self.config.db_path)
            try:
                return True, sync.refresh_pr(client, conn, repo, number)
            finally:
                conn.close()
        finally:
            with self.gate:
                self.refreshing -= 1
                self.gate.notify_all()

    def start_warm(self, repos) -> None:
        """Fill the panel store for `repos` in a background thread, one fill at a time."""

        def run():
            with self.warm_lock:
                try:
                    panel.warm(self.config, repos, progress)
                finally:
                    self.warm_progress = None

        def progress(done, total):
            self.warm_progress = {"done": done, "total": total}

        if self.warm:
            # Set before the thread starts, so that a client sees no gap after a sync.
            progress(0, None)
            threading.Thread(target=run, daemon=True).start()

    def rate_limits(self) -> dict | None:
        """Return the stored rate limits. Start a new read if they are older than a minute."""
        if time.monotonic() - self.limits_at > 60 and not self.limits_lock.locked():
            threading.Thread(target=self.read_limits, daemon=True).start()
        return self.limits

    def read_limits(self) -> None:
        """Read the rate limits from GitHub, unless a read runs."""
        if not self.limits_lock.acquire(blocking=False):
            return
        try:
            if self.limits_client is None:
                self.limits_client = github.Client(github.token(self.config.root))
            self.limits = self.limits_client.rate_limits()
        except BaseException as e:
            self.limits = {"error": error_text(e)}
        finally:
            self.limits_at = time.monotonic()
            self.limits_lock.release()


def app(config: Config, warm: bool = False, hosts: Sequence[str] = ()) -> Starlette:
    """Return the application. `warm` fills the panel store at the start and after each sync.
    `hosts` are more host names to accept."""
    conn = db.connect(config.db_path)
    codex.configure(config.model_processes)
    reviews = agent.Reviews(config.db_path)
    syncer = Syncer(config, warm, reviews.lock)
    # The user works on the imported data.
    syncer.store_cycle()
    syncer.start_warm(config.select(None))
    stop = threading.Event()
    if config.store:
        threading.Thread(target=syncer.store_timer, args=(stop,), daemon=True).start()

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await run_in_threadpool(syncer.stop_assess)
            await run_in_threadpool(reviews.close)
            stop.set()
            # The turns that `close` stopped go up too.
            await run_in_threadpool(syncer.store_cycle)

    def pr_key(request: Request) -> tuple[str, int]:
        p = request.path_params
        return f"{p['owner']}/{p['name']}", p["number"]

    async def meta(request: Request) -> JSONResponse:
        synced = {r["slug"]: r for r in conn.execute("SELECT * FROM repos")}
        repos = [
            {
                "slug": r.slug,
                "last_sync_at": synced[r.slug]["last_sync_at"] if r.slug in synced else None,
                "last_full_sync_at": synced[r.slug]["last_full_sync_at"]
                if r.slug in synced
                else None,
                "syncing": r.slug in syncer.running,
                "last_error": syncer.errors.get(r.slug),
                "last_run": syncer.last_run.get(r.slug),
                "permissions": db.permissions(conn, r.slug),
                "queue_command": r.queue_command,
            }
            for r in config.repos
        ]
        return JSONResponse(
            {
                "me": config.me,
                "root": str(config.root),
                "repos": repos,
                "sync": syncer.progress,
                "rows_version": syncer.rows_version,
                "warm": syncer.warm_progress,
                "rate_limits": syncer.rate_limits(),
                "assess_settings": {
                    "model": triage_pass.MODEL,
                    "effort": triage_pass.EFFORT,
                    "processes": config.model_processes,
                },
                "assess": syncer.assess_progress,
                "last_assess": syncer.last_assess,
                "store": syncer.store_status,
            }
        )

    async def rows(request: Request) -> JSONResponse:
        (latest,) = conn.execute("SELECT coalesce(max(id), 0) FROM assessments").fetchone()
        agents = {
            f"{r['repo']}#{r['number']}": {"head": r["head"], "status": r["status"]}
            for r in conn.execute(
                "SELECT latest.repo,latest.number,latest.head,"
                " CASE WHEN latest.status IN ('failed','cancelled') AND EXISTS ("
                " SELECT 1 FROM agent_turns AS review WHERE review.repo=latest.repo"
                " AND review.number=latest.number AND review.head=latest.head"
                " AND review.merge_base=latest.merge_base AND review.action='start'"
                " AND review.status='done') THEN 'done' ELSE latest.status END AS status"
                " FROM agent_turns AS latest WHERE latest.id IN"
                " (SELECT max(id) FROM agent_turns GROUP BY repo,number) ORDER BY latest.id"
            )
        }
        out = {"assessment_id": latest, "agents": agents}
        if request.query_params.get("after") != str(latest):
            out["rows"] = db.rows(conn)
        return JSONResponse(out)

    async def history(request: Request) -> JSONResponse:
        return JSONResponse({"assessments": db.history(conn, *pr_key(request))})

    async def user_state(request: Request) -> JSONResponse:
        repo, number = pr_key(request)
        if db.row(conn, repo, number) is None:
            return JSONResponse({"error": "unknown PR"}, status_code=404)
        patch = await json_body(request)
        if errs := assess.errors(assess.USER_STATE_SCHEMA, patch):
            return JSONResponse({"error": "invalid user state", "details": errs}, status_code=400)
        db.update_user_state(conn, repo, number, patch)
        return JSONResponse(db.row(conn, repo, number))

    async def start_sync(request: Request) -> JSONResponse:
        body = await json_body(request)
        if not isinstance(body, dict):
            return JSONResponse({"error": "body must be {slug?}"}, status_code=400)
        slug = body.get("slug")
        if slug is not None and slug not in [r.slug for r in config.repos]:
            return JSONResponse({"error": f"unknown repository {slug}"}, status_code=404)
        if not syncer.start(slug, body.get("full") is True):
            return JSONResponse({"error": "a sync is running"}, status_code=409)
        return JSONResponse({"started": True}, status_code=202)

    async def assess_run(request: Request) -> JSONResponse:
        """Start a triage pass (see `ASSESS_SCHEMA`), or stop it with DELETE."""
        if request.method == "DELETE":
            syncer.assess_cancel.set()
            return JSONResponse({"stopping": syncer.assess_progress is not None})
        body = await json_body(request)
        if errs := assess.errors(ASSESS_SCHEMA, body):
            return JSONResponse({"error": "invalid body", "details": errs}, status_code=400)
        slug = body.get("slug")
        if slug is not None and slug not in [r.slug for r in config.repos]:
            return JSONResponse({"error": f"unknown repository {slug}"}, status_code=404)
        if body.get("numbers") and slug is None:
            return JSONResponse({"error": "numbers need a slug"}, status_code=400)
        if body.get("stale") and (body.get("numbers") or body.get("all")):
            return JSONResponse({"error": "stale excludes numbers and all"}, status_code=400)
        if body.get("exclude") and body.get("numbers"):
            return JSONResponse({"error": "exclude excludes numbers"}, status_code=400)
        if not syncer.start_assess(body):
            return JSONResponse({"error": "a triage pass is running"}, status_code=409)
        return JSONResponse({"started": True}, status_code=202)

    async def refresh(request: Request) -> JSONResponse:
        """Read the facts of one PR again from GitHub. Returns `{row, error}`."""
        row, repo = known_pr(request)
        await json_body(request)
        try:
            done, error = await run_in_threadpool(syncer.refresh, client(), repo, row["number"])
        except Exception as e:
            traceback.print_exc()
            raise BadRequest(502, f"refresh failed: {error_text(e)}") from e
        if not done:
            raise BadRequest(409, "a sync runs; it reads this PR too")
        return JSONResponse({"row": db.row(conn, repo.slug, row["number"]), "error": error})

    async def views(request: Request) -> JSONResponse:
        cur = conn.execute("SELECT name, state FROM views WHERE NOT deleted ORDER BY name")
        return JSONResponse({"views": [{"name": n, "state": json.loads(s)} for n, s in cur]})

    async def view(request: Request) -> JSONResponse:
        name = request.path_params["name"]
        if request.method == "DELETE":
            conn.execute(
                "UPDATE views SET deleted = 1, updated_at = ? WHERE name = ?", (db.now(), name)
            )
        else:
            body = await json_body(request)
            if not isinstance(body, dict) or "state" not in body:
                return JSONResponse({"error": "body must be {state}"}, status_code=400)
            conn.execute(
                "INSERT OR REPLACE INTO views (name, state, updated_at) VALUES (?, ?, ?)",
                (name, json.dumps(body["state"]), db.now()),
            )
        conn.commit()
        return JSONResponse({"name": name})

    async def drafts(request: Request) -> JSONResponse:
        """The drafts of a PR, or the write of one draft with `{key, draft}`."""
        known_pr(request)
        key = pr_key(request)
        if request.method == "PUT":
            body = await json_body(request)
            if errs := assess.errors(DRAFT_SCHEMA, body):
                raise BadRequest(400, f"invalid body: {errs}")
            draft = None if body["draft"] is None else json.dumps(body["draft"])
            conn.execute(
                "INSERT OR REPLACE INTO drafts VALUES (?, ?, ?, ?, ?)",
                (*key, body["key"], db.now(), draft),
            )
            conn.commit()
        cur = conn.execute(
            "SELECT key, at, data FROM drafts WHERE repo = ? AND number = ? AND data NOT NULL", key
        )
        return JSONResponse({"drafts": {k: json.loads(d) | {"at": at} for k, at, d in cur}})

    async def import_drafts(request: Request) -> JSONResponse:
        """Write each draft of the browser store of an earlier version that is newer than its
        row."""
        body = await json_body(request)
        if errs := assess.errors(IMPORT_SCHEMA, body):
            raise BadRequest(400, f"invalid body: {errs}")
        rows = []
        for name, draft in body["drafts"].items():
            m = LEGACY_DRAFT.fullmatch(name)
            if not m or not isinstance(draft.get("at"), str):
                continue
            repo, number, key = m[1], int(m[2]), m[3]
            if m[5] == "0":
                # The chat of the current diff had the ID 0. Its drafts get the head of the PR.
                found = conn.execute(
                    "SELECT facts ->> 'head_sha' FROM prs WHERE repo = ? AND number = ?",
                    (repo, number),
                ).fetchone()
            elif m[5]:
                # The key names a local turn ID. The draft gets the uid of the turn.
                found = conn.execute(
                    "SELECT uid FROM agent_turns WHERE repo = ? AND number = ? AND id = ?",
                    (repo, number, int(m[5])),
                ).fetchone()
            if m[5]:
                if found is None or found[0] is None:
                    continue
                key = f"{m[4]}:{found[0]}{m[6]}"
            data = {k: v for k, v in draft.items() if k != "at"}
            rows.append((repo, number, key, draft["at"], json.dumps(data), repo, number))
        cur = conn.executemany(
            "INSERT INTO drafts SELECT ?, ?, ?, ?, ?"
            " WHERE EXISTS (SELECT 1 FROM prs WHERE repo = ? AND number = ?)"
            " ON CONFLICT DO UPDATE SET at = excluded.at, data = excluded.data"
            " WHERE excluded.at > drafts.at",
            rows,
        )
        conn.commit()
        return JSONResponse({"imported": cur.rowcount})

    async def layout(request: Request) -> JSONResponse:
        if request.method == "PUT":
            body = await json_body(request)
            if not isinstance(body, dict) or not isinstance(body.get("layout"), dict):
                return JSONResponse({"error": "body must be {layout: object}"}, status_code=400)
            conn.execute(
                "INSERT OR REPLACE INTO layout VALUES (1, ?)", (json.dumps(body["layout"]),)
            )
            conn.commit()
        row = conn.execute("SELECT value FROM layout").fetchone()
        return JSONResponse({"layout": json.loads(row[0]) if row else None})

    @functools.cache
    def client() -> github.Client:
        return github.Client(github.token(config.root))

    def known_pr(request: Request) -> tuple[dict, object]:
        """Return the row and the repository config of the PR in the path, or raise 404."""
        slug, number = pr_key(request)
        row = db.row(conn, slug, number)
        if row is None:
            raise BadRequest(404, "unknown PR")
        return row, config.repo(slug)

    async def assignee(request: Request) -> JSONResponse:
        """Assign one user to the PR on GitHub, or remove the user. Returns the new row."""
        row, repo = known_pr(request)
        body = await json_body(request)
        if errs := assess.errors(ASSIGNEE_SCHEMA, body):
            raise BadRequest(400, f"invalid body: {errs}")
        try:
            await run_in_threadpool(github.check_viewer, client(), config.me)
            await run_in_threadpool(
                assign.set_assignee,
                client(),
                conn,
                repo.slug,
                row["number"],
                body["login"],
                body["assigned"],
            )
        except (assign.AssignError, github.IdentityError) as e:
            raise BadRequest(422, str(e)) from e
        except Exception as e:
            raise BadRequest(502, f"GitHub write failed: {error_text(e)}") from e
        return JSONResponse(db.row(conn, repo.slug, row["number"]))

    def write_review(pr_id: str, repo, action: str, body: dict) -> tuple[str | None, str | None]:
        """Make one review write on GitHub. Nothing here uses the database.

        Return the author association of a submitted review or the close time of a close, and
        the error of a failed queue comment after an approval or of a close after its comment.
        """
        c = client()
        github.check_viewer(c, config.me)
        if action == "inline" and "thread" in body:
            review.inline_reply(c, pr_id, body["thread"], body["body"])
        elif action in ("thread", "inline"):
            target = {k: body.get(k) for k in ("path", "line", "side", "start_line", "start_side")}
            add = review.add_thread if action == "thread" else review.inline
            add(c, pr_id, body["head"], target, body["body"], body["base"])
        elif action == "reply":
            review.reply(c, pr_id, body["thread"], body["body"])
        elif action == "edit":
            review.edit(c, pr_id, body["id"], body["base"], body["body"])
        elif action == "title":
            review.retitle(c, pr_id, body["base"], body["title"])
        elif action == "delete":
            review.delete(c, pr_id, body["comment"])
        elif action == "discard":
            review.discard(c, pr_id, body["pending"])
        elif action == "queue":
            review.queue(c, pr_id, body["head"], repo.queue_command)
        elif action == "comment":
            review.comment(c, pr_id, body["body"])
        elif action == "close":
            return review.close(c, pr_id, body["body"])
        elif action in ("draft", "ready"):
            review.set_draft(c, pr_id, action == "draft")
        elif action == "react":
            review.react(c, pr_id, body["subject"], body["content"], body["on"])
        else:
            text = body["body"] or None
            event, head = body["event"], body["head"]
            association = review.submit(c, pr_id, event, text, head, body["pending"])
            if body.get("queue"):
                try:
                    review.queue(c, pr_id, head, repo.queue_command)
                except review.WriteUnknown as e:
                    return association, f"Approved. The queue comment is not known: {e}"
                except review.ReviewError as e:
                    return association, f"Approved, but not queued: {e}"
                except Exception as e:
                    return (
                        association,
                        f"Approved, but not queued: GitHub read failed: {error_text(e)}",
                    )
            return association, None
        return None, None

    async def review_write(request: Request) -> JSONResponse:
        """Make one review write on GitHub. Returns `{row, discussion, error}` after it.

        With `?discussion=0`, the discussion is not read again and is null.
        """
        row, repo = known_pr(request)
        number = row["number"]
        action = request.path_params["action"]
        if action not in REVIEW_SCHEMAS:
            raise BadRequest(404, f"unknown review action {action}")
        body = await json_body(request)
        if errs := assess.errors(REVIEW_SCHEMAS[action], body):
            raise BadRequest(400, f"invalid body: {errs}")
        queues = action == "queue" or body.get("queue")
        if queues and not repo.queue_command:
            raise BadRequest(400, f"{repo.slug} has no queue_command in triage.toml")
        if body.get("queue") and body["event"] != "APPROVE":
            raise BadRequest(400, "only an approval queues")
        pr_id = review.node_id(conn, repo.slug, number)
        try:
            done, error = await run_in_threadpool(write_review, pr_id, repo, action, body)
        except (review.ReviewError, github.IdentityError) as e:
            raise BadRequest(422, str(e)) from e
        except review.WriteUnknown as e:
            raise BadRequest(502, str(e)) from e
        except Exception as e:
            # Each failure of a write is one of the two above, so this is a failed read.
            raise BadRequest(502, f"GitHub read failed: {error_text(e)}") from e
        # The write is done, so a failure after it is no failure of the request: a retry writes
        # again.
        errors = [error] if error else []
        if action == "submit" and body["event"] != "COMMENT":
            try:
                approved = body["event"] == "APPROVE"
                review.store_verdict(conn, repo, number, config.me, approved, done, body["head"])
            except Exception as e:
                traceback.print_exc()
                errors.append(f"Saved on GitHub, but the store of the verdict failed: {e}")
        if action == "title":
            try:
                review.store_title(conn, repo.slug, number, body["title"])
            except Exception as e:
                traceback.print_exc()
                errors.append(f"Saved on GitHub, but the store of the title failed: {e}")
        if action in ("close", "draft", "ready") and not error:
            try:
                review.store_state(conn, repo.slug, number, action, done)
            except Exception as e:
                traceback.print_exc()
                errors.append(f"Saved on GitHub, but the store of the state failed: {e}")
        row = db.row(conn, repo.slug, number)
        data = None
        try:
            if request.query_params.get("discussion") != "0":
                found = await run_in_threadpool(
                    panel.response, "discussion", client(), conn, repo, row, True
                )
                data = found and json.loads(gzip.decompress(found))
        except Exception as e:
            traceback.print_exc()
            errors.append(
                f"Saved on GitHub, but the read of the discussion failed: {error_text(e)}"
            )
        return JSONResponse({"row": row, "discussion": data, "error": " ".join(errors) or None})

    async def pr_panel(request: Request, kind: str) -> Response:
        """The diff or the discussion of a PR from the panel store. `?fresh=1` builds it again."""
        row, repo = known_pr(request)
        if kind == "diff" and repo.checkout is None:
            raise BadRequest(409, f"{repo.slug} has no checkout in triage.toml")
        fresh = "fresh" in request.query_params
        try:
            body = await run_in_threadpool(
                lambda: panel.response(kind, client(), conn, repo, row, fresh)
            )
        except subprocess.CalledProcessError as e:
            raise BadRequest(502, f"git failed: {git_error(e)}") from e
        except Exception as e:
            traceback.print_exc()
            raise BadRequest(502, f"{kind} failed: {error_text(e)}") from e
        if body is None:
            raise BadRequest(404, "GitHub has no such PR")
        return Response(body, media_type="application/json", headers={"Content-Encoding": "gzip"})

    async def agent_review(request: Request) -> JSONResponse:
        row, repo = known_pr(request)
        if request.method == "POST":
            body = await json_body(request)
            if errs := assess.errors(AGENT_SCHEMA, body):
                raise BadRequest(400, f"invalid body: {errs}")
            threads = body.get("threads", [])
            if "threads" in body and body["action"] not in {"reply", "ask", "draft"}:
                raise BadRequest(400, "Only a reply, question or draft can include threads.")
            if (
                threads
                and not body.get("message", "").strip()
                and any(not t["question"].strip() for t in threads)
            ):
                raise BadRequest(400, "Write a question for each thread or general instructions.")
            if len({t["id"] for t in threads}) != len(threads):
                raise BadRequest(400, "Thread IDs must be unique.")
            if (
                body["action"] in {"reply", "ask"}
                and not body.get("message", "").strip()
                and not threads
            ):
                raise BadRequest(400, "Write a message first.")
            if body["action"] != "start" and ("model" in body or "effort" in body):
                raise BadRequest(400, "Choose a model and effort when starting a review.")
            if "review_id" in body and body["action"] not in {"reply", "draft", "delete"}:
                raise BadRequest(400, "Only a reply, draft or deletion can select a review.")
            if body["action"] == "delete" and "review_id" not in body:
                raise BadRequest(400, "Choose a review to delete.")
            if body["action"] == "draft":
                if "review_id" not in body or "finding_numbers" not in body:
                    raise BadRequest(400, "Choose a review and findings to draft.")
                if any(type(n) is not int for n in body["finding_numbers"]):
                    raise BadRequest(400, "Finding numbers must be integers.")
            elif "finding_numbers" in body:
                raise BadRequest(400, "Only a draft can select findings.")
            try:
                await run_in_threadpool(reviews.submit, repo, row["number"], body)
            except agent.Conflict as e:
                raise BadRequest(409, str(e)) from e
            except subprocess.CalledProcessError as e:
                raise BadRequest(409, f"Cannot verify the local diff: {git_error(e)}") from e
        full = {int(n) for n in request.query_params.get("events", "").split(",") if n.isdecimal()}
        return JSONResponse(
            {"turns": agent.turns(conn, pr_key(request), full)},
            headers={"Cache-Control": "no-store"},
        )

    async def pr_file(request: Request) -> JSONResponse:
        """The lines of one file at a commit, for the context that the diff hides."""
        _, repo = known_pr(request)
        commit = request.query_params.get("commit", "")
        path = request.query_params.get("path", "")
        if repo.checkout is None or not re.fullmatch(r"[0-9a-f]{40,64}", commit) or not path:
            raise BadRequest(400, "needs a checkout, a commit id and a path")
        try:
            lines = await run_in_threadpool(diff.file_lines, repo.checkout, commit, path)
        except subprocess.CalledProcessError as e:
            raise BadRequest(502, f"git failed: {git_error(e)}") from e
        except Exception as e:
            traceback.print_exc()
            raise BadRequest(502, f"file failed: {error_text(e)}") from e
        return JSONResponse({"lines": lines})

    async def pr_commit(request: Request) -> JSONResponse:
        """The diff of one commit of the PR, with the map of its lines to the PR diff."""
        row, repo = known_pr(request)
        if repo.checkout is None:
            raise BadRequest(409, f"{repo.slug} has no checkout in triage.toml")
        sha = request.query_params.get("sha", "")
        if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            raise BadRequest(400, "needs a commit id")
        args = (repo, row["number"], row["base_ref"], row["head_sha"], sha, row.get("base_sha"))
        try:
            out = await run_in_threadpool(diff.commit_diff, *args)
        except subprocess.CalledProcessError as e:
            raise BadRequest(502, f"git failed: {git_error(e)}") from e
        except Exception as e:
            traceback.print_exc()
            raise BadRequest(502, f"commit failed: {error_text(e)}") from e
        if out is None:
            raise BadRequest(404, "the commit is not in the PR")
        return JSONResponse(out)

    pr = "{owner}/{name}/{number:int}"
    routes = [
        Route("/api/meta", meta),
        Route("/api/rows", rows),
        Route(f"/api/history/{pr}", history),
        Route(f"/api/user-state/{pr}", user_state, methods=["PATCH"]),
        *(Route(f"/api/{k}/{pr}", functools.partial(pr_panel, kind=k)) for k in panel.KINDS),
        Route(f"/api/agent/{pr}", agent_review, methods=["GET", "POST"]),
        Route("/api/drafts/import", import_drafts, methods=["POST"]),
        Route(f"/api/drafts/{pr}", drafts, methods=["GET", "PUT"]),
        Route(f"/api/file/{pr}", pr_file),
        Route(f"/api/commit/{pr}", pr_commit),
        Route(f"/api/assignee/{pr}", assignee, methods=["POST"]),
        Route(f"/api/review/{pr}/{{action}}", review_write, methods=["POST"]),
        Route("/api/sync", start_sync, methods=["POST"]),
        Route("/api/assess", assess_run, methods=["POST", "DELETE"]),
        Route(f"/api/refresh/{pr}", refresh, methods=["POST"]),
        Route("/api/views", views),
        Route("/api/layout", layout, methods=["GET", "PUT"]),
        # `path` keeps a name that holds an encoded slash in one parameter.
        Route("/api/views/{name:path}", view, methods=["PUT", "DELETE"]),
        Mount("/", NoCacheStatic(directory=config.root / "web", html=True, check_dir=False)),
    ]
    # The server has no authentication. Only local host names and `hosts` reach it.
    trusted = Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *hosts])
    return Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[trusted],
        exception_handlers={BadRequest: bad_request},
    )
