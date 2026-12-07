"""One-time import of a `triage.md` file as assessments.

The file format is the one of `review-triage/UPDATING.md` in the wgpu repository: summary tables
under the top-level headings "Yours" and "By other people", then one entry for each PR under
"Details".
"""

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from . import assess, db

LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
ENTRY = re.compile(r"^#### #(\d+): (.*?)(?: \[(draft|issue)\])?\s*$")
FIELD = re.compile(r"^- \*\*([^*]+?):\*\*\s?(.*)$")
FINDING = re.compile(r"^\s*\d+\.\s+(.*)$")
SEVERITY = re.compile(r"^\[(high|medium|low|info)\b([^\]]*)\]\s*", re.IGNORECASE)
PATH = re.compile(r"^`([\w./-]+(?:/[\w.-]+|\.[A-Za-z0-9]+))(?::(\d+))?[^`]*`\s*")

VERDICTS = {
    "land as is": "ready",
    "needs a bit of work": "minor_work",
    "needs a lot of work": "major_work",
    "close": "close",
    "status note": "status_only",
}
EFFORTS = {"low": "small", "medium": "medium", "high": "large"}
SECTIONS = {
    "waiting on you": "maintainer",
    "waiting on a different maintainer": "maintainer",
    "waiting on a maintainer": "maintainer",
    "waiting on the author": "author",
    "drafts": "nobody",
    "prs that you wrote": "nobody",
    "renovate prs": "maintainer",
}
# Fields that become structured assessment fields. All other fields go to the discussion.
STRUCTURED = {"Verdict", "Summary", "Findings", "Move-along action"}


@dataclass
class Entry:
    number: int
    title: str
    kind: str | None
    """`draft`, `issue`, or None for a ready PR."""
    fields: list[list[str]] = field(default_factory=list)
    """`[label, value]` in file order. The label keeps a parenthetical such as a date."""
    extra: list[str] = field(default_factory=list)
    """Lines after the field list, such as a quoted follow-up check."""

    def get(self, key: str) -> str | None:
        for label, value in self.fields:
            if label.split(" (")[0] == key:
                return value
        return None


def parse(text: str) -> tuple[str | None, dict[int, str], list[Entry]]:
    """Return the update date, the summary section of each PR, and the entries."""
    text = LINK.sub(r"\1", text)
    update = re.search(r"Last update: (\d{4}-\d{2}-\d{2})", text)
    sections: dict[int, str] = {}
    entries: list[Entry] = []
    top = heading = ""
    entry: Entry | None = None
    current: list | None = None
    for line in text.splitlines():
        if line.startswith("#"):
            entry = current = None
            if m := ENTRY.match(line):
                entry = Entry(int(m[1]), m[2], m[3])
                entries.append(entry)
            elif line.startswith("# "):
                top = line[2:].strip()
            else:
                heading = re.sub(r"\s*\(\d+.*\)\s*$", "", line.lstrip("#").strip()).lower()
            continue
        if entry is None:
            if top.startswith(("Yours", "By other people")) and line.startswith("| #"):
                for n in re.findall(r"#(\d+)", line.split("|")[1]):
                    sections.setdefault(int(n), heading)
            continue
        if m := FIELD.match(line):
            current = [m[1], m[2]]
            entry.fields.append(current)
        elif not line.strip():
            current = None
            entry.extra.append(line)
        elif current is not None:
            current[1] += "\n" + line
        else:
            entry.extra.append(line)
    return (update[1] if update else None), sections, entries


def findings(value: str | None, notes: Counter) -> tuple[list[dict], str | None]:
    """Return the numbered findings, and the unnumbered text, if any, for the discussion."""
    items: list[str] = []
    loose: list[str] = []
    for line in (value or "").splitlines():
        if m := FINDING.match(line):
            items.append(m[1])
        elif items:
            items[-1] += " " + line.strip()
        elif line.strip():
            loose.append(line.strip())
    out = []
    for item in items:
        severity, qualifier, rest = "low", "", item
        if m := SEVERITY.match(item):
            severity, qualifier, rest = m[1].lower(), m[2].strip(" ,;"), item[m.end() :]
            # The schema has no `info`; it is the lowest severity.
            if severity == "info":
                severity, qualifier = "low", ", ".join(filter(None, ["info", qualifier]))
        else:
            notes["finding without severity (stored as low)"] += 1
        path = line_no = None
        if m := PATH.match(rest):
            path, line_no, rest = m[1], int(m[2]) if m[2] else None, rest[m.end() :]
        if qualifier:
            rest = f"({qualifier}) {rest}"
        out.append(
            {"severity": severity, "path": path, "line": line_no, "text": rest, "basis": "code"}
        )
    text = " ".join(loose)
    return out, (text if text and not text.lower().startswith("none") else None)


