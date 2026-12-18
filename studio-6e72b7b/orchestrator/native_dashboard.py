"""Loopback management UI and read-only Star Office UI state adapter."""
import argparse
from contextlib import suppress
import difflib
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import signal
from threading import Thread
from time import time
from urllib.parse import parse_qs, urlsplit
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from benchmarks.model_transport import native
from generators.packages import encoded, write_once
from orchestrator.endurance_monitor import endurance_monitor_payload, list_endurance_runs, read_final_report
from orchestrator.local_chat import chat_response, models_payload
from orchestrator.native_endurance import is_usage_row_active
from orchestrator.native_policy import DEFAULT_ROLE_OUTPUT_BUDGETS, EXECUTION_MODES, model_timeout_policy
from orchestrator.native_profile import NATIVE, RESERVE, ROOT, preflight, profile_for, role_specs
from orchestrator.native_telemetry import system_resources
from orchestrator.native_worker import (ATTEMPTS, ORCHESTRATION_MODES, PREFIX, STAGES, Workflow,
                                        imported_bytes, job_id, model_digests, operator_lock, snapshot)
from orchestrator.runner import TAG

ASSETS = ROOT / "dashboard"
HOST = "127.0.0.1"
PORT = 19001
MAX_REQUEST = 48 * 1024
FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/chat.js": ("chat.js", "text/javascript"),
    "/i18n.js": ("i18n.js", "text/javascript"),
    "/chat.css": ("chat.css", "text/css"),
    "/office.js": ("office.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/vendor/star-office/layout.js": ("vendor/star-office/layout.js", "text/javascript"),
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/logo.png": ("logo.png", "image/png"),
}
OFFICE_LABELS = {
    "idle": "Idle",
    "planning": "Planning",
    "reading": "Reading",
    "coding": "Coding",
    "testing": "Testing",
    "reviewing": "Reviewing",
    "packaging": "Packaging",
    "documenting": "Documenting",
    "waiting_for_approval": "Waiting for approval",
    "paused": "Paused",
    "failed": "Failed",
    "unknown": "Offline or unknown",
}
ROLE_ACTIVE_STATE = {
    "main": ("planning", "writing"),
    "requirements": ("planning", "writing"),
    "architect": ("planning", "writing"),
    "developer": ("coding", "executing"),
    "qa": ("testing", "executing"),
    "security": ("reviewing", "researching"),
    "devops": ("packaging", "syncing"),
    "documentation": ("documenting", "writing"),
}
_LAST_LIVE_SAMPLE = {}


def read_resources(workflow):
    with workflow.connection() as db:
        telemetry = db.execute("SELECT sampled_at,payload FROM native_resources WHERE id=1").fetchone()
    if telemetry and time() - telemetry["sampled_at"] < 185:
        resources = json.loads(telemetry["payload"])
        resources["sampled_at"] = telemetry["sampled_at"]
        resources["telemetry_source"] = "worker"
    else:
        resources = {}
    if resources:
        free = resources.get("disk_free_bytes")
        if isinstance(free, (int, float)):
            resources["disk_reserve_bytes"] = RESERVE
            resources["disk_headroom_bytes"] = free - RESERVE
    return resources


def live_dashboard_resources(workflow):
    resources = read_resources(workflow)
    if resources and time() - resources.get("sampled_at", 0) < 15:
        return resources
    # Worker sample is absent or stale: take a read-only local sample for the dashboard UI.
    fresh = system_resources(ROOT, _LAST_LIVE_SAMPLE or resources)
    _LAST_LIVE_SAMPLE.clear()
    _LAST_LIVE_SAMPLE.update(fresh)
    try:
        resident = native("/api/ps", timeout=2)["models"]
        fresh["resident_models"] = [row["name"] for row in resident]
        fresh["resident_vram_bytes"] = sum(row.get("size_vram", 0) for row in resident)
    except (OSError, ValueError):
        fresh["resident_models"] = None
        fresh["resident_vram_bytes"] = None
    fresh["sampled_at"] = time()
    fresh["telemetry_source"] = "dashboard_readonly"
    free = fresh.get("disk_free_bytes")
    if isinstance(free, (int, float)):
        fresh["disk_reserve_bytes"] = RESERVE
        fresh["disk_headroom_bytes"] = free - RESERVE
    return fresh


