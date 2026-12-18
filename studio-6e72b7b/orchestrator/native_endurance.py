"""Bounded continuous-operation monitor and 24-hour autonomous endurance harness.

Tracks all 7 persistent services, hardware/thermal/storage telemetry, endpoint health,
active inference lifecycle, containers, OOM/application errors, and optional bounded
autonomous SDLC workloads with safety gates and automatic final report generation.

Distinguishes infrastructure stability from autonomous software development outcomes.
Never auto-approves human production deployment gates, never fabricates missing metrics,
and never silently resets failed project budgets.
"""
import argparse
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
from threading import Event
from time import monotonic, time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from benchmarks.model_transport import native
from generators.packages import encoded, write_once
from orchestrator.controller import digest
from orchestrator.native_platform import PRIVATE_TEXT
from orchestrator.native_profile import NATIVE, RESERVE, ROOT, STATE, profile_for
from orchestrator.native_telemetry import system_resources
from orchestrator.native_worker import PREFIX, ROLES, STAGES, Workflow, job_id, model_digests
from orchestrator.pilot_sandbox import docker

USER_UNITS = (
    "asrlab-docker-rootless.service",
    "asrlab-openclaw-phase04.service",
    "asrlab-native-worker.service",
    "asrlab-native-dashboard.service",
)
SYSTEM_UNITS = (
    "ollama.service",
    "ssh.service",
    "rustdesk.service",
)
CORE_INFERENCE_UNITS = (
    "ollama.service",
    "asrlab-docker-rootless.service",
    "asrlab-openclaw-phase04.service",
    "asrlab-native-worker.service",
    "asrlab-native-dashboard.service",
)
MODEL_STORAGE_ROOT = Path("/srv/asrlab-data")
MODEL_STORAGE_UUID = "83664310-3c14-487b-8fc2-804fd492cd3c"
DASHBOARD_HEALTH_URL = "http://127.0.0.1:19001/health"
OLLAMA_VERSION_URL = "http://127.0.0.1:11434/api/version"
ENDURANCE_LOCK_PATH = NATIVE / "endurance.lock"
LATEST_RUN_POINTER = NATIVE / "endurance" / "LATEST_RUN.json"
MAX_SAMPLES_PER_FILE = 4500
MAX_SAMPLE_FILE_BYTES = 50 * 1024 * 1024
DEFAULT_MODEL = "qwen4:35b-a3b-q4_K_M"
OOM_PATTERN = re.compile(r"out of memory|killed process|oom-kill|invoked oom-killer", re.IGNORECASE)

DEFAULT_SAFETY_THRESHOLDS = {
    "min_root_free_gib_for_dispatch": 15.25,
    "min_model_storage_free_gib": 10.0,
    "min_ram_available_gib": 2.0,
    "max_cpu_temp_c_for_dispatch": 88.0,
    "resume_cpu_temp_c": 78.0,
    "max_gpu_temp_c_for_dispatch": 83.0,
    "resume_gpu_temp_c": 75.0,
    "max_nvme_temp_c_for_dispatch": 75.0,
    "resume_nvme_temp_c": 68.0,
    "min_remaining_minutes_for_dispatch": 60.0,
}


def _utc_now(ts=None):
    dt = datetime.fromtimestamp(ts, tz=timezone.utc) if ts is not None else datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path, raw_bytes):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(raw_bytes)
    os.replace(tmp, path)


def _redact_line(text):
    raw = text.encode("utf-8", errors="replace")
    if PRIVATE_TEXT.search(raw):
        return "[REDACTED_SENSITIVE_LINE]"
    return text.strip()[:240]


def _is_writable_dir(path):
    try:
        path = Path(path)
        return path.is_dir() and os.access(path, os.W_OK | os.X_OK)
    except OSError:
        return False


def resolve_evidence_dir(run_name, explicit_dir=None):
    """Select dedicated evidence directory preferring writable storage on /srv/asrlab-data."""
    if explicit_dir:
        target = Path(explicit_dir)
    elif _is_writable_dir(MODEL_STORAGE_ROOT / "endurance"):
        target = MODEL_STORAGE_ROOT / "endurance" / run_name
    elif _is_writable_dir(MODEL_STORAGE_ROOT):
        target = MODEL_STORAGE_ROOT / "endurance" / run_name
    elif _is_writable_dir(MODEL_STORAGE_ROOT / "qwen4-evaluation"):
        target = MODEL_STORAGE_ROOT / "qwen4-evaluation" / "endurance" / run_name
    else:
        target = NATIVE / "endurance" / run_name
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    return target


