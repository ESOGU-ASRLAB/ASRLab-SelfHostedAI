"""Run reviewed candidate bytes using the verified rootless Docker isolation profile."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

from generators.packages import write_once
from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import digest
from orchestrator.runner import Uncertain

RUNTIME = Path.home() / ".local/share/asrlab-docker"
IMAGE = "openclaw-sandbox@sha256:cc1ccaf8acc36904bf62587103c8b6f9a024ec1b2911ac60a57b099bccd698cb"
PREFLIGHT_MARKER = "ASRLAB_SANDBOX_PREFLIGHT_OK"
RUNNER_RESULT_PREFIX = "ASRLAB_TEST_RUNNER_RESULT:"
LIMITS = ("--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
          "--user=1000:1000", "--cpus=2", "--memory=1g", "--memory-swap=1g", "--pids-limit=256",
          "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777")
PROBE = b"""
import os, socket, sys
from pathlib import Path
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
assert os.geteuid() == 1000 and os.getegid() == 1000
assert int(status['CapEff'], 16) == 0 and status['NoNewPrivs'].strip() == '1' and status['Seccomp'].strip() == '2'
assert {name for _, name in socket.if_nameindex()} == {'lo'}
assert not Path('/run/docker.sock').exists() and not Path('/var/run/docker.sock').exists()
mounts = {row.split()[4]: row.split()[5].split(',') for row in Path('/proc/self/mountinfo').read_text().splitlines()}
assert 'ro' in mounts['/'] and 'ro' in mounts['/inputs'] and 'rw' in mounts['/tmp']
limits = Path('/sys/fs/cgroup')
quota, period = (limits/'cpu.max').read_text().split()
assert int(quota) == 2*int(period)
assert (limits/'memory.max').read_text().strip() == '1073741824'
assert (limits/'memory.swap.max').read_text().strip() == '0'
assert (limits/'pids.max').read_text().strip() == '256'
print('ASRLAB_SANDBOX_PREFLIGHT_OK', flush=True)
os.chdir('/inputs')
import unittest
sys.path.insert(0, '/inputs')
program = unittest.main(module='recovery_acceptance', argv=['unittest', '-v', *sys.argv[1:]], exit=False)
raise SystemExit(0 if program.result.wasSuccessful() and program.result.testsRun else 1)
"""


def parse_runner_result(stdout_bytes):
    """Parse structured runner result emitted by the trusted test wrapper, if present."""
    text = stdout_bytes.decode("utf-8", errors="replace")
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith(RUNNER_RESULT_PREFIX):
            raw_json = stripped[len(RUNNER_RESULT_PREFIX):].strip()
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict) and isinstance(parsed.get("phase"), str):
                    return parsed
            except ValueError:
                return None
    return None


def docker(*args, timeout=35):
    command = (str(RUNTIME / "bin/docker"), "--host", f"unix:///run/user/{os.getuid()}/asrlab-docker/docker.sock", *args)
    env = {"PATH": os.defpath, "DOCKER_CONFIG": str(RUNTIME / "cli")}
    try:
        result = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise Uncertain("Sandbox client timed out. Reconcile its labeled container before retrying.") from error
    return command, result


def run_fixture(files, tests, method, token, log):
    _, daemon = docker("info", "--format", "{{json .SecurityOptions}}")
    _, image = docker("image", "inspect", IMAGE, "--format", "{{.Id}}")
    if daemon.returncode or image.returncode or not any("name=rootless" in opt for opt in json.loads(daemon.stdout)):
        raise OSError("The verified rootless daemon and local image are required")
    if image.stdout.decode().strip() != IMAGE.split("@")[1]:
        raise OSError("Pinned sandbox image identity differs")
    package = ArtifactSet.capture({**{"app/" + name: raw for name, raw in files.items()},
                                   "recovery_acceptance.py": tests, "verify.py": PROBE})
    with tempfile.TemporaryDirectory(prefix="asrlab-recovery-") as folder:
        root = Path(folder)
        for name, raw in package.files:
            path = root / name
            write_once(path, raw)
            path.chmod(0o444)
        for directory, _, _ in os.walk(root):
            Path(directory).chmod(0o755)
        package.require(ArtifactSet.capture({name: (root/name).read_bytes() for name, _ in package.files}).sha256)
        args = [method] if method else []
        cmd, result = docker("run", "--rm", "--pull=never", "--label", f"org.asrlab.recovery={token}", *LIMITS,
                             "--mount", f"type=bind,src={root},dst=/inputs,readonly",
                             "--entrypoint", "python3", IMAGE, "-I", "-B", "/inputs/verify.py", *args,
                             timeout=55)
    raw_log = (shlex.join(cmd) + "\n").encode() + result.stdout + f"\n[exit {result.returncode}]\n".encode()
    write_once(log, raw_log)
    preflight_ok = PREFLIGHT_MARKER.encode("ascii") in result.stdout
    if not preflight_ok:
        raise OSError("Sandbox preflight failed before test execution. See the recorded log.")
    runner_result = parse_runner_result(result.stdout)
    if runner_result is not None:
        phase = runner_result.get("phase")
        code = result.returncode
        valid = (
            (code == 0 and phase == "executed" and runner_result.get("passed") is True
             and int(runner_result.get("tests_run", 0)) > 0
             and int(runner_result.get("executed_non_skipped", 0)) > 0
             and b"Ran " in result.stdout)
            or (code == 1 and phase == "executed" and runner_result.get("passed") is False
                and int(runner_result.get("tests_run", 0)) > 0
                and b"Ran " in result.stdout)
            or (code == 2 and phase == "vacuous")
            or (code == 3 and phase == "import_error")
            or (code == 4 and phase in {"syntax_error", "load_error"})
        )
        if not valid:
            raise OSError(f"Trusted test runner returned inconsistent status (exit={code}, phase={phase}). See the recorded log.")
        return {
            "exit_code": code,
            "log_sha256": digest(raw_log),
            "image": IMAGE,
            "preflight_ok": True,
            "runner_result": runner_result,
        }
    if result.returncode not in {0, 1} or b"Ran " not in result.stdout:
        raise OSError("Sandbox or trusted test preflight failed. See the recorded log.")
    return {"exit_code": result.returncode, "log_sha256": digest(raw_log), "image": IMAGE, "preflight_ok": True, "runner_result": None}
