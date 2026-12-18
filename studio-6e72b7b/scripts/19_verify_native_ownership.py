#!/usr/bin/env python3
"""Test rootless native-workspace ownership with deterministic bytes and zero inference."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
from shutil import disk_usage
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.model_transport import native
from generators.packages import encoded, write_once
from orchestrator.pilot_sandbox import IMAGE, LIMITS, docker

GUEST_USER = (1000, 1000)
CREATED = b"duration fixture\nnew line\n"
EDITED = b"duration fixture\nupdated line\n"
PROBE = """
import hashlib, json, os, socket, stat, tempfile
from pathlib import Path
root = Path("/workspace")
pid = Path("/proc/self")
status = dict(line.split(":", 1) for line in (pid / "status").read_text().splitlines())
assert os.geteuid() == os.getegid() == 1000
assert int(status["CapEff"], 16) == 0 and status["NoNewPrivs"].strip() == "1"
assert status["Seccomp"].strip() == "2"
assert {name for _, name in socket.if_nameindex()} == {"lo"}
assert not Path("/var/run/docker.sock").exists() and not Path("/run/docker.sock").exists()
mounts = {line.split()[4]: line.split()[5].split(",") for line in (pid / "mountinfo").read_text().splitlines()}
assert "ro" in mounts["/"] and "rw" in mounts["/workspace"]
cgroup = Path("/sys/fs/cgroup")
quota, period = map(int, (cgroup / "cpu.max").read_text().split())
assert quota == 2 * period
assert (cgroup / "memory.max").read_text().strip() == "1073741824"
assert (cgroup / "memory.swap.max").read_text().strip() == "0"
assert (cgroup / "pids.max").read_text().strip() == "256"
file = root / "candidate.txt"
original = b"duration fixture\\nnew line\\n"
edited = b"duration fixture\\nupdated line\\n"
descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(descriptor, "wb") as stream:
    stream.write(original)
assert file.read_bytes() == original and stat.S_IMODE(file.stat().st_mode) == 0o600
with tempfile.NamedTemporaryFile(dir=root, delete=False) as replacement:
    replacement.write(file.read_bytes().replace(b"new line", b"updated line"))
os.replace(replacement.name, file)
assert file.read_bytes() == edited and stat.S_IMODE(file.stat().st_mode) == 0o600
print(json.dumps({"uid_map": (pid / "uid_map").read_text(), "gid_map": (pid / "gid_map").read_text(),
                  "created_sha256": hashlib.sha256(original).hexdigest(),
                  "edited_sha256": hashlib.sha256(edited).hexdigest(),
                  "container_uid": os.geteuid(), "container_gid": os.getegid(), "sandbox_checks": "PASS"}))
"""


def mapped_id(mapping, identity):
    for line in mapping.splitlines():
        inside, outside, length = map(int, line.split())
        if inside <= identity < inside + length:
            return outside + identity - inside
    raise ValueError(f"Container identity {identity} absent from kernel map")


def checked_docker(*arguments):
    command, result = docker(*arguments)
    if result.returncode:
        raise RuntimeError(result.stdout.decode(errors="replace"))
    return shlex.join(command), result.stdout


def probe(folder, options=()):
    workspace = folder / "workspace"
    workspace.mkdir(parents=True, mode=0o700)
    for option in options:
        subprocess.run(["setfacl", "-m", option, str(workspace)], check=True)
    command, payload = checked_docker(
        "run", "--rm", "--pull=never", *LIMITS,
        "--mount", f"type=bind,source={workspace},target=/workspace",
        "--entrypoint", "python3", IMAGE, "-I", "-B", "-c", PROBE,
    )
    result = json.loads(payload)
    file = workspace / "candidate.txt"
    metadata = file.stat()
    result.update(command=command, host_file_uid=metadata.st_uid, host_file_gid=metadata.st_gid,
                  host_file_mode=oct(metadata.st_mode & 0o777))
    try:
        raw = file.read_bytes()
        result.update(host_read="PASS" if raw == EDITED else "WRONG_BYTES",
                      host_sha256=hashlib.sha256(raw).hexdigest())
    except PermissionError:
        result["host_read"] = "EACCES"
    result["file_access_acl"] = subprocess.check_output(["getfacl", "-cn", str(file)], text=True)
    assert result["created_sha256"] == hashlib.sha256(CREATED).hexdigest()
    assert result["edited_sha256"] == hashlib.sha256(EDITED).hexdigest()
    return result


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    output = args.evidence.resolve()
    if not output.is_relative_to(ROOT / "state/native_openclaw") or output.exists():
        raise ValueError("Use a fresh private directory under state/native_openclaw")
    free = disk_usage(ROOT).free
    if free < 15 * 1024**3 + 32 * 1024**2:
        raise ValueError("The 15 GiB storage reserve would be at risk")
    with (ROOT / "state/model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = native("/api/ps", timeout=8)["models"]
        assert not before
        daemon, security = checked_docker("info", "--format", "{{json .SecurityOptions}}")
        assert "name=rootless" in json.loads(security)
        image, image_id = checked_docker("image", "inspect", IMAGE, "--format", "{{.Id}}")
        assert image_id.decode().strip() == IMAGE.split("@")[1]
        map_command, raw_maps = checked_docker(
            "run", "--rm", "--pull=never", *LIMITS, "--entrypoint", "python3", IMAGE, "-I", "-B", "-c",
            "from pathlib import Path; import json; "
            "print(json.dumps({k: Path('/proc/self/'+k).read_text() for k in ('uid_map','gid_map')}))",
        )
        maps = json.loads(raw_maps)
        uid, gid = (mapped_id(maps[key], identity) for key, identity in zip(maps, GUEST_USER))
        host_uid = os.getuid()
        results = {
            "named_workspace_acl": probe(output / "named-workspace", (f"u:{uid}:rwx",)),
            "named_workspace_and_default_host_acl": probe(
                output / "default-host-acl", (f"u:{uid}:rwx", f"d:u:{host_uid}:rwx"),
            ),
        }
        assert all(row["host_file_uid"] == uid and row["host_file_gid"] == gid for row in results.values())
        assert not native("/api/ps", timeout=8)["models"]
        receipt = {"daemon_command": daemon, "image_command": image, "map_command": map_command,
                   "kernel_maps": maps, "host_identity": [host_uid, os.getgid()],
                   "nonroot_sandbox_host_identity": [uid, gid],
                   "namespace_zero_host_identity": [mapped_id(maps["uid_map"], 0), mapped_id(maps["gid_map"], 0)],
                   "fixtures": results, "new_inference_calls": 0, "internal_free_bytes_before": free,
                   "internal_free_bytes_after": disk_usage(ROOT).free}
        write_once(output / "OWNERSHIP_FIXTURE.json", encoded(receipt))
    print(json.dumps({k: row["host_read"] for k, row in results.items()}, indent=2))


if __name__ == "__main__":
    main()
