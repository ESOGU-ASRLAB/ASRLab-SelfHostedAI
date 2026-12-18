"""Strict schemas shared by requirements and architecture batches."""
import json
import re

from orchestrator.ported.architecture_runner import GROUPS as ARCHITECTURE_GROUPS
from orchestrator.ported.architecture_runner import query_guard

IDS = tuple([f"FR-{i:03}" for i in range(1, 13)] + [f"NFR-{i:03}" for i in range(1, 7)])
REQUIREMENT_GROUPS = dict(zip(
    ("fr-001-004", "fr-005-008", "fr-009-012", "nfr-001-003", "nfr-004-006"),
    (IDS[:4], IDS[4:8], IDS[8:12], IDS[12:15], IDS[15:]),
))
FIELDS = {
    "requirements": ("id", "title", "requirement", "given", "when", "then"),
    "architecture": ("id", "component", "design", "verification", "open_questions"),
}
REQUIREMENT_CHECKS = {
    "FR-004": (r"\bOR\b", r"\bAND\b", r"\bexact\b", r"delet"),
    "FR-008": (r"maintenance.date.*\bID\b",),
    "FR-009": (r"formula", r"apostrophe|text transformation|prefix", r"spreadsheet|import"),
    "NFR-001": (r"\bp95\b", r"\b100\b", r"1,?000", r"\b2\s*(?:s\b|seconds?\b)"),
    "NFR-002": (r"loopback|localhost|127\.0\.0\.1", r"external\b"),
    "NFR-003": (r"backup", r"restor", r"foreign.key", r"uncommitted|roll.?back|partial"),
    "NFR-004": (r"operator", r"four|4", r"errors?"),
    "NFR-005": (r"document", r"traceab", r"tests?"),
    "NFR-006": (r"digest", r"local.*CRUD|CRUD.*local", r"restart", r"volume", r"preload"),
}
ARCHITECTURE_CHECKS = {
    "FR-004": (r"casefold|unicode", r"bound|parameter", r"literal", r"exact status"),
    "FR-006": (r"deleted_at", r"confirm", r"preserve.*(?:history|maintenance|rows)"),
    "FR-008": (r"foreign key", r"restrict", r"(?:history|append.only)"),
    "FR-009": (r"csv", r"UTF-8", r"spreadsheet", r"preserv.*ordinary"),
    "FR-011": (r"\bWAL\b", r"foreign.keys.{0,12}on", r"transaction"),
    "NFR-002": (r"standard.library", r"loopback|127\.0\.0\.1"),
    "NFR-003": (r"backup\s*API|sqlite3\.Connection\.backup", r"integrity_check", r"foreign_key_check", r"restor"),
}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key}")
        result[key] = value
    return result


def parse(text):
    wrapped = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n```\s*", text, re.DOTALL)
    return json.loads(wrapped[1] if wrapped else text, object_pairs_hook=_unique)


def validate(text, kind, expected, *, semantics=False):
    data = parse(text)
    fields = FIELDS[kind]
    if type(data) is not list or len(data) != len(expected):
        raise ValueError("Wrong number of items")
    for row in data:
        if (type(row) is not dict or set(row) != set(fields)
                or any(type(v) is not str or not v.strip() or len(v) > 4000 for v in row.values())):
            raise ValueError("Every item must have exactly the required nonempty string fields")
    if [row["id"] for row in data] != list(expected):
        raise ValueError("Wrong requirement IDs or order")
    if kind == "requirements" and semantics:
        for row in data:
            content = " ".join(row[key] for key in ("requirement", "given", "when", "then"))
            checks = REQUIREMENT_CHECKS.get(row["id"], ())
            missing = [pattern for pattern in checks if not re.search(pattern, content, re.I)]
            if missing:
                raise ValueError(f"{row['id']} omits required acceptance details: {', '.join(missing)}")
    if kind == "architecture":
        forbidden_framework = re.compile(r"\b(flask|django|fastapi|sqlalchemy)\b", re.I)
        if any(forbidden_framework.search(row["design"]) for row in data):
            raise ValueError("Architecture must use Python standard library only")
        if set(expected) == {"FR-003", "FR-004", "FR-009"}:
            query_guard(data)
        for row in data:
            missing = [item for item in ARCHITECTURE_CHECKS.get(row["id"], ())
                       if not re.search(item, row["design"], re.I)]
            if missing:
                raise ValueError(f"{row['id']} omits contract details: {', '.join(missing)}")
    return data
