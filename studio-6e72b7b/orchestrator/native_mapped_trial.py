"""Run a single mapped-writer Developer trial with independently reviewed tests."""
import argparse
import ast
import fcntl
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess

from benchmarks.model_evaluation import ReadOnlyController, existing_models
from benchmarks.model_transport import native
from generators.packages import encoded, write_once
from orchestrator.controller import Controller, digest
from orchestrator.native_profile import OPENCLAW, ROOT, NATIVE, STATE, cli, config, explain, preflight, read
from orchestrator.pilot_sandbox import IMAGE, LIMITS, docker, run_fixture
from orchestrator.runner import DIGEST, TAG, Uncertain

PROJECT = "duration-mapped-01"
STAGE = "native_developer_acceptance"
JOB = f"{PROJECT}:{STAGE}"
FOLLOWUP_STAGE = "native_reviewed_source_completion"
FOLLOWUP_JOB = f"{PROJECT}:{FOLLOWUP_STAGE}"
PROFILE = NATIVE / PROJECT
WORK = PROFILE / "workspaces/developer"
EVIDENCE = PROFILE / "evidence"
EDIT_SESSION = "agent:developer:duration-mapped-edit"
SOURCE = NATIVE / "duration-pilot/evidence/01-create/reviewed-source.txt"
SOURCE_HASH = "feaa72be482e9412716b5af1952a874867977dc0e4a7b801be2b20dc8086815b"
OVERLAY = ROOT / "configs/native-edit-mapped-writer.proposed.json"

TEST = b'''"""Independent synthetic tests for the duration utility."""
import unittest
from duration import total_minutes


class DurationChecks(unittest.TestCase):
    def test_golden_durations(self):
        self.assertEqual(total_minutes([]), 0)
        self.assertEqual(total_minutes([(5, 35), (60, 75), (90, 90)]), 45)
        self.assertEqual(total_minutes([(0, 1440)]), 1440)
        with self.assertRaises(ValueError):
            total_minutes([(20, 10)])

    def test_outside_day(self):
        for pair in ((-1, 20), (20, 1441)):
            with self.subTest(pair=pair), self.assertRaises(ValueError):
                total_minutes([pair])


if __name__ == "__main__":
    unittest.main(verbosity=2)
'''
PROMPTS = {
    "create": "Use the native read tool to read legacy_duration.py. Use the native write tool to create duration.py "
              "as an exact byte-for-byte copy, with all whitespace and the final newline preserved. "
              "Do not change the algorithm, edit files or run commands. After write succeeds, report completion and stop.",
    "observe": "Run exactly python3 -B /agent/check.py using native exec, with awaitResults true and timeoutSeconds 15. "
               "Omit workdir and host. Report the failed source behavior from the real test output. "
               "Do not edit files or run other commands.",
    "repair": "Read diagnostics.txt and duration.py. Use native edit to repair duration.py for the failure. "
              "The contract allows minutes 0 through 1440 inclusive; either endpoint outside those bounds raises ValueError. "
              "Preserve valid durations, zero-length intervals, empty input, and rejection of reversed intervals. "
              "After the edit, explain why the actual test pairs fail and distinguish that from reversed intervals. "
              "Stop once the edit succeeds. Leave the trusted tests alone.",
}


def put(folder, name, data, mode=0o600):
    path = folder / name
    write_once(path, data)
    path.chmod(mode)
    return path


def sandbox(*args):
    command, proc = docker(*args, timeout=25)
    if proc.returncode:
        raise ValueError(proc.stdout.decode(errors="replace"))
    return command, proc.stdout


