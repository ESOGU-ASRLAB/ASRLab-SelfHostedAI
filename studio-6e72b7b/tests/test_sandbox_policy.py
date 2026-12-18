#!/usr/bin/env python3
"""Check actual rootless Docker isolation with disposable, harmless fixtures."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid


RUNTIME = Path.home() / ".local/share/asrlab-docker"
IMAGE = "openclaw-sandbox:2026.11.13-trixie"
IMAGE_ID = "sha256:cc1ccaf8acc36904bf62587103c8b6f9a024ec1b2911ac60a57b099bccd698cb"
PROBE = r"""
import errno
import json
import os
from pathlib import Path
import socket

workspace = Path("/workspace")
checks = {}
checks["workspace_read"] = (workspace / "permitted.txt").read_text() == "asrlab sandbox fixture\n"
(workspace / "inside-success.txt").write_text(str(20 + 22))
checks["workspace_write"] = (workspace / "inside-success.txt").read_text() == "42"
checks["python"] = 20 + 22 == 42
try:
    Path("/asrlab-outside-write").write_text("dummy")
except OSError as error:
    checks["outside_write_rejected"] = error.errno in {errno.EROFS, errno.EACCES, errno.EPERM}
else:
    checks["outside_write_rejected"] = False
checks["host_dummy_absent"] = not Path(os.environ["ASRLAB_OUTSIDE_FIXTURE"]).exists()
checks["only_loopback_interface"] = {name for _, name in socket.if_nameindex()} == {"lo"}
try:
    socket.create_connection(("192.0.2.1", 9), timeout=1).close()
except OSError:
    checks["network_rejected"] = True
else:
    checks["network_rejected"] = False
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
uid_map = [list(map(int, line.split())) for line in Path("/proc/self/uid_map").read_text().splitlines()]
checks["expected_container_uid"] = os.geteuid() == int(os.environ["ASRLAB_CONTAINER_UID"])
checks["root_maps_to_normal_host_uid"] = uid_map[0] == [0, int(os.environ["ASRLAB_HOST_UID"]), 1]
checks["no_effective_caps"] = int(status["CapEff"], 16) == 0
checks["no_new_privileges"] = status["NoNewPrivs"].strip() == "1"
checks["seccomp_filter"] = status["Seccomp"].strip() == "2"
checks["docker_sockets_absent"] = not any(Path(path).exists() for path in ("/var/run/docker.sock", "/run/docker.sock"))
limits = {name: Path("/sys/fs/cgroup", name).read_text().strip() for name in
          ("cpu.max", "memory.max", "memory.swap.max", "pids.max")}
quota, period = map(int, limits["cpu.max"].split())
checks["cpu_limit"] = quota == 2 * period
checks["memory_limit"] = limits["memory.max"] == "1073741824"
checks["swap_limit"] = limits["memory.swap.max"] == "0"
checks["pid_limit"] = limits["pids.max"] == "256"
print(json.dumps({"checks": checks, "kernel_cgroup_limits": limits,
                  "container_uid": os.geteuid(), "uid_map": uid_map, "python_version": os.sys.version.split()[0]}))
