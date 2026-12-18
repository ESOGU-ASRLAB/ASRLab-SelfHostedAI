from datetime import datetime, timezone
from pathlib import Path
import sqlite3


def connect(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=FULL")
    conn.row_factory = sqlite3.Row
    return conn


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def initialize(path):
    from framework.schema_loader import Schema

    artifact = Path(__file__).with_name("DATABASE_SCHEMA.sql").read_bytes()
    schema = Schema.from_bytes(artifact, "5dd1151be6e01437890180c5b8b39200bbdbad51d06a1774c854f6f055881fca")
    schema.initialize(path, connection_factory=connect)


def snapshot(path, destination):
    from framework.backup import snapshot as verified_snapshot

    verified_snapshot(path, destination)


def restore(snapshot_path, destination):
    from framework.backup import restore as verified_restore

    verified_restore(snapshot_path, destination)
