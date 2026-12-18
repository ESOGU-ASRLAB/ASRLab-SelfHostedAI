"""Prepare the hash-bound recovery gate for the verified offline hybrid candidate."""
from collections import Counter
import fcntl
import json
import os

from benchmarks.model_evaluation import ReadOnlyController, read
from generators.packages import encoded
from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import Controller, digest
from orchestrator.framework_integration import (
    ADAPTER, EVIDENCE, INTEGRATION_TEST, JOB, QUERY, QUERY_TEST, REVISION, require_references, reference,
)
from orchestrator.hybrid_plan import FRAMEWORK, REUSE, classify
from orchestrator.pilot import PROJECT, ROOT, STATE, put
from orchestrator.pilot_sandbox import IMAGE, LIMITS
from orchestrator.recovery_plan import ARCHITECTURE, CONTRACT, GRAPH, REQUIREMENTS, TESTS
from orchestrator.runner import DIGEST, TAG

PROVENANCE = EVIDENCE / "ARTIFACT_PROVENANCE.json"
PUBLIC_SEARCH = EVIDENCE / "PUBLIC_SEARCH_RECEIPT.json"
TASK_GRAPH = EVIDENCE / "IMPLEMENTATION_TASK_GRAPH.json"
PLAN = EVIDENCE / "RECOVERY_PLAN.json"
SNAPSHOT = STATE / "WORKFLOW_STATUS.json"

VERIFICATION = (
    ("D_hybrid_integration", "Offline composite passes the three original benchmark tasks and lifecycle tests."),
    ("D_integrated_application", "Assemble every approved interface and pass the full task and application suites."),
    ("D_browser_performance", "Record 100 browser request-to-render timings against 1,000 records. Nearest-rank p95 at most 2 seconds."),
    ("D_human_usability_acceptance", "Collect independent human register, search, update and export acceptance before release."),
    ("D_quality_assurance", "Run trusted full application tests, requirement traceability and approved compatibility checks."),
    ("D_defensive_security_review", "Review local boundaries, bound SQL, output handling, error redaction, CSV and backup controls."),
    ("D_traceability_and_dependency_inventory", "Record the 18 approved requirement mappings, exact source hashes and runtime dependency inventory."),
    ("D_offline_build_and_runtime", "Build and validate the digest-pinned local image offline, with loopback-only access and persistent data."),
    ("D_technical_documentation", "Verify instructions for startup, API, backup, restore, offline packaging and operation against the candidate."),
    ("D_release_candidate_validation", "Validate the exact candidate package and evidence, then stop at human Release Approval."),
)

FRAMEWORK_BINDINGS = {
    **FRAMEWORK,
    "state": "Reuse the approved exact-status rule in the equipment search adapter via validation.status.",
    "search": "Expose the verified equipment adapter listing(path, q='', state=None) through equipment.py.",
    "equipment_get": "Delegate to the verified lookup contract and close the read connection after converting its row.",
    "history_rows": "Use the fixed read contract with bound equipment_id and approved maintenance_date, id ordering.",
    "history_insert": "Keep the approved low-level insert_maintenance signature with a fixed bound INSERT and caller-owned transaction.",
    "history_read": "Use the existing lookup and ordered history reader with the approved include_deleted contract.",
    "entry": "Wire approved CLI and entrypoint to pinned infrastructure and exact application interfaces.",
}


