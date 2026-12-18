"""Independent architecture checks against temporary synthetic data."""
from contextlib import closing
import csv
import io
from pathlib import Path
import sqlite3
import tempfile
import unicodedata


def check(condition, label):
    if not condition:
        raise ValueError(f"Architecture fixture failed: {label}")


def rejected(db, statement):
    try:
        with db:
            db.execute(statement)
    except sqlite3.IntegrityError:
        return
    raise ValueError("Database accepted an invalid fixture operation")


def verify_database(schema):
    with tempfile.TemporaryDirectory(prefix="asrlab-architecture-") as folder:
        root = Path(folder)
        with closing(sqlite3.connect(root / "database.sqlite3")) as source, \
             closing(sqlite3.connect(root / "snapshot.sqlite3")) as backup, \
             closing(sqlite3.connect(root / "restored.sqlite3")) as restored:
            check(source.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",), "WAL")
            for db in (source, backup, restored):
                db.execute("PRAGMA foreign_keys=ON")
                check(db.execute("PRAGMA foreign_keys").fetchone() == (1,), "foreign_keys")
            source.executescript(schema)
            for table in ("equipment", "maintenance"):
                columns = source.execute(f"PRAGMA table_info({table})").fetchall()
                check([(c[1], c[2]) for c in columns if c[5]] == [("id", "INTEGER")], f"{table} primary key")
            with source:
                source.executemany(
                    "INSERT INTO equipment(name,description,status,created_at,updated_at,status_changed_at) VALUES(?,?,?,?,?,?)",
                    [("Straße_%", "", "ACTIVE", "t", "t", "t"),
                     ("Retired", "STRASSE_%", "DECOMMISSIONED", "t", "t", "t"),
                     ("Fixture", "StraßeXY", "MAINTENANCE", "t", "t", "t"),
                     ("Removed", "STRASSE_%", "ACTIVE", "t", "t", "t")])
                source.execute("INSERT INTO maintenance(equipment_id,maintenance_date,created_at,description,type,result) "
                               "VALUES(4,'2026-12-02','t','Inspection','Routine','Received')")
                source.execute("UPDATE equipment SET deleted_at=? WHERE id=?", ("t", 4))
            rejected(source, "UPDATE equipment SET status='UNKNOWN' WHERE id=1")
            rejected(source, "UPDATE maintenance SET equipment_id=999 WHERE id=1")
            rejected(source, "DELETE FROM equipment WHERE id=4")
            check(source.execute("SELECT status,deleted_at FROM equipment WHERE id=4").fetchone()
                  == ("ACTIVE", "t"), "soft delete preserves status")
            check(source.execute("SELECT equipment_id FROM maintenance").fetchall() == [(4,)], "maintenance preservation")
            source.create_function("casefold", 1, str.casefold, deterministic=True)
            base = "SELECT id FROM equipment WHERE deleted_at IS NULL"
            order = " ORDER BY id DESC"
            check(source.execute(base + order).fetchall() == [(3,), (2,), (1,)], "non-deleted listing")
            filtered = base + " AND (instr(casefold(name),?) > 0 OR instr(casefold(description),?) > 0)"
            needle = "straße_%".casefold()
            check(source.execute(filtered + order, (needle, needle)).fetchall() == [(2,), (1,)], "literal Unicode OR")
            check(source.execute(filtered + " AND status=?" + order, (needle, needle, "DECOMMISSIONED")).fetchall()
                  == [(2,)], "exact status conjunction")
            source.backup(backup)
            backup.backup(restored)
            check(restored.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "restored integrity")
            check(not restored.execute("PRAGMA foreign_key_check").fetchall(), "restored foreign keys")
            for table in ("equipment", "maintenance"):
                query = f"SELECT * FROM {table} ORDER BY id"
                check(source.execute(query).fetchall() == restored.execute(query).fetchall(), "restored committed rows")
    return {"checks": ["schema and primary keys", "WAL and foreign keys", "invalid state and physical deletion",
                       "soft deletion and maintenance", "listing and literal Unicode search",
                       "SQLite Backup API snapshot and restore"], "sqlite_version": sqlite3.sqlite_version,
            "exit_code": 0, "application_tests": "NOT_RUN"}


def export_text(text):
    normalized = unicodedata.normalize("NFKC", text)
    control = normalized[:1] in {"\t", "\r", "\n"}
    leading = normalized.lstrip()[:1]
    return "'" + text if control or leading in {"=", "+", "-", "@"} else text


def csv_fixture():
    cases = ["Pump, \"A\"", "Équipement\nsecond line", "'literal", "=1+1", "  +2", "－1", "\t@1", "Café"]
    expected = cases[:3] + ["'" + item for item in cases[3:7]] + cases[7:]
    buffer = io.StringIO(newline="")
    csv.writer(buffer, quoting=csv.QUOTE_ALL).writerow([export_text(item) for item in cases])
    check(next(csv.reader(io.StringIO(buffer.getvalue()))) == expected, "CSV field round-trip and transformation")
    return buffer.getvalue()
