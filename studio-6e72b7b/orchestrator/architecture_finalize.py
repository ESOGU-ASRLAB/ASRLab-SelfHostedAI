"""Verify live architecture lineage and publish a separate semantic review revision."""
import csv
import io
from pathlib import Path

from generators.packages import add_manifest, architecture_contract, encoded
from orchestrator.architecture_review import check_coverage, compare
from orchestrator.controller import digest
from orchestrator.requirements_review import inspect_package
from orchestrator.runner import DIGEST, TAG
from validators.architecture import check, csv_fixture, verify_database
from validators.structured import ARCHITECTURE_GROUPS, parse, validate

DECISIONS = (
    "Maintenance field limits and UTC date policy, including whether to permit new entries for DECOMMISSIONED equipment.",
    "Seven daily verified SQLite snapshots and an operator-managed retention procedure.",
    "A workload alternating 50 list and 50 search operations with p95 request-to-render at most 2 seconds, using documented hardware and browser.",
    "Four representative operator tasks completed unassisted, with individual outcomes and observed errors.",
    "Supported spreadsheet versions and import settings. One LibreOffice headless import passed the fixture. Excel and CSV save/reopen remain unverified.",
    "Application container loopback publication, egress restriction and pinned image availability on the target runtime.",
)

RESOLVED = (
    "Use ACTIVE by default and keep status_changed_at for actual status transitions.",
    "Exclude soft-deleted equipment from normal queries. Allow reading its history through the dedicated maintenance endpoint.",
    "SQLite manages its own WAL and shared-memory files in the persistent volume. No auxiliary sidecar format is required.",
)

COMPONENTS = {
    "FR-001": "Equipment API and repository", "FR-002": "Request validation and UI",
    "FR-003": "Inventory repository", "FR-004": "Inventory repository and search service",
    "FR-005": "Equipment API and service", "FR-006": "Equipment API and service",
    "FR-007": "Equipment service and schema", "FR-008": "Maintenance API and repository",
    "FR-009": "CSV export service", "FR-010": "Statistics API and UI",
    "FR-011": "SQLite repository and persistent storage", "FR-012": "HTTP errors and transactions",
    "NFR-001": "Browser verification", "NFR-002": "Local HTTP boundary",
    "NFR-003": "SQLite backup and restore", "NFR-004": "Operator UI acceptance",
    "NFR-005": "Component boundaries and traceability", "NFR-006": "Offline container packaging",
}

QUESTIONS = {
    "FR-008": DECISIONS[0], "FR-009": DECISIONS[4], "NFR-001": DECISIONS[2],
    "NFR-003": DECISIONS[1], "NFR-004": DECISIONS[3], "NFR-006": DECISIONS[5],
}


def verify_manifest(directory, name):
    record = parse((directory / name).read_text())
    for filename, expected in record["files"].items():
        check(Path(filename).name == filename, "manifest uses local file names")
        raw = (directory / filename).read_bytes()
        check(expected == {"sha256": digest(raw), "bytes": len(raw)}, f"manifest matches {filename}")
    return record


