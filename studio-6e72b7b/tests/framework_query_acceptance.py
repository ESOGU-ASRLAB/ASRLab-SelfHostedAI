"""Independent acceptance for deterministic search and its fixed query contract."""
from contextlib import closing
import json
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile
from time import perf_counter
import unittest

APP = Path(__file__).parent / "app"
sys.path.insert(0, str(APP))
from database import connect
from equipment import listing
from framework.query import Select
from framework.schema_loader import Schema
from framework.transactions import transaction
from search_unit import search
from validation import Invalid

SCHEMA_SHA = "5dd1151be6e01437890180c5b8b39200bbdbad51d06a1774c854f6f055881fca"
STAMP = "2026-01-01T00:00:00.000000Z"
INSERT = (
    "INSERT INTO equipment (name,description,status,created_at,updated_at,status_changed_at,deleted_at) "
    "VALUES (?,?,?,?,?,?,?)"
)


class QueryAcceptance(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "equipment.sqlite3"
        Schema.from_bytes((APP / "DATABASE_SCHEMA.sql").read_bytes(), SCHEMA_SHA).initialize(
            self.path, connection_factory=connect
        )

    def seed(self, db, name, description="", status="ACTIVE", *, deleted=None):
        return db.execute(INSERT, (name, description, status, STAMP, STAMP, STAMP, deleted)).lastrowid

    def test_search_public_interface_and_filter_combinations(self):
        with closing(connect(self.path)) as db, transaction(db, write=True):
            name = self.seed(db, "Straße_%", status="MAINTENANCE")
            description = self.seed(db, "Other", "STRASSE_%", "DECOMMISSIONED")
            wildcard = self.seed(db, "StrasseXY")
            self.seed(db, "strasse_%", deleted=STAMP)
            accents = self.seed(db, "ÉQUIPEMENT")
        self.assertEqual([r["id"] for r in listing(self.path, "straße_%")], [description, name])
        self.assertEqual([r["id"] for r in listing(self.path, "strasse_%", "MAINTENANCE")], [name])
        self.assertEqual([r["id"] for r in listing(self.path, state="DECOMMISSIONED")], [description])
        self.assertEqual([r["id"] for r in listing(self.path, "équipement")], [accents])
        self.assertEqual([r["id"] for r in listing(self.path)], [accents, wildcard, description, name])
        self.assertEqual([r["id"] for r in listing(self.path, "_")], [description, name])
        self.assertEqual([r["id"] for r in listing(self.path, "%")], [description, name])
        self.assertEqual(listing(self.path, "no match"), [])

    def test_invalid_query_and_status(self):
        for value in (None, 0, [], b"bytes"):
            with self.subTest(query=value), self.assertRaises(Invalid):
                listing(self.path, value)
        for value in ("", "active", "ACTIVE ", ["ACTIVE"], True):
            with self.subTest(status=value), self.assertRaises(Invalid):
                listing(self.path, state=value)

    def test_fixed_bindings_and_declared_columns(self):
        value = "operator's 100%_"
        with closing(connect(":memory:")) as db:
            statement = Select("SELECT :value AS data", ("data",), (("value", (str,)),))
            self.assertEqual(statement.rows(db, value=value), [{"data": value}])
            for bindings in ({}, {"value": 3}, {"value": value, "extra": 1}):
                with self.subTest(bindings=bindings), self.assertRaises(ValueError):
                    statement.rows(db, **bindings)
            with self.assertRaises(ValueError):
                Select("SELECT 1 AS other", ("data",)).rows(db)
            with self.assertRaises(ValueError):
                Select("DELETE FROM equipment", ("id",))

    def test_search_leaves_caller_transaction_and_connection_open(self):
        with closing(connect(self.path)) as db:
            self.assertFalse(db.in_transaction)
            self.assertEqual(search(db, "", None), [])
            self.assertFalse(db.in_transaction)
            with self.assertRaisesRegex(RuntimeError, "rollback fixture"):
                with transaction(db, write=True):
                    row = self.seed(db, "Uncommitted")
                    self.assertEqual(search(db, "uncommitted", None)[0]["id"], row)
                    with self.assertRaises(Invalid):
                        search(db, [], None)
                    self.assertTrue(db.in_transaction)
                    raise RuntimeError("rollback fixture")
            self.assertFalse(db.in_transaction)
            self.assertEqual(db.execute("SELECT count(*) FROM equipment").fetchone()[0], 0)

    def test_component_performance_at_pilot_workload(self):
        with closing(connect(self.path)) as db, transaction(db, write=True):
            for index in range(1000):
                status = ("ACTIVE", "MAINTENANCE", "DECOMMISSIONED")[index % 3]
                self.seed(db, f"Equipment {index}", "Straße_%" if index % 10 == 0 else "General", status)
        samples = []
        for index in range(100):
            began = perf_counter()
            rows = listing(self.path, "STRASSE_%" if index % 2 else "")
            samples.append(round((perf_counter() - began) * 1000, 6))
            self.assertEqual(len(rows), 100 if index % 2 else 1000)
        p95 = sorted(samples)[94]
        print("QUERY_TIMINGS " + json.dumps({
            "rows_seeded": 1000, "list_calls": 50, "search_calls": 50, "p95_ms": p95,
            "elapsed_ms": samples, "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "platform": platform.machine(), "measurement": "repository list/search, including read connection",
        }), flush=True)
        self.assertLessEqual(p95, 2000)
