"""Build deterministic review packages from independently validated checkpoints."""
import csv
import hashlib
import io
import json
from pathlib import Path

from generators.architecture import artifacts
from orchestrator.architecture_review import compare
from validators.architecture import csv_fixture, verify_database
from validators.structured import IDS, parse, validate

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contracts/equipment.json"


def architecture_contract():
    return parse(CONTRACT_PATH.read_text(encoding="utf-8"))


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def write_once(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("xb") as target:
        target.write(payload)


def table(rows):
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows(rows)
    return stream.getvalue().encode()


def add_manifest(directory, name, files, evidence, *, provenance=None):
    payload = {filename: {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
               for filename, raw in files.items()}
    manifest = {"files": payload, "checkpoints": evidence}
    if provenance is not None:
        manifest["provenance"] = provenance
    files[name] = encoded(manifest)
    for filename, raw in files.items():
        write_once(directory / filename, raw)
    for filename, record in payload.items():
        actual = (directory / filename).read_bytes()
        if len(actual) != record["bytes"] or hashlib.sha256(actual).hexdigest() != record["sha256"]:
            raise ValueError(f"Written artifact differs from its manifest: {filename}")


def package_requirements(directory, rows, evidence, *, provenance=None):
    rows = validate(encoded(rows).decode(), "requirements", IDS)
    matrix = [["Requirement", "Acceptance", "Test", "Status"]]
    srs = ["# Equipment Management System requirements", "",
           "Synthetic data only. Python standard library, SQLite, HTML/CSS and vanilla JavaScript.",
           "Local REST API and offline operation."]
    acceptance = ["# Acceptance criteria"]
    for row in rows:
        rid = row["id"]
        srs += ["", f"## {rid} — {row['title']}", "", row["requirement"]]
        acceptance += ["", f"## AC-{rid}", "", f"- Given {row['given']}",
                       f"- When {row['when']}", f"- Then {row['then']}"]
        matrix.append([rid, f"AC-{rid}", f"TEST-{rid}", "NOT_RUN"])
    files = {
        "REQUIREMENTS.json": encoded(rows),
        "SRS.md": ("\n".join(srs) + "\n").encode(),
        "ACCEPTANCE_CRITERIA.md": ("\n".join(acceptance) + "\n").encode(),
        "TRACEABILITY_MATRIX.csv": table(matrix),
        "REQUIREMENTS_REPORT.md": (
            "# Requirements validation\n\n"
            "Validated 12 functional and six non-functional requirements and 18 mappings. "
            "Software test status is NOT_RUN. Human approval is PENDING.\n"
        ).encode(),
    }
    add_manifest(directory, "SOURCE_MANIFEST.json", files, evidence, provenance=provenance)
    return directory / "REQUIREMENTS.json"


def package_architecture(directory, rows, baseline, evidence, *, requirements=None):
    ordered = sorted(rows, key=lambda row: IDS.index(row["id"]))
    ordered = validate(encoded(ordered).decode(), "architecture", IDS)
    contract = architecture_contract()
    designs, findings = compare(ordered, requirements, contract, encoded)
    design_files = artifacts(contract, designs, encoded)
    packet = {"status": "PENDING_HUMAN_APPROVAL", "requirements_sha256": baseline,
              "software_tests": "NOT_RUN", "implementation_authorized": False, "designs": ordered}
    revised = {"status": "PENDING_HUMAN_APPROVAL", "requirements_sha256": baseline,
               "original_sha256": hashlib.sha256(encoded(packet)).hexdigest(),
               "implementation_authorized": False, "software_tests": "NOT_RUN",
               "contract_sha256": hashlib.sha256(encoded(contract)).hexdigest(),
               "contract": contract, "designs": designs, "semantic_review": findings,
               "unresolved_design_decisions": contract["review_required"]}
    files = {
        "ARCHITECTURE_DRAFT.json": encoded(packet),
        "ARCHITECTURE_DRAFT.md": ("# Model-generated architecture draft\n\n" + "\n\n".join(
            f"## {row['id']} — {row['component']}\n\n{row['design']}\n\n"
            f"Verification — {row['verification']}\n\nOpen questions — {row['open_questions']}"
            for row in ordered) + "\n").encode(),
        "ARCHITECTURE_TRACEABILITY.csv": table([["Requirement", "Component", "Test", "Status"]] + [
            [row["id"], row["component"], f"TEST-{row['id']}", "NOT_RUN"] for row in ordered]),
        **design_files,
    }
    add_manifest(directory, "ARCHITECTURE_SOURCE_MANIFEST.json", files, evidence)
    receipt = verify_database((directory / "DATABASE_SCHEMA.sql").read_text(encoding="utf-8"))
    csv_fixture()
    receipt["csv_round_trip"] = "PASS"
    receipt["spreadsheet_import"] = "Requires the supported-version and import-mode evidence"
    revision = directory / "review"
    markdown = ["# Proposed architecture revision", "",
                "Human semantic approval pending. Implementation and deployment remain separately gated.", "",
                "## Endpoints", ""]
    markdown.extend(f"- `{method} {route}` — {behavior}" for method, route, behavior in contract["api"])
    markdown += ["", "## Proposed decisions", ""]
    markdown.extend(f"### {row['id']} — {row['component']}\n\n{row['design']}\n\nVerification — {row['verification']}\n"
                    for row in revised["designs"])
    review_files = {
        "ARCHITECTURE_REVISED_DRAFT.md": ("\n".join(markdown) + "\n").encode(),
        "ARCHITECTURE_VERIFICATION.json": encoded(receipt),
        **design_files,
    }
    revised["review_file_sha256"] = {name: hashlib.sha256(raw).hexdigest() for name, raw in review_files.items()}
    review_files["ARCHITECTURE_REVISED_DRAFT.json"] = encoded(revised)
    add_manifest(revision, "ARCHITECTURE_REVIEW_MANIFEST.json", review_files,
                 {"original_sha256": revised["original_sha256"]})
    return revision / "ARCHITECTURE_REVISED_DRAFT.json"
