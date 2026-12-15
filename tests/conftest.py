"""Shared fixtures: a repository config, PR nodes in the GraphQL shape, a database and a store."""

import gzip
import hashlib
import io
import json

import pytest

from pr_triage import db
from pr_triage.config import Area, Repo


@pytest.fixture
def repo() -> Repo:
    return Repo(
        slug="o/r",
        extra_maintainers=["privmember"],
        bots=["renovate", "mergify"],
        test_paths=["tests/**", "**/tests/**"],
        generated_paths=["naga/tests/out/**", "**/Cargo.lock"],
        areas=[Area("naga", ["naga/**"]), Area("core", ["wgpu-core/**"])],
    )


def user(login: str, typename: str = "User") -> dict:
    return {"login": login, "__typename": typename, "avatarUrl": f"https://avatars.example/{login}"}


def comment(at: str, login: str, association: str = "NONE", body: str = "hi", bot=False) -> dict:
    return {
        "__typename": "IssueComment",
        "author": user(login, "Bot" if bot else "User"),
        "authorAssociation": association,
        "createdAt": at,
        "body": body,
    }


def review(at: str, login: str, association: str = "MEMBER", state: str = "COMMENTED") -> dict:
    return {
        "author": user(login),
        "authorAssociation": association,
        "submittedAt": at,
        "state": state,
    }


def commit(at: str, login: str, merge: bool = False) -> dict:
    return {
        "__typename": "PullRequestCommit",
        "commit": {
            "committedDate": at,
            "parents": {"totalCount": 2 if merge else 1},
            "author": {"user": user(login)},
        },
    }


def force_push(at: str, login: str) -> dict:
    return {"__typename": "HeadRefForcePushedEvent", "createdAt": at, "actor": user(login)}


def ready(at: str, login: str) -> dict:
    return {"__typename": "ReadyForReviewEvent", "createdAt": at, "actor": user(login)}


def node(timeline=(), reviews=(), files=(), draft=False, author="alice", **extra) -> dict:
    """Return a PR node in the shape of the sync query, with all pages present."""
    out = {
        "id": "PR_1",
        "number": 1,
        "title": "t",
        "url": "https://github.com/o/r/pull/1",
        "state": "OPEN",
        "isDraft": draft,
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-02T00:00:00Z",
        "closedAt": None,
        "author": user(author),
        "authorAssociation": "CONTRIBUTOR",
        "headRefOid": "a" * 40,
        "baseRefName": "trunk",
        "baseRef": {"target": {"oid": "b" * 40}},
        "body": "",
        "mergeable": "MERGEABLE",
        "reviewDecision": None,
        "changedFiles": len(files),
        "labels": {"nodes": []},
        "assignees": {"nodes": []},
        "reviewRequests": {"nodes": []},
        "latestOpinionatedReviews": {"nodes": []},
        "latestReviews": {"nodes": []},
        "commits": {"nodes": []},
        "files": {"nodes": list(files)},
        "reviews": {"nodes": list(reviews)},
        "timelineItems": {"nodes": list(timeline)},
    }
    return out | extra


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


class FakeS3:
    """The calls of `store` on an S3 client, on a dict. A list page holds two keys."""

    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.calls: list[tuple[str, str]] = []

    def get_paginator(self, name):
        assert name == "list_objects"
        keys = sorted(self.objects)
        self.calls.append(("list", ""))

        class Paginator:
            def paginate(_, Bucket, Prefix):
                found = [k for k in keys if k.startswith(Prefix)]
                for i in range(0, len(found), 2):
                    yield {
                        "Contents": [
                            {"Key": k, "ETag": self.objects[k][1]} for k in found[i : i + 2]
                        ]
                    }

        return Paginator()

    def get_object(self, Bucket, Key):
        self.calls.append(("get", Key))
        if Key not in self.objects:
            raise self.exceptions.NoSuchKey()
        body, etag = self.objects[Key]
        return {"Body": io.BytesIO(body), "ETag": etag}

    def put_object(self, Bucket, Key, Body):
        self.calls.append(("put", Key))
        self.objects[Key] = (Body, f'"{hashlib.md5(Body).hexdigest()}"')
        return {"ETag": self.objects[Key][1]}

    def delete_object(self, Bucket, Key):
        self.calls.append(("delete", Key))
        self.objects.pop(Key, None)

    def doc(self, key):
        return json.loads(gzip.decompress(self.objects[key][0]))


@pytest.fixture
def s3():
    return FakeS3()
