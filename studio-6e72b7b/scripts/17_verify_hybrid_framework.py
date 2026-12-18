#!/usr/bin/env python3
"""Execute the trusted framework suite with the pinned rootless harness."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from orchestrator.pilot_sandbox import run_fixture
from orchestrator.controller import Controller

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("log", type=Path)
args = parser.parse_args()
c = Controller(ROOT / "state/orchestration.sqlite3")
with c.connection() as db:
    row = c._artifact(db, "ASRLAB-EQUIPMENT-001", "architecture")
    c._verify_architecture_files(row)
schema = Path(row["path"]).parent / "DATABASE_SCHEMA.sql"
files = {path.relative_to(ROOT).as_posix(): path.read_bytes() for path in (ROOT/"framework").glob("*.py")}
files["DATABASE_SCHEMA.sql"] = schema.read_bytes()
proof = run_fixture(files, (ROOT/"tests/hybrid_framework_acceptance.py").read_bytes(), None, "hybrid-framework-fixtures", args.log)
print(proof)
raise SystemExit(proof["exit_code"])
