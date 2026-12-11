"""GitHub GraphQL client. The writes of the tool are in `assign.py` and `review.py`.

The one REST read is the rate limits, which cost nothing.
"""

import os
import subprocess
import threading
from pathlib import Path

import httpx

URL = "https://api.github.com/graphql"
VIEWER = "query { viewer { login } }"
RATE_LIMIT_URL = "https://api.github.com/rate_limit"


def token(cwd: Path) -> str:
    """Return the token from `GH_TOKEN`, `GITHUB_TOKEN`, or `gh auth token` run in `cwd`."""
    for var in ("GH_TOKEN", "GITHUB_TOKEN"):
        if value := os.environ.get(var):
            return value
    try:
        out = subprocess.run(
            ["gh", "auth", "token"], cwd=cwd, capture_output=True, text=True, check=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise SystemExit(f"no GitHub token: set GH_TOKEN or log in with gh ({e})") from e
    return out.stdout.strip()


class GraphQLError(RuntimeError):
    """A request that GitHub answered with errors. `messages` holds the text of each error."""

    def __init__(self, errors: list[dict] | None):
        super().__init__(f"GraphQL errors: {errors}")
        self.messages = [e.get("message", "") for e in errors or []]


class IdentityError(Exception):
    """The token belongs to a user other than the configured user."""


def check_viewer(client: "Client", me: str) -> None:
    """Refuse a write unless the token belongs to the configured user."""
    login = client.run(VIEWER)["viewer"]["login"]
    if login.casefold() != me.casefold():
        raise IdentityError(
            f"The GitHub token belongs to {login}, but the configured user is {me}."
            " Use the token of the configured user before writing."
        )


class Client:
    """A GraphQL client that adds up the rate limit cost of its queries."""

    def __init__(self, token: str):
        self.http = httpx.Client(
            headers={"Authorization": f"bearer {token}", "User-Agent": "pr-triage"},
            timeout=120,
        )
        self.cost = 0
        self.remaining: int | None = None
        # Threads share the client.
        self.lock = threading.Lock()

    def query(self, query: str, **variables) -> dict:
        """Run `query` and return its `data`. Adds `rateLimit { cost remaining }` to the query."""
        data = self.run(query.replace("{", "{ rateLimit { cost remaining } ", 1), **variables)
        with self.lock:
            self.cost += data["rateLimit"]["cost"]
            self.remaining = data["rateLimit"]["remaining"]
        return data

    def rate_limits(self) -> dict:
        """Return the limits of REST and GraphQL as `{core, graphql}`.

        Each is `{limit, remaining, used, reset}`; `reset` is in epoch seconds.
        """
        resp = self.http.get(RATE_LIMIT_URL, timeout=10)
        resp.raise_for_status()
        res = resp.json()["resources"]
        keys = ("limit", "remaining", "used", "reset")
        return {k: {f: res[k][f] for f in keys} for k in ("core", "graphql")}

    def run(self, query: str, **variables) -> dict:
        """Run a query or a mutation as it is and return its `data`."""
        body = {"query": query}
        if variables:
            body["variables"] = variables
        # GitHub returns 502 for queries that time out on its side. Try a query again, but not a
        # mutation: it can be done on GitHub.
        tries = 1 if query.lstrip().startswith("mutation") else 3
        for attempt in range(tries):
            resp = self.http.post(URL, json=body)
            if resp.status_code not in (502, 503, 504) or attempt == tries - 1:
                break
        resp.raise_for_status()
        out = resp.json()
        # A deleted PR gives a NOT_FOUND error and a null node. The caller handles the null.
        errors = [e for e in out.get("errors", []) if e.get("type") != "NOT_FOUND"]
        if errors or not out.get("data"):
            raise GraphQLError(out.get("errors"))
        return out["data"]