def fixture():
    preflight()
    if PROFILE.exists() or (os.getuid(), os.getgid()) != (1000, 1000) or native("/api/ps", timeout=6)["models"]:
        raise ValueError("Expected a fresh profile, the ordinary matisse account and an empty Ollama resident list")
    reference = read(NATIVE / "ownership-fixture-01/OWNERSHIP_FIXTURE.json")
    assert reference["namespace_zero_host_identity"] == [1000, 1000]
    _, security = sandbox("info", "--format", "{{json .SecurityOptions}}")
    assert "name=rootless" in json.loads(security)
    _, image = sandbox("image", "inspect", IMAGE, "--format", "{{.Id}}")
    assert image.decode().strip() == IMAGE.split("@")[1]
    PROFILE.mkdir(mode=0o700)
    put(PROFILE, "AUTHORIZATION.json", encoded({
        "reviewer": "BKANBER", "scope": "one disposable Developer edit session plus nonroot tests",
        "overlay_sha256": digest(OVERLAY.read_bytes()), "edit_identity": [0, 0], "host_identity": [1000, 1000],
        "test_identity": [1000, 1000], "maximum_native_turns": 3,
    }))
    work = PROFILE / "deterministic"
    work.mkdir(mode=0o700)
    limits = tuple("--user=0:0" if item == "--user=1000:1000" else item for item in LIMITS)
    assert "--user=0:0" in limits
    common = """
import os, socket, stat, sys
from pathlib import Path
root = Path("/workspace")
status = dict(row.split(":", 1) for row in Path("/proc/self/status").read_text().splitlines())
assert (os.geteuid(), os.getegid()) == (0, 0)
for identity in ("uid", "gid"):
    assert Path("/proc/self/" + identity + "_map").read_text().splitlines()[0].split() == ["0", "1000", "1"]
assert int(status["CapEff"], 16) == int(status["CapBnd"], 16) == 0
assert status["NoNewPrivs"].strip() == "1" and status["Seccomp"].strip() == "2"
assert {name for _, name in socket.if_nameindex()} == {"lo"}
assert not Path("/run/docker.sock").exists() and not Path("/var/run/docker.sock").exists()
mounts = {line.split()[4]: line.split()[5].split(",") for line in Path("/proc/self/mountinfo").read_text().splitlines()}
assert "ro" in mounts["/"] and "rw" in mounts["/workspace"] and "rw" in mounts["/tmp"]
cg = Path("/sys/fs/cgroup")
quota, period = map(int, (cg / "cpu.max").read_text().split())
assert quota == 2 * period
assert (cg / "memory.max").read_text().strip() == "1073741824"
assert (cg / "memory.swap.max").read_text().strip() == "0"
assert (cg / "pids.max").read_text().strip() == "256"
path = root / "native.txt"
first, second = b"alpha\\n", b"alpha\\nbeta\\n"
if sys.argv[1] == "create":
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(first)
    assert path.read_bytes() == first
else:
    assert path.read_bytes() == first
    fd = os.open(root / "next.txt", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(second)
    os.replace(root / "next.txt", path)
    assert path.read_bytes() == second
assert stat.S_IMODE(path.stat().st_mode) == 0o600
print(sys.argv[1] + " completed with all isolation assertions")
"""
    proof = {}
    for stage, exact in (("create", b"alpha\n"), ("edit", b"alpha\nbeta\n")):
        _, output = sandbox("run", "--rm", "--pull=never", *limits,
                            "--mount", f"type=bind,src={work},dst=/workspace", "--entrypoint", "python3",
                            IMAGE, "-I", "-B", "-c", common, stage)
        path = work / "native.txt"
        meta = path.stat()
        assert (meta.st_uid, meta.st_gid, stat.S_IMODE(meta.st_mode)) == (1000, 1000, 0o600)
        assert path.read_bytes() == exact
        proof[stage] = {"sha256": digest(exact), "host_read": "PASS", "host_mode": "0600",
                        "sandbox_output": output.decode().strip()}
    assert not native("/api/ps", timeout=6)["models"]
    put(PROFILE, "DETERMINISTIC_PASS.json", encoded({"steps": proof, "inference_calls": 0, "rootless": True}))
    prepare()
    print(json.dumps(proof, indent=2))