def office_state(workflow, project=None, authenticated=False):
    now = time()
    with workflow.connection() as db:
        entries = db.execute("""
            SELECT j.id,j.project,p.title,j.stage,j.status,r.control,r.model,r.orchestration_mode,r.execution_mode,
            (SELECT action FROM workflow_events WHERE job=j.id ORDER BY seq DESC LIMIT 1) AS last_action,
            (SELECT strftime('%Y-%m-%dT%H:%M:%SZ', at) FROM workflow_events WHERE job=j.id ORDER BY seq DESC LIMIT 1) AS updated,
            o.accepted,
            (SELECT approval_source FROM native_validations WHERE job=j.id ORDER BY id DESC LIMIT 1) AS val_source,
            (SELECT decision FROM native_validations WHERE job=j.id ORDER BY id DESC LIMIT 1) AS val_decision,
            (SELECT started_at FROM native_turn_usage WHERE job=j.id ORDER BY started_at DESC LIMIT 1) AS turn_started,
            (SELECT payload FROM native_turn_usage WHERE job=j.id ORDER BY started_at DESC LIMIT 1) AS turn_payload
            FROM jobs j JOIN native_runs r ON r.project=j.project
            JOIN projects p ON p.id=j.project
            LEFT JOIN native_outputs o ON o.job=j.id
            WHERE j.stage LIKE ? AND (? IS NULL OR j.project=?)
            ORDER BY j.rowid DESC
            """, (PREFIX + "%", project, project)).fetchall()
    resources = read_resources(workflow)
    resident_models = resources.get("resident_models") if isinstance(resources.get("resident_models"), list) else []
    result = []
    for role, spec in role_specs().items():
        rows = [entry for entry in entries if entry["stage"] == PREFIX + role]
        active = next((entry for entry in rows if entry["status"] in {"RUNNING", "RECONCILIATION_REQUIRED"}), None)
        row = active or (rows[0] if rows else None)
        star_state = "unknown"
        o_state = "unknown"
        detail = OFFICE_LABELS["unknown"]
        turn = json.loads(row["turn_payload"]) if row and row["turn_payload"] else {}
        started_at = row["turn_started"] if row and row["turn_started"] else None
        elapsed = None
        controller_driven = bool(row and role == "main" and row["orchestration_mode"] == "deterministic")
        if row:
            if controller_driven:
                if row["status"] == "FAILED":
                    star_state, o_state, detail = "error", "failed", "Controller handoff failed"
                elif row["control"] == "PAUSED":
                    star_state, o_state, detail = "idle", "paused", "Controller-driven · Paused"
                elif row["control"] == "CANCELLED":
                    star_state, o_state, detail = "idle", "idle", "Controller-driven · Cancelled"
                elif row["status"] == "SUCCEEDED":
                    star_state, o_state, detail = "idle", "idle", "Controller-driven · Handoff ready"
                else:
                    star_state, o_state, detail = "idle", "idle", "Controller-driven (deterministic)"
            elif role == "qa" and is_usage_row_active(turn) and turn.get("qa_test_spec_prep") and row["last_action"] == "QA_TEST_SPEC_DISPATCH":
                star_state, o_state, detail = "executing", "testing", "Authoring acceptance tests"
                if started_at:
                    elapsed = max(0, int(now - started_at))
            elif row["status"] == "RECONCILIATION_REQUIRED":
                star_state, o_state, detail = "error", "failed", "Reconciliation required"
            elif row["status"] == "RUNNING":
                confirmed = (
                    (row["last_action"] == "NATIVE_DISPATCH" and row["model"] in resident_models)
                    or (row["last_action"] == "NATIVE_DISPATCH" and bool(turn.get("agent_turns")))
                )
                if confirmed:
                    tool = turn.get("tool_activity")
                    if tool == "read":
                        o_state, star_state = "reading", "researching"
                    elif tool in {"write", "edit"}:
                        o_state, star_state = "coding", "writing"
                    else:
                        o_state, star_state = ROLE_ACTIVE_STATE[role]
                    detail = OFFICE_LABELS[o_state]
                    if started_at:
                        elapsed = max(0, int(now - started_at))
                else:
                    star_state, o_state, detail = "unknown", "unknown", "Turn status unconfirmed"
            elif row["control"] == "PAUSED":
                star_state, o_state, detail = "idle", "paused", OFFICE_LABELS["paused"]
            elif row["control"] == "CANCELLED":
                star_state, o_state, detail = "idle", "idle", "Cancelled"
            elif row["accepted"] == 0:
                if row["val_decision"] == "POLICY_BLOCKED":
                    star_state, o_state, detail = "idle", "waiting_for_approval", "Policy-blocked · Human review"
                else:
                    star_state, o_state, detail = "idle", "waiting_for_approval", OFFICE_LABELS["waiting_for_approval"]
            elif row["status"] == "FAILED":
                star_state, o_state, detail = "error", "failed", "Stage failed"
            elif row["status"] in {"BLOCKED", "READY", "SUCCEEDED", "INTERRUPTED"}:
                if row["status"] == "SUCCEEDED" and row["val_source"] == "POLICY_VALIDATED":
                    star_state, o_state, detail = "idle", "idle", "Policy validated"
                else:
                    labels = {
                        "BLOCKED": "Waiting for handoff",
                        "READY": "Queued",
                        "SUCCEEDED": "Handoff accepted",
                        "INTERRUPTED": "Interrupted",
                    }
                    star_state, o_state, detail = "idle", "idle", labels[row["status"]]
        elif resources:
            star_state, o_state, detail = "idle", "idle", OFFICE_LABELS["idle"]

        actor_model = turn.get("model") or (row["model"] if row else None)
        actor = {
            "agentId": role,
            "name": spec["name"],
            "state": star_state,
            "office_state": o_state,
            "office_label": "Controller-driven" if controller_driven and o_state == "idle" else OFFICE_LABELS[o_state],
            "detail": detail,
            "bubbleText": detail,
            "isMain": role == "main",
            "controller_driven": controller_driven,
            "orchestration_mode": row["orchestration_mode"] if (row and role == "main") else None,
            "llm_invoked": False if controller_driven else None,
            "isDemo": False,
            "authStatus": "approved",
            "updated_at": row["updated"] if row else None,
            "elapsed_seconds": elapsed,
            "stage": role,
            "model": None if controller_driven else (actor_model if (row and o_state not in {"idle", "unknown"}) else None),
        }
        if authenticated and row:
            actor.update({
                "project": row["project"],
                "project_title": row["title"],
                "model": None if controller_driven else actor_model,
                "started_at": started_at,
                "agent_turns": 0 if controller_driven else turn.get("agent_turns", 0),
                "model_requests": 0 if controller_driven else turn.get("model_requests", 0),
                "completed_model_requests": 0 if controller_driven else turn.get("completed_model_requests", 0),
                "prompt_tokens": 0 if controller_driven else turn.get("prompt_tokens", 0),
                "output_tokens": 0 if controller_driven else turn.get("output_tokens", 0),
                "cloud_fallbacks": turn.get("cloud_fallbacks", 0),
                "tool_activity": None if controller_driven else turn.get("tool_activity"),
                "request_active": False if controller_driven else bool(turn.get("request_active")),
            })
        result.append(actor)
    return result, resources


