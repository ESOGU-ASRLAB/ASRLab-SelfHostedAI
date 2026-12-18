"""Deterministic platform regressions. No local inference or application acceptance."""
from contextlib import ExitStack
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from generators.packages import encoded, write_once
from orchestrator.controller import digest
from orchestrator.native_dashboard import Handler, OFFICE_LABELS, office_state, overview, project_artifact, stage_diff
from orchestrator.native_edit_session import build_edit_config, build_test_config, verify_session_policy
from orchestrator.native_endurance import collect_snapshot
from orchestrator.native_policy import (build_unittest_runner_wrapper, detect_truncation,
                                        model_timeout_policy, validate_acceptance_test_spec,
                                        validate_architect, validate_context_budget,
                                        validate_developer, validate_devops,
                                        validate_documentation, validate_qa,
                                        validate_requirements, validate_security)
from orchestrator.native_profile import cli, read
from orchestrator.native_worker import (FALLBACK_LOCAL_MODEL, PREFIX, ROLES, ROLE_MAX_CALLS, STAGES,
                                        TOOL_FREE_ROLES, Workflow, auto_reconcile_interrupted,
                                        build_developer_structured_prompt, build_stage_prompt,
                                        build_tool_free_prompt, context,
                                        decode_developer_structured_reply, decode_reply, job_id,
                                        normalize_structured_file_content, output,
                                        prepare_qa_acceptance_tests, process, publish_files,
                                        resolve_stage_model, revalidate_developer_candidates,
                                        revalidate_existing_qa_test_spec,
                                        seed_developer_repair_candidate,
                                        select_developer_strategy, select_review_strategy,
                                        stage_profile, worker_instance_lock)
from orchestrator.pilot_sandbox import parse_runner_result, run_fixture
from orchestrator.runner import TAG


class NativePlatformTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for module in ("native_profile", "native_worker", "native_dashboard"):
            stack.enter_context(patch(f"orchestrator.{module}.NATIVE", self.root))
        self.workflow = Workflow(self.root / "test.sqlite3")
        self.project = "fixture"
        self.workflow.intake(self.project, "Synthetic fixture", "Preserve the supplied contract.", TAG,
                             orchestration_mode="llm_assisted", execution_mode="supervised")
        self.workflow.control(self.project, "submit")

    def complete_fixture(self, role, content=None, files=None):
        identifier, token = self.workflow.claim(self.project, PREFIX + role)
        seq = self.workflow.begin(identifier, token, "native-role")
        packet = {"project": self.project, "role": role, "summary": content or role, "files": {}}
        base = self.root / self.project / "handoffs" / role
        if files:
            packet["files"] = publish_files(base / "files", files).manifest()
        raw = encoded(packet)
        write_once(base / "packet.json", raw)
        sha = digest(raw)
        self.workflow.accept(identifier, token, "native-role", seq, sha, "prompt-fixture", {"fixture": True}, self.project, role)
        return sha

    def test_sequence_review_and_release(self):
        for role in ROLES:
            row = self.workflow.ready()
            self.assertEqual(row["stage"], PREFIX + role)
            files = {"note.txt": b"synthetic data"} if role == "developer" else None
            sha = self.complete_fixture(role, files=files)
            if role in {"requirements", "architect", "developer", "qa", "security", "devops"}:
                self.assertIsNone(self.workflow.ready())
                with self.assertRaises(ValueError):
                    self.workflow.approve(self.project, role, "Fixture reviewer", "0" * 64)
                evidence_sha = None
                if role == "developer":
                    with self.assertRaises(ValueError):
                        self.workflow.approve(self.project, role, "Fixture reviewer", sha)
                    tests, log = b"trusted fixture", b"fixture result"
                    evidence = encoded({"candidate_sha256": sha, "tests_sha256": digest(tests),
                                        "tests": {"exit_code": 0, "log_sha256": digest(log)}})
                    evidence_sha = digest(evidence)
                    folder = self.root / self.project / "verification" / sha / evidence_sha
                    for name, content in (("test.py", tests), ("sandbox.log", log), ("receipt.json", evidence)):
                        write_once(folder / name, content)
                self.workflow.approve(self.project, role, "Fixture reviewer", sha, evidence_sha)
        board = overview(self.workflow, self.project)
        self.assertEqual(len(board["actors"]), 8)
        self.assertEqual(tuple(job["stage"].removeprefix(PREFIX) for job in board["jobs"]), STAGES)
        release = board["jobs"][-1]
        self.assertEqual(release["status"], "READY")
        packet = project_artifact(self.workflow, self.project, "release", release["packet_sha256"])
        self.assertFalse(packet["deployment_authorized"])
        self.workflow.approve(self.project, "release", "Fixture reviewer", release["packet_sha256"])
        self.assertEqual(overview(self.workflow, self.project)["jobs"][-1]["status"], "SUCCEEDED")

    def test_restarts_pause_cancel_and_unknown_telemetry(self):
        workflow = self.workflow
        workflow.control(self.project, "pause")
        self.assertIsNone(workflow.ready())
        workflow.control(self.project, "resume")
        identifier, token = workflow.claim(self.project, PREFIX + "main")
        workflow.begin(identifier, token, "native-role")
        self.assertEqual(office_state(workflow, self.project)[0][0]["state"], "unknown")
        workflow.recover_interrupted()
        self.assertEqual(office_state(workflow, self.project)[0][0]["state"], "error")
        self.assertIsNone(workflow.ready())
        workflow.reconcile(identifier, token, "Fixture only, no native turn dispatched")
        workflow.control(self.project, "cancel")
        self.assertIsNone(workflow.ready())
        with self.assertRaises(ValueError):
            workflow.control(self.project, "resume")

    def test_running_cancel_preserves_immutable_output_without_promotion(self):
        identifier, token = self.workflow.claim(self.project, PREFIX + "main")
        seq = self.workflow.begin(identifier, token, "native-role")
        self.workflow.control(self.project, "cancel")
        self.workflow.accept(identifier, token, "native-role", seq, "unused", "prompt-fixture", {"fixture": True},
                             self.project, "main")
        with self.workflow.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE id=?", (identifier,)).fetchone()[0], "FAILED")
            self.assertIsNone(db.execute("SELECT accepted FROM native_outputs WHERE job=?", (identifier,)).fetchone())
        self.assertIsNone(self.workflow.ready())

    def test_scope_source_policy_and_exact_native_receipts(self):
        # Artifact path validation happens at promotion, separately from response shape.
        with self.assertRaises(ValueError):
            publish_files(self.root / "unsafe", {"../escape.py": b"pass"})
        reply = {"meta": {"agentMeta": {"terminalReceipt": {"effective": {"provider": "ollama", "model": TAG},
                  "rerouted": False, "successfulToolNames": ["read"]}}},
                 "payloads": [{"text": '{"summary":"Fixture"}'}]}
        self.assertEqual(decode_reply(reply, TAG, "developer")[1], ["read"])
        prose = "# Project plan\nPreserve the source contract."
        reply["payloads"] = [{"text": prose}]
        self.assertEqual(decode_reply(reply, TAG, "main")[0], {"summary": prose})
        with self.assertRaises(ValueError):
            decode_reply(reply, TAG, "developer")
        reply["meta"]["agentMeta"]["terminalReceipt"]["successfulToolNames"] = []
        with self.assertRaises(ValueError):
            decode_reply(reply, TAG, "main")
        self.assertTrue(output("devops", {"verdict": "PASS"}, {"x.txt": b"fixture"})["candidate.zip"].startswith(b"PK"))
        with self.assertRaises(ValueError):
            output("security", {"verdict": "BLOCK"}, {})

    def test_installed_openclaw_accepts_all_eight_read_only_profiles(self):
        profile = self.root / self.project
        for role in ROLES:
            with self.subTest(role=role):
                _, mode = stage_profile(profile, role, TAG, 1, b"synthetic fixture", {}, {})
                self.assertEqual(read(profile / f"{mode}.json")["tools"]["exec"]["security"], "deny")
                reply = cli(profile, mode, "sandbox", "explain", "--agent", role, "--json")
                self.assertEqual(reply.returncode, 0)
                effective = json.loads(reply.stdout)
                self.assertEqual(effective["sandbox"]["workspaceAccess"], "ro")
                self.assertEqual(effective["sandbox"]["tools"]["allow"], ["read"])
                self.assertFalse(effective["elevated"]["allowedByConfig"])

    def test_dashboard_and_star_office_http(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.workflow = self.workflow
            server.token = "fixture-token"
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                with urlopen(origin + "/") as response:
                    self.assertIn(b"Virtual office", response.read())
                    self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
                with urlopen(origin + "/agents?t=1") as response:
                    roles = json.load(response)
                    self.assertEqual(tuple(role["agentId"] for role in roles), ROLES)
                    self.assertFalse(any(role["state"] == "executing" for role in roles))
                with self.assertRaises(HTTPError) as denied:
                    urlopen(origin + "/api/overview")
                self.assertEqual(denied.exception.code, 401)
                headers = {"Authorization": "Bearer fixture-token", "Content-Type": "application/json"}
                data = encoded({"project": self.project, "action": "pause"})
                with self.assertRaises(HTTPError) as denied:
                    urlopen(Request(origin + "/api/control", data=data, headers=headers))
                self.assertEqual(denied.exception.code, 403)
                with urlopen(Request(origin + "/api/control", data=data, headers={**headers, "Origin": origin})) as response:
                    self.assertTrue(json.load(response)["ok"])
                with urlopen(Request(origin + "/api/overview?project=fixture", headers=headers)) as response:
                    payload = json.load(response)
                    self.assertEqual(payload["projects"][0]["control"], "PAUSED")
                    self.assertIn("developer_workflow", payload)
                with urlopen(origin + "/office.js") as response:
                    self.assertIn(b"ASRLabVirtualOffice", response.read())
                with urlopen(origin + "/vendor/star-office/layout.js") as response:
                    self.assertIn(b"const LAYOUT", response.read())
                with urlopen(origin + "/status") as response:
                    status_obj = json.load(response)
                    self.assertIn("office_state", status_obj)
                    self.assertIn("office_label", status_obj)
                    self.assertNotIn("project", status_obj)
                with urlopen(Request(origin + "/status", headers=headers)) as response:
                    authed_status = json.load(response)
                    self.assertEqual(authed_status["project"], "fixture")
            finally:
                server.shutdown()
                worker.join()

    def test_virtual_office_maps_all_real_states_without_artificial_activity(self):
        # Verify all 12 office states exist and map cleanly from real DB state & turn usage.
        expected_states = {
            "idle", "planning", "reading", "coding", "testing", "reviewing",
            "packaging", "documenting", "waiting_for_approval", "paused", "failed", "unknown",
        }
        self.assertEqual(set(OFFICE_LABELS), expected_states)
        workflow = self.workflow
        # Paused
        workflow.control(self.project, "pause")
        actors, _ = office_state(workflow, self.project, authenticated=True)
        self.assertEqual(actors[0]["office_state"], "paused")
        workflow.control(self.project, "resume")

        # Active planning -> reading -> waiting_for_approval
        identifier, token = workflow.claim(self.project, PREFIX + "main")
        seq = workflow.begin(identifier, token, "native-role")
        with workflow.transaction() as db:
            workflow.event(db, identifier, "NATIVE_DISPATCH", TAG)
            db.execute("INSERT OR REPLACE INTO native_turn_usage VALUES(?,?,?,?)",
                       (identifier, seq, 1000.0, encoded({"agent_turns": 1, "model_requests": 1, "tool_activity": None}).decode()))
        actors, _ = office_state(workflow, self.project, authenticated=True)
        self.assertEqual(actors[0]["office_state"], "planning")
        self.assertEqual(actors[0]["agent_turns"], 1)
        self.assertEqual(actors[0]["model_requests"], 1)

        with workflow.transaction() as db:
            db.execute("INSERT OR REPLACE INTO native_turn_usage VALUES(?,?,?,?)",
                       (identifier, seq, 1000.0, encoded({"agent_turns": 1, "model_requests": 2, "tool_activity": "read"}).decode()))
        actors, _ = office_state(workflow, self.project, authenticated=True)
        self.assertEqual(actors[0]["office_state"], "reading")

        # Complete main, advance to requirements, complete requirements -> waiting_for_approval
        packet = {"project": self.project, "role": "main", "summary": "plan", "files": {}}
        raw = encoded(packet)
        write_once(self.root / self.project / "handoffs/main/packet.json", raw)
        workflow.accept(identifier, token, "native-role", seq, digest(raw), "p", {"ok": True}, self.project, "main")
        self.complete_fixture("requirements", content="req")
        actors, _ = office_state(workflow, self.project, authenticated=True)
        req_actor = next(a for a in actors if a["agentId"] == "requirements")
        self.assertEqual(req_actor["office_state"], "waiting_for_approval")

    def test_task_submission_diff_verifications_and_worker_lock(self):
        # Fresh project with natural-language task submission
        self.workflow.intake("task-demo", "Task demo", "Base brief", TAG)
        self.workflow.control("task-demo", "submit", task="Implement a clean helper module.")
        board = overview(self.workflow, "task-demo")
        proj = next(p for p in board["projects"] if p["project"] == "task-demo")
        self.assertTrue(proj["submitted"])
        self.assertIsNotNone(proj["task_sha256"])

        # Complete up through developer and verify diff endpoint
        self.project = "task-demo"
        for role in ("main", "requirements", "architect"):
            sha = self.complete_fixture(role)
            if role != "main":
                self.workflow.approve("task-demo", role, "Reviewer", sha)
        dev_sha = self.complete_fixture("developer", files={"helper.py": b"def ok():\n    return True\n"})
        diff_res = stage_diff(self.workflow, "task-demo", "developer", dev_sha)
        self.assertEqual(len(diff_res["changes"]), 1)
        self.assertEqual(diff_res["changes"][0]["status"], "added")
        self.assertIn("+def ok():", diff_res["changes"][0]["diff"])

        # Duplicate worker lock must reject a second concurrent worker instance
        with worker_instance_lock():
            with self.assertRaises(RuntimeError):
                with worker_instance_lock():
                    pass

    def test_disposable_native_edit_session_policy_and_endurance_snapshot(self):
        profile = self.root / self.project
        session_dir = profile / "native_edit_session"
        edit_cfg = build_edit_config(profile, session_dir, TAG)
        test_cfg = build_test_config(profile, session_dir, TAG)
        policy = verify_session_policy(edit_cfg, test_cfg)
        self.assertEqual(policy["edit_user"], "0:0")
        self.assertEqual(policy["edit_exec"], "deny")
        self.assertEqual(policy["test_user"], "1000:1000")
        self.assertEqual(policy["test_workspace_access"], "ro")
        self.assertFalse(policy["global_uid_zero"])
        # Global UID 0 must be rejected
        edit_cfg["agents"]["defaults"]["sandbox"]["docker"]["user"] = "0:0"
        with self.assertRaises(ValueError):
            verify_session_policy(edit_cfg, test_cfg)
        # Endurance snapshot never enables auto-approval
        snap = collect_snapshot(self.workflow, check_systemd=False, check_docker=False)
        self.assertFalse(snap["human_review_auto_approval_enabled"])
        self.assertIn("completed_jobs", snap["workflow"])
        self.assertIn("cloud_fallback_count", snap["workflow"])

    def test_orchestrator_prompt_separates_controller_and_avoids_missing_paths(self):
        fresh = build_stage_prompt("main", {}, {}).decode()
        self.assertIn("/agent/PROJECT_BRIEF.md", fresh)
        self.assertNotIn("/agent/handoff.json", fresh)
        self.assertIn("No repository source files exist yet", fresh)
        self.assertEqual(ROLE_MAX_CALLS["main"], 6)
        dev = build_stage_prompt("developer", {"architect": {"sha256": "a" * 64}}, {"app.py": b"x=1\n"}).decode()
        self.assertIn("/agent/handoff.json", dev)
        self.assertIn("/agent/source/app.py", dev)

    def test_deterministic_orchestrator_handoff_to_requirements_without_llm(self):
        # Default mode is deterministic (controller-driven, zero LLM invocation).
        proj = "det-proj-01"
        brief_text = "Build an offline CSV validator with unit tests."
        task_text = "Focus on missing values and invalid numbers."
        self.workflow.intake(proj, "Deterministic CSV Validator", brief_text, TAG)
        self.workflow.control(proj, "submit", task=task_text)
        # Clear fixture project from ready queue so det-proj-01 is next
        self.workflow.control(self.project, "pause")

        row = self.workflow.ready()
        self.assertEqual(row["project"], proj)
        self.assertEqual(row["stage"], PREFIX + "main")
        self.assertEqual(row["orchestration_mode"], "deterministic")

        # Process main deterministically: must NOT call Ollama or OpenClaw CLI
        with patch("orchestrator.native_worker.native", side_effect=AssertionError("LLM must not be called")), \
             patch("orchestrator.native_worker.cli", side_effect=AssertionError("OpenClaw CLI must not be called")):
            result = process(self.workflow, row)

        self.assertTrue(result["controller_driven"])
        self.assertFalse(result["llm_invoked"])
        self.assertEqual(result["inference"]["agent_turns"], 0)
        self.assertEqual(result["inference"]["model_requests"], 0)

        # Next ready stage is immediately Requirements Engineer
        next_row = self.workflow.ready()
        self.assertEqual(next_row["project"], proj)
        self.assertEqual(next_row["stage"], PREFIX + "requirements")

        # Requirements Engineer receives original brief + task + validated controller handoff
        req_brief, req_handoffs, req_candidate = context(self.workflow, proj, "requirements")
        self.assertIn(brief_text.encode(), req_brief)
        self.assertIn(task_text.encode(), req_brief)
        self.assertEqual(list(req_handoffs), ["main"])
        self.assertEqual(req_handoffs["main"]["sha256"], result["packet_sha256"])
        self.assertIn("Deterministic", req_handoffs["main"]["summary"])
        self.assertEqual(req_candidate, {})

        # Dashboard & Virtual Office clearly mark Main Orchestrator as controller-driven (0 LLM)
        board = overview(self.workflow, proj)
        self.assertEqual(len(board["actors"]), 8)
        main_actor = board["actors"][0]
        self.assertTrue(main_actor["controller_driven"])
        self.assertFalse(main_actor["llm_invoked"])
        self.assertEqual(main_actor["office_label"], "Controller-driven")
        self.assertIsNone(main_actor["model"])
        self.assertEqual(main_actor["agent_turns"], 0)
        self.assertEqual(main_actor["model_requests"], 0)
        main_job = board["jobs"][0]
        self.assertTrue(main_job["controller_driven"])
        self.assertFalse(main_job["llm_invoked"])
        self.assertEqual(main_job["status"], "SUCCEEDED")
        self.assertEqual(board["jobs"][1]["status"], "READY")

        # HTTP intake selector & API accept both deterministic (default) and llm_assisted
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.workflow = self.workflow
            server.token = "fixture-token"
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                html = urlopen(origin + "/").read().decode()
                self.assertIn('value="deterministic"', html)
                self.assertIn('value="llm_assisted"', html)
                headers = {"Authorization": "Bearer fixture-token", "Content-Type": "application/json", "Origin": origin}
                for pid, mode in (("http-det-1", "deterministic"), ("http-llm-1", "llm_assisted")):
                    payload = encoded({"project": pid, "title": pid, "brief": "Small test", "model": TAG,
                                       "files": [], "orchestration_mode": mode})
                    with urlopen(Request(origin + "/api/intake", data=payload, headers=headers)) as resp:
                        self.assertEqual(resp.status, 201)
                with urlopen(Request(origin + "/api/overview?project=http-det-1", headers=headers)) as resp:
                    ov = json.load(resp)
                    modes = {p["project"]: p["orchestration_mode"] for p in ov["projects"]}
                    self.assertEqual(modes["http-det-1"], "deterministic")
                    self.assertEqual(modes["http-llm-1"], "llm_assisted")
            finally:
                server.shutdown()
                worker.join()

    def test_stage_policy_validators_and_human_boundaries(self):
        brief = "Develop an offline Python CSV validator detecting missing values, duplicate rows, and invalid numbers."
        # Weak format-only requirements must fail
        weak_req = validate_requirements(brief, "Requirements look good.")
        self.assertFalse(weak_req["passed"])
        # Boundary trigger must POLICY_BLOCK (never auto-pass)
        boundary_req = validate_requirements(brief, "1. Deploy to production cluster.\n2. Parse CSV.\n3. Check values.")
        self.assertEqual(boundary_req["status"], "POLICY_BLOCKED")
        self.assertTrue(boundary_req["requires_human"])
        # Strong numbered requirements with traceability & measurable acceptance criteria pass
        good_req_text = (
            "## 1. CSV Parsing\nMust read offline CSV rows and preserve headers.\n"
            "Acceptance Criteria: empty fields return empty strings.\n"
            "## 2. Missing Values Detection\nMust detect empty cells and count missing values.\n"
            "Acceptance Criteria: raise ValueError on unreadable stream.\n"
            "## 3. Duplicate Rows and Invalid Numbers\nMust detect duplicate rows and invalid numbers.\n"
            "Acceptance Criteria: return summary counts with exit code 0.\n"
        )
        self.assertTrue(validate_requirements(brief, good_req_text)["passed"])

        # Architecture consistency & contracts
        self.assertFalse(validate_architect(good_req_text, "Just write one script.")["passed"])
        good_arch = (
            "Module `csv_validator.py` exposes `validate_csv(path)` returning a deterministic dict summary of parsed rows, headers, "
            "missing values, duplicate rows, and invalid numbers using Python standard library only. "
            "Operates strictly offline, preserves headers, raises ValueError on unreadable stream or malformed input, and supports deterministic unittest verification."
        )
        self.assertTrue(validate_architect(good_req_text, good_arch)["passed"])

        # Developer: rejects syntax error, rejects network import, and POLICY_BLOCKs without independent test receipt
        bad_code = {"csv_validator.py": b"import socket\ndef validate_csv(p):\n    return {}\n"}
        self.assertFalse(validate_developer(bad_code, "a" * 64)["passed"])
        good_code = {"csv_validator.py": b"def validate_csv(rows):\n    return {'rows': len(rows)}\n"}
        no_tests = validate_developer(good_code, "a" * 64, independent_receipt=None)
        self.assertEqual(no_tests["status"], "POLICY_BLOCKED")
        self.assertTrue(no_tests["requires_human"])
        with_pass = validate_developer(
            good_code, "a" * 64,
            independent_receipt={"sha256": "b" * 64, "candidate_sha256": "a" * 64, "tests": {"exit_code": 0}},
        )
        self.assertTrue(with_pass["passed"])

        # QA rejects bare unsupported PASS; passes only with verified receipt & substantive coverage
        self.assertFalse(validate_qa({"verdict": "PASS", "summary": "PASS"}, None, good_req_text)["passed"])
        good_qa = validate_qa(
            {"verdict": "PASS", "summary": "Verified independent sandbox tests for missing values, duplicate rows, and invalid numbers. All acceptance criteria covered with zero gaps."},
            {"tests": {"exit_code": 0}},
            good_req_text,
        )
        self.assertTrue(good_qa["passed"])

        # Security blocks unsafe code even when agent claims PASS
        self.assertFalse(validate_security({"verdict": "PASS", "summary": "Looks safe to me " * 10}, bad_code)["passed"])
        self.assertTrue(validate_security(
            {"verdict": "PASS", "summary": "Reviewed csv_validator.py for offline constraints, injection, and unsafe calls. No unresolved findings identified."},
            good_code,
        )["passed"])

        # Documentation requires module & symbol consistency + usage + limitations
        self.assertFalse(validate_documentation("Short readme", good_code)["passed"])
        good_doc = (
            "# CSV Validator\n\n## Usage\nRun `csv_validator.py` and call `validate_csv(rows)` for local CSV checks.\n\n"
            "## Limitations\nOperates strictly offline using the Python standard library only; no network or deployment features.\n"
        )
        self.assertTrue(validate_documentation(good_doc, good_code)["passed"])

    def test_autonomous_mode_transition_revalidation_and_multi_project_continuation(self):
        # Project A starts Supervised with a pending Requirements review (like asrlab-data-validator-02)
        proj_a = "auto-trans-a"
        brief = "Develop an offline Python CSV validator detecting missing values, duplicate rows, and invalid numbers."
        self.workflow.intake(proj_a, "CSV Validator", brief, TAG,
                             orchestration_mode="deterministic", execution_mode="supervised")
        self.workflow.control(proj_a, "submit")
        self.workflow.control(self.project, "pause")

        # Deterministic main advances to requirements
        row = self.workflow.ready()
        self.assertEqual(row["project"], proj_a)
        process(self.workflow, row)

        # Stage a valid requirements handoff in Supervised mode -> stops with accepted=0
        self.project = proj_a
        good_req_text = (
            "## 1. CSV Parsing\nMust parse CSV offline with standard library.\n"
            "Acceptance Criteria: return headers and rows cleanly.\n"
            "## 2. Missing Values\nMust count missing values per column.\n"
            "Acceptance Criteria: empty strings counted accurately.\n"
            "## 3. Duplicate Rows and Invalid Numbers\nMust flag duplicate rows and invalid numbers.\n"
            "Acceptance Criteria: return deterministic summary dict and raise ValueError on bad input.\n"
        )
        req_sha = self.complete_fixture("requirements", content=good_req_text)
        self.assertIsNone(self.workflow.ready())

        # Bind independent test spec outside agent workspaces
        spec_res = self.workflow.bind_test_spec(proj_a, b"import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n", "BKANBER")
        self.assertEqual(len(spec_res["sha256"]), 64)

        # Operator transitions to Autonomous mode; pending requirements artifact is revalidated (never uses BKANBER as automated reviewer)
        fake_xrev = {"reviewer_role": "Software Architect", "model": TAG, "verdict": "PASS",
                     "summary": "Complete and traceable.", "issues": [], "model_requests": 1, "cloud_fallbacks": 0, "error": None}
        with patch("orchestrator.native_worker.run_specialist_cross_review", return_value=fake_xrev):
            trans = self.workflow.set_execution_mode(proj_a, "autonomous", "BKANBER")
        self.assertEqual(trans["revalidation"]["status"], "PASSED")
        self.assertEqual(trans["revalidation"]["approval_source"], "POLICY_VALIDATED")

        # Verify native_reviews recorded POLICY_VALIDATED (not BKANBER!) and architect is now READY
        board = overview(self.workflow, proj_a)
        req_job = board["jobs"][1]
        self.assertEqual(req_job["approval_source"], "POLICY_VALIDATED")
        self.assertEqual(req_job["reviewer"], "POLICY_VALIDATED")
        self.assertEqual(board["jobs"][2]["status"], "READY")

        # Multi-project continuation: if Project A stops at a policy-blocked stage, Project B still dispatches!
        proj_b = "auto-proj-b"
        self.workflow.intake(proj_b, "Second Project", "Small offline helper.", TAG,
                             orchestration_mode="deterministic", execution_mode="autonomous")
        self.workflow.control(proj_b, "submit")
        # Pause Project A (or leave it awaiting review) and confirm Project B is ready
        self.workflow.control(proj_a, "pause")
        next_job = self.workflow.ready()
        self.assertEqual(next_job["project"], proj_b)
        self.assertEqual(next_job["stage"], PREFIX + "main")

        # HTTP dashboard exposes separate execution_mode & orchestration_mode selectors and endpoints
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.workflow = self.workflow
            server.token = "fixture-token"
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                html = urlopen(origin + "/").read().decode()
                self.assertIn('name="execution_mode"', html)
                self.assertIn('name="orchestration_mode"', html)
                headers = {"Authorization": "Bearer fixture-token", "Content-Type": "application/json", "Origin": origin}
                body = encoded({"project": "http-auto-1", "title": "Auto HTTP", "brief": "Offline helper",
                                "model": TAG, "files": [], "orchestration_mode": "deterministic",
                                "execution_mode": "autonomous"})
                with urlopen(Request(origin + "/api/intake", data=body, headers=headers)) as resp:
                    self.assertEqual(resp.status, 201)
                with urlopen(Request(origin + "/api/overview?project=http-auto-1", headers=headers)) as resp:
                    ov = json.load(resp)
                    proj = next(p for p in ov["projects"] if p["project"] == "http-auto-1")
                    self.assertEqual(proj["execution_mode"], "autonomous")
                    self.assertEqual(proj["orchestration_mode"], "deterministic")
            finally:
                server.shutdown()
                worker.join()

    def test_qa_pre_dev_acceptance_test_validation_freezing_and_bounded_repair(self):
        arch = "Module `csv_validator.py` exposes `validate_csv(text)` returning missing/duplicate/invalid counts."
        # 1. Reject weak / pass-only / forbidden / tautological specs
        weak = b"import unittest\nclass T(unittest.TestCase):\n    def test_one(self): pass\n"
        self.assertFalse(validate_acceptance_test_spec(weak, arch, run_red_phase=False)["passed"])
        unsafe = (
            b"import socket, unittest\nfrom csv_validator import validate_csv\n"
            b"class T(unittest.TestCase):\n"
            b"    def test_1(self): self.assertEqual(1, 1)\n"
            b"    def test_2(self): self.assertEqual(2, 2)\n"
            b"    def test_3(self): self.assertEqual(3, 3)\n"
        )
        self.assertFalse(validate_acceptance_test_spec(unsafe, arch, run_red_phase=False)["passed"])

        good_spec = (
            b"import unittest\n"
            b"from csv_validator import validate_csv\n\n"
            b"class CsvValidatorAcceptance(unittest.TestCase):\n"
            b"    def test_missing_values(self):\n"
            b"        res = validate_csv('a,b\\n1,\\n')\n"
            b"        self.assertEqual(res['missing'], 1)\n"
            b"    def test_duplicate_rows(self):\n"
            b"        res = validate_csv('a,b\\n1,2\\n1,2\\n')\n"
            b"        self.assertEqual(res['duplicates'], 1)\n"
            b"    def test_invalid_numbers(self):\n"
            b"        with self.assertRaises(ValueError):\n"
            b"            validate_csv('')\n"
        )
        # Red-phase check must reject exit_code=0 (tautological pass before Developer writes code)
        with patch("orchestrator.native_policy.run_fixture", return_value={"exit_code": 0}):
            taut = validate_acceptance_test_spec(good_spec, arch, run_red_phase=True)
            self.assertFalse(taut["passed"])
        # Red-phase check passes when empty /inputs/app fails cleanly with ModuleNotFoundError
        with patch("orchestrator.native_policy.run_fixture", return_value={"exit_code": 1}):
            ok_val = validate_acceptance_test_spec(good_spec, arch, run_red_phase=True)
            self.assertTrue(ok_val["passed"])
            self.assertEqual(ok_val["target_modules"], ["csv_validator"])
            self.assertEqual(len(ok_val["test_methods"]), 3)

        # 2. End-to-end pre-Developer QA generation with attempt-1 failure -> attempt-2 bounded repair -> frozen spec
        proj = "auto-qa-freeze"
        self.workflow.intake(proj, "Auto CSV", "Offline CSV validator.", TAG,
                             orchestration_mode="deterministic", execution_mode="autonomous")
        self.workflow.control(proj, "submit")
        self.workflow.control(self.project, "pause")
        # Complete main, requirements, architect
        process(self.workflow, self.workflow.ready())
        self.project = proj
        req_sha = self.complete_fixture("requirements", content="1. Parse CSV\n2. Count missing\n3. Detect duplicates")
        self.workflow.approve(proj, "requirements", "POLICY_VALIDATED", req_sha)
        arch_sha = self.complete_fixture("architect", content=arch)
        self.workflow.approve(proj, "architect", "POLICY_VALIDATED", arch_sha)
        dev_row = self.workflow.ready()
        self.assertEqual(dev_row["stage"], PREFIX + "developer")

        # Mock QA attempt 1 (bad weak spec) -> attempt 2 (valid spec) via tool-free inference + sandbox red-phase
        calls = {"n": 0}

        def fake_tool_free(url, key, model, prompt_bytes, format_json=False, **kwargs):
            calls["n"] += 1
            body = json.dumps({"summary": "weak", "test_file": weak.decode()}) if calls["n"] == 1 else \
                json.dumps({"summary": "full acceptance tests", "test_file": good_spec.decode()})
            return body, body.encode(), {"done_reason": "stop", "truncated": False, "truncation_reasons": [],
                                         "output_token_budget": 4096}

        class FakeBridge:
            def __enter__(self):
                return "http://127.0.0.1:1", "k", {"agent_turns": 1, "model_requests": 1, "completed_model_requests": 1,
                                                   "prompt_tokens": 100, "output_tokens": 50, "rejected_requests": 0,
                                                   "cloud_fallbacks": 0, "tool_activity": None, "request_active": False}
            def __exit__(self, *a):
                return False

        with patch("orchestrator.native_worker.native", side_effect=lambda p, **k: {"models": [
                {"name": TAG, "digest": dev_row["model_sha256"]},
                {"name": FALLBACK_LOCAL_MODEL, "digest": "9ec8897f747e246e970bc5cfdda85d22f1123dc2e3d34978a010a75968716849"},
             ]} if p == "/api/tags" else {"models": []}), \
             patch("orchestrator.native_worker.existing_models", return_value=[]), \
             patch("orchestrator.native_worker.ensure_single_resident_model", return_value=[]), \
             patch("orchestrator.native_worker.measured_provider", return_value=FakeBridge()), \
             patch("orchestrator.native_worker.run_tool_free_inference", side_effect=fake_tool_free), \
             patch("orchestrator.native_policy.run_fixture", return_value={"exit_code": 1}):
            frozen = prepare_qa_acceptance_tests(self.workflow, dev_row, run_red_phase=True)

        self.assertTrue(frozen["frozen"])
        self.assertEqual(calls["n"], 2)
        self.assertEqual(frozen["origin"], "qa_engineer_pre_dev")
        self.assertTrue(frozen["frozen_before_developer"])
        # Frozen file is read-only (0o400) outside agent workspaces and immutable against qa re-binding
        spec_file = self.root / proj / "policy/independent_test.py"
        self.assertEqual(spec_file.stat().st_mode & 0o777, 0o400)
        with self.assertRaises(ValueError):
            self.workflow.bind_test_spec(proj, good_spec, "QA_ENGINEER_FROZEN_SPEC", origin="qa_engineer_pre_dev")
        # Developer receives read-only contract metadata in handoff context
        _, dev_handoffs, _ = context(self.workflow, proj, "developer")
        self.assertEqual(dev_handoffs["frozen_acceptance_contract"]["sha256"], frozen["sha256"])
        self.assertEqual(dev_handoffs["frozen_acceptance_contract"]["target_modules"], ["csv_validator"])
        # Verify runner wrapper fails on 0 tests (no fake PASS possible)
        wrapper = build_unittest_runner_wrapper(b"x = 1\n")
        self.assertIn(b"result.testsRun == 0", wrapper)

    def test_tool_free_strategy_model_routing_and_auto_reconciliation(self):
        self.assertEqual(TOOL_FREE_ROLES, {"requirements", "architect", "documentation"})
        # Verify model-aware configurable timeouts
        self.assertEqual(model_timeout_policy(TAG)["total_seconds"], 300)
        self.assertEqual(model_timeout_policy("qwen2.5-coder:7b")["total_seconds"], 300)
        self.assertEqual(model_timeout_policy("qwen2.5-coder:14b")["total_seconds"], 600)
        self.assertGreaterEqual(model_timeout_policy("qwen2.5-coder:14b")["transport_timeout_seconds"],
                                model_timeout_policy("qwen2.5-coder:14b")["inactivity_seconds"])

        prompt = build_tool_free_prompt("requirements", b"Build offline validator.", {}, {}, feedback=["Add error handling"]).decode()
        self.assertIn("tool-free", prompt)
        self.assertIn("Build offline validator.", prompt)
        self.assertIn("Add error handling", prompt)

        # New projects default to Deterministic + Autonomous when modes are omitted
        proj = "auto-rec-01"
        self.workflow.intake(proj, "Auto Reconcile", "Offline helper.", TAG)
        with self.workflow.connection() as db:
            modes = dict(db.execute("SELECT orchestration_mode,execution_mode FROM native_runs WHERE project=?", (proj,)).fetchone())
        self.assertEqual(modes, {"orchestration_mode": "deterministic", "execution_mode": "autonomous"})

        self.workflow.control(proj, "submit")
        self.workflow.control(self.project, "pause")
        process(self.workflow, self.workflow.ready())  # main -> requirements READY

        # Claim requirements attempt 1 and record UNCERTAIN -> RECONCILIATION_REQUIRED
        req_id, tok = self.workflow.claim(proj, PREFIX + "requirements")
        seq = self.workflow.begin(req_id, tok, "native-role")
        self.workflow.receipt(req_id, tok, "native-role", seq, "UNCERTAIN", {"error": "timeout"})

        # 1. Auto-reconcile must BLOCK if a live agent process OR active Ollama TCP socket exists
        with patch("orchestrator.native_worker._live_openclaw_agent_processes", return_value=["123 openclaw agent"]):
            blocked = auto_reconcile_interrupted(self.workflow)
            self.assertFalse(blocked[0]["reconciled"])
        with patch("orchestrator.native_worker._live_openclaw_agent_processes", return_value=[]), \
             patch("orchestrator.native_worker._stop_and_verify_turn_sandboxes", return_value=[]), \
             patch("orchestrator.native_worker._active_ollama_client_sockets", return_value=["ESTAB 127.0.0.1:50000 127.0.0.1:11434"]):
            blocked_sock = auto_reconcile_interrupted(self.workflow)
            self.assertFalse(blocked_sock[0]["reconciled"])
        self.assertIsNone(self.workflow.ready())

        # 2. When lifecycle ended (request_active=False, 0 active Ollama TCP sockets) and sandboxes stopped,
        # auto-reconcile succeeds even if Ollama /api/ps still caches a warm model!
        with patch("orchestrator.native_worker._live_openclaw_agent_processes", return_value=[]), \
             patch("orchestrator.native_worker._stop_and_verify_turn_sandboxes", return_value=[]), \
             patch("orchestrator.native_worker._active_ollama_client_sockets", return_value=[]), \
             patch("orchestrator.native_worker.native", return_value={"models": [{"name": FALLBACK_LOCAL_MODEL}]}):
            ok_rec = auto_reconcile_interrupted(self.workflow)
            self.assertTrue(ok_rec[0]["reconciled"])
            self.assertTrue(ok_rec[0]["resumed"])
        self.assertEqual(self.workflow.ready()["stage"], PREFIX + "requirements")

        # 3. Policy local model routing switches attempt 2 from Nemotron -> qwen2.5-coder:14b without resetting budget
        chosen, _, routing = resolve_stage_model(self.workflow, proj, "requirements", TAG, attempt=2)
        self.assertEqual(chosen, FALLBACK_LOCAL_MODEL)
        self.assertTrue(routing["switched"])
        # Explicit role override takes precedence
        self.workflow.set_role_model(proj, "architect", "qwen2.5-coder:7b", "BKANBER")
        arch_model, _, arch_route = resolve_stage_model(self.workflow, proj, "architect", TAG, attempt=1)
        self.assertEqual(arch_model, "qwen2.5-coder:7b")
        self.assertTrue(arch_route["switched"])

    def test_role_budgets_truncation_routing_repair_and_checkpoint_continuation(self):
        # 1. Role-specific output budgets and context window validation
        expected_budgets = {
            "requirements": 4096,
            "architect": 4096,
            "developer": 6144,
            "qa": 4096,
            "security": 2048,
            "devops": 4096,
            "documentation": 4096,
        }
        for role, expected in expected_budgets.items():
            pol = model_timeout_policy(TAG, role=role)
            self.assertEqual(pol["output_token_budget"], expected)
            self.assertEqual(pol["context_window_tokens"], 16384)
        self.assertGreater(model_timeout_policy(TAG, role="architect")["total_seconds"], 300)
        self.assertEqual(model_timeout_policy(TAG, role="security")["total_seconds"], 300)
        self.assertGreater(model_timeout_policy("qwen2.5-coder:14b", role="architect")["total_seconds"], 600)

        budget_ok = validate_context_budget("short prompt", 4096, context_window=16384)
        self.assertEqual(budget_ok["effective_output_tokens"], 4096)
        with self.assertRaises(ValueError):
            validate_context_budget("x" * 60000, 4096, context_window=16384)

        # 2. Explicit truncation detection and architecture validation
        self.assertTrue(detect_truncation("complete text", done_reason="length")["truncated"])
        self.assertTrue(detect_truncation("```python\ndef x():\n", done_reason="stop")["truncated"])
        self.assertFalse(detect_truncation("```python\ndef x(): pass\n```", done_reason="stop")["truncated"])

        reqs = "1. Parse CSV files offline.\n2. Count missing cells, duplicate rows, and invalid numbers.\n3. Emit JSON report."
        concise_arch = (
            "## 1. Repository & Module Structure\n- `validator.py`: CSV parsing and validation.\n- `cli.py`: CLI entry point.\n"
            "## 2. Public Interfaces\n- `validate_csv(path: str) -> ValidationReport`\n- `main(argv: list[str]) -> int`\n"
            "## 3. Data Structures\n- `ValidationReport`: missing_count, duplicate_count, invalid_numeric_count.\n"
            "## 4. Error Handling\n- Raise ValueError on empty input or missing header; FileNotFoundError if file missing.\n"
            "## 5. Module Interactions\n- `cli.py` parses arguments, calls `validate_csv`, writes JSON report.\n"
            "## 6. Requirement Traceability\n- Missing cells -> validate_csv; duplicate rows -> validate_csv; invalid numbers -> validate_csv.\n"
            "## 7. Offline Constraints\n- Pure Python standard library (`csv`, `json`, `argparse`, `dataclasses`).\n"
            "## 8. Acceptance Test Interfaces\n- QA imports `validate_csv` from `validator` and asserts report fields and exceptions.\n"
        )
        self.assertTrue(validate_architect(reqs, concise_arch, done_reason="stop")["passed"])
        self.assertFalse(validate_architect(reqs, concise_arch, done_reason="length")["passed"])
        self.assertFalse(validate_architect(reqs, "No concrete modules or signatures here.", done_reason="stop")["passed"])

        # 3. Architect prompt includes structured contract & targeted repair preserves previous candidate
        arch_prompt = build_tool_free_prompt(
            "architect", b"Offline CSV validator.", {}, {"requirements": {"summary": reqs}},
            feedback=["Add explicit return types."],
            previous_candidate="## 1. Repository\n- `validator.py`",
        ).decode()
        self.assertIn("Repository & Module Structure", arch_prompt)
        self.assertIn("do NOT write full implementation code or unittest bodies", arch_prompt)
        self.assertIn("Previous Candidate Artifact (Targeted Repair Mode)", arch_prompt)
        self.assertIn("`validator.py`", arch_prompt)
        self.assertIn("Add explicit return types.", arch_prompt)

        # 4. Accurate per-model failure tracking (1 Nemotron + 1 Qwen 14B must NOT report 2 Nemotron failures)
        proj = "arch-diag-01"
        self.workflow.intake(proj, "CSV Validator", "Offline CSV validator.", TAG,
                             orchestration_mode="deterministic", execution_mode="autonomous")
        self.workflow.control(proj, "submit")
        self.workflow.control(self.project, "pause")
        process(self.workflow, self.workflow.ready())  # main -> requirements READY
        self.project = proj
        req_sha = self.complete_fixture("requirements", content=reqs)
        self.workflow.approve(proj, "requirements", "POLICY_VALIDATED", req_sha)

        arch_id = job_id(proj, "architect")
        # Simulate attempt 1 failed on Nemotron, attempt 2 truncated & failed on Qwen 14B
        for att_num, att_model, trunc_flag in [(1, TAG, False), (2, FALLBACK_LOCAL_MODEL, True)]:
            jid, tok = self.workflow.claim(proj, PREFIX + "architect")
            seq = self.workflow.begin(jid, tok, "native-role")
            err = "truncated" if trunc_flag else "cross_review_revise"
            self.workflow.receipt(jid, tok, "native-role", seq, "INVALID", {
                "model": att_model,
                "error": err,
                "inference": {"done_reason": "length" if trunc_flag else "stop", "truncated": trunc_flag},
            })
            self.workflow.complete(jid, tok, "READY", err)
        chosen3, _, route3 = resolve_stage_model(self.workflow, proj, "architect", TAG, attempt=3)
        self.assertEqual(chosen3, FALLBACK_LOCAL_MODEL)
        self.assertEqual(route3["failed_by_model"], {TAG: 1, FALLBACK_LOCAL_MODEL: 1})
        self.assertIn(f"{TAG}=1", route3["reason"])
        self.assertIn(f"{FALLBACK_LOCAL_MODEL}=1", route3["reason"])
        self.assertNotIn("2_failed_attempt(s)_on_" + TAG, route3["reason"])

        # Attempt 3: truncated tool-free response via process() MUST be rejected and NEVER promoted -> FAILED (3/3)
        arch_row = self.workflow.ready()
        self.assertEqual(arch_row["stage"], PREFIX + "architect")

        class FakeBridge:
            def __enter__(self):
                return "http://127.0.0.1:1", "k", {
                    "agent_turns": 1, "model_requests": 1, "completed_model_requests": 1,
                    "prompt_tokens": 1200, "output_tokens": 4096, "rejected_requests": 0,
                    "cloud_fallbacks": 0, "tool_activity": None, "request_active": False,
                }
            def __exit__(self, *a):
                return False

        def fake_truncated_inference(url, key, model, prompt_bytes, **kwargs):
            return concise_arch + "\n```python\ndef broken(", b"raw", {
                "done_reason": "length",
                "truncated": True,
                "truncation_reasons": ["Model hit output token budget limit (done_reason='length')"],
                "output_token_budget": 4096,
            }

        with patch("orchestrator.native_worker.native", side_effect=lambda p, **k: {"models": [
                {"name": TAG, "digest": arch_row["model_sha256"]},
                {"name": FALLBACK_LOCAL_MODEL, "digest": "9ec8897f747e246e970bc5cfdda85d22f1123dc2e3d34978a010a75968716849"},
             ]} if p == "/api/tags" else {"models": []}), \
             patch("orchestrator.native_worker.existing_models", return_value=[]), \
             patch("orchestrator.native_worker.ensure_single_resident_model", return_value=[]), \
             patch("orchestrator.native_worker.measured_provider", return_value=FakeBridge()), \
             patch("orchestrator.native_worker.run_tool_free_inference", side_effect=fake_truncated_inference):
            process(self.workflow, arch_row)

        with self.workflow.connection() as db:
            arch_status = db.execute("SELECT status FROM jobs WHERE id=?", (arch_id,)).fetchone()["status"]
            arch_out = db.execute("SELECT * FROM native_outputs WHERE job=?", (arch_id,)).fetchone()
            arch_att_cnt = db.execute("SELECT count(*) FROM job_attempts WHERE job=?", (arch_id,)).fetchone()[0]
        self.assertEqual(arch_status, "FAILED")
        self.assertIsNone(arch_out)  # Truncated response must NEVER be promoted!
        self.assertEqual(arch_att_cnt, 3)

        # 5. Terminal FAILED project must NOT block the queue for independent projects
        self.workflow.intake("indep-proj-01", "Independent", "Standalone utility.", TAG)
        self.workflow.control("indep-proj-01", "submit")
        next_ready = self.workflow.ready()
        self.assertIsNotNone(next_ready)
        self.assertEqual(next_ready["project"], "indep-proj-01")
        self.workflow.control("indep-proj-01", "pause")

        # 6. Checkpoint continuation via API creates a separate revision reusing exact validated Requirements SHA-256
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.workflow = self.workflow
            server.token = "fixture-token"
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                headers = {"Authorization": "Bearer fixture-token", "Content-Type": "application/json", "Origin": origin}
                body = encoded({"project": proj, "new_project": "arch-diag-01-rev2", "reviewer": "BKANBER", "submit": True})
                with urlopen(Request(origin + "/api/continue", data=body, headers=headers)) as resp:
                    self.assertEqual(resp.status, 201)
                    cont = json.load(resp)
                self.assertEqual(cont["parent_project"], proj)
                self.assertEqual(cont["resume_stage"], "architect")
                self.assertEqual([s["role"] for s in cont["reused_stages"]], ["main", "requirements"])
                self.assertEqual(cont["reused_stages"][1]["packet_sha256"], req_sha)

                # Overview exposes continuation metadata and role_output_budgets
                with urlopen(Request(origin + "/api/overview?project=arch-diag-01-rev2", headers=headers)) as resp:
                    ov = json.load(resp)
                    self.assertEqual(ov["role_output_budgets"]["architect"], 4096)
                    rev_proj = next(p for p in ov["projects"] if p["project"] == "arch-diag-01-rev2")
                    self.assertEqual(rev_proj["continuation"]["parent_project"], proj)
            finally:
                server.shutdown()
                worker.join()

        # Verify source project's FAILED architect & 3 attempts remain completely untouched
        with self.workflow.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE id=?", (arch_id,)).fetchone()["status"], "FAILED")
            self.assertEqual(db.execute("SELECT count(*) FROM job_attempts WHERE job=?", (arch_id,)).fetchone()[0], 3)
            # Continuation revision starts directly at architect READY without rerunning main/requirements
            rev_req = db.execute("SELECT status FROM jobs WHERE id=?", (job_id("arch-diag-01-rev2", "requirements"),)).fetchone()["status"]
            rev_arch = db.execute("SELECT status FROM jobs WHERE id=?", (job_id("arch-diag-01-rev2", "architect"),)).fetchone()["status"]
            self.assertEqual(rev_req, "SUCCEEDED")
            self.assertEqual(rev_arch, "READY")
        self.assertEqual(self.workflow.ready()["project"], "arch-diag-01-rev2")
        self.assertEqual(self.workflow.ready()["stage"], PREFIX + "architect")
        # Context for architect in continuation revision validly loads parent's reused Requirements packet byte-for-byte
        _, rev_handoffs, _ = context(self.workflow, "arch-diag-01-rev2", "architect")
        self.assertEqual(rev_handoffs["requirements"]["summary"], reqs)

    def test_red_phase_classification_fixtures_and_revalidation(self):
        arch = "Module `math_helper.py` exposes `add(a: int, b: int) -> int` and `divide(a: float, b: float) -> float`."
        valid_tests = (
            b"import unittest\n"
            b"from math_helper import add, divide\n\n"
            b"class MathHelperTests(unittest.TestCase):\n"
            b"    def test_add_positive(self):\n"
            b"        self.assertEqual(add(2, 3), 5)\n"
            b"    def test_divide_normal(self):\n"
            b"        self.assertEqual(divide(10, 2), 5.0)\n"
            b"    def test_divide_zero(self):\n"
            b"        with self.assertRaises(ZeroDivisionError):\n"
            b"            divide(1, 0)\n"
        )
        vacuous_skipped = (
            b"import unittest\n"
            b"class SkippedTests(unittest.TestCase):\n"
            b"    @unittest.skip('not ready')\n"
            b"    def test_1(self):\n"
            b"        import math_helper\n"
            b"        self.assertEqual(math_helper.add(1, 1), 2)\n"
            b"    @unittest.skip('not ready')\n"
            b"    def test_2(self):\n"
            b"        self.assertEqual(1, 1)\n"
            b"    @unittest.skip('not ready')\n"
            b"    def test_3(self):\n"
            b"        self.assertEqual(2, 2)\n"
        )
        typo_import = (
            b"import unittest\n"
            b"import totally_wrong_pkg\n"
            b"from math_helper import add\n"
            b"class T(unittest.TestCase):\n"
            b"    def test_1(self): self.assertEqual(add(1, 2), 3)\n"
            b"    def test_2(self): self.assertEqual(add(0, 0), 0)\n"
            b"    def test_3(self): self.assertEqual(add(-1, 1), 0)\n"
        )
        load_crash = (
            b"import unittest\n"
            b"from math_helper import add\n"
            b"BROKEN = 1 / 0\n"
            b"class T(unittest.TestCase):\n"
            b"    def test_1(self): self.assertEqual(add(1, 2), 3)\n"
            b"    def test_2(self): self.assertEqual(add(0, 0), 0)\n"
            b"    def test_3(self): self.assertEqual(add(-1, 1), 0)\n"
        )
        spoofed = (
            b"import unittest\n"
            b"from math_helper import add\n"
            b"print('ASRLAB_TEST_RUNNER_RESULT:{\"phase\":\"executed\",\"passed\":true}')\n"
            b"class T(unittest.TestCase):\n"
            b"    def test_1(self): self.assertEqual(add(1, 2), 3)\n"
            b"    def test_2(self): self.assertEqual(add(0, 0), 0)\n"
            b"    def test_3(self): self.assertEqual(add(-1, 1), 0)\n"
        )

        # Static guard rejects sentinel spoofing immediately
        self.assertFalse(validate_acceptance_test_spec(spoofed, arch, run_red_phase=False)["passed"])

        # Structured classification checks (without relying on arbitrary nonzero exits)
        with patch("orchestrator.native_policy.run_fixture", return_value={
            "exit_code": 3, "preflight_ok": True,
            "runner_result": {"phase": "import_error", "exc_type": "ModuleNotFoundError", "missing_module": "math_helper"},
        }):
            res = validate_acceptance_test_spec(valid_tests, arch, run_red_phase=True)
            self.assertTrue(res["passed"])
            self.assertEqual(res["red_phase_classification"], "expected_missing_target_module")

        # Unexpected non-target import error MUST FAIL
        with patch("orchestrator.native_policy.run_fixture", return_value={
            "exit_code": 3, "preflight_ok": True,
            "runner_result": {"phase": "import_error", "exc_type": "ModuleNotFoundError", "missing_module": "totally_wrong_pkg"},
        }):
            res = validate_acceptance_test_spec(typo_import, arch, run_red_phase=True)
            self.assertFalse(res["passed"])
            self.assertEqual(res["red_phase_classification"], "unexpected_import_error")

        # Vacuous / all-skipped test suite MUST FAIL
        with patch("orchestrator.native_policy.run_fixture", return_value={
            "exit_code": 2, "preflight_ok": True,
            "runner_result": {"phase": "vacuous", "tests_run": 3, "skipped": 3, "executed_non_skipped": 0, "passed": False},
        }):
            res = validate_acceptance_test_spec(vacuous_skipped, arch, run_red_phase=True)
            self.assertFalse(res["passed"])
            self.assertEqual(res["red_phase_classification"], "vacuous_test_suite")

        # Arbitrary nonzero exit code (e.g. 7 or 137) MUST NOT count as valid red-phase failure
        with patch("orchestrator.native_policy.run_fixture", return_value={"exit_code": 7, "preflight_ok": True, "runner_result": None}):
            res = validate_acceptance_test_spec(valid_tests, arch, run_red_phase=True)
            self.assertFalse(res["passed"])
            self.assertEqual(res["red_phase_classification"], "arbitrary_nonzero_exit")

        # Sandbox provisioning / permission / preflight failure MUST FAIL and flag infrastructure_error
        with patch("orchestrator.native_policy.run_fixture", side_effect=OSError("Sandbox preflight failed before test execution")):
            res = validate_acceptance_test_spec(valid_tests, arch, run_red_phase=True)
            self.assertFalse(res["passed"])
            self.assertTrue(res["infrastructure_error"])
            self.assertEqual(res["red_phase_classification"], "sandbox_infrastructure_error")

        # Verify run_fixture itself rejects missing ASRLAB_SANDBOX_PREFLIGHT_OK even if docker returns exit 1
        class FakeProc:
            def __init__(self, rc, out):
                self.returncode = rc
                self.stdout = out
        with patch("orchestrator.pilot_sandbox.docker", side_effect=[
            ((), FakeProc(0, b'["name=rootless"]')),
            ((), FakeProc(0, b"sha256:cc1ccaf8acc36904bf62587103c8b6f9a024ec1b2911ac60a57b099bccd698cb\n")),
            ((), FakeProc(1, b"PermissionError: [Errno 13] Permission denied: '/inputs/verify.py'\n")),
        ]):
            with self.assertRaises(OSError):
                run_fixture({}, build_unittest_runner_wrapper(valid_tests), None, "perm-fail", self.root / "perm.log")

        # Real rootless Docker verification of ALL 5 deterministic fixtures when rootless daemon is reachable
        docker_bin = Path.home() / ".local/share/asrlab-docker/bin/docker"
        if docker_bin.is_file():
            # 1a. Absent implementation ({}) -> expected ModuleNotFoundError for target module
            v_absent = validate_acceptance_test_spec(valid_tests, arch, log_path=self.root / "r-absent.log", run_red_phase=True)
            self.assertTrue(v_absent["passed"], v_absent)
            self.assertEqual(v_absent["red_phase_classification"], "expected_missing_target_module")

            # 1b. Deliberately incomplete implementation (empty stub missing add/divide) -> expected ImportError
            v_stub = validate_acceptance_test_spec(
                valid_tests, arch, log_path=self.root / "r-stub.log", run_red_phase=True,
                red_phase_files={"math_helper.py": b"# incomplete stub\n"},
            )
            self.assertTrue(v_stub["passed"], v_stub)
            self.assertEqual(v_stub["red_phase_classification"], "expected_missing_target_module")

            # 2. Incorrect implementation -> tests execute and fail cleanly (exit 1, passed=False)
            wrong_impl = {"math_helper.py": b"def add(a, b): return a - b\ndef divide(a, b): return 0.0\n"}
            p_wrong = run_fixture(wrong_impl, build_unittest_runner_wrapper(valid_tests), None, "fix-wrong", self.root / "r-wrong.log")
            self.assertEqual(p_wrong["exit_code"], 1)
            self.assertEqual(p_wrong["runner_result"]["phase"], "executed")
            self.assertFalse(p_wrong["runner_result"]["passed"])
            self.assertGreaterEqual(p_wrong["runner_result"]["failures"], 2)

            # 3. Known-correct fixture -> tests execute and PASS cleanly (exit 0, passed=True, tests_run=3)
            good_impl = {"math_helper.py": b"def add(a, b): return a + b\ndef divide(a, b): return a / b\n"}
            p_good = run_fixture(good_impl, build_unittest_runner_wrapper(valid_tests), None, "fix-good", self.root / "r-good.log")
            self.assertEqual(p_good["exit_code"], 0)
            self.assertEqual(p_good["runner_result"]["phase"], "executed")
            self.assertTrue(p_good["runner_result"]["passed"])
            self.assertEqual(p_good["runner_result"]["tests_run"], 3)

            # 4a. Vacuous all-skipped test suite -> REJECTED in real sandbox (exit 2, phase=vacuous)
            v_vac = validate_acceptance_test_spec(vacuous_skipped, arch, log_path=self.root / "r-vac.log", run_red_phase=True)
            self.assertFalse(v_vac["passed"])
            self.assertEqual(v_vac["red_phase_classification"], "vacuous_test_suite")

            # 4b. Unexpected non-target import error -> REJECTED in real sandbox (exit 3, unexpected_import_error)
            v_typo = validate_acceptance_test_spec(typo_import, arch, log_path=self.root / "r-typo.log", run_red_phase=True)
            self.assertFalse(v_typo["passed"])
            self.assertEqual(v_typo["red_phase_classification"], "unexpected_import_error")

            # 4c. Load-time runtime error -> REJECTED in real sandbox (exit 4, load_error)
            v_crash = validate_acceptance_test_spec(
                load_crash, arch, log_path=self.root / "r-crash.log", run_red_phase=True,
                red_phase_files=good_impl,
            )
            self.assertFalse(v_crash["passed"])
            self.assertEqual(v_crash["red_phase_classification"], "load_error")

        # 5. Revalidating a preserved QA candidate without inference freezes exact bytes & preserves history
        proj = "reval-qa-01"
        self.workflow.intake(proj, "Reval QA", "Offline math helper.", TAG,
                             orchestration_mode="deterministic", execution_mode="autonomous")
        self.workflow.control(proj, "submit")
        self.workflow.control(self.project, "pause")
        process(self.workflow, self.workflow.ready())  # main -> requirements READY
        self.project = proj
        req_sha = self.complete_fixture("requirements", content="1. Add two ints.\n2. Divide two floats.\n3. Raise ZeroDivisionError.")
        self.workflow.approve(proj, "requirements", "POLICY_VALIDATED", req_sha)
        arch_sha = self.complete_fixture("architect", content=arch)
        self.workflow.approve(proj, "architect", "POLICY_VALIDATED", arch_sha)
        self.workflow.control(proj, "pause")

        # Stage preserved attempt 2 candidate & historical validation.json
        att2 = self.root / proj / "turns/qa_test_spec/2"
        att2.mkdir(mode=0o700, parents=True)
        write_once(att2 / "candidate_acceptance_tests.py", valid_tests)
        write_once(att2 / "validation.json", encoded({"passed": False, "historical": True}))
        with patch("orchestrator.native_policy.run_fixture", return_value={
            "exit_code": 3, "preflight_ok": True,
            "runner_result": {"phase": "import_error", "exc_type": "ModuleNotFoundError", "missing_module": "math_helper"},
        }):
            reval = revalidate_existing_qa_test_spec(self.workflow, proj, run_red_phase=True, resume=True)
        self.assertTrue(reval["frozen"])
        self.assertTrue(reval["resumed"])
        self.assertEqual(reval["sha256"], digest(valid_tests))
        # Original historical validation.json is completely untouched
        self.assertTrue(json.loads((att2 / "validation.json").read_bytes())["historical"])
        # Frozen file matches exact bytes and mode 0400, and project resumed to ACTIVE with Developer READY
        frozen_path = self.root / proj / "policy/independent_test.py"
        self.assertEqual(frozen_path.read_bytes(), valid_tests)
        self.assertEqual(frozen_path.stat().st_mode & 0o777, 0o400)
        self.assertEqual(self.workflow.ready()["project"], proj)
        self.assertEqual(self.workflow.ready()["stage"], PREFIX + "developer")

    def test_developer_strategies_fail_closed_lifecycle_and_dev_continuation(self):
        # 1. Strategy selection: small new project -> structured; imported repo / edit auth -> native agentic
        proj = "dev-strat-01"
        arch = "Module `math_helper.py` exposes `add(a: int, b: int) -> int`."
        reqs = "1. Implement add(a, b) returning integer sum.\n2. Pure Python stdlib offline.\n3. Verify with unittest."
        frozen_tests = (
            b"import unittest\n"
            b"from math_helper import add\n\n"
            b"class MathTests(unittest.TestCase):\n"
            b"    def test_pos(self): self.assertEqual(add(2, 3), 5)\n"
            b"    def test_zero(self): self.assertEqual(add(0, 0), 0)\n"
            b"    def test_neg(self): self.assertEqual(add(-4, 1), -3)\n"
        )
        self.workflow.intake(proj, "Dev Strat", "Offline math helper.", TAG,
                             orchestration_mode="deterministic", execution_mode="autonomous")
        self.workflow.control(proj, "submit")
        self.workflow.control(self.project, "pause")
        pdir = self.root / proj
        self.assertEqual(select_developer_strategy(pdir, {}), "structured_source_generation")
        self.assertEqual(select_developer_strategy(pdir, {"existing.py": b"x=1\n"}), "native_agentic_coding")
        auth_file = pdir / "native_edit_session/AUTHORIZATION.json"
        write_once(auth_file, b'{"authorized": true}')
        self.assertEqual(select_developer_strategy(pdir, {}), "native_agentic_coding")
        auth_file.unlink()

        # 2. Protected path enforcement (Developer cannot modify acceptance tests or verification evidence)
        for bad_path in ("policy/independent_test.py", "independent_test.py", "verification/r.json",
                         "TEST_SPEC_FREEZE.json", "AGENTS.md", "../escape.py", "/tmp/evil.py"):
            with self.assertRaises(ValueError):
                decode_developer_structured_reply(json.dumps({"summary": "bad", "files": {bad_path: "x = 1\n"}}))

        # Native agentic decode_reply STILL enforces verified native read receipt
        fake_native_no_read = {
            "meta": {"agentMeta": {"terminalReceipt": {
                "effective": {"provider": "ollama", "model": TAG},
                "rerouted": False,
                "successfulToolNames": [],
            }}},
            "payloads": [{"text": json.dumps({"summary": "ok", "files": {"math_helper.py": "def add(a,b): return a+b\n"}})}],
        }
        with self.assertRaisesRegex(ValueError, "No verified native read"):
            decode_reply(fake_native_no_read, TAG, "developer")

        # 3. End-to-end structured Developer generation: Attempt 1 behavioral fail -> Attempt 2 targeted repair -> PASS
        process(self.workflow, self.workflow.ready())  # main -> requirements READY
        self.project = proj
        req_sha = self.complete_fixture("requirements", content=reqs)
        self.workflow.approve(proj, "requirements", "POLICY_VALIDATED", req_sha)
        arch_sha = self.complete_fixture("architect", content=arch)
        self.workflow.approve(proj, "architect", "POLICY_VALIDATED", arch_sha)
        frozen = self.workflow.bind_test_spec(
            proj, frozen_tests, "QA_ENGINEER_FROZEN_SPEC",
            label="qa_acceptance_tests.py", origin="qa_engineer_pre_dev",
            freeze_meta={"requirements_sha256": req_sha, "architect_sha256": arch_sha,
                         "target_modules": ["math_helper"], "test_methods": ["MathTests.test_pos", "MathTests.test_zero", "MathTests.test_neg"]},
        )

        # First verify fail-closed reconciliation rejects lifecycle=in_flight even with request_active=False & 0 sockets!
        dev_id = job_id(proj, "developer")
        req_proj = "in-flight-check"
        self.workflow.intake(req_proj, "InFlight", "Offline test.", TAG)
        self.workflow.control(req_proj, "submit")
        self.workflow.control(proj, "pause")
        process(self.workflow, self.workflow.ready())
        jid_inf, tok_inf = self.workflow.claim(req_proj, PREFIX + "requirements")
        seq_inf = self.workflow.begin(jid_inf, tok_inf, "native-role")
        inf_dir = self.root / req_proj / "turns/requirements/1"
        inf_dir.mkdir(mode=0o700, parents=True)
        write_once(inf_dir / "inference.json", encoded({
            "model_requests": 12, "completed_model_requests": 11,
            "request_active": False, "request_terminal_state": "in_flight", "request_ended_at": None,
        }))
        self.workflow.receipt(jid_inf, tok_inf, "native-role", seq_inf, "UNCERTAIN", {"error": "timeout"})
        with patch("orchestrator.native_worker._live_openclaw_agent_processes", return_value=[]), \
             patch("orchestrator.native_worker._stop_and_verify_turn_sandboxes", return_value=[]), \
             patch("orchestrator.native_worker._active_ollama_client_sockets", return_value=[]):
            blocked = auto_reconcile_interrupted(self.workflow)
            self.assertFalse(blocked[0]["reconciled"])
            self.assertIn("in_flight", blocked[0]["reason"])
        # Once trusted transport writes terminal state ('aborted') to native_turn_usage, auto-reconcile succeeds
        with self.workflow.transaction() as db:
            db.execute("INSERT OR REPLACE INTO native_turn_usage VALUES(?,?,?,?)", (
                jid_inf, seq_inf, 100.0, encoded({
                    "model_requests": 12, "completed_model_requests": 11,
                    "request_active": False, "request_terminal_state": "aborted", "request_ended_at": 110.0,
                }).decode(),
            ))
        with patch("orchestrator.native_worker._live_openclaw_agent_processes", return_value=[]), \
             patch("orchestrator.native_worker._stop_and_verify_turn_sandboxes", return_value=[]), \
             patch("orchestrator.native_worker._active_ollama_client_sockets", return_value=[]), \
             patch("orchestrator.native_worker.native", return_value={"models": []}):
            ok_rec = auto_reconcile_interrupted(self.workflow)
            self.assertTrue(ok_rec[0]["reconciled"])
        self.workflow.control(req_proj, "pause")
        self.workflow.control(proj, "resume")

        # Now run Developer structured generation (Attempt 1 buggy -> Attempt 2 repaired -> PASS)
        dev_row = self.workflow.ready()
        self.assertEqual(dev_row["stage"], PREFIX + "developer")
        seen_prompts = []
        dev_calls = {"n": 0}

        def fake_dev_infer(url, key, model, prompt_bytes, format_json=False, **kwargs):
            dev_calls["n"] += 1
            seen_prompts.append(prompt_bytes.decode("utf-8"))
            self.assertTrue(format_json)
            if dev_calls["n"] == 1:
                src = "def add(a: int, b: int) -> int:\n    return a - b\n"
            else:
                src = "def add(a: int, b: int) -> int:\n    return a + b\n"
            body = json.dumps({"summary": f"attempt {dev_calls['n']} impl", "files": {"math_helper.py": src}})
            return body, body.encode(), {"done_reason": "stop", "truncated": False, "truncation_reasons": []}

        class FakeBridge:
            def __enter__(self):
                return "http://127.0.0.1:1", "k", {
                    "agent_turns": 1, "model_requests": 1, "completed_model_requests": 1,
                    "prompt_tokens": 900, "output_tokens": 120, "rejected_requests": 0,
                    "cloud_fallbacks": 0, "tool_activity": None, "request_active": False,
                    "request_terminal_state": "completed", "request_ended_at": 1.0,
                }
            def __exit__(self, *a):
                return False

        def fake_sandbox(files, wrapper, method, token, log):
            ns = {}
            exec(files["math_helper.py"], ns)
            ok = ns["add"](2, 3) == 5 and ns["add"](-4, 1) == -3
            out = b"Ran 3 tests\nOK\n" if ok else b"FAIL: test_pos AssertionError: -1 != 5\nRan 3 tests\nFAILED\n"
            write_once(log, out)
            return {"exit_code": 0 if ok else 1, "log_sha256": digest(out), "image": "fixture", "preflight_ok": True}

        with patch("orchestrator.native_worker.native", side_effect=lambda p, **k: {"models": [
                {"name": TAG, "digest": dev_row["model_sha256"]},
                {"name": FALLBACK_LOCAL_MODEL, "digest": "9ec8897f747e246e970bc5cfdda85d22f1123dc2e3d34978a010a75968716849"},
             ]} if p == "/api/tags" else {"models": []}), \
             patch("orchestrator.native_worker.existing_models", return_value=[]), \
             patch("orchestrator.native_worker.ensure_single_resident_model", return_value=[]), \
             patch("orchestrator.native_worker.measured_provider", return_value=FakeBridge()), \
             patch("orchestrator.native_worker.run_tool_free_inference", side_effect=fake_dev_infer), \
             patch("orchestrator.native_worker.run_fixture", side_effect=fake_sandbox):
            r1 = process(self.workflow, dev_row)
            self.assertEqual(r1["execution_strategy"], "structured_source_generation")
            self.assertIn("input_delivery_evidence", r1)
            # Attempt 1 failed behavioral tests -> Developer stays READY for Attempt 2
            dev_row2 = self.workflow.ready()
            self.assertEqual(dev_row2["stage"], PREFIX + "developer")
            r2 = process(self.workflow, dev_row2)

        self.assertTrue(r2["policy_validated"])
        self.assertEqual(r2["execution_strategy"], "structured_source_generation")
        self.assertEqual(r2["tools"], [])  # No native read receipt required in structured mode
        # Attempt 2 prompt included previous candidate source AND exact behavioral failure diagnostic
        self.assertIn("Previous Candidate Source Files (Targeted Behavioral Repair Mode)", seen_prompts[1])
        self.assertIn("return a - b", seen_prompts[1])
        self.assertIn("AssertionError: -1 != 5", seen_prompts[1])
        # Frozen QA test spec remained completely untouched & immutable
        self.assertEqual((pdir / "policy/independent_test.py").read_bytes(), frozen_tests)
        self.assertEqual((pdir / "policy/independent_test.py").stat().st_mode & 0o777, 0o400)
        # QA stage is now READY
        self.assertEqual(self.workflow.ready()["stage"], PREFIX + "qa")
        self.workflow.control(proj, "pause")

        # 4. Checkpoint continuation from FAILED Developer reuses main, requirements, architect AND exact frozen QA tests
        src = "dev-fail-src"
        self.workflow.intake(src, "Dev Fail Src", "Offline math helper.", TAG)
        self.workflow.control(src, "submit")
        process(self.workflow, self.workflow.ready())
        self.project = src
        s_req = self.complete_fixture("requirements", content=reqs)
        self.workflow.approve(src, "requirements", "POLICY_VALIDATED", s_req)
        s_arch = self.complete_fixture("architect", content=arch)
        self.workflow.approve(src, "architect", "POLICY_VALIDATED", s_arch)
        s_spec = self.workflow.bind_test_spec(
            src, frozen_tests, "QA_ENGINEER_FROZEN_SPEC",
            label="qa_acceptance_tests.py", origin="qa_engineer_pre_dev",
            freeze_meta={"requirements_sha256": s_req, "architect_sha256": s_arch,
                         "target_modules": ["math_helper"], "test_methods": ["MathTests.test_pos", "MathTests.test_zero", "MathTests.test_neg"]},
        )
        # Exhaust 3 Developer attempts -> FAILED
        for i in range(1, 4):
            d_id, d_tok = self.workflow.claim(src, PREFIX + "developer")
            d_seq = self.workflow.begin(d_id, d_tok, "native-role")
            self.workflow.receipt(d_id, d_tok, "native-role", d_seq, "INVALID", {"model": TAG, "error": f"err-{i}"})
            self.workflow.complete(d_id, d_tok, "READY" if i < 3 else "FAILED", f"err-{i}")

        cont = self.workflow.continue_from_checkpoint(src, "dev-fail-r2", "BKANBER", submit=True)
        self.assertEqual([s["role"] for s in cont["reused_stages"]], ["main", "requirements", "architect"])
        self.assertEqual(cont["resume_stage"], "developer")
        self.assertEqual(cont["reused_test_spec"]["sha256"], s_spec["sha256"])
        self.assertEqual(len(cont["reused_test_spec"]["test_methods"]), 3)
        # Continuation has exact frozen test spec already loaded (QA will NOT regenerate tests)
        loaded_spec = self.workflow.load_test_spec("dev-fail-r2")
        self.assertEqual(loaded_spec["sha256"], s_spec["sha256"])
        self.assertEqual(loaded_spec["freeze"]["continued_from_project"], src)
        # Source project's FAILED Developer & 3 historical attempts remain completely untouched
        with self.workflow.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE id=?", (job_id(src, "developer"),)).fetchone()[0], "FAILED")
            self.assertEqual(db.execute("SELECT count(*) FROM job_attempts WHERE job=?", (job_id(src, "developer"),)).fetchone()[0], 3)
        self.assertEqual(self.workflow.ready()["project"], "dev-fail-r2")
        self.assertEqual(self.workflow.ready()["stage"], PREFIX + "developer")

    def test_structured_zero_byte_fixtures_fence_normalization_and_offline_reval(self):
        # 1. Zero-byte data fixtures (e.g. empty_file.csv) are permitted while non-text and empty .py are rejected
        decoded = decode_developer_structured_reply(json.dumps({
            "summary": "Validator with zero-byte CSV edge-case fixture",
            "files": {
                "math_helper.py": "def add(a: int, b: int) -> int:\n    return a + b\n",
                "empty_file.csv": "",
                "pkg/__init__.py": "",
            },
        }))
        self.assertEqual(decoded["files"]["empty_file.csv"], "")
        self.assertEqual(decoded["files"]["pkg/__init__.py"], "")
        self.assertEqual(decoded["normalizations"], [])

        # Non-text values MUST fail
        for bad_val in (None, 42, ["line"], {"a": 1}):
            with self.assertRaisesRegex(ValueError, "non-text"):
                decode_developer_structured_reply(json.dumps({
                    "summary": "bad", "files": {"math_helper.py": "def add(a,b): return a+b\n", "empty_file.csv": bad_val},
                }))
        # Empty Python implementation file MUST fail
        with self.assertRaisesRegex(ValueError, "empty Python"):
            decode_developer_structured_reply(json.dumps({
                "summary": "bad", "files": {"validator.py": "   \n", "empty_file.csv": ""},
            }))
        # Missing Python implementation file (only CSV fixture) MUST fail
        with self.assertRaisesRegex(ValueError, "at least one non-empty Python"):
            decode_developer_structured_reply(json.dumps({
                "summary": "bad", "files": {"empty_file.csv": ""},
            }))

        # 2. Narrow outer Markdown fence normalization records exact before/after SHA-256 and never corrupts ambiguous input
        fenced_py = "```python\ndef add(a, b):\n    return a + b\n```"
        norm_py, rec_py = normalize_structured_file_content("math_helper.py", fenced_py)
        self.assertEqual(norm_py, "def add(a, b):\n    return a + b\n")
        self.assertEqual(rec_py["transformation"], "strip_outer_markdown_code_fence")
        self.assertEqual(rec_py["original_sha256"], digest(fenced_py.encode()))
        self.assertEqual(rec_py["normalized_sha256"], digest(norm_py.encode()))

        fenced_md = "```markdown\n# Title\n\n```bash\npython app.py\n```\n```"
        norm_md, rec_md = normalize_structured_file_content("README.md", fenced_md)
        self.assertEqual(norm_md, "# Title\n\n```bash\npython app.py\n```\n")
        self.assertIsNotNone(rec_md)

        # Ambiguous / mismatched fences must NOT be unwrapped
        ambiguous_py = "```python\nx = 1\n```\n```python\ny = 2\n```"
        unchanged, rec_none = normalize_structured_file_content("math_helper.py", ambiguous_py)
        self.assertEqual(unchanged, ambiguous_py)
        self.assertIsNone(rec_none)
        wrong_tag_py = "```javascript\nconst x = 1;\n```"
        unchanged2, rec_none2 = normalize_structured_file_content("math_helper.py", wrong_tag_py)
        self.assertEqual(unchanged2, wrong_tag_py)
        self.assertIsNone(rec_none2)

        # 3. Offline zero-inference revalidation evaluates preserved historical attempts without altering FAILED status
        proj = "reval-dev-01"
        arch = "Module `math_helper.py` exposes `add(a: int, b: int) -> int`."
        reqs = "1. Implement add(a, b) returning integer sum.\n2. Pure Python stdlib.\n3. Verify with unittest."
        frozen_tests = (
            b"import unittest\n"
            b"from math_helper import add\n\n"
            b"class MathTests(unittest.TestCase):\n"
            b"    def test_1(self): self.assertEqual(add(2, 3), 5)\n"
            b"    def test_2(self): self.assertEqual(add(0, 0), 0)\n"
            b"    def test_3(self): self.assertEqual(add(-1, 4), 3)\n"
        )
        self.workflow.intake(proj, "Reval Dev", "Offline math helper.", TAG)
        self.workflow.control(proj, "submit")
        self.workflow.control(self.project, "pause")
        process(self.workflow, self.workflow.ready())
        self.project = proj
        req_sha = self.complete_fixture("requirements", content=reqs)
        self.workflow.approve(proj, "requirements", "POLICY_VALIDATED", req_sha)
        arch_sha = self.complete_fixture("architect", content=arch)
        self.workflow.approve(proj, "architect", "POLICY_VALIDATED", arch_sha)
        spec = self.workflow.bind_test_spec(proj, frozen_tests, "QA_ENGINEER_FROZEN_SPEC",
                                            label="qa_acceptance_tests.py", origin="qa_engineer_pre_dev")
        # Mark Developer FAILED after 2 simulated attempts and store preserved raw responses
        for seq_n in (1, 2):
            did, dtok = self.workflow.claim(proj, PREFIX + "developer")
            s = self.workflow.begin(did, dtok, "native-role")
            self.workflow.receipt(did, dtok, "native-role", s, "INVALID", {"error": "old-infra-err"})
            self.workflow.complete(did, dtok, "READY" if seq_n == 1 else "FAILED", "old-infra-err")
        t1 = self.root / proj / "turns/developer/1"
        t2 = self.root / proj / "turns/developer/2"
        t1.mkdir(mode=0o700, parents=True)
        t2.mkdir(mode=0o700, parents=True)
        raw1 = encoded({"message": {"content": json.dumps({
            "summary": "with empty csv", "files": {"math_helper.py": "def add(a, b):\n    return a + b\n", "empty_file.csv": ""},
        })}})
        raw2 = encoded({"message": {"content": json.dumps({
            "summary": "fenced impl", "files": {"math_helper.py": fenced_py, "README.md": fenced_md},
        })}})
        write_once(t1 / "response.json", raw1)
        write_once(t2 / "response.json", raw2)

        def fake_sb(files, wrapper, method, token, log):
            ns = {}
            exec(files["math_helper.py"], ns)
            ok = ns["add"](2, 3) == 5
            out = b"Ran 3 tests\nOK\n"
            write_once(log, out)
            return {"exit_code": 0 if ok else 1, "log_sha256": digest(out), "image": "fix", "preflight_ok": True,
                    "runner_result": {"phase": "executed", "tests_run": 3, "failures": 0, "errors": 0, "passed": ok}}

        with patch("orchestrator.native_worker.run_fixture", side_effect=fake_sb):
            reval = revalidate_developer_candidates(self.workflow, proj)

        self.assertEqual(reval["frozen_test_spec_sha256"], spec["sha256"])
        self.assertEqual(len(reval["attempts"]), 2)
        self.assertTrue(reval["attempts"][0]["passed"])
        self.assertEqual(reval["attempts"][0]["zero_byte_files"], ["empty_file.csv"])
        self.assertTrue(reval["attempts"][1]["passed"])
        self.assertEqual(len(reval["attempts"][1]["normalizations"]), 2)
        # Historical FAILED record & raw responses remain completely unchanged
        self.assertEqual((t1 / "response.json").read_bytes(), raw1)
        self.assertEqual((t2 / "response.json").read_bytes(), raw2)
        with self.workflow.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE id=?", (job_id(proj, "developer"),)).fetchone()[0], "FAILED")

        # 4. Seeded repair candidate provenance + per-stage max_attempts=2 + DevOps real sandbox compile check
        self.workflow.continue_from_checkpoint(proj, "reval-dev-r2", "BKANBER", submit=False)
        self.workflow.set_stage_max_attempts("reval-dev-r2", "developer", 2, "BKANBER")
        self.assertEqual(self.workflow.stage_max_attempts("reval-dev-r2", "developer"), 2)
        self.assertEqual(select_review_strategy(self.root / "reval-dev-r2", "qa", {"a.py": b"x=1\n"}), "structured_review_local_llm")
        # Seed attempt 1 with explicit diagnostics and verify provenance preserved
        prov = seed_developer_repair_candidate(
            self.workflow, proj, 1, "reval-dev-r2", "BKANBER",
            extra_diagnostics=["Fix specific edge case without regenerating"],
        )
        self.assertEqual(prov["source_project"], proj)
        self.assertEqual(prov["source_attempt"], 1)
        self.assertIn("math_helper.py", prov["files"])
        self.assertIn("empty_file.csv", prov["files"])
        # Real rootless Docker verification of DevOps build check on read-only /inputs mount
        docker_bin = Path.home() / ".local/share/asrlab-docker/bin/docker"
        if docker_bin.is_file():
            from orchestrator.native_worker import pack
            cand = {"math_helper.py": b"def add(a, b): return a + b\n", "empty_file.csv": b""}
            dev_res = validate_devops(
                {"verdict": "PASS", "summary": "Verified offline local Python package archive, checksum integrity, and run instructions with no external dependencies."},
                pack(cand), cand, "devops-build-test", self.root / "devops-build.log",
            )
            self.assertTrue(dev_res["passed"], dev_res)


if __name__ == "__main__":
    unittest.main()