def build_graph(manifest, history):
    dependency_map = classify()["requirements_traceability"]
    tests = read(GRAPH)["tasks"]
    routes = []
    for task in tests:
        key = task["id"]
        available = 0
        if key in REUSE:
            category, status = "A", "VERIFIED_FOR_PROPOSED_REUSE"
            implementation = {"checkpoint_sha256": manifest["historical_checkpoints"][key]}
        elif key in {"register", "history_append"}:
            source = next(row for row in manifest["revalidated_model_artifacts"] if row["model"] == "nemotron" and row["task"] == key)
            category, status = "A", "SEMANTIC_CORE_VERIFIED_ADAPTER_PENDING"
            implementation = {
                "core": source["files"]["assembled.py.txt"], "core_signature": source["approved_signature"],
                "adapter": (
                    "Validate the body, open and close the connection, supply the UTC stamp, and call the accepted core "
                    "inside framework.transactions.transaction(db, write=True). Preserve the public signature and return."
                ),
            }
        elif key in FRAMEWORK_BINDINGS:
            category = "B"
            status = "COMPONENT_VERIFIED_PRODUCT_WIRING_PENDING" if key in FRAMEWORK or key == "search" else "PENDING_AUTHORIZATION"
            implementation = {"framework": FRAMEWORK_BINDINGS[key]}
            if key == "search":
                implementation["adapter"] = manifest["project_search_adapter"]
        else:
            category, status = "C", "PENDING_AUTHORIZATION"
            available = max(0, 4 - history["recovery_calls"].get(key, 0))
            if not available:
                raise ValueError(f"An unresolved semantic task exhausted its lifetime budget: {key}")
            form = "exact_complete_python_function" if task["kind"] == "function" else "exact_existing_non_python_asset_contract"
            implementation = {"model": TAG, "response_form": form}
        routes.append({
            **task, "category": category, "status": status, "implementation": implementation,
            "independent_fixture": f"TaskTests.{task['test']}",
            "max_new_calls": available,
            "max_new_targeted_repairs": int(available > 1 and not history["recovery_repairs"].get(key, 0)),
        })
    known = {row["id"] for row in routes}
    gates = {key for key, _ in VERIFICATION}
    requirements = {f"FR-{i:03d}" for i in range(1, 13)} | {f"NFR-{i:03d}" for i in range(1, 7)}
    if set(dependency_map) != requirements or any(not units or set(units) - known - gates for units in dependency_map.values()):
        raise ValueError("The approved requirement mappings changed")
    return {
        "revision": REVISION, "architecture_sha256": ARCHITECTURE, "requirements_sha256": REQUIREMENTS,
        "approved_task_graph_sha256": digest(GRAPH.read_bytes()),
        "categories": {"A": "Verified artifact reuse", "B": "Deterministic framework", "C": "Nemotron semantic work",
                       "D": "Independent verification"},
        "tasks": routes, "requirements_traceability": dependency_map,
        "verification_tasks": [{"id": key, "category": "D", "acceptance": detail, "max_new_calls": 0,
                                "status": "VERIFIED_OFFLINE" if key == "D_hybrid_integration" else "PENDING"}
                               for key, detail in VERIFICATION],
    }


def historical_state(controller):
    result = {}
    with controller.connection() as db:
        for table in ("jobs", "implementation_recoveries", "workflow_events", "job_attempts", "execution_receipts",
                      "checkpoint_feedback", "checkpoints", "implementation_authorizations", "artifacts", "approvals"):
            identifier = "id" if table == "jobs" else "job"
            rows = db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            records = [{key: value.hex() if isinstance(value, bytes) else value
                        for key, value in dict(row).items()} for row in rows if dict(row).get(identifier) != JOB]
            result[table] = {"count": len(records), "sha256": digest(encoded(records))}
    return result


def attempt_history(controller):
    with controller.connection() as db:
        budget = db.execute("SELECT maximum FROM recovery_budget_limits WHERE project=?", (PROJECT,)).fetchone()[0]
        rows = db.execute(
            "SELECT j.stage,a.batch,a.kind FROM job_attempts a JOIN jobs j ON j.id=a.job "
            "WHERE j.project=? AND (j.stage='implementation' OR j.stage LIKE 'implementation_recovery/%')",
            (PROJECT,),
        ).fetchall()
    applied = [row for row in rows if row["stage"].startswith("implementation_recovery/")]
    return {"cumulative_limit": budget, "historical_calls": len(rows),
            "recovery_calls": dict(Counter(row["batch"] for row in applied)),
            "recovery_repairs": dict(Counter(row["batch"] for row in applied if row["kind"] == "repair"))}


