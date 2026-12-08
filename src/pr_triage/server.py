"""HTTP server: the JSON API and the static files of `web/`."""

import functools
import json
import subprocess
import threading
import traceback

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import assess, db, diff, discussion, github, sync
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


class Syncer:
    """Runs one sync at a time in a background thread."""

    def __init__(self, config: Config):
        self.config = config
        self.lock = threading.Lock()
        self.running: list[str] = []
        self.errors: dict[str, str] = {}

    def start(self, slug: str | None) -> bool:
        """Start a sync of `slug`, or of all repositories. Return False if one runs already."""
        repos = self.config.select(slug)
        if not self.lock.acquire(blocking=False):
            return False
        self.running = [r.slug for r in repos]
        threading.Thread(target=self.run, args=(repos,), daemon=True).start()
        return True

    def run(self, repos) -> None:
        try:
            conn = db.connect(self.config.db_path)
            client = github.Client(github.token(self.config.root))
            for repo in repos:
                try:
                    result = sync.sync_repo(client, conn, self.config, repo)
                    if result["git_error"]:
                        self.errors[repo.slug] = result["git_error"]
                    else:
                        self.errors.pop(repo.slug, None)
                except Exception as e:
                    traceback.print_exc()
                    self.errors[repo.slug] = f"{type(e).__name__}: {e}"
            conn.close()
        except BaseException as e:
            for repo in repos:
                self.errors[repo.slug] = f"{type(e).__name__}: {e}"
        finally:
            self.running = []
            self.lock.release()


def app(config: Config) -> Starlette:
    conn = db.connect(config.db_path)
    syncer = Syncer(config)

    def pr_key(request: Request) -> tuple[str, int]:
        p = request.path_params
        return f"{p['owner']}/{p['name']}", p["number"]

    async def meta(request: Request) -> JSONResponse:
        synced = dict(conn.execute("SELECT slug, last_sync_at FROM repos").fetchall())
        repos = [
            {
                "slug": r.slug,
                "last_sync_at": synced.get(r.slug),
                "syncing": r.slug in syncer.running,
                "last_error": syncer.errors.get(r.slug),
                "permissions": db.permissions(conn, r.slug),
            }
            for r in config.repos
        ]
        return JSONResponse({"me": config.me, "root": str(config.root), "repos": repos})

    async def rows(request: Request) -> JSONResponse:
        return JSONResponse({"rows": db.rows(conn)})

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
        if not syncer.start(slug):
            return JSONResponse({"error": "a sync is running"}, status_code=409)
        return JSONResponse({"started": True}, status_code=202)

    async def views(request: Request) -> JSONResponse:
        cur = conn.execute("SELECT name, state FROM views ORDER BY name")
        return JSONResponse({"views": [{"name": n, "state": json.loads(s)} for n, s in cur]})

    async def view(request: Request) -> JSONResponse:
        name = request.path_params["name"]
        if request.method == "DELETE":
            conn.execute("DELETE FROM views WHERE name = ?", (name,))
        else:
            body = await json_body(request)
            if not isinstance(body, dict) or "state" not in body:
                return JSONResponse({"error": "body must be {state}"}, status_code=400)
            conn.execute(
                "INSERT OR REPLACE INTO views VALUES (?, ?)", (name, json.dumps(body["state"]))
            )
        conn.commit()
        return JSONResponse({"name": name})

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

    async def pr_diff(request: Request) -> JSONResponse:
        row, repo = known_pr(request)
        if repo.checkout is None:
            raise BadRequest(409, f"{repo.slug} has no checkout in triage.toml")
        try:
            out = await run_in_threadpool(
                diff.pr_diff, repo, row["number"], row["base_ref"], row["head_sha"]
            )
        except subprocess.CalledProcessError as e:
            stderr = (
                (e.stderr or b"").decode(errors="replace")
                if isinstance(e.stderr, bytes)
                else e.stderr
            )
            raise BadRequest(502, f"git failed: {(stderr or '').strip() or e}") from e
        except Exception as e:
            traceback.print_exc()
            raise BadRequest(502, f"diff failed: {type(e).__name__}: {e}") from e
        return JSONResponse(out)

    async def pr_discussion(request: Request) -> JSONResponse:
        row, repo = known_pr(request)
        try:
            out = await run_in_threadpool(
                lambda: discussion.read(client(), conn, repo, row["number"])
            )
        except Exception as e:
            raise BadRequest(502, f"GitHub read failed: {type(e).__name__}: {e}") from e
        if out is None:
            raise BadRequest(404, "GitHub has no such PR")
        return JSONResponse(out)

    pr = "{owner}/{name}/{number:int}"
    routes = [
        Route("/api/meta", meta),
        Route("/api/rows", rows),
        Route(f"/api/history/{pr}", history),
        Route(f"/api/user-state/{pr}", user_state, methods=["PATCH"]),
        Route(f"/api/diff/{pr}", pr_diff),
        Route(f"/api/discussion/{pr}", pr_discussion),
        Route("/api/sync", start_sync, methods=["POST"]),
        Route("/api/views", views),
        Route("/api/layout", layout, methods=["GET", "PUT"]),
        # `path` keeps a name that holds an encoded slash in one parameter.
        Route("/api/views/{name:path}", view, methods=["PUT", "DELETE"]),
        Mount("/", NoCacheStatic(directory=config.root / "web", html=True, check_dir=False)),
    ]
    # The server has no authentication. Only local host names reach it.
    hosts = Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    return Starlette(
        routes=routes, middleware=[hosts], exception_handlers={BadRequest: bad_request}
    )
