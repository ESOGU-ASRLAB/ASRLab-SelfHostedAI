"""Test the composite rather than awarding standalone model qualification."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

APP = Path(__file__).parent / "app"
sys.path.insert(0, str(APP))
from create_unit import create
from database import connect, now
from equipment import Missing, listing
from framework.database import verify_integrity
from framework.schema_loader import Schema
from framework.transactions import transaction
from maintenance_unit import append_history
from search_unit import search

SCHEMA_SHA = "5dd1151be6e01437890180c5b8b39200bbdbad51d06a1774c854f6f055881fca"


class IntegrationAcceptance(unittest.TestCase):
    def test_initialization_writes_search_rollback_and_restart(self):
        schema = Schema.from_bytes((APP / "DATABASE_SCHEMA.sql").read_bytes(), SCHEMA_SHA)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pilot.sqlite3"
            self.assertTrue(schema.initialize(path, connection_factory=connect))
            stamp = now()
            self.assertRegex(stamp, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")
            fields = {"maintenance_date": "2026-01-01", "description": "Check", "type": "Routine", "result": "Pass"}
            with closing(connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
                self.assertIs(db.row_factory, sqlite3.Row)
                with transaction(db, write=True):
                    item = create(db, {"name": "Straße_%", "description": "", "status": "DECOMMISSIONED"}, stamp)
                    history = append_history(db, item["id"], fields, stamp)
                    self.assertEqual(search(db, "STRASSE_%", "DECOMMISSIONED"), [item])
                    self.assertTrue(db.in_transaction)
                with self.assertRaises(Missing):
                    with transaction(db, write=True):
                        extra = create(db, {"name": "Rollback", "description": "", "status": "ACTIVE"}, stamp)
                        append_history(db, extra["id"], fields, stamp)
                        append_history(db, extra["id"] + 100, fields, stamp)
                self.assertEqual(search(db, "", None), [item])
                self.assertEqual([dict(row) for row in db.execute("SELECT * FROM maintenance")], [history])
                verify_integrity(db)
            self.assertFalse(schema.initialize(path, connection_factory=connect))
            self.assertEqual(listing(path, "strasse_%"), [item])
            with closing(connect(path)) as db:
                self.assertEqual([dict(row) for row in db.execute("SELECT * FROM maintenance")], [history])
                verify_integrity(db)
