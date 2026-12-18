#!/usr/bin/env python3
"""Verify the role mount boundaries with disposable Docker fixtures."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path.home() / ".local/share"
PROFILE = RUNTIME / "asrlab-openclaw/sdlc"
DOCKER = [str(RUNTIME / "asrlab-docker/bin/docker"),
          "--host", f"unix:///run/user/{os.getuid()}/asrlab-docker/docker.sock"]
IMAGE = "sha256:cc1ccaf8acc36904bf62587103c8b6f9a024ec1b2911ac60a57b099bccd698cb"
LIMITS = ["run", "--rm", "--network=none", "--read-only", "--cap-drop=ALL",
          "--security-opt=no-new-privileges", "--user=1000:1000", "--cpus=2",
          "--memory=1g", "--memory-swap=1g", "--pids-limit=256"]
FIXTURE = """
from pathlib import Path
import os
import stat

assert os.getuid() == 1000
source = Path('/input', __import__('sys').argv[1])
assert source.read_text() == 'ASRLAB_ROLE_FIXTURE'
try:
    source.write_text('overwrite')
except OSError:
    pass
else:
    raise ValueError('Read-only input was writable')
destination = Path('/output', source.name)
fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as out:
    out.write('ASRLAB_ROLE_FIXTURE')
assert stat.S_IMODE(destination.stat().st_mode) == 0o600
assert destination.read_text() == 'ASRLAB_ROLE_FIXTURE'
destination.unlink()
assert not Path('/var/run/docker.sock').exists()
assert not Path('/controller').exists()
print('PASS')
"""


def docker(*args):
    return subprocess.run([*DOCKER, *args], check=True, capture_output=True, text=True)


def acl(path, *entries):
    subprocess.run(["setfacl", "-m", ",".join(entries), str(path)], check=True)


def main():
    security = json.loads(docker("info", "--format", "{{json .SecurityOptions}}").stdout)
    if not any("name=rootless" in item for item in security):
        raise ValueError("The expected rootless Docker endpoint is required")
    raw = docker(*LIMITS, "--entrypoint=cat", IMAGE, "/proc/self/uid_map").stdout
    ranges = [tuple(map(int, line.split())) for line in raw.splitlines()]
    if (0, os.getuid(), 1) not in ranges:
        raise ValueError("Rootless container UID 0 must map to the operator")
    uid, = [host + 1000 - inside for inside, host, count in ranges if inside <= 1000 < inside + count]
    if uid in {0, os.getuid()}:
        raise ValueError("Role UID must use a subordinate mapping")
    results = {}
    for role in json.loads((ROOT / "contracts/roles.json").read_text()):
        workspace = PROFILE / role / "work"
        inputs = workspace / "input"
        outputs = workspace / "output"
        acl(inputs, f"u:{uid}:r-x")
        acl(outputs, f"u:{uid}:rwx")
        with tempfile.NamedTemporaryFile(prefix=".asrlab-probe-", dir=inputs) as source:
            source.write(b"ASRLAB_ROLE_FIXTURE")
            source.flush()
            item = Path(source.name)
            acl(item, f"u:{uid}:r--")
            result = docker(*LIMITS, "--mount", f"type=bind,src={inputs},dst=/input,readonly",
                            "--mount", f"type=bind,src={outputs},dst=/output",
                            "--entrypoint=python3", IMAGE, "-I", "-B", "-c", FIXTURE, item.name)
            if result.stdout.strip() != "PASS":
                raise ValueError(f"Unexpected fixture output for {role}")
            results[role] = result.returncode
    print(json.dumps({"subordinate_uid": uid, "exit_codes": results}, indent=2))


if __name__ == "__main__":
    main()
