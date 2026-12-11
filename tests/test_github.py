"""Tests of GraphQL error handling, node reads in chunks, and context of a deleted PR."""

import httpx
import pytest

from pr_triage import context, sync
from pr_triage.config import Repo
from pr_triage.github import Client, IdentityError, check_viewer

RATE = {"rateLimit": {"cost": 1, "remaining": 99}}


def client_with(response: dict) -> Client:
    c = Client("t")
    c.http = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=response))
    )
    return c


def test_not_found_errors_are_allowed():
    c = client_with({"data": {**RATE, "nodes": [None]}, "errors": [{"type": "NOT_FOUND"}]})
    assert c.query("query { x }")["nodes"] == [None]
    c = client_with({"data": {**RATE, "nodes": []}, "errors": [{"type": "FORBIDDEN"}]})
    with pytest.raises(RuntimeError):
        c.query("query { x }")


def test_retry_only_queries():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(502)

    c = Client("t")
    c.http = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        c.run("query { x }")
    assert len(sent) == 3
    sent.clear()
    with pytest.raises(httpx.HTTPStatusError):
        c.run("\nmutation { x }")
    assert len(sent) == 1


def test_rate_limits():
    def limit(n):
        return {"limit": n, "remaining": n - 1, "used": 1, "reset": 1765000000}

    resources = {"core": limit(5000), "graphql": limit(5000), "search": limit(30)}
    c = client_with({"resources": resources, "rate": limit(5000)})
    assert c.rate_limits() == {"core": limit(5000), "graphql": limit(5000)}


class FakeClient:
    """Answers `nodes(ids:)` queries and records the size of each call."""

    def __init__(self, mergeable: dict):
        self.mergeable = mergeable
        self.calls: list[int] = []

    def query(self, query: str, ids: list[str]) -> dict:
        self.calls.append(len(ids))
        return {
            "nodes": [
                {"id": i, "mergeable": self.mergeable[i]} if i in self.mergeable else None
                for i in ids
            ]
        }


def test_read_nodes_in_chunks_of_100(monkeypatch):
    monkeypatch.setattr(sync.time, "sleep", lambda s: None)
    nodes = [{"id": f"n{i}", "mergeable": "UNKNOWN"} for i in range(150)]
    fake = FakeClient({f"n{i}": "MERGEABLE" for i in range(149)})
    sync.requery_mergeable(fake, nodes)
    assert fake.calls == [100, 50]
    assert nodes[0]["mergeable"] == "MERGEABLE"
    # A deleted PR gives a null node and keeps its value.
    assert nodes[149]["mergeable"] == "UNKNOWN"


def test_context_of_deleted_pr(conn, monkeypatch):
    class OneShot:
        def query(self, query, **variables):
            return {"repository": {"p5": None}}

    monkeypatch.setattr(
        context.db, "row", lambda conn, slug, n: {"number": n, "user": {}, "assessment": None}
    )
    [out] = context.build(OneShot(), conn, Repo(slug="o/r"), [5])
    assert out["facts"]["number"] == 5
    assert "deleted" in out["error"]


def test_read_permissions():
    edges = [{"permission": "TRIAGE", "node": {"login": "a"}}]
    page = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "edges": edges}
    c = client_with({"data": {**RATE, "repository": {"collaborators": page}}})
    assert sync.read_permissions(c, Repo(slug="o/r")) == {"a": "triage"}
    refused = {
        "data": {**RATE, "repository": {"collaborators": None}},
        "errors": [{"type": "FORBIDDEN"}],
    }
    assert sync.read_permissions(client_with(refused), Repo(slug="o/r")) is None


def test_context_roles():
    repo = Repo(slug="o/r", permissions={"tri": "triage", "wri": "write"})
    assert context.who(repo, {"login": "wri"}, "NONE")["role"] == "maintainer"
    assert context.who(repo, {"login": "tri"}, "MEMBER")["role"] == "reviewer"
    assert context.who(repo, {"login": "x"}, "CONTRIBUTOR")["role"] == "other"
    assert context.who(repo, {"login": "y", "__typename": "Bot"}, "NONE")["role"] == "bot"


def test_read_first_pr_counts():
    data = {**RATE, "u0": {"pullRequests": {"totalCount": 1}}}
    nodes = [
        {
            "authorAssociation": "FIRST_TIME_CONTRIBUTOR",
            "author": {"login": "a", "__typename": "User"},
        },
        {"authorAssociation": "CONTRIBUTOR", "author": {"login": "b", "__typename": "User"}},
    ]
    sync.read_first_pr_counts(client_with({"data": data}), nodes)
    assert nodes[0]["author"]["pullRequests"] == {"totalCount": 1}
    assert "pullRequests" not in nodes[1]["author"]


def test_viewer_check_matches_login_without_case():
    c = client_with({"data": {"viewer": {"login": "Me"}}})
    check_viewer(c, "me")
    with pytest.raises(IdentityError, match="token belongs to Me"):
        check_viewer(c, "other")
