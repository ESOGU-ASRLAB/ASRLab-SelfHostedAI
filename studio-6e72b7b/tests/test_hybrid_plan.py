"""Independent tests of the hybrid routing, experiment cap, and source boundaries."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from orchestrator.controller import Controller
from orchestrator.hybrid_plan import EXPERIMENT, classify
from orchestrator import hybrid_recovery as runner
from validators.recovery_normalization import normalize


class HybridPlanTests(unittest.TestCase):
    def test_original_units_and_requirements_remain_traceable(self):
        graph = classify()
        original = graph["tasks"]
        self.assertEqual(len({task["id"] for task in original}), 34)
        self.assertEqual(len(graph["requirements_traceability"]), 18)
        self.assertTrue(all(graph["requirements_traceability"].values()))
        by_id = {task["id"]: task for task in original}
        self.assertEqual(by_id["initialize"]["route"], "A_framework")
        self.assertTrue(all(by_id[task["id"]]["route"] == "B_nemotron" for task in EXPERIMENT))
        seen = set()
        for task in original:
            self.assertTrue(set(task["depends_on"]) <= seen)
            seen.add(task["id"])

    def test_semantic_candidate_still_uses_original_scope_validator(self):
        for body in ("return eval('None')", "import subprocess\nreturn []",
                     'return db.execute(f"SELECT {query}")'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                normalize(body, EXPERIMENT[2], response="body")
        result = normalize("return []", EXPERIMENT[2], response="body")
        self.assertIn("def search(db, query, status):", result.text)
        self.assertIn("return []", result.text)

    def test_fixture_methods_exist_for_every_proposed_unit(self):
        import ast
        definitions = {node.name for node in ast.walk(ast.parse(runner.SUITE.read_text())) if isinstance(node, ast.FunctionDef)}
        for task in EXPERIMENT:
            self.assertIn(task["test"].split(".")[-1], definitions)


class ExperimentGateTests(unittest.TestCase):
    def setUp(self):
        class FixtureController(Controller):
            def _implementation_authorized(self, db, project):
                return runner.ARCHITECTURE

            def _approved(self, db, project, kind):
                return runner.REQUIREMENTS

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.c = FixtureController(Path(temporary.name) / "test.sqlite3")
        self.c.initialize(runner.PROJECT,"Synthetic fixture")
        with self.c.transaction() as db:
            db.execute("UPDATE jobs SET status='READY' WHERE stage='implementation'")
        job, token = self.c.claim(runner.PROJECT, "implementation")
        self.c.complete(job,token,"FAILED")
        with self.c.connection() as db:
            db.executescript(runner.SCHEMA)
        self.sha = "a"*64
        self.c.prepare_recovery(runner.PROJECT,"phase12-r2",runner.ARCHITECTURE,runner.REQUIREMENTS,"c"*64,"d"*64)
        self.c.prepare_recovery(runner.PROJECT,runner.REVISION,runner.ARCHITECTURE,runner.REQUIREMENTS,self.sha,"d"*64)
        with self.c.transaction() as db:
            db.execute("INSERT INTO hybrid_experiments VALUES(?,?,?,?)",(runner.JOB,runner.PREDECESSOR,self.sha,12))
        self.engine = runner.Experiment(self.c)

    def test_exact_authorization_and_experiment_cap(self):
        with self.assertRaisesRegex(ValueError,"Separate exact-plan"):
            self.engine.require(self.sha)
        with self.assertRaises(ValueError):
            self.c.authorize_recovery(runner.PROJECT,runner.JOB,"0"*64,"Synthetic fixture")
        self.c.authorize_recovery(runner.PROJECT,runner.JOB,self.sha,"Synthetic fixture")
        self.engine.require(self.sha)
        _,token = self.c.claim(runner.PROJECT,runner.STAGE)
        with self.assertRaisesRegex(sqlite3.IntegrityError,"Unknown hybrid"):
            self.c.begin(runner.JOB,token,"unauthorized_unit")
        for task in EXPERIMENT:
            for _ in range(4):
                seq = self.c.begin(runner.JOB,token,task["id"])
                self.c.receipt(runner.JOB,token,task["id"],seq,"INVALID",{"error":"synthetic"})
        with self.assertRaisesRegex(sqlite3.IntegrityError,"experiment inference limit"):
            self.c.begin(runner.JOB,token,"unauthorized_unit")
        self.assertEqual(len(self.c.receipts()),12)
        with self.assertRaisesRegex(ValueError,"verified recovery"):
            self.c.complete(runner.JOB,token,"SUCCEEDED")
        self.assertEqual(next(row for row in self.c.status()["jobs"] if row["stage"]=="qa")["status"],"BLOCKED")
