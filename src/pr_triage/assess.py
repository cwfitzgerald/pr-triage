"""Assessments: the output schema of the triage pass, its validation and its store.

Also the schema of a change of the user state.
"""

import copy
import json
import re
import sqlite3
import unicodedata

import jsonschema

from . import db

# The user override of `waiting_on`.
WAITING_ON = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind"],
    "properties": {
        "kind": {"enum": ["maintainer", "author", "external", "nobody"]},
        "who": {"type": "array", "items": {"type": "string"}},
        "why": {"type": "string"},
    },
}

# The `kind` of `waiting_on` for each `need` of the triage pass.
NEED_KIND = {
    "review": "maintainer",
    "rereview": "maintainer",
    "decision": "maintainer",
    "merge": "maintainer",
    "changes": "author",
    "answer": "author",
    "external": "external",
    "none": "nobody",
}

_VERDICT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "reason"],
    "properties": {"verdict": {"type": "boolean"}, "reason": {"type": "string"}},
}

# The output of the triage pass, as the CLI gets it. It has no length caps; `validate` cuts.
# `findings` and `injection` come before the verdicts, so the model writes them first.
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "waiting_on",
        "findings",
        "injection",
        "trivial",
        "serious_fix",
        "close",
        "summary",
    ],
    "properties": {
        "waiting_on": {
            "type": "object",
            "additionalProperties": False,
            "required": ["need", "who", "why"],
            "properties": {
                "need": {"enum": list(NEED_KIND)},
                "who": {"type": "array", "items": {"type": "string"}},
                "why": {"type": "string"},
            },
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["path", "line", "text"],
                "properties": {
                    "path": {"type": ["string", "null"]},
                    "line": {"type": ["integer", "null"], "minimum": 1},
                    "text": {"type": "string"},
                },
            },
        },
        "injection": {
            "type": "object",
            "additionalProperties": False,
            "required": ["verdict", "quote"],
            "properties": {"verdict": {"type": "boolean"}, "quote": {"type": "string"}},
        },
        "trivial": {"$ref": "#/$defs/verdict"},
        "serious_fix": {"$ref": "#/$defs/verdict"},
        "close": {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind", "by", "reason"],
            "properties": {
                "kind": {"enum": ["none", "superseded", "duplicate"]},
                "by": {"type": ["integer", "null"], "minimum": 1},
                "reason": {"type": "string"},
            },
        },
        "summary": {"type": "string", "minLength": 1},
    },
    "$defs": {"verdict": _VERDICT},
}

# The caps of the texts, in characters, and of the lists.
CAPS = {"why": 300, "finding": 160, "quote": 160, "reason": 100, "summary": 140}
MAX_WHO = 1
MAX_FINDINGS = 3
NO_CLOSE = {"kind": "none", "by": None, "reason": ""}


def _cut(text: str, cap: int, name: str, cuts: list[str]) -> str:
    """Return `text` on one line with no Unicode control (Cc) or format (Cf) characters, such as
    bidi controls, cut at `cap` characters with `…`. Record a cut in `cuts`.
    """
    kept = (" " if unicodedata.category(c) == "Cc" else c for c in text)
    text = " ".join("".join(c for c in kept if unicodedata.category(c) != "Cf").split())
    if len(text) <= cap:
        return text
    cuts.append(name)
    return text[: cap - 1] + "…"


def _people(doc: dict) -> dict[str, str]:
    """Return the requested reviewers, assignees and conversation authors, by lower-case login."""
    conv = doc["conversation"]
    logins = [*doc["pr"]["review_requests"], *doc["pr"]["assignees"]]
    logins += [i["author"] for i in conv["timeline"]]
    logins += [c["author"] for t in conv["threads"] for c in t.get("comments", [])]
    logins += [t["last_author"] for t in conv["threads"] if t.get("last_author")]
    return {login.lower(): login for login in logins}


def _close_named(doc: dict, slug: str, by: int) -> bool:
    """True if the body, or a timeline item of the PR author or a maintainer, names PR `by`."""
    pattern = re.compile(rf"#{by}\b|github\.com/{re.escape(slug)}/pull/{by}\b", re.IGNORECASE)
    texts = [doc["body"]] + [
        i["body"]
        for i in doc["conversation"]["timeline"]
        if i["author"] == doc["pr"]["author"] or i["role"] == "maintainer"
    ]
    return any(pattern.search(t) for t in texts)


