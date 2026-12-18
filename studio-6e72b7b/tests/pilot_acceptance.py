"""Independent Codex-authored tests for the synthetic equipment pilot."""
from contextlib import closing
import csv
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import database
import equipment
import history
import http_api
import inventory
import validation


class PilotAcceptance(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "equipment.db"
        database.initialize(self.path)

    def add(self, name="Pump", **kwargs):
        return equipment.create(self.path, {"name": name, **kwargs})

    def test_FR_001_registration(self):
        first = self.add()
        second = self.add()
        self.assertLess(first["id"], second["id"])
        self.assertEqual(first["status"], "ACTIVE")
        self.assertEqual(equipment.get(self.path, first["id"]), first)

    def test_FR_002_invalid_fields(self):
        item = self.add()
        for body in ({"name": " "}, {"name": "x"*121}, {"description": "x"*2001},
                     {"status": "invalid"}, {"name": False}, {"id": 17}, {}):
            with self.subTest(body=str(body)[:25]), self.assertRaises(validation.Invalid):
                equipment.update(self.path, item["id"], body)
        self.assertEqual(equipment.get(self.path, item["id"]), item)

    def test_FR_003_all_statuses_listing(self):
        ids = [self.add(state, status=state)["id"] for state in ("ACTIVE", "MAINTENANCE", "DECOMMISSIONED")]
        removed = self.add()
        equipment.delete(self.path, removed["id"], True)
        self.assertEqual([e["id"] for e in equipment.listing(self.path)], ids[::-1])

    def test_FR_004_literal_unicode_filter(self):
        name = self.add("Straße_%")
        description = self.add("Other", description="STRASSE_%", status="DECOMMISSIONED")
        self.add("StraßeXY")
        deleted = self.add("strasse_%")
        equipment.delete(self.path, deleted["id"], True)
        self.assertEqual([r["id"] for r in equipment.listing(self.path, "straße_%")], [description["id"], name["id"]])
        self.assertEqual([r["id"] for r in equipment.listing(self.path, "straße_%", "DECOMMISSIONED")], [description["id"]])

    def test_FR_005_patch_and_timestamps(self):
        before = self.add(description="fixture")
        with patch.object(equipment, "now", return_value="2099-01-01T00:00:00Z"):
            after = equipment.update(self.path, before["id"], {"name": "Drill"})
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["description"], before["description"])
        self.assertEqual(after["created_at"], before["created_at"])
        self.assertEqual(after["status_changed_at"], before["status_changed_at"])
        self.assertEqual(after["updated_at"], "2099-01-01T00:00:00Z")

    def test_FR_006_confirmation_soft_delete_and_history(self):
        item = self.add(status="DECOMMISSIONED")
        eid = item["id"]
        line = history.add_history(self.path, eid, {"maintenance_date": "2020-01-01", "description": "Done",
                                                   "type": "Inspection", "result": "Clear"})
        with self.assertRaises(validation.Invalid):
            equipment.delete(self.path, eid, 1)
        self.assertEqual(equipment.get(self.path, eid), item)
        equipment.delete(self.path, eid, True)
        self.assertEqual(equipment.listing(self.path), [])
        self.assertEqual(history.list_history(self.path, eid), [line])
        with closing(database.connect(self.path)) as db:
            status, deleted = db.execute("SELECT status,deleted_at FROM equipment WHERE id=?", (eid,)).fetchone()
            self.assertEqual(status, "DECOMMISSIONED")
            self.assertTrue(deleted)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM equipment WHERE id=?", (eid,))

    def test_FR_007_status_transitions(self):
        before = self.add()
        with patch.object(equipment, "now", return_value="2099-01-01T00:00:00Z"):
            after = equipment.update(self.path, before["id"], {"status": "MAINTENANCE"})
        with patch.object(equipment, "now", return_value="2099-01-02T00:00:00Z"):
            same = equipment.update(self.path, before["id"], {"status": "MAINTENANCE"})
        self.assertNotEqual(after["status_changed_at"], before["status_changed_at"])
        self.assertEqual(same["status_changed_at"], after["status_changed_at"])

    def test_FR_008_append_and_order(self):
        eid = self.add()["id"]
        body = {"maintenance_date": "2020-02-01", "description": "Fixture", "type": "Log", "result": "Fine"}
        newest = history.add_history(self.path, eid, body)
        first = history.add_history(self.path, eid, {**body, "maintenance_date": "2020-01-01"})
        self.assertEqual(history.list_history(self.path, eid), [first, newest])
        with self.assertRaises(validation.Invalid):
            history.add_history(self.path, eid, {**body, "maintenance_date": "2020-02-30"})

    def test_FR_009_csv_values(self):
        self.add("Unit, A", description='Café "quoted"\nsecond line')
        self.add("=1+1", description="  －11")
        hidden = self.add("Hidden")
        equipment.delete(self.path, hidden["id"], True)
        rows = list(csv.reader(io.StringIO(inventory.export(self.path).decode("utf-8"))))
        self.assertEqual(rows[0], ["id", "name", "description", "status"])
        self.assertEqual([row[1:3] for row in rows[1:]],
                         [["'=1+1", "'  －11"], ["Unit, A", 'Café "quoted"\nsecond line']])

    def test_FR_010_dashboard_zero_and_excluded(self):
        self.add()
        gone = self.add("removed", status="MAINTENANCE")
        equipment.delete(self.path, gone["id"], True)
        self.assertEqual(inventory.stats(self.path),
                         {"total_non_deleted": 1, "counts_by_status": {"ACTIVE": 1, "MAINTENANCE": 0,
                                                    "DECOMMISSIONED": 0}, "maintenance_count": 0})

    def test_FR_011_persistent_reopen(self):
        item = self.add()
        database.initialize(self.path)
        self.assertEqual(equipment.get(self.path, item["id"]), item)
        with closing(database.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)

    def server(self):
        srv = http_api.make_server(self.path, port=0)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        connection = HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
        self.addCleanup(connection.close)
        return connection

    def test_FR_012_safe_error_and_rollback(self):
        conn = self.server()
        with closing(database.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fixture_failure BEFORE INSERT ON equipment "
                       "BEGIN SELECT RAISE(ABORT, 'PRIVATE_FIXTURE'); END")
        conn.request("POST", "/api/equipment", '{"name":"Pump"}', {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        self.assertEqual(response.status, 500)
        self.assertIn("error", json.loads(raw))
        self.assertNotIn(b"PRIVATE_FIXTURE", raw)
        self.assertEqual(equipment.listing(self.path), [])

    def test_NFR_002_loopback_and_same_origin(self):
        conn = self.server()
        self.assertEqual(conn.host, "127.0.0.1")
        for headers in ({"Host": "fixture.invalid"}, {"Origin": "http://fixture.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Content-Type": "text/plain"}):
            conn.request("POST", "/api/equipment", '{"name":"Pump"}', {"Content-Type":"application/json", **headers})
            response = conn.getresponse()
            response.read()
            self.assertGreaterEqual(response.status, 400)
        conn.request("GET", "/api/equipment")
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read()), [])
        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))

    def test_NFR_003_verified_backup_restore(self):
        item = self.add()
        with closing(database.connect(self.path)) as db:
            db.execute("INSERT INTO equipment(name,created_at,updated_at,status_changed_at) VALUES('Lost','t','t','t')")
        snapshot = self.root / "backup.db"
        restored = self.root / "restored.db"
        database.snapshot(self.path, snapshot)
        database.restore(snapshot, restored)
        self.assertEqual(equipment.listing(restored), [item])
        with closing(database.connect(restored)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall()[0][0], "ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())


if __name__ == "__main__":
    unittest.main(verbosity=2)
