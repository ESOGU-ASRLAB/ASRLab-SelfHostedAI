"""Consistent SQLite connection and integrity settings."""
import sqlite3
from pathlib import Path

from .errors import IntegrityFailure


def connect(path, *, readonly=False):
    target = Path(path).resolve().as_uri() + "?mode=ro" if readonly else path
    connection = sqlite3.connect(target, uri=readonly, timeout=5)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        return connection
    except BaseException:
        connection.close()
        raise


def verify_integrity(connection):
    if [r[0] for r in connection.execute("PRAGMA integrity_check")] != ["ok"]:
        raise IntegrityFailure("SQLite integrity check failed")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise IntegrityFailure("SQLite foreign-key check failed")
