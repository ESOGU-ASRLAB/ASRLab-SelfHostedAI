"""Install a pinned SQLite DDL artifact atomically and recognize repeat startup."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import re
import sqlite3

from .database import connect
from .errors import SchemaMismatch
from .transactions import transaction

DDL = {sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TRIGGER,
       sqlite3.SQLITE_CREATE_VIEW, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
       sqlite3.SQLITE_REINDEX}
CATALOG_SQL = ("SELECT type,name,tbl_name,sql FROM main.sqlite_schema WHERE name NOT GLOB 'sqlite_*' "
               "ORDER BY type,name")
COMMENTS = re.compile(r"(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)


def statements(script):
    start = 0
    for end, character in enumerate(script, 1):
        if character == ";" and sqlite3.complete_statement(script[start:end]):
            yield script[start:end]
            start = end
    if not COMMENTS.fullmatch(script[start:]):
        raise SchemaMismatch("Approved DDL contains an incomplete statement")


def authorize_ddl(action, subject, detail, database, trigger):
    if database not in (None, "main"):
        return sqlite3.SQLITE_DENY
    if action in DDL:
        return sqlite3.SQLITE_OK
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE) and subject in ("sqlite_master", "sqlite_schema"):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def apply_ddl(connection, sql):
    connection.set_authorizer(authorize_ddl)
    try:
        for statement in sql:
            connection.execute(statement)
    finally:
        # Python 3.10 cannot reliably clear the callback with None. A
        # pass-through callback restores the connection's prior default policy.
        connection.set_authorizer(lambda *_: sqlite3.SQLITE_OK)


def catalog(connection):
    return tuple(map(tuple, connection.execute(CATALOG_SQL)))


@dataclass(frozen=True)
class Schema:
    sha256: str
    sql: tuple
    expected: tuple

    @classmethod
    def from_bytes(cls, raw, expected_sha256):
        sha = hashlib.sha256(raw).hexdigest()
        if sha != expected_sha256:
            raise SchemaMismatch("Approved schema digest differs")
        sql = tuple(statements(raw.decode("utf-8")))
        with closing(connect(":memory:")) as sample, transaction(sample, write=True):
            apply_ddl(sample, sql)
            expected = catalog(sample)
        if not expected:
            raise SchemaMismatch("Approved DDL must create a schema")
        return cls(sha, sql, expected)

    def initialize(self, path, *, connection_factory=connect):
        with closing(connection_factory(path)) as db:
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise SchemaMismatch("SQLite WAL could not be enabled")
            with transaction(db, write=True):
                existing = catalog(db)
                if not existing:
                    apply_ddl(db, self.sql)
                if catalog(db) != self.expected:
                    raise SchemaMismatch("Existing database has a partial or incompatible schema")
            return not existing
