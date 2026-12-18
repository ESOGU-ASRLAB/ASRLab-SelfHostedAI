"""Lightweight, strictly read-only telemetry loader for the ASRLab Studio Endurance Monitor.

Reads persisted JSON/JSONL artifacts from registered endurance directories without
mutating state, touching SQLite, running subprocesses, or triggering inference.
Enforces strict path validation (no traversal, no symlinks, no arbitrary filesystem reads).
Missing metrics remain null/unavailable and are never fabricated.
"""
from contextlib import suppress
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from threading import Lock
from time import time

from orchestrator.native_endurance import is_usage_row_active
from orchestrator.native_profile import NATIVE, RESERVE

LATEST_RUN_POINTER = NATIVE / "endurance" / "LATEST_RUN.json"
REGISTERED_ENDURANCE_ROOTS = (
    Path("/srv/asrlab-data/endurance"),
    Path("/srv/asrlab-data/qwen4-evaluation/endurance"),
    NATIVE / "endurance",
)
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
ALL_SEVEN_SERVICES = (
    "ollama.service",
    "ssh.service",
    "rustdesk.service",
    "asrlab-docker-rootless.service",
    "asrlab-openclaw-phase04.service",
    "asrlab-native-worker.service",
    "asrlab-native-dashboard.service",
)
MAX_CHART_POINTS = 240
MAX_EVENTS = 150
_SAMPLES_CACHE_LOCK = Lock()
_SAMPLES_CACHE = {}


def _read_json(path):
    try:
        p = Path(path)
        if p.is_symlink() or not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_jsonl(path):
    rows = []
    try:
        p = Path(path)
        if p.is_symlink() or not p.is_file():
            return rows
        with p.open("r", encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                with suppress(ValueError):
                    rows.append(json.loads(line))
    except OSError:
        return rows
    return rows


def _gib(val):
    if not isinstance(val, (int, float)):
        return None
    return round(val / (1024**3), 2)


def _parse_iso_utc(text):
    if not text or not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _active_roots(extra_roots=None):
    roots = []
    seen = set()
    for item in (*(extra_roots or ()), *REGISTERED_ENDURANCE_ROOTS):
        try:
            p = Path(item)
            if p.is_dir() and not p.is_symlink():
                rp = p.resolve(strict=True)
                if str(rp) not in seen:
                    seen.add(str(rp))
                    roots.append(rp)
        except OSError:
            continue
    return roots


def _safe_run_dir_under(root, run_id):
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ValueError("Invalid endurance run identifier")
    candidate = root / run_id
    if candidate.is_symlink() or not candidate.is_dir():
        return None
    resolved = candidate.resolve(strict=True)
    if resolved.parent != root or resolved.name != run_id:
        raise ValueError("Path traversal or symlink escape blocked")
    return resolved


def _classify_run(summary, final_report, term_cls):
    if isinstance(term_cls, dict) and term_cls.get("classification"):
        return str(term_cls["classification"])
    if isinstance(final_report, dict) and final_report.get("run_classification"):
        return str(final_report["run_classification"])
    status = str((summary or {}).get("status") or "").upper()
    stop_reason = str((summary or {}).get("stop_reason") or (final_report or {}).get("stop_reason") or "")
    if status == "RUNNING":
        return "RUNNING"
    if status == "COMPLETED" and stop_reason in {"", "completed_window"}:
        return "COMPLETED"
    if status in {"STOPPED", "EARLY_TERMINATED"} or stop_reason.startswith("signal_"):
        return "EARLY_TERMINATED"
    return "FAILED"


def list_endurance_runs(extra_roots=None):
    """Safely enumerate all registered endurance runs (active and historical)."""
    runs = []
    seen_ids = set()
    ptr = _read_json(LATEST_RUN_POINTER) or {}
    latest_id = ptr.get("run_id")

    for root in _active_roots(extra_roots=extra_roots):
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name, reverse=True)
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue
            if not RUN_ID_RE.fullmatch(entry.name) or entry.name in seen_ids:
                continue
            summary = _read_json(entry / "SUMMARY.json")
            auth = _read_json(entry / "AUTHORIZATION.json")
            if not summary and not auth:
                continue
            final_rep = _read_json(entry / "FINAL_REPORT.json")
            term_cls = _read_json(entry / "TERMINATION_CLASSIFICATION.json")
            meta = summary or auth or {}
            classification = _classify_run(summary, final_rep, term_cls)
            elapsed_sec = (
                (final_rep.get("timing") or {}).get("elapsed_seconds")
                if isinstance(final_rep, dict)
                else (summary or {}).get("elapsed_seconds")
            )
            planned_hours = float(meta.get("planned_hours") or 24.0)
            seen_ids.add(entry.name)
            runs.append({
                "run_id": entry.name,
                "status": (summary or {}).get("status") or classification,
                "run_classification": classification,
                "is_running": classification == "RUNNING",
                "is_latest": entry.name == latest_id,
                "started_at_utc": meta.get("started_at_utc"),
                "expected_end_utc": meta.get("expected_end_utc"),
                "ended_at_utc": (summary or {}).get("ended_at_utc") or ((final_rep or {}).get("timing") or {}).get("ended_at_utc"),
                "planned_hours": planned_hours,
                "elapsed_hours": round(float(elapsed_sec) / 3600.0, 2) if isinstance(elapsed_sec, (int, float)) else None,
                "samples_recorded": (summary or {}).get("samples_recorded") or ((final_rep or {}).get("timing") or {}).get("samples_recorded") or 0,
                "primary_model": meta.get("primary_model"),
                "overall_assessment": (final_rep or {}).get("overall_assessment") or (summary or {}).get("overall_assessment"),
                "has_final_report": (entry / "FINAL_REPORT.md").is_file() and not (entry / "FINAL_REPORT.md").is_symlink(),
                "termination_reason": (term_cls or {}).get("reason"),
            })

    runs.sort(key=lambda r: (0 if r["is_running"] else 1, r.get("started_at_utc") or ""), reverse=False)
    # Sort non-running runs newest-first while keeping any RUNNING run at index 0.
    running = [r for r in runs if r["is_running"]]
    historical = sorted([r for r in runs if not r["is_running"]], key=lambda r: r.get("started_at_utc") or r["run_id"], reverse=True)
    return running + historical


