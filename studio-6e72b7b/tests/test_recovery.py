"""Regression tests for recovery accounting, compatibility and independent fixtures."""
import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from generators.packages import encoded
from orchestrator import recovery
from orchestrator.controller import Controller, digest
from orchestrator.recovery_plan import ARCHITECTURE, REQUIREMENTS, REVISION, task_list
from orchestrator.runner import Uncertain
from validators.recovery_code import validate

TASKS = {task["id"]: task for task in task_list()}
PLAN = "a" * 64
FIXTURE = "b" * 64


class CodeGates(unittest.TestCase):
    def test_single_source_envelope_and_signature(self):
        task = TASKS["history_read"]
        self.assertIn("def list_history", validate("```python\ndef list_history(path, equipment_id):\n    return []\n```", task))
        for source in ('{"history.py":"pass"}', "def list_history(path, id):\n    return []",
                       "import sys\ndef list_history(path, equipment_id):\n    return []"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                validate(source, task)
        with self.assertRaisesRegex(ValueError, "Undeclared symbols"):
            validate("def list_history(path, equipment_id):\n    return undeclared(path)", task)

    def test_incorrect_backup_api(self):
        task = TASKS["backup"]
        for body in ("    connect(path).backup(destination)",
                     "    target = Path(destination)\n    connect(path).backup(target)"):
            with self.assertRaisesRegex(ValueError, "backup target"):
                validate("def snapshot(path, destination):\n" + body, task, ("connect",))
        self.assertIn(".backup(target)", validate("def snapshot(path, destination):\n"
                      "    with closing(connect(destination)) as target:\n"
                      "        with closing(connect(path)) as source:\n"
                      "            source.backup(target)", task, ("connect",)))

    def test_incorrect_equipment_queries(self):
        task = TASKS["equipment_lookup"]
        for sql in ('f"SELECT * FROM equipment WHERE id={equipment_id}"',
                    '"SELECT serial, location FROM equipment"'):
            with self.assertRaises(ValueError):
                validate("def find(db, equipment_id, include_deleted=False):\n    return db.execute(" + sql + ")", task)

    def test_graph_has_named_tests_and_bounded_relevant_prompts(self):
        accepted = set()
        fixture = Path(__file__).with_name("recovery_acceptance.py")
        methods = {n.name for n in ast.walk(ast.parse(fixture.read_text())) if isinstance(n, ast.FunctionDef)}
        for task in TASKS.values():
            self.assertTrue(set(task["depends_on"]) <= accepted)
            self.assertIn(task["test"], methods)
            prompt = recovery.prompt_for(task, {"columns":{"equipment":["id"],"maintenance":["id"]},
                                                  "api":{"routes":[{"path":"/api/equipment"}]}}, TASKS)
            self.assertLess(len(prompt), 4500)
            accepted.add(task["id"])


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        class FixtureController(Controller):
            def _approved(self, db, project, kind):
                return {"architecture": ARCHITECTURE, "requirements": REQUIREMENTS}[kind]

            def _implementation_authorized(self, db, project):
                return ARCHITECTURE

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, value in (("ROOT", root), ("EVIDENCE", root / "evidence")):
            patcher = patch.object(recovery, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.c = FixtureController(root / "recovery.sqlite3")
        self.c.initialize(recovery.PROJECT, "Synthetic recovery fixture")
        with self.c.transaction() as db:
            db.execute("UPDATE jobs SET status='READY' WHERE stage='implementation'")
        self.original, token = self.c.claim(recovery.PROJECT, "implementation")
        for j in range(1, 5):
            i = self.c.begin(self.original, token, "04-history", repair=j == 2)
            self.c.receipt(self.original, token, "04-history", i, "INVALID", {"error": "fixture", "seq": j})
        self.c.complete(self.original, token, "FAILED")
        self.origin = [row for row in self.c.receipts() if row["job"] == self.original]
        self.job = self.c.prepare_recovery(recovery.PROJECT, REVISION, ARCHITECTURE, REQUIREMENTS, PLAN, FIXTURE)
        self.contract = {"schema_sql":"CREATE TABLE equipment(id INTEGER PRIMARY KEY);", "columns":{}}

    def start(self):
        self.c.authorize_recovery(recovery.PROJECT, self.job, PLAN, "Synthetic reviewer")
        return self.c.claim(recovery.PROJECT, recovery.STAGE)[1]

    @staticmethod
    def verify_fixture(exit_code):
        def fake_run(files, tests, method, token, log):
            log.write_text(f"Independent fixture {method}: exit {exit_code}\n")
            return {"exit_code":exit_code, "log_sha256":digest(log.read_bytes())}
        return fake_run

    def test_explicit_authorization_and_historical_audit(self):
        with self.assertRaises(ValueError):
            self.c.claim(recovery.PROJECT, recovery.STAGE)
        with self.assertRaisesRegex(ValueError, "exact prepared plan"):
            self.c.authorize_recovery(recovery.PROJECT, self.job, "0"*64, "Synthetic reviewer")
        with self.assertRaises(ValueError):
            self.c.prepare_recovery(recovery.PROJECT, REVISION, ARCHITECTURE, REQUIREMENTS, PLAN, "0"*64)
        self.start()
        self.assertEqual(self.c.receipts(), self.origin)
        states={r["id"]:r["status"] for r in self.c.status()["jobs"]}
        self.assertEqual(states[self.original], "FAILED")
        self.assertEqual(states[self.job], "RUNNING")

    def test_behavior_failure_and_exhaustion(self):
        token = self.start()
        tasks = [TASKS["invalid"]]
        def a_candidate(*args):
            return "class Invalid(ValueError):\n    pass", {"fixture":True}
        for i in range(4):
            item = recovery.generate(self.c, token, PLAN, self.contract, tasks, call=a_candidate)
            if i == 3:
                with self.assertRaisesRegex(ValueError, "exhausted"):
                    recovery.review(self.c, token, PLAN, self.contract, tasks, item["source_sha256"], run=self.verify_fixture(1))
            else:
                outcome = recovery.review(self.c, token, PLAN, self.contract, tasks, item["source_sha256"], run=self.verify_fixture(1))
                self.assertFalse(outcome["accepted"])
                self.assertIsNone(recovery.checkpoint_set(self.c, token, PLAN, self.contract, tasks).get("invalid"))
        attempts=[r for r in self.c.status()["job_attempts"] if r["job"]==self.job]
        self.assertEqual([a["kind"] for a in attempts], ["initial","repair","retry","retry"])
        self.assertTrue(all(a["state"]=="INVALID" for a in attempts))
        self.assertEqual([row for row in self.c.receipts() if row["job"]==self.original], self.origin)

    def test_checkpoint_dependency_invalidation(self):
        token = self.start()
        tasks = [TASKS["invalid"], TASKS["state"]]
        sources = iter(("class Invalid(ValueError):\n    pass", "def status(value):\n    return value"))
        for task in tasks:
            ready = recovery.generate(self.c, token, PLAN, self.contract, tasks, call=lambda *p:(next(sources),{"fixture":True}))
            if task["id"]=="invalid":
                with self.assertRaisesRegex(ValueError, "exact source"):
                    recovery.review(self.c, token, PLAN, self.contract, tasks, "0"*64, run=self.verify_fixture(0))
            recovery.review(self.c, token, PLAN, self.contract, tasks, ready["source_sha256"], run=self.verify_fixture(0))
        self.assertEqual(set(recovery.checkpoint_set(self.c, token, PLAN, self.contract, tasks)), {"invalid","state"})
        self.c.flag_checkpoint(self.job, token, "invalid", "Updated upstream fixture")
        self.assertEqual(recovery.checkpoint_set(self.c, token, PLAN, self.contract, tasks), {})
        with self.c.connection() as db:
            archived = [r[0] for r in db.execute("SELECT batch FROM checkpoint_feedback WHERE job=? ORDER BY batch", (self.job,))]
        self.assertEqual(archived, ["invalid","state"])

    def test_uncertain_needs_reconciliation(self):
        token = self.start()
        def timeout(*args):
            raise Uncertain("fixture timeout")
        with self.assertRaises(Uncertain):
            recovery.generate(self.c, token, PLAN, self.contract, [TASKS["invalid"]], call=timeout)
        states={r["id"]:r["status"] for r in self.c.status()["jobs"]}
        self.assertEqual(states[self.job], "RECONCILIATION_REQUIRED")
        with self.assertRaises(ValueError):
            self.c.claim(recovery.PROJECT, recovery.STAGE)

    def test_validated_recovery_releases_qa_with_original_failure_preserved(self):
        token = self.start()
        tasks = [TASKS["invalid"]]
        ready = recovery.generate(self.c, token, PLAN, self.contract, tasks,
                                  call=lambda *args: ("class Invalid(ValueError):\n    pass", {"fixture": True}))
        recovery.review(self.c, token, PLAN, self.contract, tasks, ready["source_sha256"], run=self.verify_fixture(0))
        with self.assertRaises(ValueError):
            self.c.complete(self.job, token, "SUCCEEDED")
        with patch.object(recovery, "run_fixture", self.verify_fixture(0)):
            verified = recovery.finish(self.c, token, PLAN, self.contract, tasks)
        self.c.release(recovery.PROJECT, "qa", "implementation")
        (Path(verified["manifest"]).parent / "source" / "validation.py").write_text("changed")
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.c.claim(recovery.PROJECT, "qa")
        self.assertEqual([row for row in self.c.receipts() if row["job"]==self.original], self.origin)


if __name__ == "__main__":
    unittest.main()
