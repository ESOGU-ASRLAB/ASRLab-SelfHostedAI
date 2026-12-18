"""Trusted framework and approved-schema fixtures for the rootless test harness."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import io
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).parent / "app"
sys.path.insert(0, str(ROOT))

from framework import backup, database, http_runtime, scaffolding, schema_loader, testing, transactions, validation
from framework.errors import IntegrityFailure, RequestError, SchemaMismatch

SCHEMA_SHA = "5dd1151be6e01437890180c5b8b39200bbdbad51d06a1774c854f6f055881fca"


class FrameworkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.path = self.folder / "pilot.db"
        self.schema = schema_loader.Schema.from_bytes((ROOT / "DATABASE_SCHEMA.sql").read_bytes(), SCHEMA_SHA)

    def seed(self):
        with closing(database.connect(self.path)) as db, transactions.transaction(db, write=True):
            db.execute("INSERT INTO equipment(name,created_at,updated_at,status_changed_at) VALUES(?,?,?,?)",
                       ("Synthetic pump", "fixture", "fixture", "fixture"))
            db.execute("INSERT INTO maintenance(equipment_id,maintenance_date,created_at,description,type,result) VALUES(?,?,?,?,?,?)",
                       (1, "2026-01-01", "fixture", "Inspection", "Routine", "OK"))

    def test_initialization_and_repeat_preserve_data(self):
        self.assertTrue(self.schema.initialize(self.path))
        self.seed()
        self.assertFalse(self.schema.initialize(self.path))
        with closing(database.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("SELECT name FROM equipment").fetchone()["name"], "Synthetic pump")
            self.assertEqual(db.execute("SELECT description FROM maintenance").fetchone()[0], "Inspection")
            database.verify_integrity(db)

    def test_approved_settings_and_constraints(self):
        self.schema.initialize(self.path)
        self.seed()
        with closing(database.connect(self.path)) as db:
            self.assertIs(db.row_factory, sqlite3.Row)
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
            with self.assertRaises(sqlite3.IntegrityError), transactions.transaction(db, write=True):
                db.execute("UPDATE equipment SET status=? WHERE id=?", ("INVALID", 1))
            with self.assertRaises(sqlite3.IntegrityError), transactions.transaction(db, write=True):
                db.execute("DELETE FROM equipment WHERE id=?", (1,))
            db.execute("UPDATE equipment SET deleted_at=? WHERE id=?", ("fixture", 1))
            self.assertEqual(db.execute("SELECT equipment_id FROM maintenance").fetchone()[0], 1)

    def test_repeat_start_is_serialized(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(self.schema.initialize, [self.path] * 4))
        self.assertEqual(outcomes.count(True), 1)

    def test_partial_schema_is_rejected(self):
        with closing(database.connect(self.path)) as db:
            db.execute("CREATE TABLE equipment(id INTEGER PRIMARY KEY)")
        with self.assertRaises(SchemaMismatch):
            self.schema.initialize(self.path)
        with closing(database.connect(self.path)) as db:
            self.assertEqual(len(schema_loader.catalog(db)), 1)

    def test_failed_apply_rolls_back_schema(self):
        bad = schema_loader.Schema(self.schema.sha256, self.schema.sql + ("CREATE INDEX no ON no(id);",), self.schema.expected)
        with self.assertRaises(sqlite3.DatabaseError):
            bad.initialize(self.path)
        with closing(database.connect(self.path)) as db:
            self.assertEqual(schema_loader.catalog(db), ())
        self.assertTrue(self.schema.initialize(self.path))

    def test_schema_digest_and_statement_policy(self):
        with self.assertRaises(SchemaMismatch):
            schema_loader.Schema.from_bytes(b"x", SCHEMA_SHA)
        for sql in (b"CREATE TABLE x(y); COMMIT;", b"CREATE TABLE x(y); INSERT INTO x VALUES(1);"):
            with self.assertRaises(sqlite3.DatabaseError):
                schema_loader.Schema.from_bytes(sql, sha256(sql).hexdigest())
        script = b"CREATE TABLE x(y TEXT DEFAULT ';'); -- trailing comment\n"
        self.assertEqual(len(schema_loader.Schema.from_bytes(script, sha256(script).hexdigest()).sql), 1)

    def test_transaction_rolls_back_and_propagates(self):
        self.schema.initialize(self.path)
        with closing(database.connect(self.path)) as db:
            with self.assertRaisesRegex(RuntimeError, "fixture"), transactions.transaction(db, write=True):
                db.execute("INSERT INTO equipment(name,created_at,updated_at,status_changed_at) VALUES('temp','f','f','f')")
                raise RuntimeError("fixture")
            self.assertEqual(db.execute("SELECT count(*) FROM equipment").fetchone()[0], 0)
            with transactions.transaction(db), self.assertRaises(ValueError):
                with transactions.transaction(db):
                    pass

    def test_backup_and_restore_with_pending_writer(self):
        self.schema.initialize(self.path)
        self.seed()
        copy = self.folder / "copy.db"
        restored = self.folder / "restored.db"
        with closing(database.connect(self.path)) as db:
            db.execute("UPDATE equipment SET name='pending'")
            backup.snapshot(self.path, copy)
            db.rollback()
        backup.restore(copy, restored)
        for target in (copy, restored):
            with closing(database.connect(target, readonly=True)) as db:
                self.assertEqual(db.execute("SELECT name FROM equipment").fetchone()[0], "Synthetic pump")
                self.assertEqual(db.execute("SELECT equipment_id FROM maintenance").fetchone()[0], 1)
                database.verify_integrity(db)
        with self.assertRaises(FileExistsError):
            backup.snapshot(self.path, copy)

    def test_invalid_foreign_keys_block_publication(self):
        self.schema.initialize(self.path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO maintenance(equipment_id,maintenance_date,created_at,description,type,result) VALUES(42,'f','f','f','f','f')")
        dest = self.folder / "bad.db"
        with self.assertRaises(IntegrityFailure):
            backup.snapshot(self.path, dest)
        self.assertFalse(dest.exists())

    def test_validation_and_body_bounds(self):
        self.assertEqual(validation.object_fields({"x": 1}, required=["x"]), {"x": 1})
        self.assertEqual(validation.text(" z ", minimum=1, maximum=1, trim=True), "z")
        for value in ({}, {"x": 1, "y": 2}, []):
            with self.assertRaises(RequestError):
                validation.object_fields(value, required=["x"])
        for raw in (b"[]", b'{"x":1,"x":2}', b'{"x":NaN}', b"{} "):
            with self.assertRaises(RequestError):
                http_runtime.read_json({"Content-Type": "application/json", "Content-Length": str(len(raw)+1)}, io.BytesIO(raw))

    def test_http_loopback_dispatch_and_errors(self):
        def route(method, target, body):
            if target == "/fail":
                raise RuntimeError("private fixture")
            return http_runtime.Response.json(200, body)

        with self.assertRaises(ValueError):
            http_runtime.serve(route, host="0.0.0.0")
        server = http_runtime.serve(route)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=2)) as client:
            client.request("POST", "/", b'{"x":1}', {"Content-Type": "application/json"})
            reply = client.getresponse()
            self.assertEqual((reply.status, reply.read()), (200, b'{"x": 1}'))
            client.request("GET", "/", headers={"Host": "other.invalid"})
            reply = client.getresponse()
            self.assertEqual(reply.status, 403)
            reply.read()
            with self.assertLogs("framework.http_runtime", level="ERROR") as log:
                client.request("GET", "/fail")
                reply = client.getresponse()
                self.assertEqual(reply.status, 500)
                self.assertNotIn(b"private fixture", reply.read())
            self.assertNotIn("private fixture", str(log.output))

    def test_scaffold_and_checkpoint_fingerprint(self):
        prelude, body = scaffolding.compose_function("fixture(x)", ("import math",), "return math.floor(x)")
        self.assertEqual(prelude, "import math\n\n")
        self.assertEqual(body, "def fixture(x):\n    return math.floor(x)\n")
        with self.assertRaises(ValueError):
            scaffolding.compose_function("fixture(x)", ("x = 1",), "return x")
        evidence = {"exit_code": 0, "input_sha256": testing.inputs_digest("source", {"unit": "previous"}, "suite")}
        self.assertTrue(testing.checkpoint_matches(evidence, artifact_sha256="source", dependencies={"unit":"previous"}, tests_sha256="suite"))
        self.assertFalse(testing.checkpoint_matches(evidence, artifact_sha256="source", dependencies={"unit":"changed"}, tests_sha256="suite"))