def resolve_active_evidence_dir(run_id=None, explicit_dir=None, extra_roots=None):
    """Resolve an endurance evidence directory strictly inside registered endurance roots."""
    if explicit_dir:
        p = Path(explicit_dir)
        if p.is_symlink() or not p.is_dir():
            return None
        return p.resolve(strict=True)

    roots = _active_roots(extra_roots=extra_roots)
    if run_id:
        for root in roots:
            found = _safe_run_dir_under(root, run_id)
            if found is not None:
                return found
        raise FileNotFoundError(f"Registered endurance run '{run_id}' not found")

    env_dir = os.environ.get("ASRLAB_ENDURANCE_EVIDENCE_DIR")
    if env_dir:
        p = Path(env_dir)
        if not p.is_symlink() and p.is_dir():
            resolved = p.resolve(strict=True)
            if any(resolved.parent == r for r in roots):
                return resolved

    ptr = _read_json(LATEST_RUN_POINTER)
    if ptr and isinstance(ptr.get("run_id"), str) and RUN_ID_RE.fullmatch(ptr["run_id"]):
        for root in roots:
            found = _safe_run_dir_under(root, ptr["run_id"])
            if found is not None:
                return found

    runs = list_endurance_runs(extra_roots=extra_roots)
    if runs:
        for root in roots:
            found = _safe_run_dir_under(root, runs[0]["run_id"])
            if found is not None:
                return found
    return None


def _downsample(points, max_points=MAX_CHART_POINTS):
    if len(points) <= max_points:
        return points
    step = (len(points) - 1) / (max_points - 1)
    indices = sorted({int(round(i * step)) for i in range(max_points - 1)} | {len(points) - 1})
    return [points[i] for i in indices]


