"""Isolated unit tests for the read-only ASRLab Endurance Monitor API and server."""
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest

from orchestrator.endurance_monitor import ALL_SEVEN_SERVICES, endurance_monitor_payload, list_endurance_runs, read_final_report
from orchestrator.native_dashboard import DashboardServer, HOST, Handler, office_state
from orchestrator.native_worker import Workflow, job_id


class EnduranceMonitorTests(unittest.TestCase):
    def _write_fixture_evidence(self, out_dir, with_report=False):
        out_dir.mkdir(parents=True, exist_ok=True)
        services = {
            u: {"unit": u, "active_state": "active", "sub_state": "running", "main_pid": 1000 + i, "restarts": 0}
            for i, u in enumerate(ALL_SEVEN_SERVICES)
        }
        sample = {
            "timestamp_utc": "2026-12-04T13:30:00Z",
            "epoch": 1796391000.0,
            "services": services,
            "endpoints": {
                "ollama": {"reachable": True, "version": "0.40.21", "latency_ms": 1.2, "resident_models": ["qwen4:35b-a3b-q4_K_M"]},
                "dashboard": {"reachable": True, "ok": True, "latency_ms": 0.7},
            },
            "processes": {"worker_count": 1, "duplicate_workers": False},
            "workflow": {"running_jobs": 0, "queue_depth": 0, "reconciliation_required": 0, "active_execution": None, "cloud_fallback_count": 0},
            "resources": {
                "cpu_percent": 18.4,
                "gpu_percent": 22,
                "cpu_temp_c": 48.0,
                "gpu_temp_c": 51.0,
                "nvme_temp_c": 37.5,
                "ram_used_bytes": 8 * 1024**3,
                "ram_total_bytes": 32 * 1024**3,
                "vram_used_bytes": 7 * 1024**3,
                "vram_total_bytes": 8 * 1024**3,
                "swap_used_bytes": 2 * 1024**3,
                "swap_total_bytes": 8 * 1024**3,
                "disk_free_bytes": int(17.5 * 1024**3),
                "disk_total_bytes": 98 * 1024**3,
                "disk_reserve_preserved": True,
                "resident_models": ["qwen4:35b-a3b-q4_K_M"],
                "model_storage": {"mounted": True, "free_bytes": 505 * 1024**3, "total_bytes": 620 * 1024**3},
            },
            "containers": {"reachable": True, "running_count": 0, "exited_count": 19, "orphaned_count": 0, "orphaned_sdlc_containers": []},
            "system_errors": {"kernel_journal_readable": True, "oom_event_count": 0, "service_error_count": 0},
            "distinction": {"service_availability_all_active": True, "inference_active_now": False, "overlapping_inference_detected": False},
        }
        (out_dir / "samples.jsonl").write_text(json.dumps(sample) + "\n", encoding="utf-8")
        (out_dir / "PREFLIGHT.json").write_text(json.dumps({
            "passed": True,
            "sqlite_integrity": {"all_ok": True, "databases": {"db1": {"ok": True}}},
        }), encoding="utf-8")
        (out_dir / "WORKLOAD_RESULTS.json").write_text(json.dumps([
            {
                "project": "e24-test-01",
                "title": "Test Workload 1",
                "kind": "new_project",
                "offset_minutes": 3.0,
                "dispatch_status": "submitted",
                "project_status": "COMPLETED",
                "stage_statuses": {"main": "SUCCEEDED", "release": "SUCCEEDED"},
                "prompt_tokens": 5000,
                "output_tokens": 3000,
                "total_tokens": 8000,
                "model_requests": 4,
                "completed_model_requests": 4,
                "retry_count": 1,
                "automatic_repairs_succeeded": 1,
                "auto_reconciliations": 0,
                "model_switches": 0,
                "cloud_fallbacks": 0,
                "independent_tests": {"frozen": True, "passed": True, "executed_non_skipped": 12},
                "release_candidate": {"reached": True, "packet_sha256": "a" * 64},
                "failure_reasons": [],
            }
        ]), encoding="utf-8")
        (out_dir / "workload_events.jsonl").write_text(
            json.dumps({"timestamp_utc": "2026-12-04T13:29:27Z", "event": "ENDURANCE_STARTED", "detail": "Started"}) + "\n",
            encoding="utf-8",
        )
        (out_dir / "SUMMARY.json").write_text(json.dumps({
            "run_id": "test-endurance-01",
            "authorized_by": "BKANBER",
            "status": "RUNNING",
            "primary_model": "qwen4:35b-a3b-q4_K_M",
            "planned_hours": 24.0,
            "interval_seconds": 60,
            "started_at_utc": "2026-12-04T13:29:27Z",
            "expected_end_utc": "2026-12-05T13:29:27Z",
            "updated_at_utc": "2026-12-04T13:30:00Z",
            "elapsed_seconds": 33.0,
            "remaining_seconds": 86367.0,
            "samples_recorded": 1,
            "availability_ratio": 1.0,
            "workload_counts": {"scheduled": 6, "submitted": 1, "completed": 1, "failed": 0, "in_progress": 0, "pending": 5},
            "latest": sample,
        }), encoding="utf-8")
        if with_report:
            (out_dir / "FINAL_REPORT.md").write_text("# Final Report\nPASS\n", encoding="utf-8")
            (out_dir / "FINAL_REPORT.json").write_text(json.dumps({
                "overall_assessment": "PASS",
                "infrastructure_verdict": "PASS",
                "workload_verdict": "PASS",
                "final_sqlite_integrity": {"all_ok": True},
            }), encoding="utf-8")

    def test_payload_reads_real_metrics_without_fabricating_final_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp) / "run1"
            self._write_fixture_evidence(ev, with_report=False)
            data = endurance_monitor_payload(evidence_dir=ev, read_only_mode=True)
            self.assertTrue(data["available"])
            self.assertTrue(data["read_only_mode"])
            self.assertEqual(len(data["services"]), 7)
            self.assertEqual(data["metrics"]["total_tokens"], 8000)
            self.assertEqual(data["metrics"]["model_requests"], 4)
            self.assertEqual(data["metrics"]["automatic_repairs_succeeded"], 1)
            self.assertTrue(data["reliability"]["sqlite_integrity"]["all_ok"])
            self.assertFalse(data["final_report"]["markdown_available"])
            with self.assertRaises(FileNotFoundError):
                read_final_report("md", evidence_dir=ev)

    def test_http_auth_read_only_protection_and_report_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ev = tmp_path / "run-http"
            self._write_fixture_evidence(ev, with_report=True)
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            with DashboardServer((HOST, 0), Handler) as server:
                server.token = "secret-test-key"
                server.workflow = wf
                server.read_only = True
                server.endurance_dir = ev
                port = server.server_port
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    # Unauthenticated GET /api/endurance -> 401
                    conn = HTTPConnection(HOST, port, timeout=4)
                    conn.request("GET", "/api/endurance", headers={"Host": f"{HOST}:{port}"})
                    self.assertEqual(conn.getresponse().status, 401)
                    conn.close()

                    # Authenticated GET /api/endurance -> 200
                    auth = {"Host": f"{HOST}:{port}", "Authorization": "Bearer secret-test-key"}
                    conn = HTTPConnection(HOST, port, timeout=4)
                    conn.request("GET", "/api/endurance", headers=auth)
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    payload = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(payload["available"])
                    self.assertTrue(payload["read_only_mode"])
                    self.assertTrue(payload["final_report"]["markdown_available"])
                    self.assertEqual(payload["final_report"]["overall_assessment"], "PASS")
                    conn.close()

                    # Authenticated GET /api/endurance/report?format=md&download=1 -> 200
                    conn = HTTPConnection(HOST, port, timeout=4)
                    conn.request("GET", "/api/endurance/report?format=md&download=1", headers=auth)
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    self.assertIn("attachment", resp.getheader("Content-Disposition", ""))
                    self.assertIn(b"# Final Report", resp.read())
                    conn.close()

                    # Read-only server rejects POST mutations with 405
                    conn = HTTPConnection(HOST, port, timeout=4)
                    conn.request(
                        "POST", "/api/control",
                        body=b'{"project":"x","action":"pause"}',
                        headers={**auth, "Origin": f"http://{HOST}:{port}", "Content-Type": "application/json"},
                    )
                    self.assertEqual(conn.getresponse().status, 405)
                    conn.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=4)

    def test_read_only_local_browser_session(self):
        with DashboardServer((HOST, 0), Handler) as server:
            server.token = "manual-key"
            server.workflow = None
            server.read_only = True
            origin = f"http://{HOST}:{server.server_port}"
            browser = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin"}
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def send(method, path, headers):
                conn = HTTPConnection(HOST, server.server_port, timeout=4)
                try:
                    conn.request(method, path, headers=headers)
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            try:
                self.assertEqual(send("GET", "/health", browser), (200, {"ok": True}))
                server.local_browser_access = True
                self.assertEqual(send("GET", "/health", browser), (200, {"ok": True, "local_session": True}))
                self.assertEqual(send("GET", "/health", {}), (200, {"ok": True}))
                self.assertEqual(send("GET", "/api/missing", browser)[0], 404)
                self.assertEqual(send("GET", "/api/missing", {})[0], 401)
                self.assertEqual(send("GET", "/api/missing", {**browser, "Sec-Fetch-Site": "same-site"})[0], 401)
                self.assertEqual(send("GET", "/api/missing", {**browser, "Host": "other.example"})[0], 403)
                self.assertEqual(send("GET", "/api/missing", {"Authorization": "Bearer manual-key"})[0], 404)
                self.assertEqual(send("POST", "/api/control", browser)[0], 405)
                self.assertEqual(send("POST", "/api/chat/response", {**browser, "Origin": origin + "0"})[0], 403)
                server.read_only = False
                self.assertEqual(send("GET", "/api/missing", browser)[0], 401)
            finally:
                server.shutdown()
                thread.join(timeout=4)


    def test_multi_run_historical_selection_path_traversal_and_unified_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "endurance_root"
            root.mkdir()
            v1_dir = root / "endurance-v1-test"
            self._write_fixture_evidence(v1_dir, with_report=True)
            # Mark V1 as early terminated historical run
            s1 = json.loads((v1_dir / "SUMMARY.json").read_text())
            s1["run_id"] = "endurance-v1-test"
            s1["status"] = "STOPPED"
            s1["stop_reason"] = "signal_15"
            s1["ended_at_utc"] = "2026-12-04T14:30:00Z"
            (v1_dir / "SUMMARY.json").write_text(json.dumps(s1))

            v2_dir = root / "endurance-v2-test"
            self._write_fixture_evidence(v2_dir, with_report=False)
            s2 = json.loads((v2_dir / "SUMMARY.json").read_text())
            s2["run_id"] = "endurance-v2-test"
            s2["status"] = "RUNNING"
            (v2_dir / "SUMMARY.json").write_text(json.dumps(s2))

            # Symlink escape attempt inside registered root must be rejected
            outside = tmp_path / "outside_secret"
            outside.mkdir()
            (outside / "SUMMARY.json").write_text(json.dumps(s1))
            (root / "escape-link").symlink_to(outside)

            runs = list_endurance_runs(extra_roots=(root,))
            run_ids = [r["run_id"] for r in runs]
            self.assertIn("endurance-v2-test", run_ids)
            self.assertIn("endurance-v1-test", run_ids)
            self.assertNotIn("escape-link", run_ids)

            # Historical V1 must NOT fabricate a live countdown
            v1_payload = endurance_monitor_payload(run_id="endurance-v1-test", extra_roots=(root,))
            self.assertTrue(v1_payload["is_historical"])
            self.assertFalse(v1_payload["live_countdown_applicable"])
            self.assertIsNone(v1_payload["remaining_seconds"])
            self.assertEqual(v1_payload["run_classification"], "EARLY_TERMINATED")

            # Unified (non-read-only) dashboard rejects POST /api/endurance* with 405 & blocks traversal
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            with DashboardServer((HOST, 0), Handler) as server:
                server.token = "unified-secret"
                server.workflow = wf
                server.endurance_roots = (root,)
                port = server.server_port
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    auth = {"Host": f"{HOST}:{port}", "Authorization": "Bearer unified-secret"}

                    # List runs endpoint
                    c = HTTPConnection(HOST, port, timeout=4)
                    c.request("GET", "/api/endurance/runs", headers=auth)
                    r = c.getresponse()
                    self.assertEqual(r.status, 200)
                    listed = json.loads(r.read().decode())["runs"]
                    self.assertGreaterEqual(len(listed), 2)
                    c.close()

                    # Historical report download works on V1, returns 404 on V2 (report not ready)
                    c = HTTPConnection(HOST, port, timeout=4)
                    c.request("GET", "/api/endurance/report?run_id=endurance-v1-test&format=md", headers=auth)
                    self.assertEqual(c.getresponse().status, 200)
                    c.close()

                    c = HTTPConnection(HOST, port, timeout=4)
                    c.request("GET", "/api/endurance/report?run_id=endurance-v2-test&format=md", headers=auth)
                    self.assertEqual(c.getresponse().status, 404)
                    c.close()

                    # Path traversal blocked (returns 400 or available=False)
                    c = HTTPConnection(HOST, port, timeout=4)
                    c.request("GET", "/api/endurance/report?run_id=../outside_secret&format=md", headers=auth)
                    self.assertEqual(c.getresponse().status, 400)
                    c.close()

                    # POST /api/endurance rejected with 405 even on writable unified dashboard
                    c = HTTPConnection(HOST, port, timeout=4)
                    c.request(
                        "POST", "/api/endurance",
                        body=b"{}",
                        headers={**auth, "Origin": f"http://{HOST}:{port}", "Content-Type": "application/json"},
                    )
                    self.assertEqual(c.getresponse().status, 405)
                    c.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=4)

    def test_virtual_office_ignores_stale_qa_prep_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wf = Workflow(tmp_path / "orchestration.sqlite3")
            from unittest.mock import patch
            with patch("orchestrator.native_worker.model_digests", return_value={"qwen4:35b-a3b-q4_K_M": "a" * 64}), \
                 patch("orchestrator.native_profile.NATIVE", tmp_path / "profiles"):
                (tmp_path / "profiles").mkdir()
                wf.intake("stale-office-01", "Stale QA Check", "Offline brief.", "qwen4:35b-a3b-q4_K_M")
                wf.control("stale-office-01", "submit")
                with wf.transaction() as db:
                    db.execute("UPDATE native_runs SET control='PAUSED' WHERE project='stale-office-01'")
                    db.execute(
                        "INSERT INTO workflow_events(job,action,detail) VALUES(?,?,?)",
                        (job_id("stale-office-01", "qa"), "QA_TEST_SPEC_DISPATCH", "attempt:2"),
                    )
                    db.execute(
                        "INSERT INTO native_turn_usage VALUES(?,?,?,?)",
                        (job_id("stale-office-01", "qa"), -2, 1000.0, json.dumps({
                            "qa_test_spec_prep": True, "request_active": False,
                            "request_terminal_state": "completed", "request_ended_at": 1100.0,
                        })),
                    )
                actors, _ = office_state(wf, "stale-office-01", authenticated=True)
                qa_actor = next(a for a in actors if a["agentId"] == "qa")
                self.assertEqual(qa_actor["office_state"], "paused")
                self.assertFalse(qa_actor["request_active"])


if __name__ == "__main__":
    unittest.main()
