#!/usr/bin/env python3
"""Verify SQLite settings in the rootless harness using trusted synthetic fixtures."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator.pilot_sandbox import run_fixture
from orchestrator.recovery_plan import TESTS

GOOD = b"""
import sqlite3
def connect(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA synchronous = FULL")
    return connection
"""
BAD = GOOD.replace(b"    connection.row_factory = sqlite3.Row\n",b"")


def main(folder):
    for name, fixture, expected in [("fixture-passing", GOOD, 0), ("fixture-no-row-factory", BAD, 1)]:
        result = run_fixture({"DATABASE_SCHEMA.sql":b"", "database.py":fixture}, TESTS.read_bytes(),
                             "TaskTests.test_connect","r2-trusted-fixture",folder/f"{name}.log")
        print(name, result)
        if result["exit_code"] != expected:
            raise SystemExit("Unexpected rootless fixture outcome")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_directory",type=Path)
    main(parser.parse_args().evidence_directory)
