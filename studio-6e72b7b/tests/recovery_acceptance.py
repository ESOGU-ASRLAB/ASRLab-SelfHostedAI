"""Trusted isolated fixtures. Run one named test against its candidate and verified dependencies."""
from contextlib import closing
import csv
import importlib
import io
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.client import HTTPConnection
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parent / "app"


def load(name):
    if str(SOURCE) not in sys.path:
        sys.path.insert(0, str(SOURCE))
    return importlib.import_module(name)


class TaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "fixture.sqlite3"
        self.schema = (SOURCE / "DATABASE_SCHEMA.sql").read_text()

    def fixture(self):
        with closing(self.connection()) as db, db:
            db.executescript(self.schema)
        return self.path

    def connection(self):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def seed(self, name="Pump", desc="", status="ACTIVE", deleted=None):
        with self.connection() as db:
            return db.execute("INSERT INTO equipment(name,description,status,created_at,updated_at,status_changed_at,deleted_at) "
                              "VALUES(?,?,?,'t','t','t',?)", (name, desc, status, deleted)).lastrowid

    def seed_history(self, eid, day="2020-01-01"):
        with self.connection() as db:
            return db.execute("INSERT INTO maintenance(equipment_id,maintenance_date,created_at,description,type,result) "
                              "VALUES(?,?,'t','Synthetic','Routine','Clear')", (eid, day)).lastrowid

    def maintenance(self, day="2020-01-01"):
        return {"maintenance_date": day, "description": "Synthetic", "type": "Routine", "result": "Clear"}

    def test_invalid(self):
        self.assertTrue(issubclass(load("validation").Invalid, ValueError))

    def test_missing(self):
        self.assertTrue(issubclass(load("equipment").Missing, LookupError))

    def test_utc_now(self):
        value = load("database").now()
        self.assertTrue(value.endswith("Z"))
        self.assertIsNotNone(datetime.fromisoformat(value[:-1] + "+00:00").tzinfo)

    def test_connect(self):
        with closing(load("database").connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT 1 AS x").fetchone()["x"], 1)

    def test_initialize(self):
        mod = load("database")
        mod.initialize(self.path)
        self.seed()
        mod.initialize(self.path)
        with self.connection() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("SELECT count(*) FROM equipment").fetchone()[0], 1)
            self.assertTrue(db.execute("PRAGMA table_info(maintenance)").fetchall())

    def test_backup(self):
        self.fixture()
        eid = self.seed()
        self.seed_history(eid)
        other = self.root / "backup.sqlite3"
        load("database").snapshot(self.path, other)
        with closing(sqlite3.connect(other)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT equipment_id FROM maintenance").fetchone()[0], eid)
        with self.assertRaises(FileExistsError):
            load("database").snapshot(self.path, other)
        with self.assertRaises(FileNotFoundError):
            load("database").snapshot(self.root / "missing.sqlite3", self.root / "new.sqlite3")

    def test_restore(self):
        self.fixture()
        eid = self.seed()
        self.seed_history(eid)
        db = self.connection()
        db.execute("INSERT INTO equipment(name,created_at,updated_at,status_changed_at) VALUES('Uncommitted','t','t','t')")
        other = self.root / "restore.sqlite3"
        load("database").restore(self.path, other)
        db.rollback()
        with closing(sqlite3.connect(other)) as restored:
            self.assertEqual(restored.execute("SELECT name FROM equipment").fetchall(), [("Pump",)])
            self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(restored.execute("SELECT equipment_id FROM maintenance").fetchall(), [(eid,)])

    def test_state(self):
        mod = load("validation")
        self.assertEqual(mod.status("DECOMMISSIONED"), "DECOMMISSIONED")
        for value in ([], True, "active", "", None):
            with self.assertRaises(mod.Invalid):
                mod.status(value)

    def test_equipment_input(self):
        mod = load("validation")
        self.assertEqual(mod.equipment({"name": " X "}), {"name": "X", "description": "", "status": "ACTIVE"})
        self.assertEqual(mod.equipment({"description": " note "}, True), {"description": " note "})
        self.assertEqual(mod.equipment({"name": "X" * 120})["name"], "X" * 120)
        for value in ({}, {"name": " "}, {"name": "x" * 121}, {"name": True},
                      {"description": "x"*2001}, {"status": "OTHER"}, {"id": 1}):
            with self.assertRaises(mod.Invalid):
                mod.equipment(value, partial=True)

    def test_maintenance_input(self):
        mod = load("validation")
        body = self.maintenance()
        self.assertEqual(mod.maintenance({**body, "type": " X "})["type"], "X")
        self.assertEqual(mod.maintenance({**body, "type": "T"*120})["type"], "T"*120)
        for update in ({"type": "T"*121}, {"result": False}, {"extra": "z"},
                       {"maintenance_date": "2099-01-01"}, {"maintenance_date": "2020-2-30"},
                       {"maintenance_date": "20200101"}, {"description": " "}):
            with self.assertRaises(mod.Invalid):
                mod.maintenance({**body, **update})

    def test_equipment_lookup(self):
        self.fixture()
        mod = load("equipment")
        active = self.seed(status="DECOMMISSIONED")
        hidden = self.seed(deleted="t")
        db = self.connection()
        self.assertEqual(mod.find(db, active)["status"], "DECOMMISSIONED")
        self.assertEqual(mod.find(db, hidden, True)["deleted_at"], "t")
        for key in (hidden, 999):
            with self.assertRaises(mod.Missing):
                mod.find(db, key)

    def test_register(self):
        self.fixture()
        mod = load("equipment")
        first = mod.create(self.path, {"name": " X "})
        second = mod.create(self.path, {"name": "X"})
        self.assertEqual((first["name"], first["status"]), ("X", "ACTIVE"))
        self.assertLess(first["id"], second["id"])
        self.assertEqual(first["created_at"], first["status_changed_at"])

    def test_equipment_get(self):
        self.fixture()
        mod = load("equipment")
        active, deleted = self.seed(status="DECOMMISSIONED"), self.seed(deleted="t")
        self.assertEqual(mod.get(self.path, active)["id"], active)
        with self.assertRaises(mod.Missing):
            mod.get(self.path, deleted)

    def test_equipment_patch(self):
        self.fixture()
        mod = load("equipment")
        eid = self.seed(desc="keep")
        before = dict(self.connection().execute("SELECT * FROM equipment").fetchone())
        after = mod.update(self.path, eid, {"name": "New"})
        self.assertEqual((after["id"], after["description"], after["created_at"]), (eid, "keep", before["created_at"]))
        self.assertEqual(after["status_changed_at"], before["status_changed_at"])
        self.assertNotEqual(after["updated_at"], before["updated_at"])
        changed = mod.update(self.path, eid, {"status": "MAINTENANCE"})
        same = mod.update(self.path, eid, {"status": "MAINTENANCE"})
        self.assertEqual(changed["status_changed_at"], same["status_changed_at"])
        with self.connection() as db:
            db.execute("CREATE TRIGGER fixture BEFORE UPDATE ON equipment BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            mod.update(self.path, eid, {"name": "Rollback"})
        self.assertEqual(self.connection().execute("SELECT name FROM equipment").fetchone()[0], "New")

    def test_equipment_delete(self):
        self.fixture()
        mod = load("equipment")
        eid = self.seed(status="DECOMMISSIONED")
        self.seed_history(eid)
        with self.assertRaises(load("validation").Invalid):
            mod.delete(self.path, eid, 1)
        self.assertIsNone(self.connection().execute("SELECT deleted_at FROM equipment").fetchone()[0])
        mod.delete(self.path, eid, True)
        db = self.connection()
        row = db.execute("SELECT deleted_at,status FROM equipment").fetchone()
        self.assertTrue(row["deleted_at"])
        self.assertEqual(row["status"], "DECOMMISSIONED")
        self.assertEqual(db.execute("SELECT equipment_id FROM maintenance").fetchone()[0], eid)
        with self.assertRaises(mod.Missing):
            mod.delete(self.path, eid, True)

    def test_search(self):
        self.fixture()
        mod = load("equipment")
        name = self.seed("Straße_%")
        desc = self.seed("Other", "STRASSE_%", "DECOMMISSIONED")
        alt = self.seed("StraßeXY")
        self.seed("STRASSE_%", deleted="t")
        self.assertEqual([x["id"] for x in mod.listing(self.path, "straße_%")], [desc, name])
        self.assertEqual([x["id"] for x in mod.listing(self.path, "straße_%", "DECOMMISSIONED")], [desc])
        self.assertEqual([x["id"] for x in mod.listing(self.path)], [alt, desc, name])

    def test_history_rows(self):
        self.fixture()
        eid = self.seed()
        other = self.seed()
        later = self.seed_history(eid, "2020-02-01")
        first = self.seed_history(eid)
        tie = self.seed_history(eid)
        self.seed_history(other)
        rows = load("history").maintenance_rows(self.connection(), eid)
        self.assertEqual([x["id"] for x in rows], [first, tie, later])
        self.assertEqual(set(rows[0]), {"id","equipment_id","created_at","maintenance_date","description","type","result"})

    def test_history_insert(self):
        self.fixture()
        eid = self.seed()
        mod = load("history")
        db = self.connection()
        saved = mod.insert_maintenance(db, eid, self.maintenance(), "fixture-time")
        self.assertEqual((saved["equipment_id"], saved["created_at"]), (eid, "fixture-time"))
        db.rollback()
        self.assertEqual(db.execute("SELECT count(*) FROM maintenance").fetchone()[0], 0)
        with self.assertRaises(sqlite3.IntegrityError):
            mod.insert_maintenance(db, 999, self.maintenance(), "fixture-time")

    def test_history_read(self):
        self.fixture()
        eid = self.seed(deleted="t")
        expected = self.seed_history(eid)
        mod = load("history")
        self.assertEqual([x["id"] for x in mod.list_history(self.path, eid)], [expected])
        with self.assertRaises(load("equipment").Missing):
            mod.list_history(self.path, 999)

    def test_history_append(self):
        self.fixture()
        mod = load("history")
        eid = self.seed(status="DECOMMISSIONED")
        old = self.seed_history(eid)
        new = mod.add_history(self.path, eid, self.maintenance("2020-02-03"))
        self.assertEqual(self.connection().execute("SELECT id FROM maintenance ORDER BY id").fetchall()[0][0], old)
        self.assertNotEqual(new["id"], old)
        with self.assertRaises(load("equipment").Missing):
            mod.add_history(self.path, self.seed(deleted="t"), self.maintenance())
        with self.assertRaises(load("validation").Invalid):
            mod.add_history(self.path, eid, self.maintenance("2020-02-31"))
        with self.connection() as db:
            db.execute("CREATE TRIGGER fixture BEFORE INSERT ON maintenance BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            mod.add_history(self.path, eid, self.maintenance())
        self.assertEqual(self.connection().execute("SELECT count(*) FROM maintenance").fetchone()[0], 2)

    def test_export_cell(self):
        convert = load("inventory").csv_text
        for raw in ("=1+1", "　＋1", "\tTEXT", "\rTEXT", "\nTEXT", " @1"):
            self.assertEqual(convert(raw), "'" + raw)
        self.assertEqual(convert('Café, "plain"'), 'Café, "plain"')

    def test_csv_export(self):
        self.fixture()
        self.seed("Café", 'a,"\"quote"\nline')
        self.seed("=1+1")
        self.seed("Hidden", deleted="t")
        rows = list(csv.reader(io.StringIO(load("inventory").export(self.path).decode())))
        self.assertEqual(rows[0], ["id","name","description","status"])
        self.assertEqual([r[1] for r in rows[1:]], ["'=1+1", "Café"])
        self.assertEqual(rows[-1][2], 'a,"\"quote"\nline')

    def test_statistics(self):
        self.fixture()
        self.seed()
        self.seed(status="DECOMMISSIONED")
        self.seed(status="MAINTENANCE", deleted="t")
        self.assertEqual(load("inventory").stats(self.path),
                         {"total_non_deleted":2,"maintenance_count":0,
                          "counts_by_status":{"ACTIVE":1,"MAINTENANCE":0,"DECOMMISSIONED":1}})

    def test_responses(self):
        code, media, data = load("http_routes").response(201, {"name":"Café"})
        self.assertEqual(code, 201)
        self.assertTrue(media.startswith("application/json"))
        self.assertEqual(json.loads(data), {"name":"Café"})

    def test_route_inventory(self):
        self.fixture()
        mod = load("http_routes")
        create = mod.inventory_route(self.path, "POST", "/api/equipment", {}, {"name":"Pump"})
        self.assertEqual(create[0], 201)
        listing = mod.inventory_route(self.path, "GET", "/api/equipment", {"q":"ump"}, None)
        self.assertEqual(len(json.loads(listing[2])), 1)
        self.assertTrue(mod.inventory_route(self.path, "GET", "/api/equipment/export.csv", {}, None)[1].startswith("text/csv"))
        self.assertIsNone(mod.inventory_route(self.path, "GET", "/unmatched", {}, None))

    def test_route_item(self):
        self.fixture()
        mod = load("http_routes")
        eid = self.seed()
        self.assertEqual(mod.item_route(self.path, "GET", f"/api/equipment/{eid}", None)[0], 200)
        with self.assertRaises(load("validation").Invalid):
            mod.item_route(self.path, "DELETE", f"/api/equipment/{eid}", {"confirm":1})
        self.assertEqual(mod.item_route(self.path, "DELETE", f"/api/equipment/{eid}", {"confirm":True}), (204, "", b""))

    def test_dispatch(self):
        self.fixture()
        run = load("http_routes").dispatch
        self.assertEqual(run(self.path, "GET", "/api/equipment/999", None)[0], 404)
        rejected = run(self.path, "POST", "/api/equipment", {"name":" "})
        self.assertEqual(rejected[0], 400)
        self.assertIn("error", json.loads(rejected[2]))
        self.assertTrue(run(self.path, "GET", "/api/equipment/export.csv", None)[1].startswith("text/csv"))

    def test_request_scope(self):
        check = load("http_api").request_allowed
        target = "127.0.0.1:8080"
        self.assertTrue(check({"Host":target,"Origin":"http://"+target}, target, "PATCH"))
        for headers in ({"Host":"fixture.invalid"},{"Host":target,"Origin":"http://fixture.invalid"},
                        {"Host":target,"Sec-Fetch-Site":"cross-site"}, {}):
            self.assertFalse(check(headers, target, "POST"))

    def test_request_body(self):
        read = load("http_api").read_json
        invalid = load("validation").Invalid
        def decode(data, **extra):
            return read({"Content-Type":"application/json","Content-Length":str(len(data)), **extra}, io.BytesIO(data))
        self.assertEqual(decode(b'{"x":1}'), {"x":1})
        for value in (b"", b"[]", b"{", b'{"x":1,"x":2}', b" "*16385):
            with self.assertRaises(invalid):
                decode(value)
        with self.assertRaises(invalid):
            decode(b"{}", **{"Transfer-Encoding":"chunked"})

    def test_http_server(self):
        self.fixture()
        mod = load("http_api")
        server = mod.make_server(self.path, port=0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=2)) as client:
            client.request("GET", "/api/equipment")
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), [])
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            client.request("POST", "/api/equipment", "{}", {"Host":"fixture.invalid","Content-Type":"application/json"})
            response = client.getresponse()
            self.assertGreaterEqual(response.status, 400)
            response.read()

    def test_entry(self):
        mod = load("app")
        with patch.object(mod, "initialize") as setup, patch.object(mod, "make_server") as server:
            server.return_value.serve_forever.side_effect = KeyboardInterrupt
            mod.main(["--db", str(self.path)])
            setup.assert_called_once()
            self.assertIn("127.0.0.1", repr(server.call_args))

    def test_ui_html(self):
        html = (SOURCE / "static/index.html").read_text()
        self.assertRegex(html, r"<label\b")
        self.assertRegex(html, r'id=["\']equipment-form["\']')
        self.assertIn("/api/equipment/export.csv", html)
        self.assertRegex(html, r'<script[^>]+src=["\']/?app\.js["\']')

    def test_ui_style(self):
        css = (SOURCE / "static/style.css").read_text()
        self.assertEqual(css.count("{"), css.count("}"))
        self.assertIn(":focus-visible", css)
        self.assertLessEqual(len(css), 5000)

    def test_ui_script(self):
        script = (SOURCE / "static/app.js").read_text()
        for required in ("textContent", "/api/equipment", "/maintenance", "inventory-rendered"):
            self.assertIn(required, script)
        self.assertIsNone(re.search(r"innerHTML|https?://", script))


if __name__ == "__main__":
    unittest.main(verbosity=2)