def validate(
    raw, doc: dict, row: dict, known: set[int]
) -> tuple[dict | None, list[str], list[str]]:
    """Check and correct the output of the triage pass for the PR of `row`.

    `doc` is the input document of the pass and `known` holds the stored PR numbers of the
    repository. Return `(value, errors, cuts)`: `value` is None if `errors` is not empty, and
    `cuts` names each text or list that was cut.
    """
    if not isinstance(raw, dict):
        return None, ["(root): not an object"], []
    raw = copy.deepcopy(raw)
    # The case of an enum value is not guaranteed.
    for key, field in (("waiting_on", "need"), ("close", "kind")):
        if isinstance(raw.get(key), dict) and isinstance(raw[key].get(field), str):
            raw[key][field] = raw[key][field].lower()
    if errs := errors(SCHEMA, raw):
        return None, errs, []
    v, cuts = raw, []
    wo = v["waiting_on"]
    wo["why"] = _cut(wo["why"], CAPS["why"], "why", cuts)
    if len(v["findings"]) > MAX_FINDINGS:
        cuts.append("findings")
        v["findings"] = v["findings"][:MAX_FINDINGS]
    for f in v["findings"]:
        f["text"] = _cut(f["text"], CAPS["finding"], "finding", cuts)
    v["injection"]["quote"] = _cut(v["injection"]["quote"], CAPS["quote"], "quote", cuts)
    for key in ("trivial", "serious_fix", "close"):
        v[key]["reason"] = _cut(v[key]["reason"], CAPS["reason"], f"{key}.reason", cuts)
    v["summary"] = _cut(v["summary"], CAPS["summary"], "summary", cuts)
    if not v["summary"]:
        return None, ["summary: empty"], []
    wo["kind"] = NEED_KIND[wo["need"]]

    # Rules against the input. They correct the value and do not make it invalid.
    if not doc["diff"]["complete"] or v["findings"]:
        v["trivial"]["verdict"] = False
    if v["injection"]["verdict"]:
        v["trivial"]["verdict"] = v["serious_fix"]["verdict"] = False
    if wo["kind"] == "author":
        wo["who"] = [doc["pr"]["author"]]
    elif wo["kind"] == "nobody":
        wo["who"] = []
    else:
        people = _people(doc)
        logins = dict.fromkeys(x.removeprefix("@").lower() for x in wo["who"])
        who = [people[w] for w in logins if w in people]
        if len(who) > MAX_WHO:
            cuts.append("who")
        wo["who"] = who[:MAX_WHO]
    paths = {f["path"] for f in doc["diff"].get("files", [])}
    for f in v["findings"]:
        if f["path"] not in paths:
            f["path"] = f["line"] = None
    c = v["close"]
    if (
        c["kind"] == "none"
        or c["by"] is None
        or c["by"] == row["number"]
        or c["by"] not in known
        or not _close_named(doc, row["repo"], c["by"])
    ):
        v["close"] = dict(NO_CLOSE)
    return v, [], cuts


USER_STATE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "note": {"type": "string"},
        "pinned": {"type": "boolean"},
        "override_waiting_on": {"anyOf": [WAITING_ON, {"type": "null"}]},
        "snoozed_until": {
            "anyOf": [{"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}, {"type": "null"}]
        },
        "snooze_until_change": {"type": "boolean"},
    },
}


def errors(schema: dict, value) -> list[str]:
    """Return one message for each schema error in `value`."""
    validator = jsonschema.Draft202012Validator(schema)
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
        for e in sorted(validator.iter_errors(value), key=lambda e: list(e.absolute_path))
    ]


def store(
    conn: sqlite3.Connection, repo: str, number: int, assessed_at: str, head_sha: str, data: dict
) -> None:
    """Add an assessment. The newest one of a PR is its current assessment."""
    conn.execute(
        f"""INSERT INTO assessments (uid, repo, number, assessed_at, head_sha, data)
        VALUES ({db.UID}, ?, ?, ?, ?, ?)""",
        (repo, number, assessed_at, head_sha, json.dumps(data)),
    )