def _load_samples_cached(evidence_dir):
    files = sorted(Path(evidence_dir).glob("samples*.jsonl"))
    sig = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files if f.is_file() and not f.is_symlink())
    key = str(evidence_dir)
    with _SAMPLES_CACHE_LOCK:
        cached = _SAMPLES_CACHE.get(key)
        if cached and cached["sig"] == sig:
            return cached["data"]

    raw_samples = []
    for f in files:
        raw_samples.extend(_read_jsonl(f))

    unit_active = {u: 0 for u in ALL_SEVEN_SERVICES}
    unit_baseline_restarts = {}
    unit_latest = {}
    ollama_ok = 0
    dashboard_ok = 0
    overlapping_samples = 0
    duplicate_worker_samples = 0
    max_orphaned = 0
    max_running_containers = 0
    latest_periodic_sqlite = None
    series = []

    for snap in raw_samples:
        svcs = snap.get("services") or {}
        for u in ALL_SEVEN_SERVICES:
            st = svcs.get(u) or {}
            if st.get("active_state") == "active":
                unit_active[u] += 1
            if isinstance(st.get("restarts"), int) and u not in unit_baseline_restarts:
                unit_baseline_restarts[u] = st["restarts"]
            if st:
                unit_latest[u] = st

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
        if isinstance(snap.get("periodic_sqlite_check"), dict):
            latest_periodic_sqlite = {
                "checked_at_utc": snap.get("timestamp_utc"),
                **snap["periodic_sqlite_check"],
            }

        res = snap.get("resources") or {}
        ms = res.get("model_storage") or {}
        series.append({
            "t": snap.get("timestamp_utc"),
            "epoch": snap.get("epoch"),
            "cpu_pct": res.get("cpu_percent"),
            "gpu_pct": res.get("gpu_percent"),
            "ram_gib": _gib(res.get("ram_used_bytes")),
            "vram_gib": _gib(res.get("vram_used_bytes")),
            "swap_gib": _gib(res.get("swap_used_bytes")),
            "cpu_temp": res.get("cpu_temp_c"),
            "gpu_temp": res.get("gpu_temp_c"),
            "nvme_temp": res.get("nvme_temp_c"),
            "root_free_gib": _gib(res.get("disk_free_bytes")),
            "model_free_gib": _gib(ms.get("free_bytes")),
        })

    parsed = {
        "sample_count": len(raw_samples),
        "unit_active": unit_active,
        "unit_baseline_restarts": unit_baseline_restarts,
        "unit_latest": unit_latest,
        "ollama_ok": ollama_ok,
        "dashboard_ok": dashboard_ok,
        "overlapping_samples": overlapping_samples,
        "duplicate_worker_samples": duplicate_worker_samples,
        "max_orphaned": max_orphaned,
        "max_running_containers": max_running_containers,
        "latest_periodic_sqlite": latest_periodic_sqlite,
        "history": _downsample(series, MAX_CHART_POINTS),
        "latest_sample": raw_samples[-1] if raw_samples else None,
    }
    with _SAMPLES_CACHE_LOCK:
        _SAMPLES_CACHE[key] = {"sig": sig, "data": parsed}
    return parsed


def _normalize_workload_for_display(item, is_historical):
    """Normalize legacy V1 status strings strictly for read-only display without altering evidence."""
    w = dict(item)
    raw_status = str(w.get("project_status") or "").upper()
    if raw_status == "PAUSED":
        # Legacy V1 recorded PAUSED when qa_test_spec hit POLICY_BLOCKED without freezing tests.
        it = w.get("independent_tests") or {}
        if it.get("frozen") is False and (w.get("stage_statuses") or {}).get("developer") == "READY":
            w["project_status"] = "POLICY_BLOCKED_PAUSED"
            w.setdefault("pause_reason", "qa_test_spec: Policy-blocked paused after truncation on 4096-token budget")
        else:
            w["project_status"] = "OPERATOR_PAUSED"
    elif raw_status in {"PENDING_DISPATCH", "NOT_SUBMITTED", "SKIPPED_SAFETY"}:
        w["project_status"] = "NOT_STARTED" if is_historical else "SCHEDULED"
    elif raw_status == "IN_PROGRESS":
        w["project_status"] = "RUNNING"
    elif raw_status == "BLOCKED":
        w["project_status"] = "NOT_STARTED" if is_historical else "PENDING"
    return w