def staged_imports():
    root = NATIVE / "imports"
    if not root.is_dir():
        return []
    found = []
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        files = []
        for item in sorted(entry.rglob("*")):
            if item.is_file() and not item.is_symlink():
                rel = item.relative_to(entry).as_posix()
                if len(files) < 24:
                    files.append(rel)
        found.append({"folder": entry.name, "files": files})
    return found


def list_verifications(project, sha):
    if not project or not sha:
        return []
    folder = profile_for(project) / "verification" / sha
    if not folder.is_dir():
        return []
    results = []
    for entry in sorted(folder.iterdir()):
        receipt_path = entry / "receipt.json"
        if not entry.is_dir() or not receipt_path.is_file():
            continue
        with suppress(OSError, ValueError, KeyError):
            receipt = json.loads(receipt_path.read_bytes())
            log_path = entry / "sandbox.log"
            log_text = ""
            if log_path.is_file():
                log_text = log_path.read_bytes()[:32768].decode("utf-8", errors="replace")
            results.append({
                "evidence_sha256": entry.name,
                "candidate_sha256": receipt.get("candidate_sha256"),
                "source_reviewed_by": receipt.get("source_reviewed_by"),
                "tests_sha256": receipt.get("tests_sha256"),
                "exit_code": receipt.get("tests", {}).get("exit_code"),
                "passed": receipt.get("tests", {}).get("exit_code") == 0,
                "log_preview": log_text,
            })
    return results


