import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from generators.packages import architecture_contract
from orchestrator.controller import Controller, digest
from orchestrator.pipeline import stage_run
from orchestrator.ported.workflow import REVISIONS
from validators.structured import ARCHITECTURE_GROUPS, REQUIREMENT_GROUPS, FIELDS
from validators.structured import validate


def requirements_fixture(prompt, attempt):
    ids = REQUIREMENT_GROUPS[attempt.parent.name]
    items = [{"id": rid, **dict(zip(FIELDS["requirements"][1:], REVISIONS[rid]))} for rid in ids]
    for item in items:
        if item["id"] == "FR-004":
            item["then"] = "Match name OR description AND exact status, excluding deleted records."
        if item["id"] == "FR-009":
            item["then"] += " Verify the apostrophe transformation in the supported spreadsheet import mode."
        if item["id"] == "NFR-006":
            item["given"] += " Use an image pinned by digest."
    return json.dumps(items), {"fixture": True}


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.stage = tempfile.TemporaryDirectory()
        self.addCleanup(self.stage.cleanup)
        self.root = Path(self.stage.name)
        self.controller = Controller(self.root / "controller.sqlite3")
        self.controller.initialize("pilot", "Pilot")

    def test_one_claim_across_connections(self):
        outcomes = []
        barrier = threading.Barrier(2)
        def worker():
            barrier.wait()
            try:
                outcomes.append(self.controller.claim("pilot", "requirements_generation"))
            except ValueError:
                outcomes.append(None)
        tasks = [threading.Thread(target=worker) for _ in range(2)]
        for task in tasks:
            task.start()
        for task in tasks:
            task.join()
        self.assertEqual(sum(bool(item) for item in outcomes), 1)

    def test_uncertain_and_historical_attempt_budget(self):
        job, token = self.controller.claim("pilot", "requirements_generation")
        seq = self.controller.begin(job, token, "a")
        self.controller.receipt(job, token, "a", seq, "UNCERTAIN", {"timeout": True})
        with self.assertRaises(ValueError):
            self.controller.claim("pilot", "requirements_generation")
        self.controller.reconcile(job, token, "Operator confirmed process ended", resume=True)
        _, fresh = self.controller.claim("pilot", "requirements_generation")
        with self.assertRaises(ValueError):
            self.controller.begin(job, token, "a")
        for _ in range(3):
            seq = self.controller.begin(job, fresh, "a")
            self.controller.receipt(job, fresh, "a", seq, "INVALID", {})
        with self.assertRaises(ValueError):
            self.controller.begin(job, fresh, "a")

    def test_checkpoint_integrity_and_repair_budget(self):
        job, token = self.controller.claim("pilot", "requirements_generation")
        seq = self.controller.begin(job, token, "a")
        self.controller.receipt(job, token, "a", seq, "INVALID", {})
        seq = self.controller.begin(job, token, "a", repair=True)
        self.controller.receipt(job, token, "a", seq, "INVALID", {})
        with self.assertRaises(ValueError):
            self.controller.begin(job, token, "a", repair=True)
        seq = self.controller.begin(job, token, "a")
        self.controller.receipt(job, token, "a", seq, "VALID", {}, payload=b"[]", baseline="one")
        self.assertEqual(self.controller.checkpoint(job, "a", "one"), b"[]")
        with self.assertRaises(ValueError):
            self.controller.checkpoint(job, "a", "two")

    def test_requirements_pipeline_approval_and_tampering(self):
        packet = stage_run(self.controller, self.root, "pilot", "requirements", requirements_fixture)
        manifest = Path(packet["path"]).parent / "SOURCE_MANIFEST.json"
        self.assertEqual(len(json.loads(manifest.read_text())["files"]), 5)
        with self.assertRaises(ValueError):
            self.controller.release("pilot", "architecture_generation", "requirements_approval")
        with self.assertRaises(ValueError):
            self.controller.approve("pilot", "requirements", 1, "0"*64, "Test fixture reviewer", "APPROVE", True)
        self.controller.approve("pilot", "requirements", 1, packet["sha256"],
                                "Test fixture reviewer", "APPROVE", True)
        self.controller.release("pilot", "architecture_generation", "requirements_approval")
        Path(packet["path"]).write_text("changed")
        with self.assertRaises(ValueError):
            self.controller.claim("pilot", "architecture_generation")

    def test_architecture_pipeline_repair_and_review_package(self):
        packet = stage_run(self.controller, self.root, "pilot", "requirements", requirements_fixture)
        self.controller.approve("pilot", "requirements", 1, packet["sha256"],
                                "Test fixture reviewer", "APPROVE", True)
        self.controller.release("pilot", "architecture_generation", "requirements_approval")
        proposals = architecture_contract()["proposals"]

        def call(prompt, attempt):
            group = attempt.parent.name
            items = [{"id": rid, "component": "Fixture", "design": proposals[rid][0],
                      "verification": proposals[rid][1], "open_questions": "Review pending"}
                     for rid in ARCHITECTURE_GROUPS[group]]
            if (group, attempt.name) == ("queries", "01"):
                items[0]["open_questions"] = None
            if (group, attempt.name) == ("queries", "02"):
                self.assertIn("Correct a validation failure", prompt.read_text())
            return json.dumps(items), {"fixture": True}

        revised = stage_run(self.controller, self.root, "pilot", "architecture", call)
        review = Path(revised["path"])
        draft = review.parent.parent / "ARCHITECTURE_DRAFT.json"
        payload = json.loads(review.read_text())
        self.assertEqual(payload["original_sha256"], digest(draft.read_bytes()))
        self.assertEqual(payload["requirements_sha256"], packet["sha256"])
        self.assertEqual(len(payload["designs"]), 18)
        self.assertEqual(revised["approval"], "PENDING")
        attempts = self.controller.status()["job_attempts"]
        self.assertEqual([(row["kind"], row["state"]) for row in attempts if row["batch"] == "queries"],
                         [("initial", "INVALID"), ("repair", "VALID")])
        with self.assertRaises(ValueError):
            self.controller.release("pilot", "implementation", "architecture_approval")
        attachment = review.parent / "API_CONTRACT.json"
        valid_attachment = attachment.read_bytes()
        attachment.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "attachment changed"):
            self.controller.approve("pilot", "architecture", 1, revised["sha256"],
                                    "Test fixture reviewer", "APPROVE", True)
        attachment.write_bytes(valid_attachment)
        self.controller.approve("pilot", "architecture", 1, revised["sha256"],
                                "Test fixture reviewer", "APPROVE", True)
        with self.assertRaisesRegex(ValueError, "no implementation"):
            self.controller.release("pilot", "implementation", "architecture_approval")
        with self.assertRaisesRegex(ValueError, "must match"):
            self.controller.authorize_implementation("pilot", 2, revised["sha256"], "Fixture operator")
        self.controller.authorize_implementation("pilot", 1, revised["sha256"], "Fixture operator")
        self.controller.release("pilot", "implementation", "architecture_approval")
        with self.assertRaisesRegex(ValueError, "Prerequisite stage"):
            self.controller.release("pilot", "qa", "implementation")
        self.controller.claim("pilot", "implementation")

    def test_unique_keys_null_and_wrong_id(self):
        for value in ('[{"id":"FR-001","id":"FR-001"}]', '[null]', '[]'):
            with self.assertRaises(ValueError):
                validate(value, "requirements", ["FR-001"])

    def test_contract_schema_and_wal_backup(self):
        src = sqlite3.connect(self.root / "schema-check.sqlite3")
        dest = sqlite3.connect(":memory:")
        self.addCleanup(src.close)
        self.addCleanup(dest.close)
        self.assertEqual(src.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        src.execute("PRAGMA foreign_keys=ON")
        src.executescript(architecture_contract()["schema_sql"])
        src.execute("INSERT INTO equipment(name,created_at,updated_at,status_changed_at) VALUES('Demo','t','t','t')")
        src.execute("INSERT INTO maintenance(equipment_id,maintenance_date,created_at,description,type,result) "
                    "VALUES(1,'2026-12-02','t','Demo','Routine','Clear')")
        src.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            src.execute("DELETE FROM equipment WHERE id=1")
        src.rollback()
        src.execute("UPDATE equipment SET deleted_at='t' WHERE id=1")
        src.commit()
        src.backup(dest)
        self.assertEqual(dest.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(dest.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(dest.execute("SELECT equipment_id FROM maintenance").fetchall(), [(1,)])


if __name__ == "__main__":
    unittest.main()
