"""The assessment schema, its validation, and `triage submit`."""

import copy
import json
import sqlite3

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

SCHEMA = {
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
IMPORT_SCHEMA = copy.deepcopy(SCHEMA)
IMPORT_SCHEMA["properties"]["head_sha"] = {"type": "null"}
IMPORT_SCHEMA["required"].remove("base_ref")
for key in ("summary", "next_action"):
    IMPORT_SCHEMA["properties"][key] = {"type": "string"}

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


def check(conn: sqlite3.Connection, items, schema: dict = SCHEMA) -> list[str]:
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