def stage_diff(workflow, project, role, sha):
    bundle = project_artifact(workflow, project, role, sha)
    profile = profile_for(project)
    baseline = {k: v for k, v in snapshot(profile).items() if k != "PROJECT_BRIEF.md"}
    folder = profile / "handoffs" / role / "files"
    produced = imported_bytes(folder, bundle.get("files", {})) if bundle.get("files") else {}
    diffs = []
    for name in sorted(set(baseline) | set(produced)):
        if name.endswith(".zip"):
            continue
        before = baseline.get(name, b"").decode("utf-8", errors="replace").splitlines(keepends=True)
        after = produced.get(name, b"").decode("utf-8", errors="replace").splitlines(keepends=True)
        if before == after:
            continue
        status = "added" if name not in baseline else ("deleted" if name not in produced else "modified")
        patch = "".join(difflib.unified_diff(before, after, fromfile=f"a/{name}", tofile=f"b/{name}"))
        diffs.append({"file": name, "status": status, "diff": patch[:32768]})
    return {"project": project, "role": role, "sha256": sha, "changes": diffs}


def overview(workflow, selected):
    actors, worker_resources = office_state(workflow, selected, authenticated=True)
    resources = live_dashboard_resources(workflow) if not worker_resources else worker_resources
    with workflow.connection() as db:
        projects = [dict(row) for row in db.execute("""
            SELECT r.project,p.title,r.model,r.control,r.submitted,r.orchestration_mode,r.execution_mode,
            (SELECT sha256 FROM native_submissions WHERE project=r.project) AS task_sha256,
            (SELECT sha256 FROM native_test_specs WHERE project=r.project) AS test_spec_sha256,
            (SELECT declared_by FROM native_test_specs WHERE project=r.project) AS test_spec_by,
            (SELECT source_label FROM native_test_specs WHERE project=r.project) AS test_spec_label,
            (SELECT origin FROM native_test_specs WHERE project=r.project) AS test_spec_origin
            FROM native_runs r
            JOIN projects p ON p.id=r.project ORDER BY p.rowid DESC LIMIT 100
            """)]
        for proj_item in projects:
            freeze_path = profile_for(proj_item["project"]) / "policy/TEST_SPEC_FREEZE.json"
            if freeze_path.is_file() and not freeze_path.is_symlink():
                with suppress(OSError, ValueError):
                    proj_item["test_spec_freeze"] = json.loads(freeze_path.read_bytes())
            cont_row = db.execute(
                "SELECT parent_project,reviewer,reused_stages_json,resume_stage,at FROM native_continuations WHERE project=?",
                (proj_item["project"],),
            ).fetchone()
            if cont_row:
                proj_item["continuation"] = {
                    "parent_project": cont_row["parent_project"],
                    "reviewer": cont_row["reviewer"],
                    "reused_stages": json.loads(cont_row["reused_stages_json"]),
                    "resume_stage": cont_row["resume_stage"],
                    "at": cont_row["at"],
                }
        raw_jobs = db.execute("""
            SELECT j.id,j.stage,j.status,n.orchestration_mode,n.execution_mode,o.packet_sha256,o.accepted,
            r.reviewer,r.evidence_sha256,
            (SELECT data FROM execution_receipts WHERE job=j.id ORDER BY rowid DESC LIMIT 1) AS last_receipt,
            (SELECT payload FROM native_turn_usage WHERE job=j.id ORDER BY attempt DESC LIMIT 1) AS last_usage,
            (SELECT count(*) FROM job_attempts WHERE job=j.id) AS attempts
            FROM jobs j
            JOIN native_runs n ON n.project=j.project LEFT JOIN native_outputs o ON o.job=j.id
            LEFT JOIN native_reviews r ON r.job=j.id WHERE j.project=? ORDER BY j.rowid
            """, (selected,)).fetchall()
        jobs = []
        human_interventions = []
        for row in raw_jobs:
            item = dict(row)
            receipt = json.loads(item.pop("last_receipt")) if item.get("last_receipt") else {}
            usage = json.loads(item.pop("last_usage")) if item.get("last_usage") else {}
            inference = receipt.get("inference") or usage
            role = item["stage"].removeprefix(PREFIX)
            val_rows = db.execute(
                """SELECT attempt,packet_sha256,decision,approval_source,checks_json,cross_review_json,
                   diagnostics_json,evidence_sha256,at FROM native_validations WHERE job=? ORDER BY id DESC LIMIT 5""",
                (item["id"],),
            ).fetchall()
            validations = []
            for vr in val_rows:
                validations.append({
                    "attempt": vr["attempt"],
                    "packet_sha256": vr["packet_sha256"],
                    "decision": vr["decision"],
                    "approval_source": vr["approval_source"],
                    "checks": json.loads(vr["checks_json"]),
                    "cross_review": json.loads(vr["cross_review_json"]) if vr["cross_review_json"] else None,
                    "diagnostics": json.loads(vr["diagnostics_json"]),
                    "evidence_sha256": vr["evidence_sha256"],
                    "at": vr["at"],
                })
            latest_val = validations[0] if validations else None
            item["validations"] = validations
            item["latest_validation"] = latest_val
            item["max_attempts"] = ATTEMPTS
            item["repair_attempts"] = max(0, (item["attempts"] or 0) - 1)
            item["controller_driven"] = bool(
                (role == "main" and item.get("orchestration_mode") == "deterministic")
                or receipt.get("controller_driven")
                or inference.get("controller_driven")
            )
            item["llm_invoked"] = False if item["controller_driven"] else bool(inference.get("agent_turns", 0))
            if item["controller_driven"]:
                item["approval_source"] = "CONTROLLER_DETERMINISTIC"
            elif item.get("reviewer") == "POLICY_VALIDATED":
                item["approval_source"] = "POLICY_VALIDATED"
            elif item.get("reviewer"):
                item["approval_source"] = f"HUMAN:{item['reviewer']}"
            elif latest_val and latest_val["decision"] == "POLICY_BLOCKED":
                item["approval_source"] = "POLICY_BLOCKED"
            elif item.get("accepted") == 0:
                item["approval_source"] = "PENDING_HUMAN_REVIEW"
            else:
                item["approval_source"] = None
            item["policy_blocked"] = bool(
                item.get("accepted") == 0 and latest_val and latest_val["decision"] == "POLICY_BLOCKED"
            )
            if item.get("accepted") == 0:
                human_interventions.append({
                    "stage": role,
                    "packet_sha256": item.get("packet_sha256"),
                    "reason": "policy_blocked" if item["policy_blocked"] else "human_review_gate",
                    "diagnostics": latest_val["diagnostics"] if latest_val else ["Awaiting operator SHA-256 review"],
                })
            elif latest_val and latest_val["decision"] == "POLICY_BLOCKED" and item["status"] in {"READY", "BLOCKED"}:
                human_interventions.append({
                    "stage": role,
                    "packet_sha256": None,
                    "reason": "policy_blocked",
                    "diagnostics": latest_val["diagnostics"],
                })
            elif item["status"] == "RECONCILIATION_REQUIRED":
                human_interventions.append({
                    "stage": role,
                    "packet_sha256": None,
                    "reason": "reconciliation_required",
                    "diagnostics": [receipt.get("error") or "Uncertain execution requires operator reconciliation"],
                })
            item["last_error"] = receipt.get("error")
            item["execution_strategy"] = receipt.get("execution_strategy") or ("tool_free_local_llm" if usage.get("tool_free") else None)
            item["model_routing"] = receipt.get("model_routing")
            item["effective_model"] = receipt.get("model") or usage.get("model")
            item["agent_turns"] = 0 if item["controller_driven"] else inference.get("agent_turns", 0)
            item["model_requests"] = 0 if item["controller_driven"] else inference.get("model_requests", 0)
            item["completed_model_requests"] = 0 if item["controller_driven"] else inference.get("completed_model_requests", 0)
            item["prompt_tokens"] = 0 if item["controller_driven"] else inference.get("prompt_tokens", 0)
            item["output_tokens"] = 0 if item["controller_driven"] else inference.get("output_tokens", 0)
            item["done_reason"] = None if item["controller_driven"] else inference.get("done_reason")
            item["truncated"] = False if item["controller_driven"] else bool(inference.get("truncated"))
            item["output_token_budget"] = None if item["controller_driven"] else inference.get("output_token_budget")
            item["cloud_fallbacks"] = inference.get("cloud_fallbacks", 0)
            item["duration_seconds"] = inference.get("duration_seconds")
            if role == "developer" and item.get("packet_sha256"):
                item["verifications"] = list_verifications(selected, item["packet_sha256"])
            else:
                item["verifications"] = []
            jobs.append(item)
        events = [dict(row) for row in db.execute("""
            SELECT e.seq, e.at, e.action, e.detail, j.stage FROM workflow_events e JOIN jobs j ON j.id=e.job
            JOIN native_runs n ON n.project=j.project
            WHERE j.project=? ORDER BY seq DESC LIMIT 60
            """, (selected,))]
    active_actor = next((a for a in actors if a["office_state"] in {
        "planning", "reading", "coding", "testing", "reviewing", "packaging", "documenting"
    }), None)
    active_summary = None
    if active_actor:
        active_summary = {
            "role": active_actor["agentId"],
            "name": active_actor["name"],
            "project": active_actor.get("project"),
            "stage": active_actor["stage"],
            "office_state": active_actor["office_state"],
            "office_label": active_actor["office_label"],
            "elapsed_seconds": active_actor.get("elapsed_seconds"),
            "model": active_actor.get("model"),
            "agent_turns": active_actor.get("agent_turns", 0),
            "model_requests": active_actor.get("model_requests", 0),
        }
    edit_session_authorized = bool(selected and (profile_for(selected) / "native_edit_session/AUTHORIZATION.json").is_file())
    return {
        "projects": projects,
        "jobs": jobs,
        "events": events,
        "actors": actors,
        "active_summary": active_summary,
        "resources": resources,
        "models": list(model_digests()),
        "model_timeouts": {tag: model_timeout_policy(tag) for tag in model_digests()},
        "role_output_budgets": {r: model_timeout_policy(TAG, r)["output_token_budget"] for r in DEFAULT_ROLE_OUTPUT_BUDGETS if r != "default"},
        "role_models": workflow.role_models(selected) if selected else {},
        "orchestration_modes": list(ORCHESTRATION_MODES),
        "execution_modes": list(EXECUTION_MODES),
        "human_interventions": human_interventions,
        "imports": staged_imports(),
        "developer_workflow": {
            "general_mode": "read_only_snapshot_structured_proposal",
            "disposable_native_edit_authorized": edit_session_authorized,
        },
    }