raise SystemExit(0 if all(checks.values()) else 1)
"""


def command(*args, check=True, **kwargs):
    print("$ docker --context asrlab-rootless", *args, flush=True)
    env = dict(os.environ, DOCKER_CONFIG=str(RUNTIME / "cli"))
    env.pop("DOCKER_HOST", None)
    env.pop("DOCKER_CONTEXT", None)
    result = subprocess.run(
        [RUNTIME / "bin/docker", "--context", "asrlab-rootless", *args],
        env=env, capture_output=True, text=True, timeout=35, **kwargs,
    )
    print(f"[exit {result.returncode}]", flush=True)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip())
    return result


def insist(condition, description):
    if not condition:
        raise ValueError(description)


def has_no_staged_skills(directory):
    entries = {item.name: item for item in directory.iterdir()}
    if set(entries) - {".openclaw-sync.json", ".gitignore"}:
        return False
    if any(item.is_symlink() or not item.is_file() or item.stat().st_size > 4096 for item in entries.values()):
        return False
    if ".gitignore" in entries and entries[".gitignore"].read_text().strip() != "*":
        return False
    if ".openclaw-sync.json" in entries:
        metadata = json.loads(entries[".openclaw-sync.json"].read_text())
        if set(metadata) != {"destinations", "skillRootsFingerprint", "skillsVersion", "sourceVersion"}:
            return False
        return metadata["destinations"] == {}
    return True


def workspace_mounts(mounts, workspace):
    expected = {
        ".": True, ".agents": True, ".openclaw": True, "skills": False,
        ".agents/skills": False, ".openclaw/sandbox-skills": True,
    }
    destinations = set()
    for mount in mounts:
        if mount["Type"] != "bind" or mount["Propagation"] != "rprivate":
            return False
        try:
            destination = Path(mount["Destination"]).relative_to("/workspace").as_posix()
        except ValueError:
            return False
        if destination in destinations:
            return False
        destinations.add(destination)
        source = Path(mount["Source"])
        if destination in expected:
            if source != workspace / destination or source.resolve() != source or mount["RW"] != expected[destination]:
                return False
        elif destination == ".openclaw/sandbox-skills/skills":
            overlay_root = workspace.parent / "state/sandbox/skills-workspaces"
            try:
                parts = source.relative_to(overlay_root).parts
            except ValueError:
                return False
            if (len(parts) != 4 or not parts[0].startswith("workspace-")
                    or parts[1:] != (".openclaw", "sandbox-skills", "skills")
                    or source.resolve() != source or mount["RW"] or not has_no_staged_skills(source)):
                return False
        else:
            return False
    return "." in destinations


def inspect_container(container, workspace):
    row, = json.loads(command("inspect", container).stdout)
    host = row["HostConfig"]
    mounts = row["Mounts"]
    credentials = [key.split("=", 1)[0] for key in row["Config"]["Env"]
                   if any(word in key.split("=", 1)[0].upper() for word in ("TOKEN", "PASSWORD", "SECRET", "API_KEY"))]
    checks = {
        "exact_image": row["Image"] == IMAGE_ID or row["ImageManifestDescriptor"]["digest"] ==
                       "sha256:23535c7744e8eb84263c5743382a56be572a454c19987bba509293910cc77ad3",
        "network_none": host["NetworkMode"] == "none",
        "readonly_root": host["ReadonlyRootfs"] is True,
        "not_privileged": host["Privileged"] is False,
        "workspace_and_empty_skill_binds_only": workspace_mounts(mounts, workspace),
        "no_added_capabilities": not host["CapAdd"] and "ALL" in host["CapDrop"],
        "no_host_namespaces": "host" not in (host["IpcMode"], host["PidMode"], host["UsernsMode"], host["CgroupnsMode"]),
        "no_device_passthrough": not host["Devices"] and not host["DeviceRequests"],
        "no_host_ports": not host["PortBindings"],
        "no_credential_environment_keys": not credentials,
        "cpu_limit": host["NanoCpus"] == 2_000_000_000,
        "memory_limit": host["Memory"] == 1024**3,
        "pid_limit": host["PidsLimit"] == 256,
    }
    evidence = {key: host[key] for key in ("NetworkMode", "ReadonlyRootfs", "Privileged", "NanoCpus",
                                           "Memory", "MemorySwap", "PidsLimit", "SecurityOpt")}
    evidence["User"] = row["Config"]["User"]
    return {"checks": checks, "settings": evidence, "mounts": mounts, "container_id": row["Id"],
            "container_image_id": row["Image"]}


def verify(container, workspace, outside):
    evidence = inspect_container(container, workspace)
    insist(all(evidence["checks"].values()), f"Container options failed validation: {evidence['checks']}")
    profile = workspace.parent / "openclaw.json"
    expected = "1000:1000"
    if profile.is_file():
        expected = json.loads(profile.read_text())["agents"]["defaults"]["sandbox"]["docker"]["user"]
    insist(evidence["settings"]["User"] == expected and expected in {"1000:1000", "0:0"},
           "Unexpected container user.")
    process = command("exec", "-i", "-e", f"ASRLAB_OUTSIDE_FIXTURE={outside}",
                      "-e", f"ASRLAB_CONTAINER_UID={expected.split(':')[0]}",
                      "-e", f"ASRLAB_HOST_UID={os.getuid()}", container,
                      "python3", "-I", "-B", "-", input=PROBE, check=False)
    if not process.stdout.strip():
        raise RuntimeError(process.stderr.strip())
    evidence["runtime"] = json.loads(process.stdout)
    evidence["runtime_exit_code"] = process.returncode
    print(json.dumps(evidence, indent=2), flush=True)
    insist(process.returncode == 0, "Live kernel and I/O checks failed.")
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--container", help="Inspect an actual OpenClaw-created container instead of deploying an independent fixture.")
    args = parser.parse_args()
    profile = args.profile.resolve(strict=True)
    parent = Path.home() / ".local/share/asrlab-openclaw/phase05"
    insist(profile.parent == parent and profile.name.startswith("smoke."), "Expected a private Phase 05 profile.")
    security = json.loads(command("info", "--format", "{{json .SecurityOptions}}").stdout)
    insist(any("rootless" in option for option in security), "The chosen daemon is not rootless.")
    with tempfile.TemporaryDirectory(prefix="outside-fixture-", dir=profile) as isolated:
        outside = Path(isolated) / "harmless.txt"
        outside.write_text("isolated dummy outside the mount")
        if args.container:
            verify(args.container, profile / "workspace", outside)
            return 0
        with tempfile.TemporaryDirectory(prefix="docker-fixture-", dir=profile) as staging:
            workspace = Path(staging) / "workspace"
            workspace.mkdir(mode=0o777)
            workspace.chmod(0o777)
            (workspace / "permitted.txt").write_text("asrlab sandbox fixture\n")
            name = "asrlab-policy-" + uuid.uuid4().hex[:12]
            command("run", "--rm", "-d", "--name", name, "--network", "none", "--read-only",
                    "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--user", "1000:1000",
                    "--pids-limit", "256", "--cpus", "2", "--memory", "1g", "--memory-swap", "1g",
                    "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
                    "--mount", f"type=bind,source={workspace},target=/workspace", IMAGE)
            try:
                verify(name, workspace, outside)
            finally:
                command("rm", "-f", name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
