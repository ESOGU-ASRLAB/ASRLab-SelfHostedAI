"""Independent unit tests for the 24-hour autonomous endurance harness."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from orchestrator.native_endurance import (
    DEFAULT_MODEL,
    DEFAULT_SAFETY_THRESHOLDS,
    SYSTEM_UNITS,
    USER_UNITS,
    collect_project_metrics,
    collect_snapshot,
    endurance_instance_lock,
    evaluate_safety_gates,
    generate_final_report,
    is_usage_row_active,
    run_endurance,
    workflow_counters,
)
from orchestrator.native_policy import compute_adaptive_qa_budget
from orchestrator.native_profile import RESERVE, ROOT
from orchestrator.native_telemetry import system_resources
from orchestrator.native_worker import PREFIX, Workflow, build_qa_test_spec_prompt, job_id, prepare_qa_acceptance_tests


class EnduranceHarnessTests(unittest.TestCase):
    def _healthy_snapshot(self):
        return {
            "timestamp_utc": "2026-12-04T13:00:00Z",
            "epoch": 1796389200.0,
            "services": {
                u: {"unit": u, "active_state": "active", "restarts": 0}
                for u in (*USER_UNITS, *SYSTEM_UNITS)
            },
            "endpoints": {
                "ollama": {"reachable": True, "version": "0.40.21"},
                "dashboard": {"reachable": True, "ok": True},
            },
            "processes": {"worker_count": 1, "duplicate_workers": False},
            "workflow": {
                "running_jobs": 0,
                "queue_depth": 0,
                "reconciliation_required": 0,
                "active_execution": None,
                "cloud_fallback_count": 0,
            },
            "resources": {
                "disk_free_bytes": 18 * 1024**3,
                "disk_reserve_preserved": True,
                "ram_available_bytes": 24 * 1024**3,
                "ram_used_bytes": 8 * 1024**3,
                "swap_used_bytes": 2 * 1024**3,
                "cpu_percent": 12.5,
                "gpu_percent": 15.0,
                "cpu_temp_c": 46.0,
                "gpu_temp_c": 49.0,
                "nvme_temp_c": 39.0,
                "vram_used_bytes": 1 * 1024**3,
                "model_storage": {
                    "mounted": True,
                    "free_bytes": 500 * 1024**3,
                    "total_bytes": 620 * 1024**3,
                },
            },
            "containers": {
                "reachable": True,
                "running_count": 0,
                "orphaned_sdlc_containers": [],
                "orphaned_count": 0,
            },
            "system_errors": {
                "kernel_journal_readable": True,
                "oom_event_count": 0,
                "service_error_count": 0,
            },
            "distinction": {
                "service_availability_all_active": True,
                "core_inference_services_active": True,
                "overlapping_inference_detected": False,
            },
        }

    def test_workload_config_schema_and_synthetic_repo(self):
        cfg_path = ROOT / "configs/endurance_24h_workloads.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(cfg["defaults"]["model"], DEFAULT_MODEL)
        self.assertEqual(cfg["defaults"]["orchestration_mode"], "deterministic")
        self.assertEqual(cfg["defaults"]["execution_mode"], "autonomous")
        workloads = cfg["workloads"]
        self.assertEqual(len(workloads), 6)
        offsets = [w["offset_minutes"] for w in workloads]
        self.assertEqual(offsets, sorted(offsets))
        self.assertEqual(len({w["suffix"] for w in workloads}), 6)
        repo_items = [w for w in workloads if w["kind"] == "existing_repo_repair"]
        self.assertEqual(len(repo_items), 1)
        repo_files = repo_items[0]["synthetic_repo_files"]
        self.assertIn("calibrator.py", repo_files)
        self.assertIn("README.md", repo_files)
        # Never supply acceptance test files in the endurance schedule
        self.assertFalse(any("test" in k.lower() for k in repo_files))
        compile(repo_files["calibrator.py"], "calibrator.py", "exec")

    def test_safety_gates_enforce_disk_thermal_and_concurrency(self):
        snap = self._healthy_snapshot()
        gate = evaluate_safety_gates(snap, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200)
        self.assertTrue(gate["ok"], gate)

        # Disk reserve breach blocks dispatch
        low_disk = json.loads(json.dumps(snap))
        low_disk["resources"]["disk_free_bytes"] = int(15.1 * 1024**3)
        res = evaluate_safety_gates(low_disk, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200)
        self.assertFalse(res["ok"])
        self.assertTrue(any("root_disk" in r for r in res["reasons"]))

        # Thermal limit triggers pause and hysteresis holds until cooled below resume threshold
        hot = json.loads(json.dumps(snap))
        hot["resources"]["cpu_temp_c"] = 89.0
        res = evaluate_safety_gates(hot, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200, thermal_paused=False)
        self.assertFalse(res["ok"])
        self.assertTrue(res["thermal_triggered"])

        cooling = json.loads(json.dumps(snap))
        cooling["resources"]["cpu_temp_c"] = 81.0
        res = evaluate_safety_gates(cooling, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200, thermal_paused=True)
        self.assertFalse(res["ok"])
        self.assertTrue(res["thermal_triggered"])

        cooled = json.loads(json.dumps(snap))
        cooled["resources"]["cpu_temp_c"] = 76.0
        res = evaluate_safety_gates(cooled, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200, thermal_paused=True)
        self.assertTrue(res["ok"])
        self.assertFalse(res["thermal_triggered"])

        # Active job, OOM, cloud fallback, or <60m remaining blocks dispatch
        busy = json.loads(json.dumps(snap))
        busy["workflow"]["running_jobs"] = 1
        self.assertFalse(evaluate_safety_gates(busy, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200)["ok"])

        late = json.loads(json.dumps(snap))
        self.assertFalse(evaluate_safety_gates(late, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=1200)["ok"])

        oom = json.loads(json.dumps(snap))
        oom["system_errors"]["oom_event_count"] = 1
        self.assertFalse(evaluate_safety_gates(oom, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200)["ok"])

    def test_duplicate_endurance_lock_blocks_second_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "endurance.lock"
            with patch("orchestrator.native_endurance.ENDURANCE_LOCK_PATH", lock_path):
                with endurance_instance_lock("run-1", Path(tmp)):
                    with self.assertRaises(RuntimeError):
                        with endurance_instance_lock("run-2", Path(tmp)):
                            pass

    def test_final_report_distinguishes_infra_pass_from_idle_and_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            out_dir = tmp_path / "evidence"
            out_dir.mkdir()
            snap = self._healthy_snapshot()
            (out_dir / "samples.jsonl").write_text(json.dumps(snap) + "\n", encoding="utf-8")
            meta = {
                "run_id": "test-endur-01",
                "authorized_by": "BKANBER",
                "planned_hours": 24.0,
                "interval_seconds": 60,
                "primary_model": DEFAULT_MODEL,
                "started_at_utc": "2026-12-04T12:00:00Z",
                "expected_end_utc": "2026-12-05T12:00:00Z",
            }
            # Idle-only monitoring must NOT return PASS
            with patch("orchestrator.native_endurance.ROOT", tmp_path):
                rep_idle = generate_final_report(
                    wf, out_dir, meta, [],
                    started_epoch=1000.0, ended_epoch=1000.0 + 24 * 3600.0,
                    preflight_data={"passed": True},
                    final_integrity={"all_ok": True},
                    stop_reason="completed_window",
                    safety_events=[],
                )
            self.assertEqual(rep_idle["infrastructure_verdict"], "PASS")
            self.assertEqual(rep_idle["workload_verdict"], "IDLE_ONLY")
            self.assertEqual(rep_idle["overall_assessment"], "PARTIAL")
            self.assertTrue((out_dir / "FINAL_REPORT.md").is_file())
            self.assertTrue((out_dir / "FINAL_REPORT.json").is_file())

            # Early stop fails infrastructure window check -> FAIL
            with patch("orchestrator.native_endurance.ROOT", tmp_path):
                rep_early = generate_final_report(
                    wf, out_dir, meta, [],
                    started_epoch=1000.0, ended_epoch=1000.0 + 3600.0,
                    preflight_data={"passed": True},
                    final_integrity={"all_ok": True},
                    stop_reason="signal_15",
                    safety_events=[],
                )
            self.assertEqual(rep_early["infrastructure_verdict"], "FAIL")
            self.assertEqual(rep_early["overall_assessment"], "FAIL")

    def test_system_resources_reads_real_host_counters_without_fabrication(self):
        first = system_resources(ROOT, {})
        self.assertGreater(first["disk_free_bytes"], 0)
        self.assertGreater(first["ram_total_bytes"], 0)
        self.assertIn("uptime_seconds", first)
        self.assertIn("swap_total_bytes", first)

    def test_short_run_endurance_dispatches_repo_workload_and_generates_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            out_dir = tmp_path / "evidence"
            lock_path = tmp_path / "endurance.lock"
            ptr_path = tmp_path / "LATEST_RUN.json"
            cfg_path = tmp_path / "workloads.json"
            cfg_path.write_text(json.dumps({
                "defaults": {
                    "model": DEFAULT_MODEL,
                    "orchestration_mode": "deterministic",
                    "execution_mode": "autonomous",
                },
                "safety_thresholds": {
                    **DEFAULT_SAFETY_THRESHOLDS,
                    "min_remaining_minutes_for_dispatch": 0.0,
                },
                "workloads": [{
                    "suffix": "01-repair",
                    "offset_minutes": 0,
                    "kind": "existing_repo_repair",
                    "title": "Synthetic Repo Repair Test",
                    "brief": "Repair calibrator.py in offline Python.",
                    "task": "Fix calibrator bugs.",
                    "synthetic_repo_files": {
                        "calibrator.py": "def add(a, b):\n    return a - b\n",
                        "README.md": "# Calibrator\n",
                    },
                }],
            }), encoding="utf-8")

            snap = self._healthy_snapshot()
            with patch("orchestrator.native_endurance.ROOT", tmp_path), \
                 patch("orchestrator.native_endurance.ENDURANCE_LOCK_PATH", lock_path), \
                 patch("orchestrator.native_endurance.LATEST_RUN_POINTER", ptr_path), \
                 patch("orchestrator.native_endurance.collect_snapshot", return_value=snap), \
                 patch("orchestrator.native_endurance.run_preflight", return_value={"passed": True, "checks": {}}), \
                 patch("orchestrator.native_endurance.sqlite_integrity_check", return_value={"all_ok": True, "databases": {}}), \
                 patch("orchestrator.native_worker.model_digests", return_value={DEFAULT_MODEL: "a" * 64}), \
                 patch("orchestrator.native_profile.NATIVE", tmp_path / "profiles"):
                (tmp_path / "profiles").mkdir()
                summary = run_endurance(
                    wf,
                    hours=0.0005,
                    interval_seconds=5,
                    authorized_by="BKANBER",
                    run_id="unit-test-run",
                    workloads_config=cfg_path,
                    evidence_dir=out_dir,
                )
            self.assertEqual(summary["status"], "COMPLETED")
            self.assertEqual(summary["workload_counts"]["submitted"], 1)
            self.assertTrue((out_dir / "AUTHORIZATION.json").is_file())
            self.assertTrue((out_dir / "PREFLIGHT.json").is_file())
            self.assertTrue((out_dir / "samples.jsonl").is_file())
            self.assertTrue((out_dir / "workload_events.jsonl").is_file())
            self.assertTrue((out_dir / "WORKLOAD_RESULTS.json").is_file())
            self.assertTrue((out_dir / "FINAL_REPORT.json").is_file())
            self.assertTrue((out_dir / "FINAL_REPORT.md").is_file())
            # Verify repo materialization happened inside evidence dir
            repo_dirs = list((out_dir / "synthetic_repos").iterdir())
            self.assertEqual(len(repo_dirs), 1)
            self.assertTrue((repo_dirs[0] / "calibrator.py").is_file())
            # Verify metrics read back cleanly
            proj_id = repo_dirs[0].name
            metrics = collect_project_metrics(wf, proj_id, {"dispatch_status": "submitted"})
            self.assertEqual(metrics["project"], proj_id)
            self.assertEqual(metrics["project_status"], "SUBMITTED")

    def test_p0_request_lifecycle_stale_flag_vs_genuinely_active_and_fail_closed(self):
        # 1. Legacy V1 stale row (qa_test_spec_prep=True but completed & ended) must NOT be active
        stale_v1 = {
            "qa_test_spec_prep": True,
            "request_active": False,
            "request_terminal_state": "completed",
            "request_ended_at": 1796391600.437,
        }
        self.assertFalse(is_usage_row_active(stale_v1))

        # 2. Genuinely active request MUST be active even if its project is paused
        genuinely_active = {
            "qa_test_spec_prep": True,
            "request_active": True,
            "request_terminal_state": "in_flight",
            "request_ended_at": None,
        }
        self.assertTrue(is_usage_row_active(genuinely_active))

        # 3. Uncertain crashed QA prep without terminal state or end time fails closed
        uncertain = {
            "qa_test_spec_prep": True,
            "request_active": False,
            "request_terminal_state": "idle",
            "finished_at": None,
            "request_ended_at": None,
        }
        self.assertTrue(is_usage_row_active(uncertain))

        # 4. Paused project with stale terminal QA row must NOT block Workflow counters or safety gate
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            with patch("orchestrator.native_worker.model_digests", return_value={DEFAULT_MODEL: "a" * 64}), \
                 patch("orchestrator.native_profile.NATIVE", tmp_path / "profiles"):
                (tmp_path / "profiles").mkdir()
                wf.intake("paused-v1-proj", "Paused V1", "Offline test brief.", DEFAULT_MODEL)
                wf.control("paused-v1-proj", "submit")
                with wf.transaction() as db:
                    db.execute("UPDATE native_runs SET control='PAUSED' WHERE project='paused-v1-proj'")
                    db.execute("UPDATE jobs SET status='READY' WHERE id=?", (job_id("paused-v1-proj", "developer"),))
                    db.execute(
                        "INSERT INTO native_turn_usage VALUES(?,?,?,?)",
                        (job_id("paused-v1-proj", "qa"), -2, 1000.0, json.dumps(stale_v1)),
                    )
                    db.execute(
                        "INSERT INTO native_validations(job,attempt,packet_sha256,stage,decision,approval_source,checks_json,diagnostics_json) VALUES(?,?,?,?,?,?,?,?)",
                        (job_id("paused-v1-proj", "developer"), 0, "none", "qa_test_spec", "POLICY_BLOCKED", "POLICY_BLOCKED", "[]", '["truncated"]'),
                    )
                wc = workflow_counters(wf)
                self.assertIsNone(wc["active_execution"])
                self.assertEqual(wc["running_jobs"], 0)
                self.assertEqual(wc["queue_depth"], 0)
                self.assertIsNotNone(wc["last_completed_execution"])
                self.assertEqual(wc["last_completed_execution"]["project"], "paused-v1-proj")

                # Classify P2 policy-blocked paused accurately
                pm = collect_project_metrics(wf, "paused-v1-proj", {"dispatch_status": "submitted"})
                self.assertEqual(pm["project_status"], "POLICY_BLOCKED_PAUSED")

                # Safety gate MUST allow unrelated scheduled workload dispatch
                snap = self._healthy_snapshot()
                snap["workflow"] = wc
                self.assertTrue(evaluate_safety_gates(snap, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200)["ok"])

                # Now simulate a genuinely active request on the PAUSED project: MUST block overlapping inference!
                with wf.transaction() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO native_turn_usage VALUES(?,?,?,?)",
                        (job_id("paused-v1-proj", "qa"), -3, 2000.0, json.dumps(genuinely_active)),
                    )
                wc_active = workflow_counters(wf)
                self.assertIsNotNone(wc_active["active_execution"])
                snap["workflow"] = wc_active
                gate = evaluate_safety_gates(snap, DEFAULT_SAFETY_THRESHOLDS, remaining_seconds=7200)
                self.assertFalse(gate["ok"])
                self.assertIn("active_job_running", gate["reasons"])

    def test_p1_adaptive_qa_budget_and_compact_prompt(self):
        prompt_bytes = build_qa_test_spec_prompt(
            b"Build an offline metadata CLI.",
            {"requirements": {"summary": "REQ-001 add"}, "architect": {"summary": "module meta.py"}},
            feedback=["Truncated"],
            compact_retry=True,
        )
        prompt_str = prompt_bytes.decode("utf-8")
        self.assertIn("subTest", prompt_str)
        self.assertIn("12-20", prompt_str)
        self.assertIn("not a rigid maximum", prompt_str)
        self.assertIn("Truncation Recovery Directive", prompt_str)

        # Initial attempt uses 4096 without escalation
        init = compute_adaptive_qa_budget(DEFAULT_MODEL, prompt_str, previous_truncated=False)
        self.assertFalse(init["escalated"])
        self.assertEqual(init["effective_output_tokens"], 4096)
        self.assertEqual(init["context_window_tokens"], 16384)

        # Truncated retry escalates cleanly inside 6144..8192 without growing context window
        healthy_res = {
            "ram_available_bytes": 24 * 1024**3,
            "vram_used_bytes": 7 * 1024**3,
            "vram_total_bytes": 8 * 1024**3,
        }
        retry = compute_adaptive_qa_budget(
            DEFAULT_MODEL,
            prompt_str,
            previous_truncated=True,
            previous_actual_prompt_tokens=2960,
            previous_output_tokens=4096,
            observed_tokens_per_sec=34.0,
            resources=healthy_res,
        )
        self.assertTrue(retry["escalated"])
        self.assertEqual(retry["context_window_tokens"], 16384)
        self.assertGreaterEqual(retry["effective_output_tokens"], 6144)
        self.assertLessEqual(retry["effective_output_tokens"], 8192)
        self.assertLessEqual(retry["effective_output_tokens"], retry["source_size_cap_tokens"])

        # Low RAM blocks unsafe escalation back to initial budget
        low_ram = compute_adaptive_qa_budget(
            DEFAULT_MODEL,
            prompt_str,
            previous_truncated=True,
            previous_actual_prompt_tokens=2960,
            previous_output_tokens=4096,
            observed_tokens_per_sec=34.0,
            resources={"ram_available_bytes": 2 * 1024**3, "vram_used_bytes": 7 * 1024**3, "vram_total_bytes": 8 * 1024**3},
        )
        self.assertFalse(low_ram["escalated"])
        self.assertEqual(low_ram["effective_output_tokens"], 4096)
        self.assertTrue(any("low_ram_guard" in c for c in low_ram["constraints_applied"]))

    def test_p0_p1_prepare_qa_clears_flag_and_escalates_on_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            calls = []

            def fake_infer(url, key, model, prompt, format_json=False, total_timeout=None,
                           inactivity_timeout=None, cancel_check=None, role=None, max_output_tokens=None):
                calls.append({"max_output_tokens": max_output_tokens, "prompt": prompt.decode()})
                if len(calls) == 1:
                    raw = json.dumps({"meta": {"prompt_eval_count": 2900, "eval_count": 4096, "eval_duration": 120_000_000_000}}).encode()
                    return '{"summary": "cut', raw, {"done_reason": "length", "truncated": True, "truncation_reasons": ["done_reason='length'"]}
                valid_tests = (
                    "import unittest\n"
                    "import sample_mod\n"
                    "class TestSample(unittest.TestCase):\n"
                    "    def test_a(self): self.assertEqual(sample_mod.fn(1), 1)\n"
                    "    def test_b(self): self.assertEqual(sample_mod.fn(2), 2)\n"
                    "    def test_c(self):\n"
                    "        with self.assertRaises(ValueError): sample_mod.fn(-1)\n"
                )
                txt = json.dumps({"summary": "Full coverage", "test_file": valid_tests})
                raw = json.dumps({"meta": {"prompt_eval_count": 2950, "eval_count": 1200, "eval_duration": 35_000_000_000}}).encode()
                return txt, raw, {"done_reason": "stop", "truncated": False, "truncation_reasons": []}

            with patch("orchestrator.native_worker.model_digests", return_value={DEFAULT_MODEL: "a" * 64}), \
                 patch("orchestrator.native_profile.NATIVE", tmp_path / "profiles"), \
                 patch("orchestrator.native_worker.native", return_value={"models": [{"name": DEFAULT_MODEL, "digest": "a" * 64}]}), \
                 patch("orchestrator.native_worker.ensure_single_resident_model"), \
                 patch("orchestrator.native_worker.existing_models"), \
                 patch("orchestrator.native_worker.run_tool_free_inference", side_effect=fake_infer), \
                 patch("orchestrator.native_worker.system_resources", return_value={"ram_available_bytes": 24 * 1024**3, "vram_used_bytes": 4 * 1024**3, "vram_total_bytes": 8 * 1024**3}):
                profiles = tmp_path / "profiles"
                profiles.mkdir()
                wf.intake("qa-adapt-01", "Adaptive QA Test", "Build sample_mod.fn(x).", DEFAULT_MODEL)
                wf.control("qa-adapt-01", "submit")
                # Seed accepted main, requirements, architect handoffs
                prof = profiles / "qa-adapt-01"
                for role, summ in (
                    ("main", "Deterministic plan"),
                    ("requirements", "1. REQ-001 sample_mod.fn returns x"),
                    ("architect", "Module `sample_mod.py` exposes `def fn(x: int) -> int:`."),
                ):
                    pkt = {"project": "qa-adapt-01", "role": role, "summary": summ, "files": {}}
                    raw_p = json.dumps(pkt).encode()
                    from orchestrator.controller import digest as _dig
                    sha = _dig(raw_p)
                    hdir = prof / "handoffs" / role
                    hdir.mkdir(parents=True, exist_ok=True)
                    (hdir / "packet.json").write_bytes(raw_p)
                    with wf.transaction() as db:
                        db.execute("UPDATE jobs SET status='SUCCEEDED' WHERE id=?", (job_id("qa-adapt-01", role),))
                        db.execute("INSERT OR REPLACE INTO native_outputs VALUES(?,?,1)", (job_id("qa-adapt-01", role), sha))
                with wf.transaction() as db:
                    db.execute("UPDATE jobs SET status='READY' WHERE id=?", (job_id("qa-adapt-01", "developer"),))
                row = wf.ready()
                # Patch measured_provider to simulate completed request count on attempt 2
                from contextlib import contextmanager
                @contextmanager
                def fake_provider(*_a, **_kw):
                    yield "http://127.0.0.1:9", "k", {
                        "agent_turns": 1, "model_requests": 1, "completed_model_requests": 1,
                        "prompt_tokens": 2950, "output_tokens": 1200, "rejected_requests": 0,
                        "cloud_fallbacks": 0, "request_active": False, "request_terminal_state": "completed",
                    }
                with patch("orchestrator.native_worker.measured_provider", side_effect=fake_provider):
                    res = prepare_qa_acceptance_tests(wf, row, run_red_phase=False)

                self.assertTrue(res["frozen"], res)
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[0]["max_output_tokens"], 4096)
                self.assertGreater(calls[1]["max_output_tokens"], 4096)
                self.assertIn("Truncation Recovery Directive", calls[1]["prompt"])
                # Verify SQLite native_turn_usage cleared qa_test_spec_prep=False on BOTH attempts
                with wf.connection() as db:
                    rows = db.execute("SELECT attempt, payload FROM native_turn_usage WHERE job=?", (job_id("qa-adapt-01", "qa"),)).fetchall()
                self.assertEqual(len(rows), 2)
                for r in rows:
                    p = json.loads(r["payload"])
                    self.assertFalse(p["qa_test_spec_prep"])
                    self.assertFalse(p["request_active"])
                    self.assertFalse(is_usage_row_active(p))
                self.assertTrue((prof / "turns/qa_test_spec/2/budget_decision.json").is_file())

    def test_p0_paused_workload_1_does_not_block_endurance_dispatch_of_workload_2(self):
        """End-to-end scheduler proof: a POLICY_BLOCKED_PAUSED workload #1 never blocks workload #2."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            out_dir = tmp_path / "evidence"
            lock_path = tmp_path / "endurance.lock"
            ptr_path = tmp_path / "LATEST_RUN.json"
            cfg_path = tmp_path / "two_workloads.json"
            cfg_path.write_text(json.dumps({
                "defaults": {"model": DEFAULT_MODEL, "orchestration_mode": "deterministic", "execution_mode": "autonomous"},
                "safety_thresholds": {**DEFAULT_SAFETY_THRESHOLDS, "min_remaining_minutes_for_dispatch": 0.0},
                "workloads": [
                    {"suffix": "01-first", "offset_minutes": 0, "kind": "new_project", "title": "First", "brief": "First brief.", "task": "Task 1"},
                    {"suffix": "02-second", "offset_minutes": 0, "kind": "new_project", "title": "Second", "brief": "Second brief.", "task": "Task 2"},
                ],
            }), encoding="utf-8")

            profiles = tmp_path / "profiles"
            profiles.mkdir()
            calls = {"n": 0}

            def fake_snapshot(workflow_obj, **_kw):
                calls["n"] += 1
                snap = self._healthy_snapshot()
                # After sample 1 dispatches workload #1, simulate it pausing at QA policy block with terminal usage
                if calls["n"] == 2:
                    with workflow_obj.transaction() as db:
                        p1 = db.execute("SELECT id FROM projects WHERE id LIKE '%-01-first'").fetchone()[0]
                        db.execute("UPDATE native_runs SET control='PAUSED' WHERE project=?", (p1,))
                        db.execute("UPDATE jobs SET status='READY' WHERE id=?", (job_id(p1, "developer"),))
                        db.execute(
                            "INSERT INTO native_turn_usage VALUES(?,?,?,?)",
                            (job_id(p1, "qa"), -2, 1000.0, json.dumps({
                                "qa_test_spec_prep": False, "request_active": False,
                                "request_terminal_state": "completed", "finished_at": 1100.0,
                            })),
                        )
                        db.execute(
                            "INSERT INTO native_validations(job,attempt,packet_sha256,stage,decision,approval_source,checks_json,diagnostics_json) VALUES(?,?,?,?,?,?,?,?)",
                            (job_id(p1, "developer"), 0, "none", "qa_test_spec", "POLICY_BLOCKED", "POLICY_BLOCKED", "[]", '["blocked"]'),
                        )
                snap["workflow"] = workflow_counters(workflow_obj)
                return snap

            with patch("orchestrator.native_endurance.ROOT", tmp_path), \
                 patch("orchestrator.native_endurance.ENDURANCE_LOCK_PATH", lock_path), \
                 patch("orchestrator.native_endurance.LATEST_RUN_POINTER", ptr_path), \
                 patch("orchestrator.native_endurance.collect_snapshot", side_effect=fake_snapshot), \
                 patch("orchestrator.native_endurance.run_preflight", return_value={"passed": True, "checks": {}}), \
                 patch("orchestrator.native_endurance.sqlite_integrity_check", return_value={"all_ok": True, "databases": {}}), \
                 patch("orchestrator.native_worker.model_digests", return_value={DEFAULT_MODEL: "a" * 64}), \
                 patch("orchestrator.native_profile.NATIVE", profiles):
                summary = run_endurance(
                    wf, hours=0.002, interval_seconds=5, authorized_by="BKANBER",
                    run_id="two-wl-test", workloads_config=cfg_path, evidence_dir=out_dir,
                )
            results = json.loads((out_dir / "WORKLOAD_RESULTS.json").read_text())
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0]["project_status"], "POLICY_BLOCKED_PAUSED")
            self.assertEqual(results[1]["dispatch_status"], "submitted")
            self.assertEqual(results[1]["project_status"], "SUBMITTED")
            self.assertEqual(summary["workload_counts"]["submitted"], 2)
            self.assertEqual(summary["workload_counts"]["policy_blocked_paused"], 1)


if __name__ == "__main__":
    unittest.main()