def who(kind: str, section: str | None, why: str, row: dict, me: str) -> list[str]:
    """Return the logins of `waiting_on.who` that are obvious from the entry and the PR."""
    if section == "waiting on you":
        return [me]
    if kind == "author":
        return [row["author"]]
    if kind == "maintainer":
        known = dict.fromkeys(row["review_requests"] + row["assignees"])
        if section == "waiting on a different maintainer":
            known.pop(me, None)
        return [login for login in known if re.search(rf"\b{re.escape(login)}\b", why, re.I)]
    return []


def convert(
    entry: Entry,
    section: str | None,
    row: dict,
    slug: str,
    me: str,
    notes: Counter,
) -> dict:
    """Return the assessment of one entry."""
    verdict = (entry.get("Verdict") or "").strip().lower()
    classification = next((c for v, c in VERDICTS.items() if verdict.startswith(v)), None)
    if classification is None:
        notes[f"verdict {verdict or '(none)'!r} (stored as status_only)"] += 1
        classification = "status_only"

    depth_text = (entry.get("Depth") or "").strip().lower()
    if depth_text.startswith("full"):
        depth = "deep"
    elif depth_text.startswith("status") or not depth_text:
        depth = "status"
        if not depth_text:
            notes["no depth (stored as status)"] += 1
    else:
        depth = "light"

    effort = (entry.get("Effort") or "").lower().split(";")[0].split()
    attention = entry.get("Attention")

    if section in SECTIONS:
        kind = SECTIONS[section]
    else:
        kind = "nobody" if row["is_draft"] else "maintainer"
        notes[f"not in a summary table (waiting_on {kind})"] += 1
    why = (entry.get("Waiting on") or "").strip()

    found, loose = findings(entry.get("Findings"), notes)
    lines = [f"- **{label}:** {value}" for label, value in entry.fields if label not in STRUCTURED]
    if loose:
        lines.append(f"- **Findings:** {loose}")
    discussion = "\n".join(lines)
    if extra := "\n".join(entry.extra).strip():
        discussion += "\n\n" + extra

    item = {
        "repo": slug,
        "number": entry.number,
        "head_sha": None,
        "depth": depth,
        "classification": classification,
        "waiting_on": {"kind": kind, "who": who(kind, section, why, row, me), "why": why},
        "impact": "high" if attention else None,
        "serious_fix": attention is not None,
        "review_effort": EFFORTS.get(effort[0]) if effort else None,
        "next_action": (entry.get("Move-along action") or "").strip(),
        "summary": (entry.get("Summary") or "").strip(),
        "discussion": discussion,
        "findings": found,
        "related": [],
    }
    return item


def run(conn: sqlite3.Connection, slug: str, me: str, text: str) -> dict:
    """Replace the imported assessments of `slug` with the entries of `text`. Return a report."""
    update, sections, entries = parse(text)
    if update is None:
        raise SystemExit('import failed: no "Last update: YYYY-MM-DD" line')
    # The file is current as of its update date. The end of that day keeps activity of the same
    # day from making the assessments stale.
    assessed_at = f"{update}T23:59:59Z"
    rows = {r["number"]: r for r in db.rows(conn, slug)}
    notes: Counter = Counter()
    skipped: list[tuple[int, str]] = []
    items = []
    for e in entries:
        if e.kind == "issue":
            skipped.append((e.number, "issue"))
        elif e.number not in rows:
            skipped.append((e.number, "not in the database"))
        else:
            items.append(convert(e, sections.get(e.number), rows[e.number], slug, me, notes))
    errs = assess.check(conn, items, assess.IMPORT_SCHEMA)
    if errs:
        raise SystemExit("import failed:\n" + "\n".join(errs))
    conn.execute("DELETE FROM assessments WHERE repo = ? AND imported = 1", (slug,))
    for item in items:
        assess.store(conn, item, assessed_at, imported=True)
    conn.commit()
    return {"imported": len(items), "skipped": skipped, "defaults": dict(notes)}
