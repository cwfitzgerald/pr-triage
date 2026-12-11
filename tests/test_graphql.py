"""Validation of each GraphQL document of the tool against the GitHub schema, offline.

`github-schema-2026-12-04.graphql.gz` is the public schema of GitHub
(https://docs.github.com/public/fpt/schema.docs.graphql), last modified 2026-12-04.
"""

import functools
import gzip
import json
from pathlib import Path

import pytest
from conftest import node
from graphql import build_schema, parse, validate

from pr_triage import assign, context, discussion, github, review, sync
from pr_triage.config import Repo

SCHEMA_FILE = Path(__file__).parent / "github-schema-2026-12-04.graphql.gz"


@functools.cache
def schema():
    # The GitHub schema breaks a rule on deprecated interface fields. The documents do not care.
    sdl = gzip.decompress(SCHEMA_FILE.read_bytes()).decode()
    return build_schema(sdl, assume_valid=True, assume_valid_sdl=True)


class Stop(Exception):
    pass


class Capture(github.Client):
    """Records the document of the first request, as the client sends it, and stops."""

    def __init__(self):
        super().__init__("t")
        self.doc = None

    def run(self, query, **variables):
        self.doc = query
        raise Stop


def sent(fn, *args) -> str:
    """Return the first document that `fn(client, *args)` sends."""
    c = Capture()
    with pytest.raises(Stop):
        fn(c, *args)
    return c.doc


def documents(conn) -> dict[str, str]:
    repo = Repo(slug="o/r")
    conn.execute("INSERT INTO prs VALUES ('o/r', 1, 'id', 'open', NULL, ?)", (json.dumps({}),))
    more = {"hasNextPage": True, "endCursor": "c"}
    paged = node(authorAssociation="FIRST_TIME_CONTRIBUTOR")
    for k in ("files", "reviews", "timelineItems"):
        paged[k] = {"pageInfo": more, "nodes": []}
    docs = {
        f"review.{name}": getattr(review, name)
        for name in (
            "STATE",
            "REVIEW_COMMENTS",
            "NODE",
            "START",
            "THREAD",
            "INLINE",
            "INLINE_REPLY",
            "REPLY",
            "DELETE",
            "SUBMIT",
        )
        + ("CREATE", "DISCARD", "COMMENT", "PR_STATE", "CLOSE", "DRAFT", "READY")
    }
    for field in ("addReaction", "removeReaction"):
        docs[f"review.{field}"] = review.REACTION.format(field=field)
    for name, key in review.UPDATES.values():
        for field in ("body", "title") if name == "updatePullRequest" else ("body",):
            docs[f"review.{name}.{field}"] = review.UPDATE.format(name=name, key=key, field=field)
    docs["github.VIEWER"] = github.VIEWER
    docs["assign.USER"] = assign.USER
    for field in ("addAssigneesToAssignable", "removeAssigneesFromAssignable"):
        docs[f"assign.{field}"] = assign.MUTATION.format(field=field)
    docs["discussion.read"] = sent(discussion.read, conn, repo, 1)
    docs["sync.fetch_open"] = sent(sync.fetch_open, repo)
    docs["sync.LIGHT_PRS"] = sent(sync.read_open, repo, sync.LIGHT_PRS)
    docs["sync.refresh_pr"] = sent(sync.read_nodes, ["id"], sync.PR_FIELDS)
    docs["sync.complete_pages"] = sent(sync.complete_pages, [paged])
    docs["sync.read_nodes"] = sent(sync.read_nodes, ["id"], "state closedAt")
    docs["sync.requery_mergeable"] = sent(sync.read_nodes, ["id"], "mergeable")
    docs["sync.read_first_pr_counts"] = sent(sync.read_first_pr_counts, [paged])
    docs["sync.read_permissions"] = sent(sync.read_permissions, repo)
    docs["context.build"] = sent(context.build, conn, repo, [1])
    return docs


def test_documents_are_valid(conn):
    docs = documents(conn)
    assert all(docs.values())
    errors = {
        name: [e.message for e in validate(schema(), parse(doc))] for name, doc in docs.items()
    }
    assert {name: e for name, e in errors.items() if e} == {}