def endurance_monitor_payload(run_id=None, evidence_dir=None, read_only_mode=False, extra_roots=None):
    """Build complete read-only Endurance Monitor JSON snapshot for ASRLab Studio."""
    runs = list_endurance_runs(extra_roots=extra_roots)
    try:
        ev_dir = resolve_active_evidence_dir(run_id=run_id, explicit_dir=evidence_dir, extra_roots=extra_roots)
    except (ValueError, FileNotFoundError) as err:
        return {
            "available": False,
            "read_only_mode": bool(read_only_mode),
            "runs": runs,
            "detail": str(err),
        }

    if ev_dir is None:
        return {
            "available": False,
            "read_only_mode": bool(read_only_mode),
            "runs": runs,
            "detail": "No active or recorded endurance run found.",
        }

    summary = _read_json(ev_dir / "SUMMARY.json")
    if not summary:
        return {
            "available": False,
            "read_only_mode": bool(read_only_mode),
            "runs": runs,
            "evidence_dir": str(ev_dir),
            "detail": "Waiting for initial SUMMARY.json telemetry sample.",
        }

    preflight = _read_json(ev_dir / "PREFLIGHT.json") or {}
    config = _read_json(ev_dir / "CONFIG.json") or {}
    workloads_raw = _read_json(ev_dir / "WORKLOAD_RESULTS.json")
    if not isinstance(workloads_raw, list):
        workloads_raw = []
    events_raw = _read_jsonl(ev_dir / "workload_events.jsonl")
    final_report_json = _read_json(ev_dir / "FINAL_REPORT.json")
    term_cls = _read_json(ev_dir / "TERMINATION_CLASSIFICATION.json")
    final_md_path = ev_dir / "FINAL_REPORT.md"
    final_json_path = ev_dir / "FINAL_REPORT.json"

    agg = _load_samples_cached(ev_dir)
    latest = summary.get("latest") or agg.get("latest_sample") or {}
    res = latest.get("resources") or {}
    wf = latest.get("workflow") or {}
    cont = latest.get("containers") or {}
    errs = latest.get("system_errors") or {}
    ep = latest.get("endpoints") or {}
    dist = latest.get("distinction") or {}
    procs = latest.get("processes") or {}

    classification = _classify_run(summary, final_report_json, term_cls)
    is_historical = classification != "RUNNING"
    planned_hours = float(summary.get("planned_hours") or 24.0)
    planned_seconds = planned_hours * 3600.0
    started_ts = _parse_iso_utc(summary.get("started_at_utc"))
    ended_ts = _parse_iso_utc(summary.get("ended_at_utc") or ((final_report_json or {}).get("timing") or {}).get("ended_at_utc"))
    updated_ts = _parse_iso_utc(summary.get("updated_at_utc") or latest.get("timestamp_utc"))
    now_ts = time()

    if not is_historical and started_ts is not None:
        elapsed_seconds = max(0.0, now_ts - started_ts)
        remaining_seconds = max(0.0, planned_seconds - elapsed_seconds)
    else:
        # Historical / finished run: never fabricate a live countdown!
        rec_elapsed = ((final_report_json or {}).get("timing") or {}).get("elapsed_seconds")
        if isinstance(rec_elapsed, (int, float)):
            elapsed_seconds = float(rec_elapsed)
        elif ended_ts is not None and started_ts is not None:
            elapsed_seconds = max(0.0, ended_ts - started_ts)
        else:
            elapsed_seconds = float(summary.get("elapsed_seconds") or 0.0)
        remaining_seconds = None

    progress_percent = round(min(100.0, (elapsed_seconds / planned_seconds) * 100.0), 2) if planned_seconds > 0 else 0.0
    interval_sec = int(summary.get("interval_seconds") or 60)

    if is_historical:
        freshness = {"status": "historical", "age_seconds": None}
    elif updated_ts is not None:
        age = max(0, int(round(now_ts - updated_ts)))
        freshness = {
            "status": "fresh" if age <= interval_sec * 2 + 15 else ("aging" if age <= interval_sec * 4 else "stale"),
            "age_seconds": age,
        }
    else:
        freshness = {"status": "unknown", "age_seconds": None}

    # Filter stale non-active execution rows so historical V1 or idle states never show a phantom active agent.
    raw_active_exec = wf.get("active_execution")
    genuine_active_exec = None
    last_completed_exec = wf.get("last_completed_execution")
    if not is_historical and isinstance(raw_active_exec, dict):
        if int(wf.get("running_jobs") or 0) > 0 or is_usage_row_active(raw_active_exec):
            genuine_active_exec = raw_active_exec
        elif last_completed_exec is None:
            last_completed_exec = raw_active_exec
    elif is_historical and isinstance(raw_active_exec, dict) and last_completed_exec is None:
        last_completed_exec = raw_active_exec

    # All 7 persistent services
    sample_count = agg["sample_count"] or int(summary.get("samples_recorded") or 0)
    services_list = []
    total_restart_delta = 0
    latest_svcs = latest.get("services") or agg["unit_latest"]
    for unit in ALL_SEVEN_SERVICES:
        st = latest_svcs.get(unit) or {}
        base_r = agg["unit_baseline_restarts"].get(unit)
        cur_r = st.get("restarts")
        delta = max(0, cur_r - base_r) if isinstance(cur_r, int) and isinstance(base_r, int) else 0
        total_restart_delta += delta
        active_n = agg["unit_active"].get(unit, 0)
        avail_pct = round(100.0 * active_n / sample_count, 2) if sample_count > 0 else None
        services_list.append({
            "unit": unit,
            "active_state": st.get("active_state", "unknown"),
            "sub_state": st.get("sub_state", "unknown"),
            "main_pid": st.get("main_pid"),
            "restarts": cur_r,
            "restart_delta": delta,
            "active_samples": active_n,
            "total_samples": sample_count,
            "availability_percent": avail_pct,
        })

    workloads_norm = [_normalize_workload_for_display(w, is_historical) for w in workloads_raw]
    total_prompt = sum(int(w.get("prompt_tokens") or 0) for w in workloads_norm)
    total_output = sum(int(w.get("output_tokens") or 0) for w in workloads_norm)
    total_tokens = total_prompt + total_output
    total_requests = sum(int(w.get("model_requests") or 0) for w in workloads_norm)
    completed_requests = sum(int(w.get("completed_model_requests") or 0) for w in workloads_norm)
    total_retries = sum(int(w.get("retry_count") or 0) for w in workloads_norm)
    total_repairs_ok = sum(int(w.get("automatic_repairs_succeeded") or 0) for w in workloads_norm)
    total_auto_reconciles = sum(int(w.get("auto_reconciliations") or 0) for w in workloads_norm)
    total_switches = sum(int(w.get("model_switches") or 0) for w in workloads_norm)
    total_cloud_fallbacks = max(
        int(wf.get("cloud_fallback_count") or 0),
        sum(int(w.get("cloud_fallbacks") or 0) for w in workloads_norm),
    )

    workload_counts = {
        "scheduled": len(workloads_norm),
        "submitted": sum(1 for w in workloads_norm if w.get("dispatch_status") == "submitted"),
        "completed": sum(1 for w in workloads_norm if w.get("project_status") == "COMPLETED"),
        "running": sum(1 for w in workloads_norm if w.get("project_status") in {"RUNNING", "SUBMITTED"}),
        "policy_blocked_paused": sum(1 for w in workloads_norm if w.get("project_status") == "POLICY_BLOCKED_PAUSED"),
        "operator_paused": sum(1 for w in workloads_norm if w.get("project_status") == "OPERATOR_PAUSED"),
        "failed": sum(1 for w in workloads_norm if w.get("project_status") in {"FAILED", "RECONCILIATION_REQUIRED"}),
        "cancelled": sum(1 for w in workloads_norm if w.get("project_status") == "CANCELLED"),
        "pending": sum(1 for w in workloads_norm if w.get("project_status") in {"SCHEDULED", "PENDING"}),
        "not_started": sum(1 for w in workloads_norm if w.get("project_status") == "NOT_STARTED"),
    }

    sqlite_status = {
        "preflight": preflight.get("sqlite_integrity"),
        "latest_periodic": agg["latest_periodic_sqlite"],
        "final": (final_report_json or {}).get("final_sqlite_integrity"),
    }
    latest_integrity_source = (
        sqlite_status["final"]
        or sqlite_status["latest_periodic"]
        or sqlite_status["preflight"]
    )
    sqlite_status["all_ok"] = (
        bool(latest_integrity_source.get("all_ok"))
        if isinstance(latest_integrity_source, dict) and "all_ok" in latest_integrity_source
        else None
    )

    thresholds = summary.get("safety_thresholds") or (config.get("meta") or {}).get("safety_thresholds") or {}
    ms = res.get("model_storage") or {}

    return {
        "available": True,
        "read_only_mode": bool(read_only_mode),
        "runs": runs,
        "run_id": summary.get("run_id"),
        "authorized_by": summary.get("authorized_by"),
        "status": summary.get("status") or classification,
        "run_classification": classification,
        "is_historical": is_historical,
        "live_countdown_applicable": not is_historical,
        "termination_classification": term_cls,
        "evidence_dir": str(ev_dir),
        "primary_model": summary.get("primary_model"),
        "planned_hours": planned_hours,
        "interval_seconds": interval_sec,
        "started_at_utc": summary.get("started_at_utc"),
        "expected_end_utc": summary.get("expected_end_utc"),
        "updated_at_utc": summary.get("updated_at_utc") or latest.get("timestamp_utc"),
        "ended_at_utc": summary.get("ended_at_utc") or ((final_report_json or {}).get("timing") or {}).get("ended_at_utc"),
        "elapsed_seconds": round(elapsed_seconds, 1),
        "remaining_seconds": round(remaining_seconds, 1) if remaining_seconds is not None else None,
        "progress_percent": progress_percent,
        "telemetry_freshness": freshness,
        "samples_recorded": sample_count,
        "availability_ratio": summary.get("availability_ratio"),
        "all_seven_services_active": dist.get("service_availability_all_active"),
        "services": services_list,
        "endpoints": {
            "ollama": ep.get("ollama"),
            "dashboard": ep.get("dashboard"),
            "ollama_reachable_percent": round(100.0 * agg["ollama_ok"] / sample_count, 2) if sample_count else None,
            "dashboard_ok_percent": round(100.0 * agg["dashboard_ok"] / sample_count, 2) if sample_count else None,
        },
        "active": {
            "execution": genuine_active_exec,
            "last_completed": last_completed_exec,
            "running_jobs": 0 if is_historical else wf.get("running_jobs"),
            "queue_depth": 0 if is_historical else wf.get("queue_depth"),
            "reconciliation_required": wf.get("reconciliation_required"),
            "resident_models": res.get("resident_models"),
            "inference_active_now": False if is_historical else bool(genuine_active_exec and genuine_active_exec.get("request_active")),
        },
        "metrics": {
            "total_tokens": total_tokens,
            "prompt_tokens": total_prompt,
            "output_tokens": total_output,
            "model_requests": total_requests,
            "completed_model_requests": completed_requests,
            "retry_count": total_retries,
            "automatic_repairs_succeeded": total_repairs_ok,
            "auto_reconciliations": total_auto_reconciles,
            "model_switches": total_switches,
            "cloud_fallbacks": total_cloud_fallbacks,
        },
        "resources_latest": {
            "cpu_percent": res.get("cpu_percent"),
            "gpu_percent": res.get("gpu_percent"),
            "cpu_temp_c": res.get("cpu_temp_c"),
            "cpu_temp_source": res.get("cpu_temp_source"),
            "gpu_temp_c": res.get("gpu_temp_c"),
            "nvme_temp_c": res.get("nvme_temp_c"),
            "ram_used_gib": _gib(res.get("ram_used_bytes")),
            "ram_total_gib": _gib(res.get("ram_total_bytes")),
            "vram_used_gib": _gib(res.get("vram_used_bytes")),
            "vram_total_gib": _gib(res.get("vram_total_bytes")),
            "swap_used_gib": _gib(res.get("swap_used_bytes")),
            "swap_total_gib": _gib(res.get("swap_total_bytes")),
            "root_free_gib": _gib(res.get("disk_free_bytes")),
            "root_total_gib": _gib(res.get("disk_total_bytes")),
            "root_reserve_gib": round(RESERVE / (1024**3), 2),
            "root_reserve_preserved": res.get("disk_reserve_preserved"),
            "model_storage_mounted": ms.get("mounted"),
            "model_storage_free_gib": _gib(ms.get("free_bytes")),
            "model_storage_total_gib": _gib(ms.get("total_bytes")),
            "uptime_seconds": res.get("uptime_seconds"),
        },
        "safety_thresholds": thresholds,
        "last_safety_gate": summary.get("last_safety_gate"),
        "thermal_paused": summary.get("thermal_paused"),
        "reliability": {
            "sqlite_integrity": sqlite_status,
            "oom_event_count": errs.get("oom_event_count"),
            "kernel_journal_readable": errs.get("kernel_journal_readable"),
            "service_error_count": errs.get("service_error_count"),
            "orphaned_containers_now": cont.get("orphaned_count"),
            "orphaned_containers_max": agg["max_orphaned"],
            "running_containers_now": cont.get("running_count"),
            "exited_containers_now": cont.get("exited_count"),
            "total_service_restart_delta": total_restart_delta,
            "worker_count": procs.get("worker_count"),
            "duplicate_worker_samples": agg["duplicate_worker_samples"],
            "overlapping_inference_samples": agg["overlapping_samples"],
        },
        "history": agg["history"],
        "workload_counts": workload_counts,
        "workloads": workloads_norm,
        "events": list(reversed(events_raw[-MAX_EVENTS:])),
        "final_report": {
            "markdown_available": final_md_path.is_file() and not final_md_path.is_symlink(),
            "json_available": final_json_path.is_file() and not final_json_path.is_symlink(),
            "overall_assessment": (final_report_json or {}).get("overall_assessment") or summary.get("overall_assessment"),
            "infrastructure_verdict": (final_report_json or {}).get("infrastructure_verdict") or summary.get("infrastructure_verdict"),
            "workload_verdict": (final_report_json or {}).get("workload_verdict") or summary.get("workload_verdict"),
            "baseline_comparison": (final_report_json or {}).get("baseline_comparison"),
        },
    }


def read_final_report(fmt="md", run_id=None, evidence_dir=None, extra_roots=None):
    """Read FINAL_REPORT.md or FINAL_REPORT.json strictly from a registered endurance directory."""
    ev_dir = resolve_active_evidence_dir(run_id=run_id, explicit_dir=evidence_dir, extra_roots=extra_roots)
    if ev_dir is None:
        raise FileNotFoundError("No endurance evidence directory available")
    if fmt == "md":
        target = ev_dir / "FINAL_REPORT.md"
        mime = "text/markdown; charset=utf-8"
        ext = "md"
    elif fmt == "json":
        target = ev_dir / "FINAL_REPORT.json"
        mime = "application/json; charset=utf-8"
        ext = "json"
    else:
        raise ValueError("Unsupported report format")
    if target.is_symlink() or not target.is_file():
        raise FileNotFoundError("Final report is not yet available")
    resolved = target.resolve(strict=True)
    if resolved.parent != ev_dir:
        raise ValueError("Symlink escape blocked")
    raw = resolved.read_bytes()
    return raw, mime, f"asrlab-{ev_dir.name}-final-report.{ext}"
