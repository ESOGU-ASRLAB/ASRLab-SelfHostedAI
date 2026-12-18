"""Trusted tests for the three proposed semantic units."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).parent / "app"
sys.path.insert(0, str(ROOT))
from framework.schema_loader import Schema
from framework.transactions import transaction
import database

SCHEMA_SHA = "5dd1151be6e01437890180c5b8b39200bbdbad51d06a1774c854f6f055881fca"
STAMP = "2026-01-01T00:00:00.000000Z"


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "pilot.sqlite3"
        Schema.from_bytes((ROOT / "DATABASE_SCHEMA.sql").read_bytes(), SCHEMA_SHA).initialize(
            self.path, connection_factory=database.connect)

    def fixture(self, db, name, *, status="ACTIVE", description="", deleted=None):
        return db.execute("INSERT INTO equipment(name,description,status,created_at,updated_at,status_changed_at,deleted_at) "
                          "VALUES(?,?,?,?,?,?,?)", (name,description,status,STAMP,STAMP,STAMP,deleted)).lastrowid

    def test_register(self):
        from create_unit import create
        fields = {"name": "Fixture's pump", "description": "Synthetic", "status": "ACTIVE"}
        with closing(database.connect(self.path)) as db, transaction(db, write=True):
            one = create(db, fields, STAMP)
            two = create(db, fields, STAMP)
            self.assertTrue(db.in_transaction)
            self.assertNotEqual(one["id"], two["id"])
            self.assertEqual(one, {"id": one["id"], **fields, "created_at": STAMP, "updated_at": STAMP,
                                   "status_changed_at": STAMP, "deleted_at": None})
            with self.assertRaises(sqlite3.IntegrityError):
                create(db, {**fields,"status":"INVALID"}, STAMP)
            self.assertEqual(db.execute("SELECT count(*) FROM equipment").fetchone()[0], 2)

    def test_history_append(self):
        from maintenance_unit import append_history
        from equipment import Missing
        fields = {"maintenance_date": "2026-01-01", "description": "Routine", "type": "Inspection", "result": "Pass"}
        with closing(database.connect(self.path)) as db, transaction(db, write=True):
            parent = self.fixture(db, "Fixture", status="DECOMMISSIONED")
            deleted = self.fixture(db, "Deleted", deleted=STAMP)
            first = append_history(db, parent, fields, STAMP)
            second = append_history(db, parent, {**fields,"result":"Second"}, STAMP)
            self.assertTrue(db.in_transaction)
            self.assertNotEqual(first["id"], second["id"])
            self.assertEqual(first, {"id": first["id"], "equipment_id": parent, "created_at": STAMP, **fields})
            for eid in (deleted, 999):
                with self.assertRaises(Missing):
                    append_history(db, eid, fields, STAMP)
            self.assertEqual(db.execute("SELECT count(*) FROM maintenance WHERE equipment_id=?", (parent,)).fetchone()[0], 2)

    def test_search(self):
        from search_unit import search
        with closing(database.connect(self.path)) as db, transaction(db, write=True):
            first = self.fixture(db, "Straße_%")
            second = self.fixture(db, "Otherwise", description="STRASSE_%", status="DECOMMISSIONED")
            third = self.fixture(db, "StraßeXY")
            self.fixture(db, "strasse_%", deleted=STAMP)
            self.assertEqual([row["id"] for row in search(db, "straße_%", None)], [second, first])
            self.assertEqual([row["id"] for row in search(db, "straße_%", "DECOMMISSIONED")], [second])
            self.assertEqual([row["id"] for row in search(db, "", None)], [third, second, first])
            self.assertTrue(all(isinstance(row, dict) for row in search(db, "", None)))