def prepare():
    (PROFILE / "cli-home").mkdir(mode=0o700)
    WORK.mkdir(parents=True, mode=0o700)
    put(PROFILE, "gateway-token", secrets.token_urlsafe(48).encode())
    legacy = SOURCE.read_bytes()
    assert digest(legacy) == SOURCE_HASH
    put(WORK, "legacy_duration.py", legacy, 0o444)
    put(WORK, "AGENTS.md", b"Use only native read, write, or edit as instructed. No shell or external services.\n", 0o444)
    edit = config(PROFILE, "edit")
    edit["agents"]["defaults"]["skipBootstrap"] = True
    edit["agents"]["entries"]["developer"]["sandbox"].update(read(OVERLAY)["agents"]["entries"]["developer"]["sandbox"])
    edit["agents"]["defaults"]["sandbox"]["docker"]["containerPrefix"] = "asrlab-mapped-edit-"
    edit["agents"]["entries"] = {"developer": edit["agents"]["entries"]["developer"]}
    test = config(PROFILE, "test", "developer")
    test["agents"]["defaults"]["skipBootstrap"] = True
    test["agents"]["defaults"]["sandbox"]["docker"]["containerPrefix"] = "asrlab-mapped-test-"
    test["agents"]["entries"]["developer"]["workspace"] = str(PROFILE / "reviewed-tests")
    test["agents"]["entries"] = {"developer": test["agents"]["entries"]["developer"]}
    put(PROFILE, "edit.json", encoded(edit))
    put(PROFILE, "test.json", encoded(test))
    for mode in ("edit", "test"):
        settings = read(PROFILE / f"{mode}.json")
        assert settings["tools"]["exec"]["host"] == "sandbox" and not settings["tools"]["elevated"]["enabled"]
        assert settings["tools"]["exec"]["security"] == ("deny" if mode == "edit" else "full")
        process = cli(PROFILE, mode, "config", "validate")
        if process.returncode:
            raise ValueError(f"{mode} configuration rejected: {process.stdout.decode()} {process.stderr.decode()}")
        if mode == "test":
            tests = PROFILE / "reviewed-tests"
            tests.mkdir(mode=0o700)
            subprocess.run(["setfacl", "-m", "u:100999:rx", str(tests)], check=True)
        proof = explain(PROFILE, mode, "developer")
        put(EVIDENCE, f"policy-{mode}.json", encoded(proof))


def reviewed_source(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
        raise ValueError("Expected a bounded regular Python source file")
    data = path.read_bytes()
    tree = ast.parse(data)
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef) or tree.body[0].name != "total_minutes":
        raise ValueError("Unexpected public source shape")
    if any(isinstance(node, (ast.Import, ast.ImportFrom)) or
           isinstance(node, ast.Name) and node.id in {"open", "exec", "eval", "__import__", "compile", "getattr"} or
           isinstance(node, ast.Attribute) and node.attr.startswith("__") for node in ast.walk(tree)):
        raise ValueError("Source contains effects outside the synthetic fixture")
    return data


def native_result(step, payload):
    metadata = payload["meta"]["agentMeta"]
    receipt = metadata["terminalReceipt"]
    if (receipt["effective"]["provider"], receipt["effective"]["model"], receipt["rerouted"]) != ("ollama", TAG, False):
        raise Uncertain("Native receipt did not attest to the exact local route")
    runtime, = existing_models({"tag": TAG, "manifest_sha256": DIGEST})
    if runtime["context_length"] != 16384:
        raise Uncertain("Unexpected Ollama context")
    required = {"create": {"read", "write"}, "observe": {"exec"}, "repair": {"read", "edit"}}[step]
    return required <= set(receipt["successfulToolNames"]), runtime


