#!/usr/bin/env python3
"""Verify sandbox gates with trusted synthetic fixtures only. No model invocation."""
import argparse
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator.pilot_sandbox import run_fixture
from orchestrator.recovery_plan import CONTRACT, TESTS

PROBE = b"""
def maintenance_rows(db, equipment_id):
    return [dict(row) for row in db.execute('SELECT * FROM maintenance WHERE equipment_id=? ORDER BY maintenance_date, id',
                                           (equipment_id,))]
"""


def main(directory):
    schema = json.loads(CONTRACT.read_text())["schema_sql"].encode()
    token = "fixture-" + uuid.uuid4().hex[:12]
    cases = [
        ("pass-history", PROBE, 0),
        ("reject-history", b"def maintenance_rows(db, equipment_id):\n    return []\n", 1),
    ]
    for label, data, expected in cases:
        ticket = run_fixture({"DATABASE_SCHEMA.sql": schema, "history.py": data}, TESTS.read_bytes(),
                             "TaskTests.test_history_rows", token, directory/f"{label}.log")
        print(f"{label}: {json.dumps(ticket)}")
        if ticket["exit_code"] != expected:
            raise SystemExit(f"{label} was not observed")
    print("The trusted sandbox accepted matching behavior and rejected a deliberately incomplete fixture.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    main(parser.parse_args().evidence)
