"""The assessment schemas, the validation of the output of the triage pass, and `triage submit`."""

import copy
import json
import re
import sqlite3
import unicodedata

import jsonschema

from . import db

CLASSIFICATIONS = [
    "ready",
    "mechanical",
    "minor_work",
    "major_work",
    "needs_decision",
    "close",
    "status_only",
]

WAITING_ON = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind"],
    "properties": {
        "kind": {"enum": ["maintainer", "author", "ci", "external", "nobody"]},
        "who": {"type": "array", "items": {"type": "string"}},
        "why": {"type": "string"},
    },
}

SUBMIT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "pr-triage assessment",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "repo",
        "number",
        "head_sha",
        "base_ref",
        "depth",
        "classification",
        "waiting_on",
        "next_action",
        "summary",
    ],
    "properties": {
        "repo": {"type": "string", "pattern": "^[^/]+/[^/]+$"},
        "number": {"type": "integer", "minimum": 1},
        "head_sha": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
        "base_ref": {"type": "string", "minLength": 1},
        "read_at": {"type": "string", "pattern": "^\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\dZ$"},
        "depth": {"enum": ["reviewed", "deep", "light", "status"]},
        "classification": {"enum": CLASSIFICATIONS},
        "waiting_on": WAITING_ON,
        "impact": {"enum": ["high", "medium", "low", None]},
        "serious_fix": {"type": "boolean"},
        "review_effort": {"enum": ["small", "medium", "large", None]},
        "next_action": {"type": "string", "minLength": 1},
        "summary": {"type": "string", "minLength": 1},
        "discussion": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["severity", "text", "basis"],
                "properties": {
                    "severity": {"enum": ["high", "medium", "low"]},
                    "path": {"type": ["string", "null"]},
                    "line": {"type": ["integer", "null"]},
                    "text": {"type": "string"},
                    "basis": {"enum": ["code", "ci", "conversation"]},
                },
            },
        },
        "related": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["number", "relation"],
                "properties": {
                    "number": {"type": "integer"},
                    "relation": {
                        "enum": ["duplicates", "competes", "depends_on", "blocks", "related"]
                    },
                    "note": {"type": "string"},
                },
            },
        },
        "model": {"enum": ["opus", "sonnet", "haiku", "other"]},
    },
    # A serious fix has high impact.
    "if": {"properties": {"serious_fix": {"const": True}}, "required": ["serious_fix"]},
    "then": {"properties": {"impact": {"const": "high"}}, "required": ["impact"]},
}

# Imported assessments did not read a known head, and an old entry can lack a summary or an action.
IMPORT_SCHEMA = copy.deepcopy(SUBMIT_SCHEMA)
IMPORT_SCHEMA["properties"]["head_sha"] = {"type": "null"}
IMPORT_SCHEMA["required"].remove("base_ref")
for key in ("summary", "next_action"):
    IMPORT_SCHEMA["properties"][key] = {"type": "string"}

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
        "override_classification": {"enum": [*CLASSIFICATIONS, None]},
        "override_waiting_on": {"anyOf": [WAITING_ON, {"type": "null"}]},
        "snoozed_until": {
            "anyOf": [{"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}, {"type": "null"}]
        },
        "snooze_until_change": {"type": "boolean"},
        "deep_requested": {"type": "boolean"},
    },
}


def errors(schema: dict, value) -> list[str]:
    """Return one message for each schema error in `value`."""
    validator = jsonschema.Draft202012Validator(schema)
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
        for e in sorted(validator.iter_errors(value), key=lambda e: list(e.absolute_path))
    ]


def check(conn: sqlite3.Connection, items, schema: dict = SUBMIT_SCHEMA) -> list[str]:
    """Return the errors of a list of assessments: schema errors, and unknown PRs."""
    if not isinstance(items, list):
        return ["(root): the file must hold a JSON array of assessments"]
    out = []
    for i, item in enumerate(items):
        errs = errors(schema, item)
        if not errs:
            found = conn.execute(
                "SELECT 1 FROM prs WHERE repo = ? AND number = ?", (item["repo"], item["number"])
            ).fetchone()
            if not found:
                errs = [f"unknown PR {item['repo']}#{item['number']}; run `triage sync`"]
        label = f"#{item['number']}" if isinstance(item, dict) and "number" in item else ""
        out += [f"[{i}]{label} {e}" for e in errs]
    return out


def store(conn: sqlite3.Connection, item: dict, assessed_at: str) -> None:
    data = {k: v for k, v in item.items() if k not in ("repo", "number", "head_sha", "read_at")}
    conn.execute(
        """INSERT INTO assessments (repo, number, assessed_at, head_sha, data)
        VALUES (?, ?, ?, ?, ?)""",
        (item["repo"], item["number"], assessed_at, item["head_sha"], json.dumps(data)),
    )


def submit(conn: sqlite3.Connection, items: list[dict]) -> list[str]:
    """Store valid assessments.

    Return a warning for each assessment that is not of the code of the stored head.
    """
    warnings = []
    at = db.now()
    for item in items:
        row = db.row(conn, item["repo"], item["number"])
        ids = db.diff_ids(conn, item["repo"], row.get("base_ref", ""))
        # Activity after the read must make the assessment stale, so the read time counts.
        read_at = min(item.get("read_at", at), at)
        stale = db.stale(row, item | {"assessed_at": read_at}, ids)
        if stale == "code":
            warnings.append(f"#{item['number']}: the head or base changed; the assessment is stale")
        store(conn, item, read_at)
        if (
            stale == "fresh"
            and item["depth"] in ("reviewed", "deep")
            and (not row["assessment"] or read_at >= row["assessment"]["assessed_at"])
        ):
            conn.execute(
                "UPDATE user_state SET deep_requested = 0 WHERE repo = ? AND number = ?",
                (item["repo"], item["number"]),
            )
    conn.commit()
    return warnings