def build_plan(manifest, graph, history):
    implementation = sum(task["max_new_calls"] for task in graph["tasks"])
    documentation = 4
    total = implementation + documentation
    if history["historical_calls"] + total > history["cumulative_limit"]:
        raise ValueError("Proposed plan exceeds the historical cumulative budget")
    operators = (
        ROOT / "orchestrator/framework_integration.py", ROOT / "orchestrator/framework_recovery_plan.py",
        ROOT / "orchestrator/controller.py", ROOT / "orchestrator/pilot_sandbox.py",
        ROOT / "benchmarks/model_transport.py", ROOT / "validators/recovery_code.py",
        ROOT / "validators/recovery_normalization.py", ROOT / "configs/role_permissions.json",
        ROOT / "configs/model_routing.example.json", ROOT / "contracts/roles.json",
        TESTS, QUERY, ADAPTER, QUERY_TEST, INTEGRATION_TEST,
    )
    return {
        "revision": REVISION, "project": PROJECT, "requirements_sha256": REQUIREMENTS,
        "architecture_revision": 2, "architecture_sha256": ARCHITECTURE, "contract": reference(CONTRACT),
        "task_graph": reference(TASK_GRAPH), "artifact_provenance": reference(PROVENANCE),
        "public_search_verification": reference(PUBLIC_SEARCH),
        "hybrid_candidate_sha256": manifest["candidate_sha256"],
        "hybrid_gate": {"offline_result": "PASS", "adoption": "PENDING_EXACT_PLAN_APPROVAL",
                        "standalone_model_qualification": "UNCHANGED",
                        "verified_subject_must_match_before_adoption": True},
        "authorization_scope": ["Adopt the deterministic read framework and equipment search adapter",
                                "Reuse the exact four historical checkpoints and two verified Nemotron semantic cores",
                                "Run the proposed local Nemotron Developer integration trial without role reassignment",
                                "Finish the local pilot and integrated acceptance",
                                "Run QA, defensive security review, offline packaging and technical documentation",
                                "Validate the release candidate and stop at human Release Approval"],
        "model": {"proposed_primary": TAG, "manifest_sha256": DIGEST,
                  "optional_evaluation_candidates": ["qwen2.5-coder:7b", "qwen2.5-coder:14b"],
                  "production_role_change": False, "automatic_fallback": False},
        "budgets": {**history, "new_implementation_calls": implementation,
                    "new_documentation_calls": documentation, "new_total_calls": total,
                    "per_recovery_task_lifetime": 4, "targeted_repairs_per_task_lifetime": 1,
                    "context_tokens": 16384, "maximum_output_tokens": 2048},
        "generation": {
            "python": "Supply the exact signature, approved dependencies and contract, relevant approved DDL and framework calls. "
                      "Return one complete definition, with imports supplied by the trusted assembler. Review the exact source "
                      "before unchanged task-scoped validation and independent sandbox behavior.",
            "assets": "Use existing approved HTML, CSS and JavaScript asset format and validators.",
            "example": "A caller owning db can fetch fixed bound SQL via Select(...).rows(db, value=validated_value). "
                       "Use transaction(db, write=True) only at the explicitly approved write-owning boundary.",
            "repair": "Use the exact failing independent diagnostic at most once for the task. No edits to model semantic code.",
        },
        "execution": {
            "sequence": ["software_development", "integrated_application_acceptance", "quality_assurance",
                         "defensive_security_review", "offline_packaging", "technical_documentation",
                         "release_candidate_validation", "human_release_approval"],
            "required_before_live_calls": "Record exact-plan authorization, recheck file and receipt hashes, and verify the same "
                                          "composite evidence and active controls. Claim the single controller job only after authorization.",
            "evidence_policy": "Use fresh plan-bound checkpoints only after independent verification. Adopt hashes through the "
                               "controller with explicit provenance. Never count deterministic reuse as an inference call.",
            "stop": ["Unresolved test or security gate", "Uncertain execution requires reconciliation",
                     "Exhausted task or total budget", "Required human gate"],
        },
        "controls": {"active_jobs": 1, "resident_models": 1, "sandbox_image": IMAGE,
                     "sandbox_limits": list(LIMITS), "transport": "OpenClaw local CLI via native Ollama wire recorder",
                     "external_service_exposure": False, "external_inference": False, "additional_model_downloads": False,
                     "production_credentials": False, "minimum_disk_reserve_bytes": 15 * 1024**3,
                     "external_storage": "Separately authorized verified archives only", "automatic_new_revision": False},
        "operator_inputs": [reference(path) for path in operators],
        "production_deployment_authorized": False, "final_release_authorized": False,
    }


