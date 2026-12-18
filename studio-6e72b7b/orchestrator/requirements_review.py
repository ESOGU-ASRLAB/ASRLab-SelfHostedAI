"""Prepare the equipment requirements corrections identified during semantic review."""
import csv
import io
from pathlib import Path

from generators.packages import encoded, package_requirements
from orchestrator.controller import digest
from validators.structured import IDS, REQUIREMENT_GROUPS, parse, validate

EDITS = {
    "FR-003": {
        "given": "Non-deleted equipment spans ACTIVE, MAINTENANCE and DECOMMISSIONED, and a separate record is soft-deleted.",
        "then": "All non-deleted records appear in descending ID order, including DECOMMISSIONED equipment.",
    },
    "FR-004": {
        "requirement": "Match a Unicode case-insensitive literal substring in equipment name OR description, AND the optional exact status. Exclude soft-deleted records.",
        "given": "Synthetic names and descriptions include mixed-case Unicode and literal percent and underscore, with matches across statuses and a soft-deleted match.",
        "when": "Search by name, by description, and with an exact status filter, using both ordinary and literal punctuation queries.",
        "then": "Either text field can match. The supplied status filter must also match. Percent and underscore are literal and deleted records are excluded.",
    },
    "FR-005": {
        "then": "Only supplied business fields change. ID and created_at remain unchanged. On mutation update updated_at, and update status_changed_at only when status changes.",
    },
    "FR-007": {
        "requirement": "Restrict status to ACTIVE, MAINTENANCE or DECOMMISSIONED and use status_changed_at to record actual status changes.",
        "when": "Submit a valid changed status, submit the same status again and then submit an invalid status.",
        "then": "The valid change updates status_changed_at. A repeated status leaves status_changed_at unchanged. The invalid status is rejected without mutation.",
    },
    "FR-009": {
        "requirement": "Export non-deleted equipment as UTF-8 using Python csv with the ID, name, description and status columns. Preserve ordinary text and mitigate spreadsheet formula interpretation in name and description with a leading apostrophe for formula-like values.",
        "given": "Synthetic name and description fields contain ordinary Unicode, delimiters, quotes, embedded newlines and formula-like values.",
        "when": "Parse the exported file with a CSV reader and import it with each declared supported spreadsheet version and import mode.",
        "then": "The CSV round-trip preserves ordinary text and four fields per record. Risky text carries the documented apostrophe transformation. Claim inert spreadsheet cells only for verified versions and import modes. Record limitations including save and reopen behavior when that workflow is claimed.",
    },
    "FR-011": {
        "when": "Restart the local application and separately recreate the application container using the same persistent data directory.",
        "then": "After each restart the committed equipment and maintenance records, timestamps and deletion state remain available.",
    },
    "NFR-006": {
        "requirement": "Use a preloaded digest-pinned Docker base image and persistent SQLite storage. Verify an offline build and a loopback-accessible application runtime with no external egress as separate checks.",
        "given": "The expected image digest is available locally and the application runtime has a persistent data volume.",
        "when": "Build with external networking unavailable, verify the runtime's external-egress restriction and loopback-only host exposure, run local CRUD and recreate the container using the same volume.",
        "then": "Digest verification and build succeed without fetching dependencies. Loopback CRUD works, external egress is blocked, and committed records persist across container restart and recreation.",
    },
}


def inspect_package(path, expected_sha):
    raw = path.read_bytes()
    if digest(raw) != expected_sha:
        raise ValueError("The requirements baseline digest differs")
    rows = validate(raw.decode(), "requirements", IDS, semantics=True)
    manifest = parse((path.parent / "SOURCE_MANIFEST.json").read_text())
    expected_files = {"SRS.md", "ACCEPTANCE_CRITERIA.md", "TRACEABILITY_MATRIX.csv",
                      "REQUIREMENTS.json", "REQUIREMENTS_REPORT.md"}
    if set(manifest["files"]) != expected_files or set(manifest["checkpoints"]) != set(REQUIREMENT_GROUPS):
        raise ValueError("Requirements package is incomplete")
    for name, record in manifest["files"].items():
        payload = (path.parent / name).read_bytes()
        if record != {"bytes": len(payload), "sha256": digest(payload)}:
            raise ValueError(f"Requirements package file changed: {name}")
    for name, fields in {"SRS.md": ("title", "requirement"),
                         "ACCEPTANCE_CRITERIA.md": ("given", "when", "then")}.items():
        text = (path.parent / name).read_text()
        if any(row[field] not in text for row in rows for field in fields):
            raise ValueError(f"Requirements text differs from canonical JSON: {name}")
    matrix = list(csv.reader(io.StringIO((path.parent / "TRACEABILITY_MATRIX.csv").read_text())))
    expected = [["Requirement", "Acceptance", "Test", "Status"]]
    expected += [[rid, f"AC-{rid}", f"TEST-{rid}", "NOT_RUN"] for rid in IDS]
    if matrix != expected:
        raise ValueError("Traceability does not cover all requirements with NOT_RUN status")
    return rows, manifest


def prepare(controller, root, project, source_sha):
    with controller.connection() as db:
        source = controller._artifact(db, project, "requirements")
    rows, manifest = inspect_package(Path(source["path"]), source_sha)
    changed = [{**row, **EDITS.get(row["id"], {})} for row in rows]
    raw = encoded(changed)
    validate(raw.decode(), "requirements", IDS, semantics=True)
    edited_digests = {
        batch: digest(encoded([row for row in changed if row["id"] in ids]))
        for batch, ids in REQUIREMENT_GROUPS.items()
    }
    path = package_requirements(
        root / "artifacts" / "requirements" / ("review-" + digest(raw)[:24]), changed,
        manifest["checkpoints"], provenance={
            "method": "Deterministic semantic review of the live-generated draft",
            "source_revision": source["revision"], "source_sha256": source_sha,
            "source_manifest_sha256": digest((Path(source["path"]).parent / "SOURCE_MANIFEST.json").read_bytes()),
            "reviewed_batch_digests": edited_digests, "changed_ids": list(EDITS),
            "new_model_calls": 0,
        })
    inspect_package(path, digest(raw))
    revision, sha = controller.publish_requirements_review(project, source_sha, path, list(EDITS))
    return {"path": str(path), "revision": revision, "sha256": sha, "approval": "PENDING"}
