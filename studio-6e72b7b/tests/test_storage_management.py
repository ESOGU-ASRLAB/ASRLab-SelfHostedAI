#!/usr/bin/env python3
"""Archive an explicit set of reports using a verified removable mount."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
STORAGE = ROOT / "configs/storage.json"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW


def mount_identity(external):
    result = subprocess.run(
        ["findmnt", "--json", "--mountpoint", external["mount_point"], "-o", "TARGET,UUID,FSTYPE,OPTIONS,MAJ:MIN"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise ValueError("The approved USB filesystem is not mounted.")
    rows = json.loads(result.stdout)["filesystems"]
    if len(rows) != 1:
        raise ValueError("The mount point does not resolve to one filesystem.")
    row = rows[0]
    if (row["uuid"] != external["uuid"] or row["target"] != external["mount_point"]
            or row["fstype"] != external["filesystem"] or "rw" not in row["options"].split(",")):
        raise ValueError("Mounted filesystem identity or writable state does not match.")
    return tuple(map(int, row["maj:min"].split(":")))


def check_identity(external, fd):
    device = os.fstat(fd).st_dev
    if mount_identity(external) != (os.major(device), os.minor(device)):
        raise ValueError("The approved USB filesystem changed while the archive was open.")


def eligible_source(entry):
    candidate = ROOT / entry
    if (not candidate.is_file() or candidate.is_symlink()
            or candidate.resolve() != candidate
            or candidate.parent != ROOT / "reports" or candidate.suffix not in {".json", ".md"}):
        raise ValueError(f"Source is outside the approved report set: {entry}")
    return candidate


def sqlite_snapshot(source, target):
    with ExitStack() as stack:
        original = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        stack.callback(original.close)
        snapshot = sqlite3.connect(target)
        stack.callback(snapshot.close)
        original.backup(snapshot)
        if snapshot.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("SQLite snapshot failed its integrity check.")


def digest(stream):
    checksum = hashlib.sha256()
    while chunk := stream.read(1024**2):
        checksum.update(chunk)
    return checksum.hexdigest()


def copy_file(source, target_fd, external):
    source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    checksum = hashlib.sha256()
    with os.fdopen(source_fd, "rb") as original:
        if not stat.S_ISREG(os.fstat(original.fileno()).st_mode):
            raise ValueError(f"Source is not a regular file: {source.name}")
        check_identity(external, target_fd)
        with os.fdopen(os.open(source.name, WRITE_FLAGS, 0o600, dir_fd=target_fd), "wb") as copied:
            while chunk := original.read(8 * 1024**2):
                check_identity(external, target_fd)
                copied.write(chunk)
                checksum.update(chunk)
            copied.flush()
            os.fsync(copied.fileno())
    check_identity(external, target_fd)
    with os.fdopen(os.open(source.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=target_fd), "rb") as copied:
        if digest(copied) != checksum.hexdigest():
            raise ValueError(f"Archive checksum mismatch: {source.name}")
    return f"{checksum.hexdigest()}  {source.name}\n"


def backup(apply, include_sqlite):
    config = json.loads(STORAGE.read_text())
    external = config["external"]
    mount = Path(external["mount_point"])
    archive = Path(external["archive_directory"])
    if archive.parent != mount or archive.name != "ASRLab-Archive":
        raise ValueError("The configured archive path is outside the approved directory.")
    sources = [eligible_source(entry) for entry in config["backup_sources"]["artifacts"]]
    if len({source.name for source in sources}) != len(sources):
        raise ValueError("Duplicate archive filenames.")
    with ExitStack() as stack:
        mount_identity(external)
        mount_fd = os.open(mount, DIR_FLAGS)
        stack.callback(os.close, mount_fd)
        check_identity(external, mount_fd)
        archive_fd = os.open(archive.name, DIR_FLAGS, dir_fd=mount_fd)
        stack.callback(os.close, archive_fd)
        check_identity(external, archive_fd)
        sqlite_path = None
        if include_sqlite:
            sqlite_path = ROOT / config["backup_sources"]["optional_sqlite_database"]
            if sqlite_path != ROOT / "state/orchestration.sqlite3" or sqlite_path.resolve() != sqlite_path or not sqlite_path.is_file():
                raise ValueError("The configured orchestration database is unavailable.")
            print(f"SQLite Backup API source: {sqlite_path.relative_to(ROOT)}")
            if apply:
                staging = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="asrlab-sqlite-backup-")))
                snapshot = staging / "orchestration.sqlite3"
                sqlite_snapshot(sqlite_path, snapshot)
                sources.append(snapshot)
        required = sum(path.stat().st_size for path in sources)
        if sqlite_path is not None and not apply:
            required += sqlite_path.stat().st_size
        vfs = os.fstatvfs(archive_fd)
        available = vfs.f_bavail * vfs.f_frsize
        if required + vfs.f_frsize * (len(sources) + 3) > available:
            raise ValueError("The external volume has insufficient available space.")
        for source in sources:
            print(source.name)
        print(f"{'Apply' if apply else 'Dry run'}: {required} bytes for {archive}")
        if not apply:
            return
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        final = f"{timestamp}-{uuid.uuid4().hex[:12]}"
        pending = f"{final}.partial"
        check_identity(external, archive_fd)
        os.mkdir(pending, 0o700, dir_fd=archive_fd)
        dest_fd = os.open(pending, DIR_FLAGS, dir_fd=archive_fd)
        stack.callback(os.close, dest_fd)
        manifest = "".join(copy_file(source, dest_fd, external) for source in sources)
        check_identity(external, dest_fd)
        with os.fdopen(os.open("SHA256SUMS", WRITE_FLAGS, 0o600, dir_fd=dest_fd), "w", encoding="utf-8") as file:
            file.write(manifest)
            file.flush()
            os.fsync(file.fileno())
        os.fsync(dest_fd)
        check_identity(external, archive_fd)
        os.rename(pending, final, src_dir_fd=archive_fd, dst_dir_fd=archive_fd)
        os.fsync(archive_fd)
        print(f"Verified archive: {archive / final}")


class StorageTests(unittest.TestCase):
    def test_sqlite_snapshot_includes_committed_wal(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "dummy.sqlite3"
            target = Path(directory) / "snapshot.sqlite3"
            connection = sqlite3.connect(source)
            try:
                connection.execute("PRAGMA journal_mode=wal")
                connection.execute("CREATE TABLE fixture(value TEXT)")
                connection.execute("INSERT INTO fixture VALUES ('committed')")
                connection.commit()
                self.assertTrue(source.with_suffix(".sqlite3-wal").exists())
                sqlite_snapshot(source, target)
                with sqlite3.connect(target) as copied:
                    self.assertEqual(copied.execute("SELECT value FROM fixture").fetchone(), ("committed",))
            finally:
                connection.close()

    def test_missing_mount_refuses_before_writes(self):
        external = dict(json.loads(STORAGE.read_text())["external"])
        with tempfile.TemporaryDirectory() as directory:
            external["mount_point"] = directory
            with self.assertRaisesRegex(ValueError, "not mounted"):
                mount_identity(external)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_secret_and_live_sqlite_paths_are_not_report_sources(self):
        for entry in (".env", "state/orchestration.sqlite3", "configs/openclaw.example.json", "README.md"):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                eligible_source(entry)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    parser.add_argument("--include-sqlite", action="store_true", help="Include the reviewed orchestration DB using SQLite Backup API.")
    args = parser.parse_args()
    if args.backup:
        try:
            backup(args.apply, args.include_sqlite)
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.exit(1, f"Archive stopped: {error}\n")
        return 0
    if args.apply or args.dry_run or args.include_sqlite:
        parser.error("Backup options require --backup.")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(StorageTests)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
