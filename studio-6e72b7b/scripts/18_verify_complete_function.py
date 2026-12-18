#!/usr/bin/env python3
"""Validate known-correct extraction and all three negative acceptance fixtures in rootless Docker."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmarks.complete_function_evaluation import FIXTURE_LOG, ROOT, STATE, SUITE, TASKS, extract
from benchmarks.model_evaluation import ReadOnlyController
from orchestrator.controller import digest
from orchestrator.hybrid_recovery import Experiment
from orchestrator.pilot_sandbox import run_fixture
from generators.packages import encoded, write_once

inputs,_,_=Experiment(ReadOnlyController(STATE/"orchestration.sqlite3")).inputs()
namespace={"id":"fixture","path":"arithmetic_fixture.py","kind":"function","signature":"combine(left, right)","imports":[]}
original="```python\r\ndef combine(left, right):\r\n    return left + right  \r\n```"
unit, fixture=extract(original,namespace)
sources={"register":"def create(db, fields, stamp):\n    return {}",
         "history_append":"def append_history(db, equipment_id, fields, stamp):\n    return {}",
         "search":"def search(db, query, status):\n    return []"}
checks=[("correct-extraction-read-only",{"arithmetic_fixture.py":fixture},
         (ROOT/"tests/complete_function_sandbox_fixture.py").read_bytes(),None,0)]
for key, source in sources.items():
    task=TASKS[key]
    unit, extracted=extract(source,task)
    checks.append((key,{**inputs,task["path"]:extracted},SUITE.read_bytes(),task["test"],1))
cases=[]
for name, files, tests, method, expected in checks:
    log=ROOT/"logs/complete-function-fixtures"/f"{name}.log"
    result=run_fixture(files,tests,method,"complete-function-fixtures",log)
    if result["exit_code"]!=expected:
        raise SystemExit(f"Unexpected trusted fixture result: {name}")
    cases.append({"case":name,"exit_code":result["exit_code"],"log":log.relative_to(ROOT).as_posix(),
                  "sha256":digest(log.read_bytes())})
write_once(FIXTURE_LOG, encoded({"cases":cases,"tests_sha256":digest(SUITE.read_bytes())}))
print(FIXTURE_LOG)