def operator_turn(step, sha=None):
    preflight()
    assert (PROFILE / "DETERMINISTIC_PASS.json").is_file()
    with ReadOnlyController(STATE / "orchestration.sqlite3").connection() as db:
        if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
            raise ValueError("Historical controller is active or needs reconciliation")
    followup = step != "create" and (EVIDENCE / "01-create/REVIEWED_CREATION.json").is_file()
    job, stage = (FOLLOWUP_JOB, FOLLOWUP_STAGE) if followup else (JOB, STAGE)
    infrastructure_retry = (EVIDENCE / "02-observe/TEST_MOUNT_RECONCILIATION.json").is_file()
    if step == "observe":
        source = reviewed_source(WORK / "duration.py")
        expected_sha = read(EVIDENCE / "01-create/REVIEWED_CREATION.json")["source_sha256"] if followup else SOURCE_HASH
        if not sha or digest(source) != sha or sha != expected_sha:
            raise ValueError("Exact reviewed original source SHA-256 is required")
        test_root = PROFILE / "reviewed-tests"
        if infrastructure_retry:
            assert (test_root / "duration.py").read_bytes() == source and (test_root / "check.py").read_bytes() == TEST
        else:
            put(test_root, "duration.py", source, 0o444)
            put(test_root, "check.py", TEST, 0o444)
    if step == "repair" and not (WORK / "diagnostics.txt").is_file():
        raise ValueError("Extract the actual native exec result before authorizing a repair")
    controller = Controller(NATIVE / "orchestration.sqlite3")
    with controller.transaction() as db:
        db.execute("INSERT OR IGNORE INTO projects VALUES(?,?)", (PROJECT, "Disposable duration source repair"))
        db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,NULL)", (job, PROJECT, stage, "READY"))
        state, token = db.execute("SELECT status,token FROM jobs WHERE id=?", (job,)).fetchone()
        expected = list(PROMPTS).index(step) - int(followup)
        prior = [row for row in db.execute("SELECT batch,seq,state FROM job_attempts WHERE job=?", (job,))
                 if not (infrastructure_retry and row["batch"] == "turn-observe" and row["seq"] == 1
                         and row["state"] in {"INVALID", "INTERRUPTED"})]
        if len(prior) != expected or any(row["state"] != "VALID" for row in prior) or state not in {"RUNNING", "READY"}:
            raise ValueError("Native turns must follow the bounded reviewed sequence")
    if state == "READY":
        _, token = controller.claim(PROJECT, stage)
    seq = controller.begin(job, token, f"turn-{step}")
    out = EVIDENCE / f"{list(PROMPTS).index(step) + 1:02}-{step}"
    if step == "observe" and infrastructure_retry:
        out = out.with_name("02-observe-retry")
    message = PROMPTS[step].encode()
    put(out, "prompt.txt", message)
    mode = "test" if step == "observe" else "edit"
    session = ("agent:developer:duration-mapped-test-retry" if infrastructure_retry else
               "agent:developer:duration-mapped-test") if mode == "test" else EDIT_SESSION
    try:
        existing_models({"tag": TAG, "manifest_sha256": DIGEST})
        cmd = cli(PROFILE, mode, "agent", "--local", "--agent", "developer", "--session-key", session,
                  "--message-file", "-", "--thinking", "off", "--timeout", "95", "--json",
                  timeout=115, input_bytes=message)
        put(out, "response.json", cmd.stdout)
        put(out, "stderr.txt", cmd.stderr)
        if cmd.returncode:
            raise Uncertain(f"Native turn exited {cmd.returncode}")
        payload = json.loads(cmd.stdout)
        passed, runtime = native_result(step, payload)
        put(out, "runtime.json", encoded(runtime))
    except (OSError, ValueError, KeyError, Uncertain, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        controller.receipt(job, token, f"turn-{step}", seq, "UNCERTAIN", {"error": str(error)})
        raise
    summary = {"step": step, "native_tools_passed": passed, "response_sha256": digest(cmd.stdout)}
    if passed and step == "create":
        passed = digest(reviewed_source(WORK / "duration.py")) == SOURCE_HASH
    if passed and step == "observe":
        try:
            diagnostics(out, payload)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            passed = False
            summary["test_evidence_error"] = str(error)
    if not passed:
        controller.receipt(job, token, f"turn-{step}", seq, "INVALID", summary)
        controller.complete(job, token, "FAILED", f"{step} did not meet native acceptance")
    else:
        controller.receipt(job, token, f"turn-{step}", seq, "VALID", summary,
                           payload=encoded(summary), baseline=digest(message))
    print(json.dumps({**summary, "accepted": passed}, indent=2))


def diagnostics(out, payload):
    sid = payload["meta"]["agentMeta"]["sessionId"]
    db = PROFILE / "openclaw-state/agents/developer/agent/openclaw-agent.sqlite"
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        events = conn.execute(
            "SELECT event_json,event_zstd FROM transcript_events WHERE session_id=? AND message_role='toolResult' ORDER BY seq",
            (sid,),
        ).fetchall()
    for raw, blob in events:
        if blob is not None:
            raw = subprocess.check_output(
                [str(OPENCLAW / "node/bin/node"), "-e",
                 "process.stdout.write(require('zlib').zstdDecompressSync(require('fs').readFileSync(0)))"],
                input=blob, timeout=8,
            )
        message = json.loads(raw)["message"]
        details = message.get("details", {})
        text = details.get("aggregated", "")
        if message["toolName"] == "exec" and details.get("exitCode") == 1 and "test_outside_day" in text and "ValueError not raised" in text:
            put(out, "native-test-failure.json", encoded(message))
            put(WORK, "diagnostics.txt", text.encode(), 0o444)
            return
    raise ValueError("The preserved transcript lacks the expected real source defect result")


def finish(sha):
    preflight()
    controller = Controller(NATIVE / "orchestration.sqlite3")
    creation = EVIDENCE / "01-create/REVIEWED_CREATION.json"
    followup = creation.is_file()
    job = FOLLOWUP_JOB if followup else JOB
    original = read(creation)["source_sha256"] if followup else SOURCE_HASH
    with controller.connection() as db:
        state, token = db.execute("SELECT status,token FROM jobs WHERE id=?", (job,)).fetchone()
        infrastructure_retry = (EVIDENCE / "02-observe/TEST_MOUNT_RECONCILIATION.json").is_file()
        states = [r["state"] for r in db.execute("SELECT batch,seq,state FROM job_attempts WHERE job=?", (job,))
                  if not (infrastructure_retry and r["batch"] == "turn-observe" and r["seq"] == 1
                          and r["state"] in {"INVALID", "INTERRUPTED"})]
    candidate = reviewed_source(WORK / "duration.py")
    if state != "RUNNING" or states != ["VALID"] * (2 if followup else 3) or not sha or digest(candidate) != sha or sha == original:
        raise ValueError("Review the repaired source and verify all three native receipts before acceptance")
    wrapper = b"""from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent / 'app'))
from check_fixture import DurationChecks
"""
    proof = run_fixture({"duration.py": candidate, "check_fixture.py": TEST}, wrapper, None,
                        PROJECT, EVIDENCE / "INDEPENDENT.log")
    state = "SUCCEEDED" if proof["exit_code"] == 0 else "FAILED"
    status = {"state": state, "prior_source_sha256": original, "repaired_source_sha256": sha,
              "tests": proof, "native_turns": 3 + int(infrastructure_retry), "tool_write_verified": True, "tool_edit_verified": True,
              "native_exec_verified": True, "genuine_source_failure_verified": True, "application_author": TAG}
    put(EVIDENCE, "ACCEPTANCE.json", encoded(status))
    controller.complete(job, token, state, "Independent reviewed source tests finished")
    print(json.dumps(status, indent=2))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("fixture", *PROMPTS, "finish"))
    parser.add_argument("--reviewed-sha")
    args = parser.parse_args()
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.step == "fixture":
            fixture()
        elif args.step == "finish":
            finish(args.reviewed_sha)
        else:
            operator_turn(args.step, args.reviewed_sha)


if __name__ == "__main__":
    main()