def finalize(controller, project, spreadsheet):
    with controller.connection() as db:
        approved_sha = controller._approved(db, project, "requirements")
        approved = controller._artifact(db, project, "requirements")
        review = controller._artifact(db, project, "architecture")
    requirements, _ = inspect_package(Path(approved["path"]), approved_sha)
    check_coverage(item["id"] for item in requirements)
    prior_path = Path(review["path"])
    prior = parse(prior_path.read_text())
    source = prior_path.parent.parent
    original_raw = (source / "ARCHITECTURE_DRAFT.json").read_bytes()
    original = parse(original_raw.decode())
    contract = architecture_contract()
    check(digest(original_raw) == prior["original_sha256"], "original draft digest")
    check(prior["contract_sha256"] == digest(encoded(contract)), "contract digest")
    check(original["requirements_sha256"] == prior["requirements_sha256"] == approved_sha, "approved requirements digest")
    draft_manifest = verify_manifest(source, "ARCHITECTURE_SOURCE_MANIFEST.json")
    verify_manifest(prior_path.parent, "ARCHITECTURE_REVIEW_MANIFEST.json")
    checksums = draft_manifest["checkpoints"]
    check(set(checksums) == set(ARCHITECTURE_GROUPS), "all six checkpoint hashes available")
    job = f"{project}:architecture_generation"
    receipts = [item for item in controller.receipts() if item["job"] == job]
    controller_root = controller.path.parent
    by_id = {item["id"]: item for item in original["designs"]}
    for batch, ids in ARCHITECTURE_GROUPS.items():
        records = [by_id[rid] for rid in ids]
        check(digest(encoded(records)) == checksums[batch], f"{batch} checkpoint matches draft")
        winning = [row for row in receipts if row["batch"] == batch and "output_sha256" in row["data"]
                   and "error" not in row["data"]]
        check(len(winning) == 1, f"{batch} has one valid execution receipt")
        row = winning[0]
        receipt = row["data"]
        check(receipt["model"] == TAG and receipt["actual_runtime"] == {"digest": DIGEST, "context": 16384}
              and receipt["fallback_attempts"] == [] and receipt["tool_scope"] == "raw inference has no agent tools",
              f"{batch} pinned local execution")
        raw = (controller_root / "evidence" / "architecture" / batch / f"{row['seq']:02}" / "model-output.txt").read_bytes()
        check(digest(raw) == receipt["output_sha256"] and validate(raw.decode(), "architecture", ids) == records,
              f"{batch} original output matches terminal receipt and draft")
    revised, findings = compare(original["designs"], requirements, contract, encoded)
    for item in revised:
        item["component"] = COMPONENTS[item["id"]]
        item["original_open_questions"] = item["open_questions"]
        item["open_questions"] = QUESTIONS.get(item["id"], "No further decision identified for this requirement.")
    verify = verify_database((source / "DATABASE_SCHEMA.sql").read_text())
    csv_fixture()
    check(spreadsheet["observations"]["transformed"]["formula_cells"] == 0
          and spreadsheet["observations"]["arithmetic_control"]["formula_cells"] == 1, "spreadsheet fixture scope")
    verify.update(csv_round_trip="PASS", spreadsheet_import=spreadsheet, live_groups=len(ARCHITECTURE_GROUPS))
    attachments = {name: (source / name).read_bytes() for name in (
        "DATABASE_SCHEMA.sql", "API_CONTRACT.json", "COMPONENT_DESIGN.md")}
    decision_text = ["# Architecture decisions", "", "## Resolved against the central contract", "",
                     *[f"- {item}" for item in RESOLVED], "", "## Decisions for human review", "",
                     *[f"- {item}" for item in DECISIONS]]
    intro = ["# Revised equipment architecture", "", "Semantic review against the approved requirements and central contract.",
             "The original live draft and its checksums are preserved. Application test status is NOT_RUN.",
             "", "## Design and verification", ""]
    rows = []
    trace = io.StringIO(newline="")
    writer = csv.writer(trace, lineterminator="\n")
    writer.writerow(("Requirement", "Component", "Test", "Status"))
    for item in revised:
        rid = item["id"]
        rows.extend([f"### {rid} — {item['component']}", "", item["design"], "",
                     f"Verification — {item['verification']}", "", f"Open decision — {item['open_questions']}", ""])
        writer.writerow((rid, item["component"], f"TEST-{rid}", "NOT_RUN"))
    plan = ["# Verification plan", "", "Architecture fixtures checked the actual SQLite schema and a scoped CSV import.",
            "Application acceptance tests are NOT_RUN.", "",
            *[f"- TEST-{item['id']} · {item['verification']}" for item in revised],
            "", "Spreadsheet coverage is limited to the recorded LibreOffice version and headless import filter.",
            "Excel and finishing a CSV save/reopen cycle require separate verification."]
    attachments.update({
        "ARCHITECTURE_REVISED_DRAFT.md": ("\n".join(intro + rows) + "\n").encode(),
        "ARCHITECTURE_DECISIONS.md": ("\n".join(decision_text) + "\n").encode(),
        "VERIFICATION_PLAN.md": ("\n".join(plan) + "\n").encode(),
        "ARCHITECTURE_TRACEABILITY.csv": trace.getvalue().encode(),
        "ARCHITECTURE_VERIFICATION.json": encoded(verify),
    })
    review_packet = {**prior, "revision": review["revision"] + 1, "designs": revised, "semantic_review": findings,
                     "unresolved_design_decisions": DECISIONS, "resolved_contract_decisions": RESOLVED,
                     "previous_review_sha256": review["sha256"], "checkpoint_sha256": checksums,
                     "review_file_sha256": {key: digest(raw) for key, raw in attachments.items()}}
    raw = encoded(review_packet)
    directory = source / f"review-{review_packet['revision']}"
    attachments["ARCHITECTURE_REVISED_DRAFT.json"] = raw
    add_manifest(directory, "ARCHITECTURE_REVIEW_MANIFEST.json", attachments, checksums,
                 provenance={"original_sha256": prior["original_sha256"], "previous_review_sha256": review["sha256"]})
    path = directory / "ARCHITECTURE_REVISED_DRAFT.json"
    revision, sha = controller.publish_architecture_review(project, review["sha256"], path)
    return {"path": str(path), "revision": revision, "sha256": sha, "approval": "PENDING"}
