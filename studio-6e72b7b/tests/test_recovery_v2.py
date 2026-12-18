"""Regression fixtures for the r2 methodology and durable budgets."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from generators.packages import encoded
from orchestrator.controller import Controller, digest
from orchestrator.recovery_plan import task_list
from orchestrator import recovery_v2 as r2
from validators.recovery_normalization import normalize

TASK = next(t for t in task_list() if t["id"] == "connect")
SAMPLE = ("def connect(path):\n    import sqlite3\n    db = sqlite3.connect(path)\n"
          '    db.execute("PRAGMA foreign_keys=ON")\n    db.execute("PRAGMA synchronous=FULL")\n'
          "    db.row_factory = sqlite3.Row\n    return db\n")


class NormalizationTests(unittest.TestCase):
    def test_permitted_import_and_source_provenance(self):
        raw = "```python\r\n" + SAMPLE.replace("\n", "  \r\n") + "```\n"
        result = normalize(raw, TASK, permit_duplicate=True)
        self.assertIn("    import sqlite3", raw)
        self.assertNotIn("    import sqlite3", result.text)
        self.assertEqual(result.scaffold, "import sqlite3\n\ndef connect(path):\n")
        for event in ("remove_single_markdown_fence", "normalize_python_line_endings",
                      "remove_exact_leading_function_local_stdlib_import_sqlite3",
                      "normalize_ast_equivalent_trailing_whitespace"):
            self.assertIn(event, result.transformations)

    def test_no_concealment_of_forbidden_operations(self):
        for mutation in ("import os", "import sqlite3 as sql", "import sqlite3, os",
                         "import sqlite3; eval('2+2')", "import sqlite3\n    import os",
                         "import sqlite3\n    eval('2+2')", "import sqlite3\n    sqlite3 = None"):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                normalize(SAMPLE.replace("import sqlite3", mutation, 1), TASK, permit_duplicate=True)

    def test_no_undeclared_import(self):
        with self.assertRaisesRegex(ValueError, "imports"):
            normalize(SAMPLE, {**TASK, "imports":[]}, permit_duplicate=True)

    def test_behavior_defect_is_unmodified(self):
        missing = SAMPLE.replace("    db.row_factory = sqlite3.Row\n", "")
        result = normalize(missing, TASK, permit_duplicate=True)
        self.assertNotIn("row_factory", result.text)

    def test_body_and_exact_scaffold(self):
        body = "db = sqlite3.connect(path)\nreturn db"
        result = normalize(body, TASK, response="body")
        self.assertEqual(result.text, "def connect(path):\n    db = sqlite3.connect(path)\n    return db\n")
        self.assertEqual(result.scaffold, "import sqlite3\n\ndef connect(path):\n")
        self.assertIn("compose_body_with_contract_signature", result.transformations)

    def test_non_whitespace_string_content_preserved(self):
        source = 'def connect(path):\n    return """a  \nb"""\n'
        self.assertEqual(normalize(source,TASK).text, source)
        self.assertRaisesRegex(ValueError, "single-line strings", normalize, 'return """a\nb"""', TASK, response="body")


class ControlTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

        class Fixture(Controller):
            def _implementation_authorized(self, db, project):
                return r2.ARCHITECTURE

            def _approved(self, db, project, kind):
                return r2.REQUIREMENTS

        self.c = Fixture(self.root/"state.sqlite3")
        self.c.initialize(r2.PROJECT, "Fixture")
        with self.c.connection() as db:
            db.executescript(r2.SCHEMA)
        with self.c.transaction() as db:
            db.execute("UPDATE jobs SET status='READY' WHERE stage='implementation'")
        job, token = self.c.claim(r2.PROJECT, "implementation")
        self.c.complete(job, token, "FAILED")
        self.sha = "a"*64
        self.items = {}
        self.items["r1"] = self.c.prepare_recovery(r2.PROJECT, "phase12-r1", r2.ARCHITECTURE, r2.REQUIREMENTS, "b"*64, "f"*64)
        self.c.authorize_recovery(r2.PROJECT, self.items["r1"], "b"*64, "Fixture reviewer")
        old_job, token = self.c.claim(r2.PROJECT, "implementation_recovery/phase12-r1")
        for index in range(4):
            seq = self.c.begin(old_job,token,"connect",repair=index==1)
            self.c.receipt(old_job,token,"connect",seq,"INVALID",{"error":"Fixture"})
        self.c.complete(old_job,token,"FAILED")
        self.history = self.c.receipts()
        self.items["r2"] = self.c.prepare_recovery(r2.PROJECT,r2.REVISION,r2.ARCHITECTURE,r2.REQUIREMENTS,self.sha,"e"*64)
        with self.c.transaction() as db:
            db.execute("INSERT INTO recovery_budget_limits VALUES(?,?)",(r2.PROJECT,5))
            db.execute("INSERT INTO recovery_v2_links VALUES(?,?,?)",(r2.JOB,old_job,self.sha))
        self.engine = r2.Recovery.__new__(r2.Recovery)
        self.engine.c = self.c
        self.engine.contract = {"schema_sql":"", "columns":{}}
        self.engine.tasks = [TASK]
        self.engine.numbered = {"connect":TASK}

    def start(self):
        self.c.authorize_recovery(r2.PROJECT,r2.JOB,self.sha,"Fixture reviewer")
        return self.c.claim(r2.PROJECT,r2.STAGE)[1]

    def test_lifetime_and_overall_budget(self):
        token = self.start()
        with self.assertRaisesRegex(sqlite3.IntegrityError,"lifetime"):
            self.c.begin(r2.JOB, token, "connect")
        seq = self.c.begin(r2.JOB, token, "new_unit")
        self.c.receipt(r2.JOB,token,"new_unit",seq,"INVALID",{"error":"fixture"})
        with self.assertRaisesRegex(sqlite3.IntegrityError,"Overall"):
            self.c.begin(r2.JOB, token, "third_unit")
        self.assertEqual(self.c.receipts()[:4],self.history)

    def test_explicit_authority_before_recovery(self):
        with self.assertRaisesRegex(ValueError,"Separate exact-plan"):
            self.engine.require(self.sha)

    def test_reused_checkpoint_leaves_predecessor_unchanged(self):
        token = self.start()
        task = next(t for t in task_list() if t["id"] == "invalid")
        value = {"code":"class Invalid(ValueError):\n    pass\n"}
        evidence = {"kind":"historical_checkpoint","job":self.items["r1"],"checkpoint_sha256":"c"*64}
        self.engine.record_reuse(token, task, self.sha, value, evidence)
        self.engine.record_reuse(token, task, self.sha, value, evidence)
        with self.c.connection() as db:
            saved = db.execute("SELECT payload FROM checkpoints WHERE job=? AND batch='invalid'",(r2.JOB,)).fetchone()
        self.assertEqual(r2.unpack(saved["payload"])["provenance"],evidence)
        self.assertEqual(self.c.receipts(),self.history)

    def test_historical_candidate_revalidation_adds_no_inference(self):
        token=self.start()
        evidence=self.root/"evidence"
        folder=evidence/"preflight"
        folder.mkdir(parents=True)
        candidate=normalize(SAMPLE,TASK,permit_duplicate=True).text.encode()
        (folder/"normalized.py.txt").write_bytes(candidate)
        (folder/"CANDIDATE_PROVENANCE.json").write_bytes(encoded({"fixture":True}))
        def fixture(files, tests, method, exec_token, log):
            self.assertIn(b"import sqlite3", files["database.py"])
            self.assertEqual(method,"TaskTests.test_connect")
            log.parent.mkdir(parents=True)
            log.write_text("Fixture only\n")
            return {"exit_code":0,"log_sha256":digest(log.read_bytes())}
        with patch.multiple(r2,ROOT=self.root,EVIDENCE=evidence):
            evidence_record=self.engine.recover_connect(token,self.sha,digest(candidate),{"fixture":True},run=fixture)
            self.assertEqual(evidence_record["new_model_calls"],0)
            accepted=self.engine.verified(token,self.sha)["connect"]
        self.assertEqual(accepted["provenance"]["kind"],"deterministic_revalidation")
        self.assertEqual(self.c.receipts(),self.history)
        self.assertEqual(sum(attempt["job"]==r2.JOB for attempt in self.c.status()["job_attempts"]),0)


if __name__ == "__main__":
    unittest.main()
