"""Verified SQLite backups with atomic publication to a new file."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic

from .database import connect, verify_integrity


def snapshot(source, destination):
    source, destination = Path(source), Path(destination)
    if not source.is_file():
        raise FileNotFoundError(source)
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    deadline = monotonic() + 10

    def check_progress(status, remaining, total):
        if status != sqlite3.SQLITE_DONE and monotonic() > deadline:
            raise TimeoutError("SQLite backup did not complete within 10 seconds")

    with TemporaryDirectory(prefix=".sqlite-backup-", dir=destination.parent) as name:
        staged = Path(name) / "snapshot.sqlite3"
        with closing(connect(source, readonly=True)) as origin, closing(connect(staged)) as copy:
            origin.backup(copy, pages=128, progress=check_progress)
            verify_integrity(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
        with staged.open("rb") as fd:
            os.fsync(fd.fileno())
        os.link(staged, destination)


def restore(snapshot_path, destination):
    snapshot(snapshot_path, destination)
