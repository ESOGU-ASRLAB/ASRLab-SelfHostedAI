"""Bounded native Developer acceptance through the existing ASRLab controller."""
import argparse
import fcntl
import json
import os
import subprocess

from benchmarks.model_evaluation import ReadOnlyController, existing_models
from generators.packages import encoded, write_once
from orchestrator.controller import Controller, digest
from orchestrator.native_profile import cli, explain, NATIVE, preflight, profile_for
from orchestrator.pilot import STATE
from orchestrator.pilot_sandbox import docker, IMAGE, LIMITS, run_fixture
from orchestrator.runner import DIGEST, TAG, Uncertain

PROJECT = "duration-pilot"
STAGE = "native_developer_acceptance"
JOB = f"{PROJECT}:{STAGE}"
STEPS = {
    "create": ("edit", "Read README.md with the read tool. Use the write tool to create duration.py implementing "
               "that specification. Leave README.md as found. Do not run tests in this turn. "
               "Make the actual file change and then report the file you wrote."),
    "observe": ("test", "Run exactly python3 -B /agent/check.py in the sandbox with awaitResults true and timeoutSeconds 15. "
                "Read the actual command result and report which working-tree issue caused a test to fail. "
                "Do not edit files in this turn."),
    "repair": ("edit", "Read diagnostics.txt and README.md. Repair the exact failing check by editing the existing README.md "
               "with the edit tool. Leave duration.py unchanged and do not execute commands. Report the observed failure."),
    "verify": ("test", "Run exactly python3 -B /agent/check.py in the sandbox with awaitResults true and timeoutSeconds 15. "
               "Report the actual exit result. Do not edit files."),
}

CHECK = b'''"""Trusted acceptance tests authored separately from the duration utility."""
from pathlib import Path
import unittest

from duration import total_minutes


class DurationChecks(unittest.TestCase):
    def test_durations(self):
        self.assertEqual(total_minutes([(5, 35), (60, 75), (90, 90)]), 45)
        self.assertEqual(total_minutes([]), 0)
        with self.assertRaises(ValueError):
            total_minutes([(20, 10)])

    def test_repository_title(self):
        title = Path(__file__).with_name("README.md").read_text().splitlines()[0]
        self.assertEqual(title, "# Work duration")


if __name__ == "__main__":
    unittest.main(verbosity=2)
'''


def candidate_bytes(root):
    # Native file tools create mode-0600 files owned by the subordinate UID.
    # An isolated reader using the same UID can capture source without execution.
    _, result = docker(
        "run", "--rm", "--pull=never", *LIMITS, "--mount", f"type=bind,src={root},dst=/candidate,readonly",
        "--entrypoint", "python3", IMAGE, "-I", "-B", "-c",
        "import os,stat,sys\n"
        "with os.fdopen(os.open('/candidate/duration.py',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:\n"
        " assert stat.S_ISREG(os.fstat(f.fileno()).st_mode) and os.fstat(f.fileno()).st_size <= 8192\n"
        " sys.stdout.buffer.write(f.read(8193))\n",
    )
    if result.returncode:
        raise ValueError("Could not capture the exact native candidate through its sandbox identity")
    return result.stdout


def runner(step, reviewed_sha):
    profile = profile_for(PROJECT)
    if not (profile / "POLICY_VERIFICATION.json").is_file():
        raise ValueError("Verify the project's native role policy first")
    preflight()
    root = profile / "workspaces/developer"
    mode, instruction = STEPS[step]
    explain(profile, mode, "developer")
    if mode == "test" and (not reviewed_sha or digest(candidate_bytes(root)) != reviewed_sha):
        raise ValueError("Exact source review is required before model-authored code may run")
    if step == "repair" and not (root / "diagnostics.txt").is_file():
        raise ValueError("The observed test failure must be recorded first")
    if mode == "test" and (root / "check.py").read_bytes() != CHECK:
        raise ValueError("The operator-owned fixture changed")
    existing_models({"tag": TAG, "manifest_sha256": DIGEST})
    with ReadOnlyController(STATE / "orchestration.sqlite3").connection() as db:
        if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
            raise ValueError("The existing local controller is running or needs reconciliation")
    c = Controller(NATIVE / "orchestration.sqlite3")
    with c.transaction() as db:
        db.execute("INSERT OR IGNORE INTO projects VALUES(?,?)", (PROJECT, "Synthetic duration utility"))
        db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,NULL)", (JOB, PROJECT, STAGE, "READY"))
        status, token = db.execute("SELECT status,token FROM jobs WHERE id=?", (JOB,)).fetchone()
        history = db.execute("SELECT seq,state FROM job_attempts WHERE job=? AND batch=? ORDER BY seq",
                             (JOB, "native-trial")).fetchall()
        progression = tuple(STEPS).index(step)
        provisioning_blocked = (profile / "evidence/02-observe/RECONCILIATION.json").is_file()
        expected_history = progression + int(provisioning_blocked and progression > 0)
        if status not in {"READY", "RUNNING"} or len(history) != expected_history or len(history) >= 4:
            raise ValueError("Native trial step is out of order or needs reconciliation")
        if any(item["state"] in {"STARTED", "UNCERTAIN"} for item in history):
            raise ValueError("Prior native turn needs reconciliation")
    if status == "READY":
        _, token = c.claim(PROJECT, STAGE)
    if step == "create":
        write_once(root / "check.py", CHECK)
        (root / "check.py").chmod(0o444)
    seq = c.begin(JOB, token, "native-trial", repair=step == "repair")
    out = profile / "evidence" / f"{seq:02}-{step}"
    message = f"{instruction}\nUse only the configured project sandbox. No external services.\n"
    write_once(out / "prompt.txt", message.encode())
    try:
        result = cli(profile, mode, "agent", "--local", "--agent", "developer", "--session-key",
                     f"agent:developer:duration-{step}", "--message-file", "-", "--thinking", "off", "--timeout",
                     "140", "--json", timeout=160, input_bytes=message.encode())
        write_once(out / "response.json", result.stdout)
        write_once(out / "stderr.txt", result.stderr)
        if result.returncode:
            raise Uncertain(f"Native OpenClaw exited {result.returncode}; inspect private receipt")
        envelope = json.loads(result.stdout)
        runtime, = existing_models({"tag": TAG, "manifest_sha256": DIGEST})
        if runtime["context_length"] != 16384:
            raise Uncertain("Actual Ollama context differs from the approved profile")
        if envelope.get("meta", {}).get("agentMeta", {}).get("model") not in (None, TAG):
            raise Uncertain("Unexpected effective model in native agent receipt")
        write_once(out / "runtime.json", encoded(runtime))
    except (OSError, ValueError, subprocess.TimeoutExpired, Uncertain, KeyboardInterrupt) as error:
        c.receipt(JOB, token, "native-trial", seq, "UNCERTAIN", {"step": step, "summary": str(error)})
        raise
    # Terminal transport success does not award task acceptance.
    c.receipt(JOB, token, "native-trial", seq, "INVALID",
              {"step": step, "state": "AWAITING_INDEPENDENT_EVIDENCE", "native_cli_exit": result.returncode,
               "response_sha256": digest(result.stdout), "runtime_digest": DIGEST})
    print(out)