@contextmanager
def endurance_instance_lock(run_id, evidence_dir):
    """Prevent duplicate concurrent endurance runner instances via exclusive flock."""
    ENDURANCE_LOCK_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = ENDURANCE_LOCK_PATH.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            handle.seek(0)
            existing = handle.read().strip()
            raise RuntimeError(f"Another ASRLab endurance job is already active ({existing or 'locked'})") from err
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({
            "pid": os.getpid(),
            "run_id": run_id,
            "evidence_dir": str(evidence_dir),
            "started_at_utc": _utc_now(),
        }) + "\n")
        handle.flush()
        yield handle
    finally:
        with suppress(OSError):
            handle.seek(0)
            handle.truncate()
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _unit_state(unit, user=True):
    cmd = ["systemctl", "--user"] if user else ["systemctl"]
    cmd += ["show", unit, "--property=ActiveState,SubState,MainPID,ActiveEnterTimestampMonotonic,NRestarts"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
        if proc.returncode != 0:
            return {"unit": unit, "active_state": "unknown", "error": proc.stderr.strip()[:160]}
        props = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
        return {
            "unit": unit,
            "active_state": props.get("ActiveState", "unknown"),
            "sub_state": props.get("SubState", "unknown"),
            "main_pid": int(props.get("MainPID", "0") or 0),
            "restarts": int(props.get("NRestarts", "0") or 0),
            "active_since_monotonic_us": int(props.get("ActiveEnterTimestampMonotonic", "0") or 0),
        }
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        return {"unit": unit, "active_state": "unknown", "error": str(err)[:160]}


def detect_worker_processes():
    """Count live ASRLab worker/dashboard/endurance processes via /proc without spawning subshells."""
    workers = []
    dashboards = []
    endurances = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return {"worker_pids": [], "worker_count": None, "dashboard_pids": [], "endurance_pids": []}
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            parts = (entry / "cmdline").read_bytes().split(b"\x00")
            args = [p.decode("utf-8", errors="replace") for p in parts if p]
        except OSError:
            continue
        if not args:
            continue
        pid = int(entry.name)
        joined = " ".join(args)
        if "orchestrator.native_worker" in joined and "serve" in args:
            workers.append(pid)
        elif "orchestrator.native_dashboard" in joined:
            dashboards.append(pid)
        elif "orchestrator.native_endurance" in joined and "run" in args:
            endurances.append(pid)
    return {
        "worker_pids": sorted(workers),
        "worker_count": len(workers),
        "duplicate_workers": len(workers) > 1,
        "dashboard_pids": sorted(dashboards),
        "dashboard_count": len(dashboards),
        "endurance_pids": sorted(endurances),
        "endurance_count": len(endurances),
    }


def model_storage_status(mount_path=MODEL_STORAGE_ROOT):
    """Inspect model storage mount status and capacity without fabricating values."""
    mount_path = Path(mount_path)
    result = {
        "path": str(mount_path),
        "exists": mount_path.is_dir(),
        "mounted": False,
        "free_bytes": None,
        "total_bytes": None,
        "used_bytes": None,
        "fstype": None,
        "source": None,
        "uuid_matches": None,
    }
    if not result["exists"]:
        return result
    with suppress(OSError):
        result["mounted"] = os.path.ismount(mount_path)
    if result["mounted"]:
        with suppress(OSError):
            vol = os.statvfs(mount_path)
            result["free_bytes"] = vol.f_bavail * vol.f_frsize
            result["total_bytes"] = vol.f_blocks * vol.f_frsize
            result["used_bytes"] = max(0, (vol.f_blocks - vol.f_bfree) * vol.f_frsize)
        try:
            proc = subprocess.run(
                ["findmnt", "-rn", "-M", str(mount_path), "-o", "SOURCE,UUID,FSTYPE"],
                capture_output=True, text=True, timeout=3,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parts = proc.stdout.strip().split()
                if len(parts) >= 3:
                    result["source"], uuid_val, result["fstype"] = parts[0], parts[1], parts[2]
                    result["uuid_matches"] = (uuid_val == MODEL_STORAGE_UUID and result["fstype"] == "ext4")
        except (OSError, subprocess.SubprocessError):
            pass
    return result


def check_endpoints():
    """Probe loopback Ollama and Dashboard health endpoints without proxy."""
    opener = build_opener(ProxyHandler({}))
    ollama = {"reachable": False, "version": None, "latency_ms": None, "resident_models": None, "resident_vram_bytes": None}
    t0 = monotonic()
    try:
        with opener.open(OLLAMA_VERSION_URL, timeout=3) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        ollama["reachable"] = True
        ollama["version"] = payload.get("version")
        ollama["latency_ms"] = round((monotonic() - t0) * 1000.0, 1)
    except (OSError, ValueError, URLError) as err:
        ollama["error"] = str(err)[:120]
    try:
        resident = native("/api/ps", timeout=3)["models"]
        ollama["resident_models"] = [row["name"] for row in resident]
        ollama["resident_vram_bytes"] = sum(row.get("size_vram", 0) for row in resident)
        ollama["reachable"] = True
    except (OSError, ValueError):
        pass

    dashboard = {"reachable": False, "ok": False, "latency_ms": None}
    t1 = monotonic()
    try:
        with opener.open(DASHBOARD_HEALTH_URL, timeout=3) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        dashboard["reachable"] = True
        dashboard["ok"] = bool(payload.get("ok"))
        dashboard["latency_ms"] = round((monotonic() - t1) * 1000.0, 1)
    except (OSError, ValueError, URLError) as err:
        dashboard["error"] = str(err)[:120]

    return {"ollama": ollama, "dashboard": dashboard}


def sqlite_integrity_check(workflow, full=False):
    """Run read-only SQLite integrity verification across orchestration databases."""
    pragma = "PRAGMA integrity_check" if full else "PRAGMA quick_check"
    targets = []
    for candidate in (STATE / "orchestration.sqlite3", Path(workflow.path)):
        if candidate.is_file() and str(candidate) not in {str(t) for t in targets}:
            targets.append(candidate)
    results = {}
    all_ok = True
    for db_path in targets:
        try:
            with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5) as conn:
                rows = [row[0] for row in conn.execute(pragma).fetchall()]
            ok = rows == ["ok"]
            results[str(db_path)] = {"ok": ok, "mode": "full" if full else "quick", "detail": rows[:5]}
            if not ok:
                all_ok = False
        except (OSError, sqlite3.Error) as err:
            results[str(db_path)] = {"ok": False, "mode": "full" if full else "quick", "error": str(err)[:160]}
            all_ok = False
    return {"all_ok": all_ok, "databases": results}


def container_inventory():
    try:
        _, proc = docker("ps", "-a", "--filter", "name=asrlab-", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}", timeout=6)
        if proc.returncode != 0:
            return {"reachable": False, "running": [], "running_count": 0, "exited_count": 0, "total": 0}
        running = []
        exited = 0
        total = 0
        for line in proc.stdout.decode(errors="replace").splitlines():
            if not line.strip():
                continue
            total += 1
            parts = line.split("\t")
            state = parts[1] if len(parts) >= 2 else ""
            if state == "running":
                running.append({"name": parts[0], "status": parts[2] if len(parts) > 2 else ""})
            elif state == "exited":
                exited += 1
        return {
            "reachable": True,
            "running": running,
            "running_count": len(running),
            "exited_count": exited,
            "total": total,
        }
    except (OSError, subprocess.SubprocessError):
        return {"reachable": False, "running": [], "running_count": 0, "exited_count": 0, "total": 0}


def collect_system_errors(since_epoch):
    """Inspect real kernel OOM events and service error logs since endurance start."""
    since_arg = f"@{int(since_epoch)}"
    oom_events = []
    kernel_readable = False
    try:
        proc = subprocess.run(
            ["journalctl", "-k", "--since", since_arg, "--no-pager", "-o", "short-iso"],
            capture_output=True, text=True, timeout=5,
        )
        if proc.returncode == 0:
            kernel_readable = True
            for line in proc.stdout.splitlines():
                if OOM_PATTERN.search(line):
                    oom_events.append(_redact_line(line))
    except (OSError, subprocess.SubprocessError):
        pass

    service_errors = []
    service_journal_readable = False
    cmd_user = ["journalctl", "--user", "-p", "err", "--since", since_arg, "--no-pager", "-o", "short-iso"]
    for unit in USER_UNITS:
        cmd_user += ["-u", unit]
    try:
        proc = subprocess.run(cmd_user, capture_output=True, text=True, timeout=5)
        if proc.returncode == 0:
            service_journal_readable = True
            for line in proc.stdout.splitlines():
                if line.strip() and not line.startswith("--"):
                    service_errors.append(_redact_line(line))
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        proc = subprocess.run(
            ["journalctl", "-u", "ollama.service", "-p", "err", "--since", since_arg, "--no-pager", "-o", "short-iso"],
            capture_output=True, text=True, timeout=5,
        )
        if proc.returncode == 0:
            service_journal_readable = True
            for line in proc.stdout.splitlines():
                if line.strip() and not line.startswith("--"):
                    service_errors.append(_redact_line(line))
    except (OSError, subprocess.SubprocessError):
        pass

    return {
        "kernel_journal_readable": kernel_readable,
        "oom_event_count": len(oom_events),
        "oom_events_recent": oom_events[-10:],
        "service_journal_readable": service_journal_readable,
        "service_error_count": len(service_errors),
        "service_errors_recent": service_errors[-10:],
    }


TERMINAL_REQUEST_STATES = {"completed", "timed_out", "aborted", "cancelled", "error", "failed"}


def is_usage_row_active(payload):
    """True iff transport lifecycle evidence indicates an active or unresolved in-flight request.

    Never relies solely on project control state: a genuinely active request blocks overlapping
    inference even if its project was paused mid-turn, whereas terminal historical rows never
    masquerade as active execution even when a legacy qa_test_spec_prep flag remained true.
    """
    if not isinstance(payload, dict):
        return False
    if payload.get("request_active") is True:
        return True
    state = str(payload.get("request_terminal_state") or "").strip().lower()
    has_end = (payload.get("finished_at") is not None) or (payload.get("request_ended_at") is not None)
    if state == "in_flight" and not has_end:
        return True
    if payload.get("qa_test_spec_prep") is True:
        if state in TERMINAL_REQUEST_STATES or has_end:
            return False
        # Fail-closed when qa_test_spec_prep=True has no terminal state or end timestamp.
        return True
    return False


def workflow_counters(workflow, since_utc=None):
    with workflow.connection() as db:
        status_rows = db.execute(
            "SELECT status, count(*) AS cnt FROM jobs WHERE stage LIKE ? GROUP BY status",
            (PREFIX + "%",),
        ).fetchall()
        statuses = {row["status"]: row["cnt"] for row in status_rows}
        pending_reviews = db.execute(
            "SELECT count(*) FROM native_outputs WHERE accepted=0"
        ).fetchone()[0]
        running_rows = db.execute(
            """SELECT j.id, j.project, j.stage, r.model, r.orchestration_mode, r.execution_mode
               FROM jobs j JOIN native_runs r ON r.project=j.project
               WHERE j.status='RUNNING' AND j.stage LIKE ?""",
            (PREFIX + "%",),
        ).fetchall()
        running_jobs = len(running_rows)
        queue_depth = db.execute(
            """SELECT count(*) FROM jobs j JOIN native_runs r ON r.project=j.project
               WHERE j.status='READY' AND j.stage LIKE ? AND r.control='ACTIVE'""",
            (PREFIX + "%",),
        ).fetchone()[0]
        reconciliation_required = statuses.get("RECONCILIATION_REQUIRED", 0)

        active_execution = None
        last_completed_execution = None
        recent_usage = db.execute(
            "SELECT job, attempt, started_at, payload FROM native_turn_usage ORDER BY started_at DESC LIMIT 8"
        ).fetchall()
        for urow in recent_usage:
            with suppress(ValueError, TypeError):
                up = json.loads(urow["payload"])
                if not is_usage_row_active(up) and last_completed_execution is None:
                    proj_name = urow["job"].split(":", 1)[0]
                    last_completed_execution = {
                        "project": proj_name,
                        "role": "qa_test_spec" if int(urow["attempt"]) < 0 else urow["job"].split(PREFIX, 1)[-1],
                        "model": up.get("model"),
                        "attempt": abs(int(urow["attempt"])),
                        "request_terminal_state": up.get("request_terminal_state", "completed"),
                        "finished_at": up.get("finished_at") or up.get("request_ended_at"),
                        "prompt_tokens": int(up.get("prompt_tokens", 0) or 0),
                        "output_tokens": int(up.get("output_tokens", 0) or 0),
                    }
                    break
        if running_rows:
            row = running_rows[0]
            role = row["stage"].removeprefix(PREFIX)
            usage_row = db.execute(
                "SELECT attempt, started_at, payload FROM native_turn_usage WHERE job=? ORDER BY attempt DESC LIMIT 1",
                (row["id"],),
            ).fetchone()
            usage_payload = {}
            if usage_row:
                with suppress(ValueError, TypeError):
                    usage_payload = json.loads(usage_row["payload"])
            active_execution = {
                "project": row["project"],
                "role": role,
                "model": usage_payload.get("model") or row["model"],
                "orchestration_mode": row["orchestration_mode"],
                "execution_mode": row["execution_mode"],
                "attempt": usage_row["attempt"] if usage_row else None,
                "turn_started_at": usage_row["started_at"] if usage_row else None,
                "request_active": bool(usage_payload.get("request_active", False)),
                "request_terminal_state": usage_payload.get("request_terminal_state", "in_flight"),
                "stream_chunks": int(usage_payload.get("stream_chunks", 0) or 0),
                "tool_activity": usage_payload.get("tool_activity"),
                "last_activity_at": usage_payload.get("last_activity_at"),
                "model_requests": int(usage_payload.get("model_requests", 0) or 0),
                "completed_model_requests": int(usage_payload.get("completed_model_requests", 0) or 0),
            }
        else:
            # Check strictly for genuinely active or uncertain non-terminal pre-Developer QA/LLM requests.
            for urow in recent_usage:
                with suppress(ValueError, TypeError):
                    up = json.loads(urow["payload"])
                    if is_usage_row_active(up):
                        proj_name = urow["job"].split(":", 1)[0]
                        run_meta = db.execute(
                            "SELECT model, orchestration_mode, execution_mode FROM native_runs WHERE project=?",
                            (proj_name,),
                        ).fetchone()
                        active_execution = {
                            "project": proj_name,
                            "role": "qa_test_spec" if int(urow["attempt"]) < 0 else urow["job"].split(PREFIX, 1)[-1],
                            "model": up.get("model") or (run_meta["model"] if run_meta else None),
                            "orchestration_mode": run_meta["orchestration_mode"] if run_meta else None,
                            "execution_mode": run_meta["execution_mode"] if run_meta else None,
                            "attempt": abs(int(urow["attempt"])),
                            "turn_started_at": urow["started_at"],
                            "request_active": bool(up.get("request_active", False)),
                            "request_terminal_state": up.get("request_terminal_state", "in_flight"),
                            "stream_chunks": int(up.get("stream_chunks", 0) or 0),
                            "tool_activity": up.get("tool_activity"),
                            "last_activity_at": up.get("last_activity_at"),
                            "model_requests": int(up.get("model_requests", 0) or 0),
                            "completed_model_requests": int(up.get("completed_model_requests", 0) or 0),
                        }
                        break

        turns = 0
        model_requests = 0
        completed_requests = 0
        cloud_fallbacks = 0
        prompt_tokens = 0
        output_tokens = 0
        rejected_requests = 0
        for (raw,) in db.execute("SELECT payload FROM native_turn_usage"):
            with suppress(ValueError, TypeError):
                item = json.loads(raw)
                turns += int(item.get("agent_turns", 0) or 0)
                model_requests += int(item.get("model_requests", 0) or 0)
                completed_requests += int(item.get("completed_model_requests", 0) or 0)
                cloud_fallbacks += int(item.get("cloud_fallbacks", 0) or 0)
                prompt_tokens += int(item.get("prompt_tokens", 0) or 0)
                output_tokens += int(item.get("output_tokens", 0) or 0)
                rejected_requests += int(item.get("rejected_requests", 0) or 0)

        workflow_errors_since = {}
        if since_utc:
            since_sql = since_utc.replace("T", " ").rstrip("Z")
            for action_row in db.execute(
                """SELECT action, count(*) AS cnt FROM workflow_events
                   WHERE at >= ? AND action IN ('VALIDATION_FAILED','TRUNCATED_RESPONSE','RECONCILIATION_REQUIRED','FAILED')
                   GROUP BY action""",
                (since_sql,),
            ).fetchall():
                workflow_errors_since[action_row["action"]] = action_row["cnt"]

    return {
        "jobs_by_status": statuses,
        "completed_jobs": statuses.get("SUCCEEDED", 0),
        "failed_jobs": statuses.get("FAILED", 0),
        "interrupted_jobs": statuses.get("INTERRUPTED", 0) + reconciliation_required,
        "reconciliation_required": reconciliation_required,
        "running_jobs": running_jobs,
        "queue_depth": queue_depth,
        "active_execution": active_execution,
        "last_completed_execution": last_completed_execution,
        "pending_human_reviews": pending_reviews,
        "agent_turns": turns,
        "model_requests": model_requests,
        "completed_model_requests": completed_requests,
        "prompt_tokens": prompt_tokens,
        "output_tokens": output_tokens,
        "rejected_requests": rejected_requests,
        "cloud_fallback_count": cloud_fallbacks,
        "error_events_since_start": workflow_errors_since,
    }


def collect_snapshot(workflow, previous_resources=None, check_systemd=True, check_docker=True,
                     check_endpoints_flag=True, check_processes=True, check_errors_since=None,
                     since_utc=None, check_model_storage=True):
    resources = system_resources(ROOT, previous_resources or {})
    endpoints = check_endpoints() if check_endpoints_flag else {
        "ollama": {"reachable": None, "version": None, "resident_models": None, "resident_vram_bytes": None},
        "dashboard": {"reachable": None, "ok": None},
    }
    ollama_ep = endpoints["ollama"]
    resources["resident_models"] = ollama_ep.get("resident_models")
    resources["resident_vram_bytes"] = ollama_ep.get("resident_vram_bytes")
    free = resources.get("disk_free_bytes")
    if isinstance(free, (int, float)):
        resources["disk_reserve_bytes"] = RESERVE
        resources["disk_headroom_bytes"] = free - RESERVE
        resources["disk_reserve_preserved"] = free >= RESERVE

    storage = model_storage_status(MODEL_STORAGE_ROOT) if check_model_storage else None
    if storage is not None:
        resources["model_storage"] = storage

    counts = workflow_counters(workflow, since_utc=since_utc)
    services = {}
    if check_systemd:
        for unit in USER_UNITS:
            services[unit] = _unit_state(unit, user=True)
        for unit in SYSTEM_UNITS:
            services[unit] = _unit_state(unit, user=False)
    containers = container_inventory() if check_docker else {
        "reachable": None, "running": [], "running_count": 0, "exited_count": 0, "total": 0
    }
    orphaned_containers = [
        item["name"] for item in containers.get("running", [])
        if item["name"].startswith(("asrlab-sdlc-", "asrlab-edit-", "asrlab-test-", "asrlab-native-"))
        and counts["running_jobs"] == 0
    ]
    processes = detect_worker_processes() if check_processes else {
        "worker_count": None, "duplicate_workers": False, "worker_pids": [],
        "dashboard_count": None, "endurance_count": None,
    }
    system_errors = collect_system_errors(check_errors_since) if check_errors_since is not None else None

    all_services_active = bool(services) and all(s.get("active_state") == "active" for s in services.values())
    core_services_active = bool(services) and all(
        services.get(u, {}).get("active_state") == "active" for u in CORE_INFERENCE_UNITS
    )
    resident_models = resources.get("resident_models") or []
    overlapping_inference = bool(
        counts["running_jobs"] > 1
        or len(resident_models) > 1
        or bool(processes.get("duplicate_workers"))
    )
    active_exec = counts.get("active_execution")
    inference_in_flight = bool(active_exec and active_exec.get("request_active"))

    return {
        "timestamp_utc": _utc_now(),
        "epoch": round(time(), 3),
        "human_review_auto_approval_enabled": False,
        "distinction": {
            "service_availability_all_active": all_services_active,
            "core_inference_services_active": core_services_active,
            "inference_active_now": inference_in_flight,
            "model_resident_now": bool(resident_models),
            "overlapping_inference_detected": overlapping_inference,
            "autonomous_completion_note": "Production deployment gates remain strictly human-approved; endurance reports infrastructure stability separately from autonomous workload outcomes.",
        },
        "services": services,
        "endpoints": endpoints,
        "processes": processes,
        "workflow": counts,
        "resources": resources,
        "containers": {
            "reachable": containers.get("reachable"),
            "running_count": containers.get("running_count", 0),
            "exited_count": containers.get("exited_count", 0),
            "total": containers.get("total", 0),
            "orphaned_sdlc_containers": orphaned_containers,
            "orphaned_count": len(orphaned_containers),
        },
        "system_errors": system_errors,
    }


def _parse_sql_utc(text):
    if not text:
        return None
    try:
        dt = datetime.strptime(str(text).strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def collect_project_metrics(workflow, project, schedule_meta=None):
    """Collect real measured per-project SDLC metrics from SQLite and immutable artifacts."""
    schedule_meta = schedule_meta or {}
    base = {
        "project": project,
        "title": schedule_meta.get("title"),
        "kind": schedule_meta.get("kind"),
        "offset_minutes": schedule_meta.get("offset_minutes"),
        "dispatch_status": schedule_meta.get("dispatch_status", "unknown"),
        "project_status": "NOT_STARTED",
        "pause_reason": None,
        "submitted_at_utc": schedule_meta.get("dispatched_at_utc"),
        "completed_at_utc": None,
        "total_completion_seconds": None,
        "stage_statuses": {},
        "stage_durations_seconds": {},
        "prompt_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "agent_turns": 0,
        "model_requests": 0,
        "completed_model_requests": 0,
        "cross_review_requests": 0,
        "retry_count": 0,
        "automatic_repairs_succeeded": 0,
        "auto_reconciliations": 0,
        "model_switches": 0,
        "models_used": [],
        "independent_tests": None,
        "release_candidate": {"reached": False, "packet_sha256": None, "deployment_authorized": False},
        "cloud_fallbacks": 0,
        "failure_reasons": [],
    }
    with workflow.connection() as db:
        proj_row = db.execute("SELECT id, title FROM projects WHERE id=?", (project,)).fetchone()
        if not proj_row:
            dstat = schedule_meta.get("dispatch_status")
            run_finished = bool(schedule_meta.get("run_finished", False))
            elapsed_min = schedule_meta.get("elapsed_minutes")
            offset_min = schedule_meta.get("offset_minutes")
            if dstat == "skipped_safety" or run_finished:
                base["project_status"] = "NOT_STARTED"
                if schedule_meta.get("dispatch_error"):
                    base["failure_reasons"].append(f"not_started: {schedule_meta['dispatch_error']}")
            elif dstat == "dispatch_failed":
                base["project_status"] = "FAILED"
                if schedule_meta.get("dispatch_error"):
                    base["failure_reasons"].append(f"dispatch_failed: {schedule_meta['dispatch_error']}")
            elif dstat == "pending":
                if isinstance(elapsed_min, (int, float)) and isinstance(offset_min, (int, float)) and elapsed_min < offset_min:
                    base["project_status"] = "SCHEDULED"
                else:
                    base["project_status"] = "PENDING"
            else:
                base["project_status"] = "NOT_STARTED"
            return base
        base["title"] = proj_row["title"]
        run_row = db.execute(
            "SELECT model, control, submitted, orchestration_mode, execution_mode FROM native_runs WHERE project=?",
            (project,),
        ).fetchone()
        jobs = db.execute(
            "SELECT id, stage, status FROM jobs WHERE project=? AND stage LIKE ?",
            (project, PREFIX + "%"),
        ).fetchall()
        job_map = {row["stage"].removeprefix(PREFIX): row for row in jobs}
        base["stage_statuses"] = {stage: job_map[stage]["status"] for stage in STAGES if stage in job_map}
        job_ids = [row["id"] for row in jobs]

        # Check whether any usage row for this project is genuinely active right now.
        has_active_usage = False
        if job_ids:
            ph_act = ",".join("?" * len(job_ids))
            for (raw_u,) in db.execute(
                f"SELECT payload FROM native_turn_usage WHERE job IN ({ph_act}) ORDER BY started_at DESC LIMIT 4",
                job_ids,
            ).fetchall():
                with suppress(ValueError, TypeError):
                    if is_usage_row_active(json.loads(raw_u)):
                        has_active_usage = True
                        break

        # Determine exact P2 project status strictly from persisted SQLite state.
        release_status = base["stage_statuses"].get("release")
        if release_status == "SUCCEEDED":
            base["project_status"] = "COMPLETED"
        elif any(s in {"FAILED", "RECONCILIATION_REQUIRED"} for s in base["stage_statuses"].values()):
            base["project_status"] = "FAILED"
        elif run_row and run_row["control"] == "CANCELLED":
            base["project_status"] = "CANCELLED"
        elif any(s == "RUNNING" for s in base["stage_statuses"].values()) or has_active_usage:
            base["project_status"] = "RUNNING"
        elif run_row and run_row["control"] == "PAUSED":
            policy_block_row = None
            if job_ids:
                ph_pb = ",".join("?" * len(job_ids))
                policy_block_row = db.execute(
                    f"""SELECT stage, diagnostics_json FROM native_validations
                        WHERE job IN ({ph_pb}) AND decision='POLICY_BLOCKED'
                        ORDER BY id DESC LIMIT 1""",
                    job_ids,
                ).fetchone()
            if policy_block_row:
                base["project_status"] = "POLICY_BLOCKED_PAUSED"
                diag_txt = ""
                with suppress(ValueError, TypeError):
                    diags = json.loads(policy_block_row["diagnostics_json"] or "[]")
                    if isinstance(diags, list) and diags:
                        diag_txt = "; ".join(str(x) for x in diags[:2])[:280]
                base["pause_reason"] = f"{policy_block_row['stage']}: {diag_txt or 'POLICY_BLOCKED'}"
                base["failure_reasons"].append(base["pause_reason"])
            else:
                base["project_status"] = "OPERATOR_PAUSED"
                base["pause_reason"] = "Paused by operator control"
        elif any(s == "READY" for s in base["stage_statuses"].values()):
            succeeded_any = any(s == "SUCCEEDED" for s in base["stage_statuses"].values())
            base["project_status"] = "RUNNING" if succeeded_any else "SUBMITTED"
        else:
            base["project_status"] = "NOT_STARTED"

        for stage in STAGES:
            row = job_map.get(stage)
            if row and row["status"] in {"FAILED", "RECONCILIATION_REQUIRED"}:
                ev_row = db.execute(
                    """SELECT action, detail FROM workflow_events
                       WHERE job=? AND detail IS NOT NULL AND detail != ''
                       ORDER BY seq DESC LIMIT 1""",
                    (row["id"],),
                ).fetchone()
                fb_row = db.execute(
                    "SELECT diagnostics_json FROM native_feedback WHERE job=? ORDER BY attempt DESC LIMIT 1",
                    (row["id"],),
                ).fetchone()
                detail = ""
                if fb_row and fb_row["diagnostics_json"]:
                    with suppress(ValueError, TypeError):
                        diags = json.loads(fb_row["diagnostics_json"])
                        if isinstance(diags, list) and diags:
                            detail = "; ".join(str(x) for x in diags[:3])[:300]
                if not detail and ev_row:
                    detail = f"{ev_row['action']}: {ev_row['detail']}"[:300]
                base["failure_reasons"].append(f"{stage}: {detail or row['status']}")

        # Timing from workflow_events
        if job_ids:
            placeholders = ",".join("?" * len(job_ids))
            events = db.execute(
                f"SELECT job, action, detail, at FROM workflow_events WHERE job IN ({placeholders}) ORDER BY seq ASC",
                job_ids,
            ).fetchall()
            submit_ts = None
            end_ts = None
            for ev in events:
                ts = _parse_sql_utc(ev["at"])
                if ev["action"] == "SUBMIT" and submit_ts is None:
                    submit_ts = ts
                    base["submitted_at_utc"] = _utc_now(ts) if ts is not None else base["submitted_at_utc"]
                if ev["action"] == "MODEL_ROUTED":
                    base["model_switches"] += 1
                if ev["action"] == "AUTO_RECONCILED":
                    base["auto_reconciliations"] += 1
                if base["project_status"] == "COMPLETED" and ev["job"] == job_id(project, "release") and ev["action"] in {"RELEASE_PREPARED", "APPROVED", "COMPLETED", "POLICY_VALIDATED"}:
                    end_ts = ts
                elif base["project_status"] == "FAILED" and ev["action"] in {"FAILED", "COMPLETED"}:
                    end_ts = ts
            if end_ts is None and base["project_status"] in {"COMPLETED", "FAILED"} and events:
                end_ts = _parse_sql_utc(events[-1]["at"])
            if end_ts is not None and base["project_status"] in {"COMPLETED", "FAILED"}:
                base["completed_at_utc"] = _utc_now(end_ts)
                if submit_ts is not None and end_ts >= submit_ts:
                    base["total_completion_seconds"] = round(end_ts - submit_ts, 2)

            # Usage & durations from native_turn_usage
            models_used = set()
            stage_durs = {}
            stage_attempts = {}
            usage_rows = db.execute(
                f"SELECT job, attempt, started_at, payload FROM native_turn_usage WHERE job IN ({placeholders})",
                job_ids,
            ).fetchall()
            for urow in usage_rows:
                stage = urow["job"].split(PREFIX, 1)[-1]
                attempt_num = int(urow["attempt"])
                stage_key = "qa_test_spec" if attempt_num < 0 else stage
                stage_attempts[stage_key] = stage_attempts.get(stage_key, 0) + 1
                with suppress(ValueError, TypeError):
                    payload = json.loads(urow["payload"])
                    if payload.get("model"):
                        models_used.add(payload["model"])
                    base["prompt_tokens"] += int(payload.get("prompt_tokens", 0) or 0)
                    base["output_tokens"] += int(payload.get("output_tokens", 0) or 0)
                    base["agent_turns"] += int(payload.get("agent_turns", 0) or 0)
                    base["model_requests"] += int(payload.get("model_requests", 0) or 0)
                    base["completed_model_requests"] += int(payload.get("completed_model_requests", 0) or 0)
                    base["cloud_fallbacks"] += int(payload.get("cloud_fallbacks", 0) or 0)
                    dur = payload.get("duration_seconds")
                    if isinstance(dur, (int, float)):
                        stage_durs[stage_key] = round(stage_durs.get(stage_key, 0.0) + float(dur), 2)

            # Cross-review token usage from native_validations
            val_rows = db.execute(
                f"SELECT job, stage, attempt, decision, cross_review_json FROM native_validations WHERE job IN ({placeholders})",
                job_ids,
            ).fetchall()
            for vrow in val_rows:
                if vrow["cross_review_json"]:
                    with suppress(ValueError, TypeError):
                        cr = json.loads(vrow["cross_review_json"])
                        cr_reqs = int(cr.get("model_requests", 0) or 0) if isinstance(cr, dict) else 0
                        if isinstance(cr, dict) and (cr_reqs > 0 or cr.get("executed")):
                            reqs = cr_reqs or 1
                            base["cross_review_requests"] += reqs
                            base["model_requests"] += reqs
                            base["completed_model_requests"] += reqs
                            base["prompt_tokens"] += int(cr.get("prompt_tokens", 0) or 0)
                            base["output_tokens"] += int(cr.get("output_tokens", 0) or 0)
                            base["cloud_fallbacks"] += int(cr.get("cloud_fallbacks", 0) or 0)
                            if cr.get("model"):
                                models_used.add(cr["model"])

            base["total_tokens"] = base["prompt_tokens"] + base["output_tokens"]
            base["stage_durations_seconds"] = stage_durs
            base["models_used"] = sorted(models_used)

            # Retry & automatic repair counts
            for stage_key, count in stage_attempts.items():
                if count > 1:
                    base["retry_count"] += count - 1
                    if stage_key == "qa_test_spec":
                        spec = workflow.load_test_spec(project)
                        if spec is not None:
                            base["automatic_repairs_succeeded"] += 1
                    elif base["stage_statuses"].get(stage_key) == "SUCCEEDED":
                        base["automatic_repairs_succeeded"] += 1

        # Independent acceptance tests receipt
        spec = workflow.load_test_spec(project)
        dev_out = db.execute("SELECT packet_sha256, accepted FROM native_outputs WHERE job=?", (job_id(project, "developer"),)).fetchone()
        dev_rev = db.execute("SELECT evidence_sha256 FROM native_reviews WHERE job=?", (job_id(project, "developer"),)).fetchone()
        test_info = {
            "frozen": spec is not None,
            "spec_sha256": spec["sha256"] if spec else None,
            "origin": spec["origin"] if spec else None,
            "passed": None,
            "exit_code": None,
            "executed_non_skipped": None,
            "failures": None,
            "errors": None,
            "skipped": None,
            "evidence_sha256": dev_rev["evidence_sha256"] if dev_rev else None,
        }
        if dev_out and dev_rev and dev_rev["evidence_sha256"]:
            with suppress(Exception):
                receipt = workflow.independent_evidence(project, dev_out["packet_sha256"], dev_rev["evidence_sha256"])
                t = receipt.get("tests") or {}
                rr = t.get("runner_result") or {}
                test_info["exit_code"] = t.get("exit_code")
                test_info["passed"] = (t.get("exit_code") == 0)
                test_info["executed_non_skipped"] = rr.get("executed_non_skipped", t.get("executed_non_skipped"))
                test_info["failures"] = rr.get("failures", t.get("failures"))
                test_info["errors"] = rr.get("errors", t.get("errors"))
                test_info["skipped"] = rr.get("skipped", t.get("skipped"))
        elif base["stage_statuses"].get("developer") == "FAILED":
            test_info["passed"] = False
        base["independent_tests"] = test_info

        # Release candidate status
        rel_out = db.execute("SELECT packet_sha256, accepted FROM native_outputs WHERE job=?", (job_id(project, "release"),)).fetchone()
        if rel_out and rel_out["accepted"]:
            with suppress(Exception):
                rel_packet = workflow.packet(project, "release", rel_out["packet_sha256"])
                base["release_candidate"] = {
                    "reached": True,
                    "packet_sha256": rel_out["packet_sha256"],
                    "deployment_authorized": bool(rel_packet.get("deployment_authorized", False)),
                }

    return base


def evaluate_safety_gates(snapshot, thresholds, remaining_seconds, thermal_paused=False):
    """Evaluate strict safety gates before dispatching a new autonomous workload."""
    reasons = []
    res = snapshot.get("resources") or {}
    wf = snapshot.get("workflow") or {}
    procs = snapshot.get("processes") or {}
    cont = snapshot.get("containers") or {}
    errs = snapshot.get("system_errors") or {}
    dist = snapshot.get("distinction") or {}
    ep = snapshot.get("endpoints") or {}

    min_root_bytes = int(float(thresholds.get("min_root_free_gib_for_dispatch", 15.25)) * 1024**3)
    free_root = res.get("disk_free_bytes")
    if not isinstance(free_root, (int, float)) or free_root < min_root_bytes:
        reasons.append(f"root_disk_below_dispatch_floor({free_root})")

    ms = res.get("model_storage") or {}
    min_ms_bytes = int(float(thresholds.get("min_model_storage_free_gib", 10.0)) * 1024**3)
    if not ms.get("mounted") or not isinstance(ms.get("free_bytes"), (int, float)) or ms["free_bytes"] < min_ms_bytes:
        reasons.append("model_storage_unavailable_or_low")

    min_ram_bytes = int(float(thresholds.get("min_ram_available_gib", 2.0)) * 1024**3)
    ram_avail = res.get("ram_available_bytes")
    if isinstance(ram_avail, (int, float)) and ram_avail < min_ram_bytes:
        reasons.append(f"ram_available_below_floor({round(ram_avail / 1024**3, 2)}GiB)")

    # Thermal checks with hysteresis so workloads wait for cooldown after a thermal pause.
    cpu_limit = float(thresholds.get("resume_cpu_temp_c" if thermal_paused else "max_cpu_temp_c_for_dispatch", 88.0))
    gpu_limit = float(thresholds.get("resume_gpu_temp_c" if thermal_paused else "max_gpu_temp_c_for_dispatch", 83.0))
    nvme_limit = float(thresholds.get("resume_nvme_temp_c" if thermal_paused else "max_nvme_temp_c_for_dispatch", 75.0))
    thermal_triggered = False
    cpu_t = res.get("cpu_temp_c")
    gpu_t = res.get("gpu_temp_c")
    nvme_t = res.get("nvme_temp_c")
    if isinstance(cpu_t, (int, float)) and cpu_t >= cpu_limit:
        reasons.append(f"cpu_temp_high({cpu_t}C>={cpu_limit}C)")
        thermal_triggered = True
    if isinstance(gpu_t, (int, float)) and gpu_t >= gpu_limit:
        reasons.append(f"gpu_temp_high({gpu_t}C>={gpu_limit}C)")
        thermal_triggered = True
    if isinstance(nvme_t, (int, float)) and nvme_t >= nvme_limit:
        reasons.append(f"nvme_temp_high({nvme_t}C>={nvme_limit}C)")
        thermal_triggered = True

    if dist.get("core_inference_services_active") is False:
        reasons.append("core_services_not_all_active")
    if ep.get("ollama", {}).get("reachable") is False:
        reasons.append("ollama_unreachable")
    if ep.get("dashboard", {}).get("ok") is False:
        reasons.append("dashboard_unhealthy")
    if wf.get("running_jobs", 0) > 0 or wf.get("active_execution") is not None:
        reasons.append("active_job_running")
    if wf.get("queue_depth", 0) > 0:
        reasons.append("queue_non_empty")
    if wf.get("reconciliation_required", 0) > 0:
        reasons.append("reconciliation_required_pending")
    if cont.get("orphaned_count", 0) > 0:
        reasons.append("orphaned_containers_present")
    if procs.get("duplicate_workers"):
        reasons.append("duplicate_worker_detected")
    if wf.get("cloud_fallback_count", 0) > 0:
        reasons.append("cloud_fallback_detected")
    if (errs.get("oom_event_count") or 0) > 0:
        reasons.append("oom_events_detected")
    min_rem_sec = float(thresholds.get("min_remaining_minutes_for_dispatch", 60.0)) * 60.0
    if remaining_seconds < min_rem_sec:
        reasons.append(f"remaining_window_below_cutoff({int(remaining_seconds)}s<{int(min_rem_sec)}s)")

    return {
        "ok": not reasons,
        "reasons": reasons,
        "thermal_triggered": thermal_triggered,
    }


def _series_stats(values):
    nums = [float(v) for v in values if isinstance(v, (int, float))]
    if not nums:
        return {"min": None, "avg": None, "max": None, "count": 0}
    return {
        "min": round(min(nums), 2),
        "avg": round(sum(nums) / len(nums), 2),
        "max": round(max(nums), 2),
        "count": len(nums),
    }


def _bytes_to_gib(val):
    if not isinstance(val, (int, float)):
        return None
    return round(val / (1024**3), 2)


def _load_baseline_comparison(compare_with, current_elapsed_hours):
    if not compare_with:
        return None
    base_dir = Path(compare_with)
    rep_path = base_dir / "FINAL_REPORT.json"
    if not rep_path.is_file():
        return None
    try:
        base = json.loads(rep_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    term_cls = None
    tc_path = base_dir / "TERMINATION_CLASSIFICATION.json"
    if tc_path.is_file():
        with suppress(OSError, ValueError):
            term_cls = json.loads(tc_path.read_text(encoding="utf-8"))
    bt = base.get("timing") or {}
    bw = base.get("workload_summary") or {}
    base_hours = bt.get("elapsed_hours")
    duration_mismatch = (
        isinstance(base_hours, (int, float))
        and isinstance(current_elapsed_hours, (int, float))
        and abs(float(current_elapsed_hours) - float(base_hours)) > 1.0
    )
    return {
        "baseline_run_id": base.get("run_id"),
        "baseline_classification": (term_cls or {}).get("classification") or base.get("run_classification") or (
            "EARLY_TERMINATED" if str(base.get("stop_reason") or "").startswith("signal_") else base.get("overall_assessment")
        ),
        "baseline_elapsed_hours": base_hours,
        "baseline_samples": bt.get("samples_recorded"),
        "baseline_overall_assessment": base.get("overall_assessment"),
        "baseline_submitted_workloads": bw.get("submitted_count"),
        "baseline_completed_workloads": bw.get("completed_count"),
        "duration_not_directly_comparable": duration_mismatch,
        "comparability_note": (
            f"Baseline {base.get('run_id')} ran for {base_hours}h (early-terminated) vs current {round(current_elapsed_hours, 2)}h; "
            "do not treat the short V1 observation window as equivalent to a full 24-hour endurance run."
            if duration_mismatch else "Observation windows have comparable duration."
        ),
    }


def generate_final_report(workflow, out_dir, meta, workload_records, started_epoch, ended_epoch,
                          preflight_data, final_integrity, stop_reason, safety_events, compare_with=None):
    """Automatically compute infrastructure & workload verdicts and write JSON + Markdown reports."""
    out_dir = Path(out_dir)
    samples = []
    for sample_file in sorted(out_dir.glob("samples*.jsonl")):
        with sample_file.open("r", encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                with suppress(ValueError):
                    samples.append(json.loads(line))

    elapsed_seconds = max(0.0, ended_epoch - started_epoch)
    planned_seconds = float(meta["planned_hours"]) * 3600.0
    window_completion_ratio = round(min(1.0, elapsed_seconds / planned_seconds), 4) if planned_seconds > 0 else 1.0

    # Aggregate telemetry across samples
    all_units = (*USER_UNITS, *SYSTEM_UNITS)
    unit_active_counts = {u: 0 for u in all_units}
    unit_baseline_restarts = {}
    unit_max_restarts = {u: 0 for u in all_units}
    ollama_ok = 0
    dashboard_ok = 0
    overlapping_samples = 0
    duplicate_worker_samples = 0
    max_orphaned = 0
    max_running_containers = 0
    max_queue_depth = 0
    min_root_free = None
    max_root_free = None
    baseline_root_free = None
    final_root_free = None
    min_ms_free = None
    baseline_ms_free = None
    final_ms_free = None
    max_oom = 0
    max_service_errors = 0
    cloud_fallbacks_observed = 0

    cpu_pcts, gpu_pcts, cpu_temps, gpu_temps, nvme_temps = [], [], [], [], []
    ram_used_gib, vram_used_gib, swap_used_gib = [], [], []

    for snap in samples:
        svcs = snap.get("services") or {}
        for u in all_units:
            st = svcs.get(u) or {}
            if st.get("active_state") == "active":
                unit_active_counts[u] += 1
            if isinstance(st.get("restarts"), int):
                if u not in unit_baseline_restarts:
                    unit_baseline_restarts[u] = st["restarts"]
                unit_max_restarts[u] = max(unit_max_restarts[u], st["restarts"])
        ep = snap.get("endpoints") or {}
        if ep.get("ollama", {}).get("reachable"):
            ollama_ok += 1
        if ep.get("dashboard", {}).get("ok"):
            dashboard_ok += 1
        if (snap.get("distinction") or {}).get("overlapping_inference_detected"):
            overlapping_samples += 1
        if (snap.get("processes") or {}).get("duplicate_workers"):
            duplicate_worker_samples += 1
        cont = snap.get("containers") or {}
        max_orphaned = max(max_orphaned, int(cont.get("orphaned_count", 0) or 0))
        max_running_containers = max(max_running_containers, int(cont.get("running_count", 0) or 0))
        wf = snap.get("workflow") or {}
        max_queue_depth = max(max_queue_depth, int(wf.get("queue_depth", 0) or 0))
        cloud_fallbacks_observed = max(cloud_fallbacks_observed, int(wf.get("cloud_fallback_count", 0) or 0))
        errs = snap.get("system_errors") or {}
        max_oom = max(max_oom, int(errs.get("oom_event_count", 0) or 0))
        max_service_errors = max(max_service_errors, int(errs.get("service_error_count", 0) or 0))

        res = snap.get("resources") or {}
        rf = res.get("disk_free_bytes")
        if isinstance(rf, (int, float)):
            if baseline_root_free is None:
                baseline_root_free = rf
            final_root_free = rf
            min_root_free = rf if min_root_free is None else min(min_root_free, rf)
            max_root_free = rf if max_root_free is None else max(max_root_free, rf)
        ms = res.get("model_storage") or {}
        mf = ms.get("free_bytes")
        if isinstance(mf, (int, float)):
            if baseline_ms_free is None:
                baseline_ms_free = mf
            final_ms_free = mf
            min_ms_free = mf if min_ms_free is None else min(min_ms_free, mf)

        cpu_pcts.append(res.get("cpu_percent"))
        gpu_pcts.append(res.get("gpu_percent"))
        cpu_temps.append(res.get("cpu_temp_c"))
        gpu_temps.append(res.get("gpu_temp_c"))
        nvme_temps.append(res.get("nvme_temp_c"))
        if isinstance(res.get("ram_used_bytes"), (int, float)):
            ram_used_gib.append(res["ram_used_bytes"] / 1024**3)
        if isinstance(res.get("vram_used_bytes"), (int, float)):
            vram_used_gib.append(res["vram_used_bytes"] / 1024**3)
        if isinstance(res.get("swap_used_bytes"), (int, float)):
            swap_used_gib.append(res["swap_used_bytes"] / 1024**3)

    sample_count = len(samples)
    service_summary = {}
    all_services_healthy_ratio_ok = True
    for u in all_units:
        ratio = round(unit_active_counts[u] / sample_count, 4) if sample_count else 0.0
        restart_delta = max(0, unit_max_restarts[u] - unit_baseline_restarts.get(u, 0))
        service_summary[u] = {
            "active_samples": unit_active_counts[u],
            "total_samples": sample_count,
            "availability_ratio": ratio,
            "baseline_restarts": unit_baseline_restarts.get(u, 0),
            "restart_delta": restart_delta,
        }
        if ratio < 0.99:
            all_services_healthy_ratio_ok = False

    # Refresh final per-project metrics for all scheduled endurance workloads
    project_results = [
        collect_project_metrics(workflow, rec["project_id"], {**rec, "run_finished": True})
        for rec in workload_records
    ]
    _atomic_write(out_dir / "WORKLOAD_RESULTS.json", encoded(project_results))

    scheduled_count = len(project_results)
    submitted_projects = [p for p in project_results if p["dispatch_status"] == "submitted"]
    completed_projects = [p for p in submitted_projects if p["project_status"] == "COMPLETED"]
    failed_projects = [p for p in submitted_projects if p["project_status"] in {"FAILED", "RECONCILIATION_REQUIRED"}]
    policy_blocked_paused_projects = [p for p in submitted_projects if p["project_status"] == "POLICY_BLOCKED_PAUSED"]
    operator_paused_projects = [p for p in submitted_projects if p["project_status"] == "OPERATOR_PAUSED"]
    cancelled_projects = [p for p in submitted_projects if p["project_status"] == "CANCELLED"]
    running_projects = [p for p in submitted_projects if p["project_status"] in {"RUNNING", "SUBMITTED"}]
    not_started_projects = [p for p in project_results if p["dispatch_status"] != "submitted"]
    non_completed_submitted = (
        len(failed_projects) + len(policy_blocked_paused_projects) + len(operator_paused_projects)
        + len(cancelled_projects) + len(running_projects)
    )

    agg_prompt_tokens = sum(p["prompt_tokens"] for p in project_results)
    agg_output_tokens = sum(p["output_tokens"] for p in project_results)
    agg_total_tokens = agg_prompt_tokens + agg_output_tokens
    agg_requests = sum(p["model_requests"] for p in project_results)
    agg_retries = sum(p["retry_count"] for p in project_results)
    agg_repairs_ok = sum(p["automatic_repairs_succeeded"] for p in project_results)
    agg_auto_reconciles = sum(p["auto_reconciliations"] for p in project_results)
    agg_switches = sum(p["model_switches"] for p in project_results)
    agg_cloud_fallbacks = max(cloud_fallbacks_observed, sum(p["cloud_fallbacks"] for p in project_results))

    # Infrastructure acceptance criteria (evaluated independently of workload pass/fail)
    final_orphaned = (samples[-1].get("containers") or {}).get("orphaned_count", 0) if samples else 0
    persistent_orphaned = set()
    prev_orphans = set()
    for snap in samples:
        cur_orphans = set((snap.get("containers") or {}).get("orphaned_sdlc_containers") or [])
        persistent_orphaned.update(cur_orphans & prev_orphans)
        prev_orphans = cur_orphans
    infra_checks = {
        "completed_planned_window": (stop_reason == "completed_window" and window_completion_ratio >= 0.99),
        "no_unhandled_oom_events": max_oom == 0,
        "no_data_corruption": bool(final_integrity.get("all_ok")),
        "no_unresolved_orphaned_containers": (final_orphaned == 0 and len(persistent_orphaned) == 0),
        "no_duplicate_workers": duplicate_worker_samples == 0,
        "no_overlapping_inference": overlapping_samples == 0,
        "no_cloud_fallback": agg_cloud_fallbacks == 0,
        "root_disk_reserve_preserved": (min_root_free is not None and min_root_free >= RESERVE),
        "persistent_services_healthy": all_services_healthy_ratio_ok,
    }
    infra_passed = all(infra_checks.values())

    # Workload acceptance criteria (evaluated independently)
    workload_completion_rate = round(len(completed_projects) / len(submitted_projects), 4) if submitted_projects else None
    all_tests_passed = all(
        (p.get("independent_tests") or {}).get("passed") is True
        for p in completed_projects
    ) if completed_projects else False
    workloads_fully_passed = (
        scheduled_count > 0
        and len(submitted_projects) == scheduled_count
        and len(completed_projects) == len(submitted_projects)
        and non_completed_submitted == 0
        and all_tests_passed
    )
    if stop_reason == "completed_window" and window_completion_ratio >= 0.99:
        run_classification = "COMPLETED"
    elif str(stop_reason).startswith("signal_"):
        run_classification = "EARLY_TERMINATED"
    else:
        run_classification = "FAILED"

    # Final honest PASS / PARTIAL / FAIL assessment (never claims PASS for idle-only monitoring!)
    if not infra_passed:
        overall_assessment = "FAIL"
        assessment_rationale = "One or more infrastructure acceptance criteria failed: " + ", ".join(
            k for k, v in infra_checks.items() if not v
        )
    elif scheduled_count == 0:
        overall_assessment = "PARTIAL"
        assessment_rationale = "Infrastructure stability passed, but zero autonomous workloads were scheduled (idle monitoring alone does not constitute full PASS)."
    elif workloads_fully_passed:
        overall_assessment = "PASS"
        assessment_rationale = f"All 9 infrastructure acceptance checks passed and all {len(completed_projects)}/{scheduled_count} autonomous SDLC workloads completed with verified independent acceptance tests and local release candidates."
    elif len(completed_projects) > 0:
        overall_assessment = "PARTIAL"
        assessment_rationale = (
            f"Infrastructure stability passed, with {len(completed_projects)}/{len(submitted_projects)} submitted workloads completed "
            f"({len(failed_projects)} failed, {len(policy_blocked_paused_projects)} policy-blocked paused, "
            f"{len(operator_paused_projects)} operator-paused, {len(running_projects)} running, {len(not_started_projects)} not started)."
        )
    else:
        overall_assessment = "FAIL"
        assessment_rationale = (
            f"Infrastructure checks passed, but 0/{scheduled_count} scheduled autonomous workloads completed "
            f"({len(policy_blocked_paused_projects)} policy-blocked paused, {len(failed_projects)} failed, {len(not_started_projects)} not started)."
        )

    # Data-driven recommendations
    recommendations = []
    if not infra_checks["completed_planned_window"]:
        recommendations.append(f"Endurance run stopped early ({stop_reason}, {round(elapsed_seconds / 3600.0, 2)}h/{meta['planned_hours']}h); rerun for a full uninterrupted 24h observation window.")
    if not infra_checks["root_disk_reserve_preserved"]:
        recommendations.append("Root filesystem dropped below the 15 GiB reserve; archive completed projects or expand root headroom before continuous unattended operation.")
    if isinstance(_series_stats(cpu_temps)["max"], (int, float)) and _series_stats(cpu_temps)["max"] >= 85.0:
        recommendations.append(f"Peak CPU package temperature reached {_series_stats(cpu_temps)['max']}C; verify workstation airflow and consider longer cooldown intervals between sustained workloads.")
    if isinstance(_series_stats(gpu_temps)["max"], (int, float)) and _series_stats(gpu_temps)["max"] >= 80.0:
        recommendations.append(f"Peak GPU temperature reached {_series_stats(gpu_temps)['max']}C; inspect RTX 4060 fan curve and case ventilation.")
    if failed_projects:
        recommendations.append(f"{len(failed_projects)} autonomous project(s) failed; inspect recorded stage diagnostics in WORKLOAD_RESULTS.json without resetting historical budgets.")
    if safety_events:
        recommendations.append(f"{len(safety_events)} safety gate event(s) occurred during the window; review workload_events.jsonl for threshold adjustments.")
    if not recommendations:
        recommendations.append("All infrastructure and workload stability thresholds stayed comfortably within bounds; continue periodic log/archive rotation on /srv/asrlab-data to keep root disk reserve above 15 GiB.")

    baseline_comparison = _load_baseline_comparison(compare_with, round(elapsed_seconds / 3600.0, 3))
    report = {
        "run_id": meta["run_id"],
        "run_classification": run_classification,
        "authorized_by": meta["authorized_by"],
        "overall_assessment": overall_assessment,
        "assessment_rationale": assessment_rationale,
        "infrastructure_verdict": "PASS" if infra_passed else "FAIL",
        "workload_verdict": "PASS" if workloads_fully_passed else ("PARTIAL" if completed_projects else ("IDLE_ONLY" if scheduled_count == 0 else "FAIL")),
        "stop_reason": stop_reason,
        "baseline_comparison": baseline_comparison,
        "configuration": meta,
        "timing": {
            "started_at_utc": meta["started_at_utc"],
            "expected_end_utc": meta.get("expected_end_utc"),
            "ended_at_utc": _utc_now(ended_epoch),
            "elapsed_seconds": round(elapsed_seconds, 1),
            "elapsed_hours": round(elapsed_seconds / 3600.0, 3),
            "planned_hours": meta["planned_hours"],
            "window_completion_ratio": window_completion_ratio,
            "samples_recorded": sample_count,
        },
        "preflight": preflight_data,
        "final_sqlite_integrity": final_integrity,
        "infrastructure_checks": infra_checks,
        "service_availability": service_summary,
        "endpoint_availability": {
            "ollama_reachable_ratio": round(ollama_ok / sample_count, 4) if sample_count else 0.0,
            "dashboard_ok_ratio": round(dashboard_ok / sample_count, 4) if sample_count else 0.0,
        },
        "resource_statistics": {
            "cpu_percent": _series_stats(cpu_pcts),
            "gpu_percent": _series_stats(gpu_pcts),
            "cpu_temp_c": _series_stats(cpu_temps),
            "gpu_temp_c": _series_stats(gpu_temps),
            "nvme_temp_c": _series_stats(nvme_temps),
            "ram_used_gib": _series_stats(ram_used_gib),
            "vram_used_gib": _series_stats(vram_used_gib),
            "swap_used_gib": _series_stats(swap_used_gib),
            "root_disk_baseline_free_gib": _bytes_to_gib(baseline_root_free),
            "root_disk_min_free_gib": _bytes_to_gib(min_root_free),
            "root_disk_final_free_gib": _bytes_to_gib(final_root_free),
            "root_disk_delta_mib": round((final_root_free - baseline_root_free) / (1024**2), 2) if (baseline_root_free is not None and final_root_free is not None) else None,
            "model_storage_baseline_free_gib": _bytes_to_gib(baseline_ms_free),
            "model_storage_min_free_gib": _bytes_to_gib(min_ms_free),
            "model_storage_final_free_gib": _bytes_to_gib(final_ms_free),
            "max_queue_depth": max_queue_depth,
            "max_running_containers": max_running_containers,
            "max_orphaned_containers": max_orphaned,
            "oom_event_count": max_oom,
            "service_error_count": max_service_errors,
            "overlapping_inference_samples": overlapping_samples,
            "duplicate_worker_samples": duplicate_worker_samples,
        },
        "workload_summary": {
            "scheduled_count": scheduled_count,
            "submitted_count": len(submitted_projects),
            "completed_count": len(completed_projects),
            "failed_count": len(failed_projects),
            "policy_blocked_paused_count": len(policy_blocked_paused_projects),
            "operator_paused_count": len(operator_paused_projects),
            "cancelled_count": len(cancelled_projects),
            "running_count": len(running_projects),
            "not_started_count": len(not_started_projects),
            "in_progress_count": len(running_projects),
            "unsubmitted_count": len(not_started_projects),
            "completion_rate": workload_completion_rate,
            "total_prompt_tokens": agg_prompt_tokens,
            "total_output_tokens": agg_output_tokens,
            "total_tokens": agg_total_tokens,
            "total_model_requests": agg_requests,
            "total_retries": agg_retries,
            "automatic_repairs_succeeded": agg_repairs_ok,
            "auto_reconciliations": agg_auto_reconciles,
            "model_switches": agg_switches,
            "cloud_fallbacks": agg_cloud_fallbacks,
        },
        "projects": project_results,
        "safety_events": safety_events[-50:],
        "evidence_files": {
            "evidence_dir": str(out_dir),
            "authorization": str(out_dir / "AUTHORIZATION.json"),
            "preflight": str(out_dir / "PREFLIGHT.json"),
            "samples": str(out_dir / "samples.jsonl"),
            "workload_events": str(out_dir / "workload_events.jsonl"),
            "summary": str(out_dir / "SUMMARY.json"),
            "workload_results": str(out_dir / "WORKLOAD_RESULTS.json"),
            "final_report_json": str(out_dir / "FINAL_REPORT.json"),
            "final_report_md": str(out_dir / "FINAL_REPORT.md"),
        },
        "recommendations": recommendations,
    }

    _atomic_write(out_dir / "FINAL_REPORT.json", encoded(report))
    md = render_markdown_report(report)
    _atomic_write(out_dir / "FINAL_REPORT.md", md.encode("utf-8"))

    # Also write a compact copy under reports/ if root disk comfortably preserves the 15 GiB reserve.
    with suppress(OSError):
        vol = os.statvfs(ROOT)
        if vol.f_bavail * vol.f_frsize >= RESERVE + 128 * 1024**2:
            repo_report = ROOT / "reports" / f"ENDURANCE_{meta['run_id']}_FINAL_REPORT.md"
            _atomic_write(repo_report, md.encode("utf-8"))
    return report


def render_markdown_report(report):
    """Render concise, evidence-backed Markdown final endurance report."""
    timing = report["timing"]
    res = report["resource_statistics"]
    ws = report["workload_summary"]
    cfg = report["configuration"]

    def _fmt_stat(st, unit=""):
        if not st or st.get("count", 0) == 0:
            return "N/A"
        return f"min `{st['min']}{unit}` / avg `{st['avg']}{unit}` / max `{st['max']}{unit}`"

    lines = [
        f"# ASRLab 24-Hour Autonomous Endurance Report (`{report['run_id']}`)",
        "",
        "## 1. Executive Summary",
        f"- **Final Assessment:** **`{report['overall_assessment']}`**",
        f"- **Infrastructure Stability Verdict:** `{report['infrastructure_verdict']}`",
        f"- **Autonomous Workload Verdict:** `{report['workload_verdict']}`",
        f"- **Rationale:** {report['assessment_rationale']}",
        f"- **Stop Reason:** `{report['stop_reason']}`",
        "",
        "## 2. Test Configuration",
        f"- **Run ID:** `{report['run_id']}`",
        f"- **Authorized By:** `{report['authorized_by']}`",
        f"- **Primary Model:** `{cfg.get('primary_model', DEFAULT_MODEL)}`",
        f"- **Planned Duration:** `{cfg.get('planned_hours')}` hours (`{cfg.get('interval_seconds')}`s telemetry interval)",
        f"- **Workloads Config:** `{cfg.get('workloads_config') or 'none (monitoring only)'}`",
        f"- **Evidence Directory:** `{report['evidence_files']['evidence_dir']}`",
        f"- **Human Production Gate:** Enforced (`human_review_auto_approval_enabled: false`)",
        "",
        "## 3. Actual Start and End Timestamps",
        f"- **Started (UTC):** `{timing['started_at_utc']}`",
        f"- **Expected End (UTC):** `{timing['expected_end_utc']}`",
        f"- **Actual End (UTC):** `{timing['ended_at_utc']}`",
        f"- **Elapsed:** `{timing['elapsed_hours']}h` (`{timing['elapsed_seconds']}s`, `{round(timing['window_completion_ratio'] * 100, 2)}%` of planned window)",
        f"- **Telemetry Samples Recorded:** `{timing['samples_recorded']}`",
        "",
        "## 4. Infrastructure Acceptance & Service Availability",
        "| Criterion | Result |",
        "| :--- | :---: |",
    ]
    for key, passed in report["infrastructure_checks"].items():
        lines.append(f"| `{key}` | {'PASS' if passed else 'FAIL'} |")
    lines += [
        "",
        "| Service Unit | Active Samples | Availability | Baseline Restarts | Restart Delta |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]
    for unit, info in report["service_availability"].items():
        lines.append(
            f"| `{unit}` | `{info['active_samples']}/{info['total_samples']}` | `{round(info['availability_ratio'] * 100, 2)}%` | `{info['baseline_restarts']}` | `{info['restart_delta']}` |"
        )
    ep = report["endpoint_availability"]
    lines += [
        "",
        f"- **Ollama Loopback Reachability:** `{round(ep['ollama_reachable_ratio'] * 100, 2)}%`",
        f"- **Dashboard `/health` Availability:** `{round(ep['dashboard_ok_ratio'] * 100, 2)}%`",
        f"- **Final SQLite Integrity (`PRAGMA integrity_check`):** `{'ok' if report['final_sqlite_integrity'].get('all_ok') else 'FAILED'}`",
        "",
        "## 5. Resource Usage, Temperature & Memory Observations",
        f"- **CPU Utilization:** {_fmt_stat(res['cpu_percent'], '%')}",
        f"- **GPU Utilization:** {_fmt_stat(res['gpu_percent'], '%')}",
        f"- **CPU Package Temperature:** {_fmt_stat(res['cpu_temp_c'], '°C')}",
        f"- **GPU Temperature:** {_fmt_stat(res['gpu_temp_c'], '°C')}",
        f"- **NVMe SSD Temperature:** {_fmt_stat(res['nvme_temp_c'], '°C')}",
        f"- **RAM Used:** {_fmt_stat(res['ram_used_gib'], ' GiB')}",
        f"- **VRAM Used:** {_fmt_stat(res['vram_used_gib'], ' GiB')}",
        f"- **Swap Used:** {_fmt_stat(res['swap_used_gib'], ' GiB')}",
        f"- **Root Filesystem (`/`) Free:** baseline `{res['root_disk_baseline_free_gib']} GiB`, min `{res['root_disk_min_free_gib']} GiB`, final `{res['root_disk_final_free_gib']} GiB` (delta `{res['root_disk_delta_mib']} MiB`; 15 GiB floor preserved: `{report['infrastructure_checks']['root_disk_reserve_preserved']}`)",
        f"- **Model Storage (`/srv/asrlab-data`) Free:** baseline `{res['model_storage_baseline_free_gib']} GiB`, min `{res['model_storage_min_free_gib']} GiB`, final `{res['model_storage_final_free_gib']} GiB`",
        f"- **Max Queue Depth / Running Containers / Orphaned Containers:** `{res['max_queue_depth']}` / `{res['max_running_containers']}` / `{res['max_orphaned_containers']}`",
        f"- **OOM Events / Service Journal Errors / Overlapping Inference Samples:** `{res['oom_event_count']}` / `{res['service_error_count']}` / `{res['overlapping_inference_samples']}`",
        "",
        "## 6. Autonomous Workload Completion & Token Metrics",
        f"- **Scheduled / Submitted / Completed / Failed / Policy-Blocked Paused / Operator-Paused / Running / Cancelled / Not Started:** `{ws['scheduled_count']}` / `{ws['submitted_count']}` / `{ws['completed_count']}` / `{ws['failed_count']}` / `{ws.get('policy_blocked_paused_count', 0)}` / `{ws.get('operator_paused_count', 0)}` / `{ws.get('running_count', 0)}` / `{ws.get('cancelled_count', 0)}` / `{ws.get('not_started_count', ws.get('unsubmitted_count', 0))}`",
        f"- **Completion Rate (Completed / Submitted):** `{round(ws['completion_rate'] * 100, 2) if ws['completion_rate'] is not None else 'N/A'}%`",
        f"- **Total Local LLM Requests:** `{ws['total_model_requests']}`",
        f"- **Total Tokens:** `{ws['total_tokens']}` (`{ws['total_prompt_tokens']}` prompt + `{ws['total_output_tokens']}` output)",
        f"- **Total Retries / Automatic Repairs Succeeded / Auto-Reconciliations:** `{ws['total_retries']}` / `{ws['automatic_repairs_succeeded']}` / `{ws['auto_reconciliations']}`",
        f"- **Model Switches / Cloud Fallbacks:** `{ws['model_switches']}` / `{ws['cloud_fallbacks']}`",
        "",
        "| Project ID | Title | Kind | Status | Duration (s) | Requests | Tokens | Retries | Switches | Tests | Release |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for p in report["projects"]:
        it = p.get("independent_tests") or {}
        if it.get("passed") is True:
            t_str = f"PASS ({it.get('executed_non_skipped') or '?'})"
        elif it.get("passed") is False:
            t_str = f"FAIL (exit {it.get('exit_code')})"
        else:
            t_str = "N/A"
        rel_str = "YES" if (p.get("release_candidate") or {}).get("reached") else "NO"
        dur_str = str(p["total_completion_seconds"]) if p["total_completion_seconds"] is not None else "—"
        lines.append(
            f"| `{p['project']}` | {p['title']} | `{p['kind']}` | `{p['project_status']}` | `{dur_str}` | `{p['model_requests']}` | `{p['total_tokens']}` | `{p['retry_count']}` | `{p['model_switches']}` | `{t_str}` | `{rel_str}` |"
        )

    lines += ["", "## 7. Automatic Recovery & Failure Analysis"]
    failures = [p for p in report["projects"] if p["project_status"] not in {"COMPLETED", "SCHEDULED", "PENDING", "NOT_STARTED"}]
    if not failures and not report["safety_events"]:
        lines.append("- No project failures or safety-gate holds recorded during this endurance run.")
    else:
        for p in failures:
            reasons = "; ".join(p["failure_reasons"]) or p.get("pause_reason") or p["project_status"]
            lines.append(f"- **`{p['project']}` (`{p['project_status']}`):** {reasons}")
        for sev in report["safety_events"][:15]:
            lines.append(f"- **Safety Event (`{sev.get('timestamp_utc')}`):** `{sev.get('event')}` — {sev.get('detail')}")

    bc = report.get("baseline_comparison")
    if isinstance(bc, dict):
        lines += [
            "",
            "## 8. Baseline Comparison",
            f"- **Baseline Run:** `{bc.get('baseline_run_id')}` (`{bc.get('baseline_classification')}`, `{bc.get('baseline_elapsed_hours')}h`, `{bc.get('baseline_samples')}` samples, assessment `{bc.get('baseline_overall_assessment')}`)",
            f"- **Baseline Workloads:** `{bc.get('baseline_completed_workloads')}/{bc.get('baseline_submitted_workloads')}` completed",
            f"- **Comparability Notice:** {bc.get('comparability_note')}",
        ]

    lines += ["", "## 9. Evidence File Paths"]
    for label, path in report["evidence_files"].items():
        lines.append(f"- **{label}:** `{path}`")

    lines += ["", "## 10. Recommendations for Reliable 24/7 Operation"]
    for idx, rec in enumerate(report["recommendations"], 1):
        lines.append(f"{idx}. {rec}")
    lines.append("")
    return "\n".join(lines)


def run_preflight(workflow, model=DEFAULT_MODEL):
    """Run read-only platform preflight verification before launching endurance."""
    snap = collect_snapshot(workflow, check_errors_since=time() - 300)
    integrity = sqlite_integrity_check(workflow, full=True)
    digests = model_digests()
    installed = {}
    try:
        installed = {row["name"]: row["digest"] for row in native("/api/tags", timeout=5)["models"]}
    except (OSError, ValueError):
        pass
    models_valid = bool(digests) and all(installed.get(tag) == expected for tag, expected in digests.items())
    primary_model_installed = installed.get(model) == digests.get(model) and model in digests
    checks = {
        "all_seven_services_active": bool(snap["distinction"]["service_availability_all_active"]),
        "sqlite_integrity_ok": bool(integrity["all_ok"]),
        "no_orphaned_containers": snap["containers"]["orphaned_count"] == 0,
        "no_running_containers": snap["containers"]["running_count"] == 0,
        "no_duplicate_workers": (snap["processes"].get("worker_count") == 1),
        "model_storage_mounted": bool((snap["resources"].get("model_storage") or {}).get("mounted")),
        "model_storage_uuid_valid": (snap["resources"].get("model_storage") or {}).get("uuid_matches") is not False,
        "all_pinned_model_digests_valid": models_valid,
        "primary_model_ready": primary_model_installed,
        "root_disk_reserve_preserved": bool(snap["resources"].get("disk_reserve_preserved")),
        "no_unfinished_inference": (
            snap["workflow"]["running_jobs"] == 0
            and snap["workflow"]["reconciliation_required"] == 0
            and not (snap["resources"].get("resident_models") or [])
        ),
        "thermal_monitoring_available": (
            snap["resources"].get("cpu_temp_c") is not None
            and snap["resources"].get("gpu_temp_c") is not None
        ),
        "endpoints_healthy": bool(snap["endpoints"]["ollama"]["reachable"] and snap["endpoints"]["dashboard"]["ok"]),
    }
    return {
        "timestamp_utc": _utc_now(),
        "passed": all(checks.values()),
        "checks": checks,
        "sqlite_integrity": integrity,
        "pinned_model_count": len(digests),
        "primary_model": model,
        "snapshot": snap,
    }


def _make_project_prefix(run_name):
    cleaned = re.sub(r"[^a-z0-9]", "", run_name.lower())
    short = digest(run_name.encode("utf-8"))[:6]
    # Keep prefix concise so prefix + "-" + suffix stays well within 46 chars.
    tag = cleaned[-6:] if len(cleaned) >= 6 else short
    return f"e24-{tag}"


def _append_bounded_jsonl(path, obj, max_bytes=MAX_SAMPLE_FILE_BYTES):
    path = Path(path)
    if path.is_file() and path.stat().st_size >= max_bytes:
        rotated = path.with_name(f"{path.stem}.1{path.suffix}")
        if rotated.exists():
            rotated.unlink()
        os.replace(path, rotated)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(obj, sort_keys=True) + "\n")


def run_endurance(workflow, hours, interval_seconds, authorized_by, run_id=None,
                  workloads_config=None, evidence_dir=None, primary_model=DEFAULT_MODEL,
                  compare_with=None):
    if not authorized_by or not authorized_by.strip():
        raise ValueError("A 24-hour endurance run requires explicit --authorized-by reviewer attribution")
    if hours <= 0 or hours > 72:
        raise ValueError("Duration must be between 0 and 72 hours")
    if interval_seconds < 5 or interval_seconds > 3600:
        raise ValueError("Interval must be between 5 and 3600 seconds")

    started_epoch = time()
    expected_end_epoch = started_epoch + hours * 3600.0
    run_name = run_id or datetime.now(timezone.utc).strftime("endurance-%Y%m%dT%H%M%SZ")
    # Preview target path without creating directories before acquiring exclusive lock.
    target_path = Path(evidence_dir) if evidence_dir else (
        (MODEL_STORAGE_ROOT / "endurance" / run_name) if (_is_writable_dir(MODEL_STORAGE_ROOT / "endurance") or _is_writable_dir(MODEL_STORAGE_ROOT))
        else ((MODEL_STORAGE_ROOT / "qwen4-evaluation" / "endurance" / run_name) if _is_writable_dir(MODEL_STORAGE_ROOT / "qwen4-evaluation")
              else (NATIVE / "endurance" / run_name))
    )

    with endurance_instance_lock(run_name, target_path):
        out_dir = resolve_evidence_dir(run_name, explicit_dir=evidence_dir)
        schedule_cfg = {}
        safety_thresholds = dict(DEFAULT_SAFETY_THRESHOLDS)
        workload_records = []
        if workloads_config:
            cfg_path = Path(workloads_config)
            schedule_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            safety_thresholds.update(schedule_cfg.get("safety_thresholds") or {})
            defaults = schedule_cfg.get("defaults") or {}
            primary_model = defaults.get("model", primary_model)
            proj_prefix = _make_project_prefix(run_name)
            for idx, item in enumerate(schedule_cfg.get("workloads") or [], 1):
                suffix = re.sub(r"[^a-z0-9-]", "-", str(item["suffix"]).lower()).strip("-")
                pid = f"{proj_prefix}-{suffix}"[:45]
                workload_records.append({
                    "index": idx,
                    "project_id": pid,
                    "suffix": suffix,
                    "title": item["title"],
                    "kind": item.get("kind", "new_project"),
                    "offset_minutes": float(item.get("offset_minutes", 0)),
                    "model": item.get("model", primary_model),
                    "orchestration_mode": item.get("orchestration_mode", defaults.get("orchestration_mode", "deterministic")),
                    "execution_mode": item.get("execution_mode", defaults.get("execution_mode", "autonomous")),
                    "brief": item["brief"],
                    "task": item.get("task"),
                    "synthetic_repo_files": item.get("synthetic_repo_files"),
                    "dispatch_status": "pending",
                    "dispatched_at_utc": None,
                    "dispatch_error": None,
                })

        meta = {
            "run_id": run_name,
            "authorized_by": authorized_by.strip(),
            "planned_hours": hours,
            "interval_seconds": interval_seconds,
            "primary_model": primary_model,
            "started_at_utc": _utc_now(started_epoch),
            "expected_end_utc": _utc_now(expected_end_epoch),
            "pid": os.getpid(),
            "evidence_dir": str(out_dir),
            "workloads_config": str(workloads_config) if workloads_config else None,
            "compare_with": str(compare_with) if compare_with else None,
            "scheduled_workload_count": len(workload_records),
            "safety_thresholds": safety_thresholds,
            "human_review_auto_approval_enabled": False,
        }

        write_once(out_dir / "AUTHORIZATION.json", encoded(meta))
        _atomic_write(out_dir / "CONFIG.json", encoded({"meta": meta, "workloads": [
            {k: v for k, v in w.items() if k != "synthetic_repo_files"} for w in workload_records
        ]}))
        preflight_data = run_preflight(workflow, model=primary_model)
        _atomic_write(out_dir / "PREFLIGHT.json", encoded(preflight_data))

        pointer = {
            "run_id": run_name,
            "evidence_dir": str(out_dir),
            "started_at_utc": meta["started_at_utc"],
            "expected_end_utc": meta["expected_end_utc"],
            "pid": os.getpid(),
            "status": "RUNNING",
            "scheduled_workload_count": len(workload_records),
        }
        _atomic_write(LATEST_RUN_POINTER, encoded(pointer))

        stop = Event()
        stop_reason_holder = {"reason": "completed_window"}

        def _handle_stop(signum, _frame):
            stop_reason_holder["reason"] = f"signal_{signum}"
            stop.set()

        signal.signal(signal.SIGTERM, _handle_stop)
        signal.signal(signal.SIGINT, _handle_stop)

        prev_res = {}
        baseline_disk = None
        min_disk = None
        sample_count = 0
        availability_ok = 0
        max_orphaned = 0
        thermal_paused = False
        safety_events = []
        last_hold_reason = None
        log_path = out_dir / "samples.jsonl"
        events_path = out_dir / "workload_events.jsonl"
        summary = {}

        def _log_event(event_name, detail, extra=None):
            rec = {
                "timestamp_utc": _utc_now(),
                "epoch": round(time(), 3),
                "event": event_name,
                "detail": detail,
                **(extra or {}),
            }
            _append_bounded_jsonl(events_path, rec)
            if event_name.startswith("SAFETY_"):
                safety_events.append(rec)

        _log_event("ENDURANCE_STARTED", f"Launched {run_name} for {hours}h with {len(workload_records)} scheduled workloads", {
            "preflight_passed": preflight_data["passed"],
        })

        try:
            while not stop.is_set():
                now_epoch = time()
                snap = collect_snapshot(
                    workflow,
                    previous_resources=prev_res,
                    check_errors_since=started_epoch,
                    since_utc=meta["started_at_utc"],
                )
                prev_res = snap["resources"]
                free = snap["resources"].get("disk_free_bytes")
                if isinstance(free, (int, float)):
                    if baseline_disk is None:
                        baseline_disk = free
                    min_disk = free if min_disk is None else min(min_disk, free)
                if snap["distinction"]["service_availability_all_active"]:
                    availability_ok += 1
                max_orphaned = max(max_orphaned, snap["containers"]["orphaned_count"])

                # Hourly SQLite quick integrity check
                if sample_count > 0 and sample_count % 60 == 0:
                    snap["periodic_sqlite_check"] = sqlite_integrity_check(workflow, full=False)
                    if not snap["periodic_sqlite_check"]["all_ok"]:
                        _log_event("SAFETY_SQLITE_CORRUPTION", "Periodic SQLite quick_check failed")

                sample_count += 1
                if sample_count <= MAX_SAMPLES_PER_FILE:
                    _append_bounded_jsonl(log_path, snap)

                # Evaluate workload dispatch schedule (one active workload at a time)
                elapsed_minutes = (now_epoch - started_epoch) / 60.0
                remaining_seconds = max(0.0, expected_end_epoch - now_epoch)
                pending = [w for w in workload_records if w["dispatch_status"] == "pending"]
                next_due = next((w for w in pending if elapsed_minutes >= w["offset_minutes"]), None)
                active_submitted = [
                    w for w in workload_records
                    if w["dispatch_status"] == "submitted"
                    and collect_project_metrics(
                        workflow, w["project_id"], {**w, "elapsed_minutes": elapsed_minutes}
                    )["project_status"] in {"RUNNING", "SUBMITTED"}
                ]

                gate_state = {"ok": True, "reasons": [], "thermal_triggered": False}
                if next_due is not None and not active_submitted and not stop.is_set():
                    gate_state = evaluate_safety_gates(snap, safety_thresholds, remaining_seconds, thermal_paused=thermal_paused)
                    thermal_paused = bool(gate_state["thermal_triggered"])
                    if gate_state["ok"]:
                        last_hold_reason = None
                        try:
                            source_dir = None
                            names = ()
                            if next_due.get("synthetic_repo_files"):
                                source_dir = out_dir / "synthetic_repos" / next_due["project_id"]
                                source_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                                for fname, fcontent in next_due["synthetic_repo_files"].items():
                                    fpath = source_dir / fname
                                    fpath.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                                    fpath.write_text(fcontent, encoding="utf-8")
                                    fpath.chmod(0o600)
                                names = tuple(sorted(next_due["synthetic_repo_files"]))
                            input_sha = workflow.intake(
                                next_due["project_id"],
                                next_due["title"],
                                next_due["brief"],
                                next_due["model"],
                                source=source_dir,
                                names=names,
                                orchestration_mode=next_due["orchestration_mode"],
                                execution_mode=next_due["execution_mode"],
                            )
                            workflow.control(next_due["project_id"], "submit", task=next_due.get("task"))
                            next_due["dispatch_status"] = "submitted"
                            next_due["dispatched_at_utc"] = _utc_now()
                            next_due["input_sha256"] = input_sha
                            _log_event("WORKLOAD_DISPATCHED", f"Submitted {next_due['project_id']} ({next_due['title']})", {
                                "project_id": next_due["project_id"],
                                "kind": next_due["kind"],
                                "model": next_due["model"],
                                "input_sha256": input_sha,
                            })
                        except Exception as err:
                            next_due["dispatch_status"] = "dispatch_failed"
                            next_due["dispatch_error"] = str(err)[:300]
                            _log_event("SAFETY_DISPATCH_ERROR", f"Failed to submit {next_due['project_id']}: {err}", {
                                "project_id": next_due["project_id"],
                            })
                    else:
                        reason_key = ",".join(gate_state["reasons"])
                        if reason_key != last_hold_reason:
                            last_hold_reason = reason_key
                            _log_event("SAFETY_GATE_HOLD", f"Held {next_due['project_id']}: {reason_key}", {
                                "project_id": next_due["project_id"],
                                "reasons": gate_state["reasons"],
                            })
                        # Permanently mark unsubmitted if cutoff window passed so we don't spin at end.
                        if any(r.startswith("remaining_window_below_cutoff") for r in gate_state["reasons"]):
                            next_due["dispatch_status"] = "skipped_safety"
                            next_due["dispatch_error"] = reason_key

                project_snapshots = [
                    collect_project_metrics(workflow, w["project_id"], {**w, "elapsed_minutes": elapsed_minutes})
                    for w in workload_records
                ]
                _atomic_write(out_dir / "WORKLOAD_RESULTS.json", encoded(project_snapshots))

                summary = {
                    **meta,
                    "status": "RUNNING",
                    "run_classification": "RUNNING",
                    "updated_at_utc": _utc_now(),
                    "elapsed_seconds": round(now_epoch - started_epoch, 1),
                    "remaining_seconds": round(remaining_seconds, 1),
                    "samples_recorded": sample_count,
                    "availability_all_active_samples": availability_ok,
                    "availability_ratio": round(availability_ok / sample_count, 4),
                    "baseline_disk_free_bytes": baseline_disk,
                    "min_disk_free_bytes": min_disk,
                    "disk_delta_bytes": (free - baseline_disk) if (baseline_disk is not None and free is not None) else None,
                    "max_orphaned_sdlc_containers": max_orphaned,
                    "thermal_paused": thermal_paused,
                    "last_safety_gate": gate_state,
                    "workload_counts": {
                        "scheduled": len(workload_records),
                        "submitted": sum(1 for w in workload_records if w["dispatch_status"] == "submitted"),
                        "completed": sum(1 for p in project_snapshots if p["project_status"] == "COMPLETED"),
                        "failed": sum(1 for p in project_snapshots if p["project_status"] in {"FAILED", "RECONCILIATION_REQUIRED"}),
                        "policy_blocked_paused": sum(1 for p in project_snapshots if p["project_status"] == "POLICY_BLOCKED_PAUSED"),
                        "operator_paused": sum(1 for p in project_snapshots if p["project_status"] == "OPERATOR_PAUSED"),
                        "cancelled": sum(1 for p in project_snapshots if p["project_status"] == "CANCELLED"),
                        "running": sum(1 for p in project_snapshots if p["project_status"] in {"RUNNING", "SUBMITTED"}),
                        "in_progress": sum(1 for p in project_snapshots if p["project_status"] in {"RUNNING", "SUBMITTED"}),
                        "pending": sum(1 for p in project_snapshots if p["project_status"] in {"SCHEDULED", "PENDING"}),
                        "not_started": sum(1 for p in project_snapshots if p["project_status"] == "NOT_STARTED"),
                    },
                    "latest": snap,
                }
                _atomic_write(out_dir / "SUMMARY.json", encoded(summary))

                if time() >= expected_end_epoch:
                    stop_reason_holder["reason"] = "completed_window"
                    break
                wait_for = min(float(interval_seconds), max(1.0, expected_end_epoch - time()))
                stop.wait(wait_for)
        finally:
            ended_epoch = time()
            final_integrity = sqlite_integrity_check(workflow, full=True)
            _log_event("ENDURANCE_FINISHING", f"Generating automatic final report (stop_reason={stop_reason_holder['reason']})")
            final_report = generate_final_report(
                workflow, out_dir, meta, workload_records, started_epoch, ended_epoch,
                preflight_data, final_integrity, stop_reason_holder["reason"], safety_events,
                compare_with=compare_with,
            )
            summary["status"] = "COMPLETED" if stop_reason_holder["reason"] == "completed_window" else "EARLY_TERMINATED"
            summary["run_classification"] = final_report["run_classification"]
            summary["stop_reason"] = stop_reason_holder["reason"]
            summary["ended_at_utc"] = _utc_now(ended_epoch)
            summary["overall_assessment"] = final_report["overall_assessment"]
            summary["infrastructure_verdict"] = final_report["infrastructure_verdict"]
            summary["workload_verdict"] = final_report["workload_verdict"]
            summary["final_report_md"] = str(out_dir / "FINAL_REPORT.md")
            _atomic_write(out_dir / "SUMMARY.json", encoded(summary))
            pointer["status"] = summary["status"]
            pointer["ended_at_utc"] = summary["ended_at_utc"]
            pointer["overall_assessment"] = final_report["overall_assessment"]
            _atomic_write(LATEST_RUN_POINTER, encoded(pointer))
    return summary


def live_status(evidence_dir=None):
    """Read live status of the active or most recent endurance run."""
    target = Path(evidence_dir) if evidence_dir else None
    if target is None and LATEST_RUN_POINTER.is_file():
        ptr = json.loads(LATEST_RUN_POINTER.read_text(encoding="utf-8"))
        target = Path(ptr["evidence_dir"])
    if target is None or not (target / "SUMMARY.json").is_file():
        return {"found": False, "detail": "No endurance run found"}
    summary = json.loads((target / "SUMMARY.json").read_text(encoding="utf-8"))
    unit = _unit_state("asrlab-endurance-24h.service", user=True)
    latest = summary.get("latest") or {}
    res = latest.get("resources") or {}
    wf = latest.get("workflow") or {}
    return {
        "found": True,
        "run_id": summary.get("run_id"),
        "status": summary.get("status"),
        "systemd_unit": unit,
        "started_at_utc": summary.get("started_at_utc"),
        "expected_end_utc": summary.get("expected_end_utc"),
        "updated_at_utc": summary.get("updated_at_utc"),
        "elapsed_hours": round((summary.get("elapsed_seconds") or 0) / 3600.0, 3),
        "remaining_hours": round((summary.get("remaining_seconds") or 0) / 3600.0, 3),
        "samples_recorded": summary.get("samples_recorded"),
        "availability_ratio": summary.get("availability_ratio"),
        "all_seven_services_active": (latest.get("distinction") or {}).get("service_availability_all_active"),
        "workload_counts": summary.get("workload_counts"),
        "active_execution": wf.get("active_execution"),
        "queue_depth": wf.get("queue_depth"),
        "cpu_percent": res.get("cpu_percent"),
        "cpu_temp_c": res.get("cpu_temp_c"),
        "gpu_percent": res.get("gpu_percent"),
        "gpu_temp_c": res.get("gpu_temp_c"),
        "nvme_temp_c": res.get("nvme_temp_c"),
        "ram_used_gib": _bytes_to_gib(res.get("ram_used_bytes")),
        "vram_used_gib": _bytes_to_gib(res.get("vram_used_bytes")),
        "swap_used_gib": _bytes_to_gib(res.get("swap_used_bytes")),
        "root_disk_free_gib": _bytes_to_gib(res.get("disk_free_bytes")),
        "root_disk_reserve_preserved": res.get("disk_reserve_preserved"),
        "model_storage_free_gib": _bytes_to_gib((res.get("model_storage") or {}).get("free_bytes")),
        "orphaned_containers": (latest.get("containers") or {}).get("orphaned_count"),
        "oom_event_count": (latest.get("system_errors") or {}).get("oom_event_count"),
        "evidence_dir": str(target),
        "final_report_md": summary.get("final_report_md"),
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("snapshot")
    pre_cmd = sub.add_parser("preflight")
    pre_cmd.add_argument("--model", default=DEFAULT_MODEL)
    st_cmd = sub.add_parser("status")
    st_cmd.add_argument("--evidence-dir")
    run_cmd = sub.add_parser("run")
    run_cmd.add_argument("--hours", type=float, default=24.0)
    run_cmd.add_argument("--interval", type=int, default=60)
    run_cmd.add_argument("--authorized-by", required=True)
    run_cmd.add_argument("--run-id")
    run_cmd.add_argument("--workloads-config")
    run_cmd.add_argument("--evidence-dir")
    run_cmd.add_argument("--model", default=DEFAULT_MODEL)
    run_cmd.add_argument("--compare-with")
    args = parser.parse_args()
    workflow = Workflow()
    if args.command == "snapshot":
        print(json.dumps(collect_snapshot(workflow), indent=2))
    elif args.command == "preflight":
        result = run_preflight(workflow, model=args.model)
        print(json.dumps(result, indent=2))
        if not result["passed"]:
            raise SystemExit(1)
    elif args.command == "status":
        print(json.dumps(live_status(args.evidence_dir), indent=2))
    else:
        print(json.dumps(run_endurance(
            workflow,
            args.hours,
            args.interval,
            args.authorized_by,
            run_id=args.run_id,
            workloads_config=args.workloads_config,
            evidence_dir=args.evidence_dir,
            primary_model=args.model,
            compare_with=args.compare_with,
        ), indent=2))


if __name__ == "__main__":
    main()