def prepare():
    controller = ReadOnlyController(STATE / "orchestration.sqlite3")
    manifest = read(PROVENANCE)
    if manifest["hybrid_acceptance"] != "PASS" or manifest["production_checkpoint_promotion"]:
        raise ValueError("An independently verified, unpromoted hybrid candidate is required")
    require_references([manifest["query_framework"], manifest["project_search_adapter"], manifest["original_acceptance_suite"],
                        manifest["workload"], *manifest["historical_audits"]])
    require_references(result["log"] for result in manifest["evidence"].values())
    require_references(info["independent_revalidation"]["log"] for info in manifest["revalidated_model_artifacts"])
    for artifact in manifest["revalidated_model_artifacts"]:
        require_references(artifact["files"].values())
    subject = ROOT / manifest["candidate_directory"]
    candidate = ArtifactSet.capture({name: (subject / name).read_bytes() for name in manifest["candidate_files"]})
    candidate.require(manifest["candidate_sha256"])
    public_search = read(PUBLIC_SEARCH)
    require_references([public_search["log"]])
    if (public_search["exit_code"], public_search["image"], public_search["subject_sha256"], public_search["suite_sha256"]) != (
            0, IMAGE, candidate.sha256, digest(TESTS.read_bytes())):
        raise ValueError("The original public search test must pass against the exact composite")
    history = attempt_history(controller)
    graph = build_graph(manifest, history)
    put(TASK_GRAPH, encoded(graph))
    put(PLAN, encoded(build_plan(manifest, graph, history)))
    plan_sha = digest(PLAN.read_bytes())
    put(EVIDENCE / "RECOVERY_PLAN.sha256", f"{plan_sha}  {PLAN.relative_to(ROOT)}\n".encode())
    before = controller.status()
    if any(job["status"] in {"RUNNING", "RECONCILIATION_REQUIRED"} for job in before["jobs"]):
        raise ValueError("Resolve the active workflow job before preparing the recovery")
    recorded = any(job["id"] == JOB for job in before["jobs"])
    before_snapshot = EVIDENCE / "WORKFLOW_STATUS_BEFORE.json"
    if not recorded:
        if read(SNAPSHOT) != before:
            raise ValueError("Existing workflow snapshot differs from the controller")
        put(before_snapshot, SNAPSHOT.read_bytes())
    if read(before_snapshot) != {
        **before, "jobs": [row for row in before["jobs"] if row["id"] != JOB],
        "implementation_recoveries": [row for row in before["implementation_recoveries"] if row["job"] != JOB],
    }:
        raise ValueError("Historical workflow snapshot differs from the controller")
    historical = historical_state(controller)
    historical_path = EVIDENCE / "WORKFLOW_HISTORY_BEFORE.json"
    if not recorded:
        put(historical_path, encoded(historical))
    if read(historical_path) != historical:
        raise ValueError("Historical workflow evidence differs from the baseline")
    live = Controller(STATE / "orchestration.sqlite3")
    live.prepare_recovery(PROJECT, REVISION, ARCHITECTURE, REQUIREMENTS, plan_sha, digest(PROVENANCE.read_bytes()))
    if historical_state(controller) != historical:
        raise ValueError("Historical workflow rows changed during recovery preparation")
    after = controller.status()
    jobs = [row for row in after["jobs"] if row["id"] == JOB]
    recovery = [row for row in after["implementation_recoveries"] if row["job"] == JOB]
    if len(jobs) != 1 or jobs[0]["status"] != "BLOCKED" or len(recovery) != 1 or recovery[0]["authorized_at"] is not None:
        raise ValueError("Recovery preparation did not leave an unapproved blocked gate")
    if read(SNAPSHOT) not in (read(before_snapshot), after):
        raise ValueError("Workflow snapshot changed during recovery preparation")
    put(EVIDENCE / "PREPARATION_RECEIPT.json", encoded({
        "job": JOB, "state": "BLOCKED", "authorization": "PENDING", "plan_sha256": plan_sha,
        "verified_historical_tables": historical, "inference_calls": 0,
        "previous_workflow_snapshot": reference(EVIDENCE / "WORKFLOW_STATUS_BEFORE.json"),
    }))
    after_blob = encoded(after)
    staged = EVIDENCE / "WORKFLOW_STATUS_PREPARED.json"
    put(staged, after_blob)
    next_snapshot = SNAPSHOT.with_name(".WORKFLOW_STATUS.framework.tmp")
    put(next_snapshot, after_blob)
    os.replace(next_snapshot, SNAPSHOT)
    return {"job": JOB, "authorization": "PENDING", "plan_sha256": plan_sha}


if __name__ == "__main__":
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(prepare(), indent=2))