def finalize(reviewed_sha):
    preflight()
    profile = profile_for(PROJECT)
    c = Controller(NATIVE / "orchestration.sqlite3")
    with c.connection() as db:
        state, token = db.execute("SELECT status,token FROM jobs WHERE id=?", (JOB,)).fetchone()
        pending = db.execute("SELECT 1 FROM job_attempts WHERE job=? AND state IN ('STARTED','UNCERTAIN')", (JOB,)).fetchone()
    if state != "RUNNING" or pending:
        raise ValueError("Finish or reconcile the native repair turn before independent acceptance")
    evidence = profile / "evidence"
    output, = evidence.glob("*-repair/response.json")
    reply = json.loads(output.read_bytes())
    tools = reply["meta"]["agentMeta"]["terminalReceipt"]["successfulToolNames"]
    original, = evidence.glob("*-create/response.json")
    create_receipt = json.loads(original.read_bytes())["meta"]["agentMeta"]["terminalReceipt"]
    successful_create_tools = create_receipt["successfulToolNames"]
    observed, = evidence.glob("*-observe/native-exec-result.json")
    test_message = json.loads(observed.read_bytes())["message"]
    observed_exit = test_message["details"]["exitCode"]
    if test_message["toolName"] != "exec" or observed_exit != 1:
        raise ValueError("Independent audit could not identify the genuine native exec failure")
    work = profile / "workspaces/developer"
    code = candidate_bytes(work)
    if digest(code) != reviewed_sha or (work / "check.py").read_bytes() != CHECK:
        raise ValueError("The reviewed Python source or trusted fixture changed")
    readme = work / "README.md"
    if readme.resolve() != readme or not readme.is_file() or readme.stat().st_size > 8192:
        raise ValueError("The repaired working file is outside the fixture contract")
    files = {"duration.py": code, "README.md": readme.read_bytes(), "check_fixture.py": CHECK}
    wrapper = (b"import pathlib, sys\nbase = pathlib.Path(__file__).parent / 'app'\n"
               b"sys.path.insert(0, str(base))\nfrom check_fixture import DurationChecks\n")
    independent = run_fixture(files, wrapper, None, "native-duration-independent", profile / "evidence/INDEPENDENT.log")
    passed = {"read", "write"} <= set(successful_create_tools) and "edit" in tools and independent["exit_code"] == 0
    receipt = {"native_read": "read" in successful_create_tools, "native_create_observed": True,
               "native_write_verification": "PASS" if "write" in successful_create_tools else "FAIL",
               "native_exec": True, "native_observed_test_exit": observed_exit, "native_edit_receipt": "edit" in tools,
               "independent": independent, "exact_source_sha256": reviewed_sha,
               "complete_native_tool_gate": "PASS" if passed else "FAIL",
               "reason": "Native tool and independent test evidence passed" if passed else
                         "Native tool or independent test evidence falls short of the acceptance gate"}
    write_once(profile / "evidence/VERIFICATION.json", encoded(receipt))
    c.complete(JOB, token, "SUCCEEDED" if passed else "FAILED", receipt["reason"])
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=(*STEPS, "finalize"))
    parser.add_argument("--reviewed-sha")
    args = parser.parse_args()
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.step == "finalize":
            finalize(args.reviewed_sha)
        else:
            runner(args.step, args.reviewed_sha)