def project_artifact(workflow, project, role, sha):
    if role not in STAGES:
        raise ValueError("Unknown stage")
    with workflow.connection() as db:
        current = db.execute("SELECT packet_sha256 FROM native_outputs WHERE job=?", (job_id(project, role),)).fetchone()
    if not current or current[0] != sha:
        raise ValueError("Handoff is unavailable at this digest")
    return workflow.packet(project, role, sha)


def build_deliverable_zip(workflow, project, role, sha):
    bundle = project_artifact(workflow, project, role, sha)
    profile = profile_for(project)
    if role == "devops" and "candidate.zip" in bundle.get("files", {}):
        folder = profile / "handoffs/devops/files"
        return imported_bytes(folder, bundle["files"])["candidate.zip"], f"{project}-candidate.zip"
    if role == "release":
        accepted = bundle.get("accepted_handoffs", {})
        stream = BytesIO()
        with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
            archive.writestr(ZipInfo("release-packet.json"), encoded(bundle))
            if "developer" in accepted:
                dev = workflow.packet(project, "developer", accepted["developer"])
                dev_files = imported_bytes(profile / "handoffs/developer/files", dev.get("files", {}))
                for name, raw in sorted(dev_files.items()):
                    archive.writestr(ZipInfo(f"source/{name}"), raw)
            if "documentation" in accepted:
                doc = workflow.packet(project, "documentation", accepted["documentation"])
                doc_files = imported_bytes(profile / "handoffs/documentation/files", doc.get("files", {}))
                for name, raw in sorted(doc_files.items()):
                    archive.writestr(ZipInfo(f"docs/{name}"), raw)
        return stream.getvalue(), f"{project}-release-bundle.zip"
    if bundle.get("files"):
        folder = profile / "handoffs" / role / "files"
        files = imported_bytes(folder, bundle["files"])
        stream = BytesIO()
        with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
            for name, raw in sorted(files.items()):
                archive.writestr(ZipInfo(name), raw)
        return stream.getvalue(), f"{project}-{role}-artifacts.zip"
    raise ValueError("Package unavailable")


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *_):
        # Raw request values can include private project information.
        return

    def respond(self, status, body, kind="application/json", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        with suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def json(self, status, data):
        self.respond(status, encoded(data))

    def address_ok(self):
        expected = f"{HOST}:{self.server.server_port}"
        if self.headers.get("Host") != expected or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.json(403, {"error": "Loopback origin required"})
            return False
        return True

    def is_authorized(self):
        if self.local_browser_session():
            return True
        token = self.headers.get("Authorization", "")
        return token.isascii() and compare_digest(token, "Bearer " + self.server.token)

    def local_browser_session(self):
        return (getattr(self.server, "local_browser_access", False) and
                getattr(self.server, "read_only", False) and
                self.headers.get("Sec-Fetch-Site") == "same-origin" and
                self.headers.get("Sec-Fetch-Mode") == "same-origin")

    def authorized(self):
        if self.is_authorized():
            return True
        self.json(401, {"error": "Local access key required"})
        return False

    def do_GET(self):
        if not self.address_ok():
            return
        url = urlsplit(self.path)
        if url.path in FILES:
            filename, kind = FILES[url.path]
            ctype = kind + "; charset=utf-8" if kind.startswith("text/") else kind
            self.respond(200, (ASSETS / filename).read_bytes(), ctype)
            return
        if url.path == "/health":
            status = {"ok": True}
            if self.local_browser_session():
                status["local_session"] = True
            self.json(200, status)
            return
        workflow = self.server.workflow
        if url.path in {"/agents", "/status"}:
            authed = self.is_authorized()
            actors, _ = office_state(workflow, authenticated=authed)
            if url.path == "/agents":
                self.json(200, actors)
            else:
                active = next((a for a in actors if a["office_state"] in {
                    "planning", "reading", "coding", "testing", "reviewing", "packaging", "documenting"
                }), actors[0])
                self.json(200, active)
            return
        if not self.authorized():
            return
        args = parse_qs(url.query)
        try:
            project = args.get("project", [None])[0]
            if project:
                profile_for(project)
            if url.path == "/api/chat/models":
                self.json(200, models_payload())
            elif url.path == "/api/overview":
                data = overview(workflow, project)
                if getattr(self.server, "read_only", False):
                    data["read_only_mode"] = True
                self.json(200, data)
            elif url.path == "/api/endurance/runs":
                self.json(200, {"runs": list_endurance_runs(extra_roots=getattr(self.server, "endurance_roots", None))})
            elif url.path == "/api/endurance":
                req_run_id = args.get("run_id", [None])[0]
                if req_run_id == "":
                    req_run_id = None
                self.json(200, endurance_monitor_payload(
                    run_id=req_run_id,
                    evidence_dir=getattr(self.server, "endurance_dir", None) if not req_run_id else None,
                    read_only_mode=getattr(self.server, "read_only", False),
                    extra_roots=getattr(self.server, "endurance_roots", None),
                ))
            elif url.path == "/api/endurance/report":
                req_run_id = args.get("run_id", [None])[0]
                if req_run_id == "":
                    req_run_id = None
                fmt = args.get("format", ["md"])[0]
                download = args.get("download", ["0"])[0] == "1"
                try:
                    raw, mime, fname = read_final_report(
                        fmt=fmt,
                        run_id=req_run_id,
                        evidence_dir=getattr(self.server, "endurance_dir", None) if not req_run_id else None,
                        extra_roots=getattr(self.server, "endurance_roots", None),
                    )
                except FileNotFoundError:
                    self.json(404, {"error": "Final endurance report is not yet available"})
                    return
                hdrs = (("Content-Disposition", f"attachment; filename={fname}"),) if download else ()
                self.respond(200, raw, mime, hdrs)
            elif url.path == "/api/imports":
                self.json(200, {"imports": staged_imports()})
            elif url.path == "/api/verifications":
                sha = args["sha256"][0]
                self.json(200, {"verifications": list_verifications(project, sha)})
            elif url.path == "/api/diff":
                role = args["role"][0]
                sha = args["sha256"][0]
                self.json(200, stage_diff(workflow, project, role, sha))
            elif url.path in {"/api/artifact", "/api/package", "/api/file"}:
                role = args["role"][0]
                sha = args["sha256"][0]
                bundle = project_artifact(workflow, project, role, sha)
                if url.path == "/api/artifact":
                    self.json(200, bundle)
                elif url.path == "/api/file":
                    name = args["name"][0]
                    entry = bundle["files"][name]
                    if entry["bytes"] > MAX_REQUEST or name.endswith(".zip"):
                        raise ValueError("Preview supports bounded text artifacts only")
                    folder = profile_for(project) / "handoffs" / role / "files"
                    body = imported_bytes(folder, {name: entry})[name]
                    self.respond(200, body, "text/plain; charset=utf-8")
                else:
                    body, download_name = build_deliverable_zip(workflow, project, role, sha)
                    self.respond(200, body, "application/zip",
                                 (("Content-Disposition", f"attachment; filename={download_name}"),))
            else:
                self.json(404, {"error": "Endpoint unavailable"})
        except (ValueError, KeyError, TypeError, OSError):
            self.json(400, {"error": "Invalid request or artifact unavailable"})

    def do_POST(self):
        if not self.address_ok() or not self.authorized():
            return
        if self.path == "/api/chat/response":
            chat_response(self, HOST, MAX_REQUEST)
            return
        if self.path.startswith("/api/endurance"):
            self.json(405, {"error": "Endurance Monitor endpoints are strictly read-only"})
            return
        if getattr(self.server, "read_only", False):
            self.json(405, {"error": "Read-only endurance monitor; mutations are disabled"})
            return
        origin = f"http://{HOST}:{self.server.server_port}"
        if self.headers.get("Origin") != origin or self.headers.get_content_type() != "application/json":
            self.json(403, {"error": "Same-origin JSON required"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_REQUEST:
                raise ValueError("Request size exceeds the limit")
            body = json.loads(self.rfile.read(size))
            project = body["project"]
            profile_for(project)
            workflow = self.server.workflow
            preflight()
            if self.path == "/api/intake":
                listed = body.get("files", [])
                source = body.get("source")
                if bool(source) != bool(listed) or not isinstance(listed, list):
                    raise ValueError("Import requires a root and explicit relative file paths")
                if source:
                    allowed = (NATIVE / "imports").resolve(strict=True)
                    source = Path(source)
                    if not source.is_absolute():
                        source = allowed / source
                    source = source.resolve(strict=True)
                    if not source.is_relative_to(allowed) or source == allowed:
                        raise ValueError("Import an explicitly staged repository directory")
                sha = workflow.intake(
                    project,
                    body["title"],
                    body["brief"],
                    body.get("model", TAG),
                    source,
                    listed,
                    orchestration_mode=body.get("orchestration_mode", "deterministic"),
                    execution_mode=body.get("execution_mode", "autonomous"),
                )
                test_spec = body.get("test_spec")
                if isinstance(test_spec, str) and test_spec.strip():
                    reviewer = body.get("test_spec_reviewer", "")
                    workflow.bind_test_spec(project, test_spec.encode("utf-8"), reviewer,
                                            body.get("test_spec_label") or "dashboard-test-spec.py")
                self.json(201, {"sha256": sha})
            elif self.path == "/api/execution-mode":
                self.connection.settimeout(120)
                try:
                    with operator_lock():
                        result = workflow.set_execution_mode(
                            project,
                            body["execution_mode"],
                            body["reviewer"],
                            revalidate=bool(body.get("revalidate", True)),
                        )
                except BlockingIOError:
                    self.json(409, {"error": "Worker is currently executing a stage; retry after the turn finishes"})
                    return
                self.json(200, result)
            elif self.path == "/api/test-spec":
                test_spec = body.get("test_spec", "")
                if not isinstance(test_spec, str) or not test_spec.strip():
                    raise ValueError("Supply a Python unittest specification")
                result = workflow.bind_test_spec(
                    project,
                    test_spec.encode("utf-8"),
                    body["reviewer"],
                    body.get("label") or "dashboard-test-spec.py",
                )
                self.json(200, result)
            elif self.path == "/api/role-model":
                result = workflow.set_role_model(project, body["role"], body["model"], body["reviewer"])
                self.json(200, result)
            elif self.path == "/api/continue":
                new_project = body["new_project"]
                profile_for(new_project)
                result = workflow.continue_from_checkpoint(
                    project,
                    new_project,
                    body["reviewer"],
                    model=body.get("model") or None,
                    orchestration_mode=body.get("orchestration_mode") or None,
                    execution_mode=body.get("execution_mode") or None,
                    submit=bool(body.get("submit", True)),
                )
                self.json(201, result)
            elif self.path == "/api/control":
                task = body.get("task")
                if isinstance(task, str) and not task.strip():
                    task = None
                workflow.control(project, body["action"], task=task)
                self.json(200, {"ok": True})
            elif self.path == "/api/approve":
                workflow.approve(project, body["role"], body["reviewer"], body["sha256"], body.get("evidence_sha256"))
                self.json(200, {"ok": True})
            else:
                self.json(404, {"error": "Endpoint unavailable"})
        except ValueError as error:
            self.json(400, {"error": str(error)[:200]})
        except (KeyError, TypeError, AttributeError, OSError):
            self.json(400, {"error": "Invalid or unavailable project data"})


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    preflight()
    key = NATIVE / "dashboard.key"
    try:
        write_once(key, secrets.token_urlsafe(48).encode() + b"\n")
    except FileExistsError:
        pass
    key.chmod(0o600)
    with DashboardServer((HOST, args.port), Handler) as server:
        server.token = key.read_text().strip()
        server.workflow = Workflow()
        signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        signal.signal(signal.SIGINT, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        print(f"Local dashboard on http://{HOST}:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
