"""Tests of GraphQL error handling, node reads in chunks, and context of a deleted PR."""

import httpx
import pytest

from pr_triage import context, sync
from pr_triage.config import Repo
from pr_triage.github import Client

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
