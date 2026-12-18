"""Verify Docker Desktop sandbox limits with trusted, local checks."""

import os
from pathlib import Path
import socket


status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
assert (os.geteuid(), os.getegid()) == (1000, 1000), "Unexpected container identity"
assert int(status["CapEff"], 16) == 0, "Effective capabilities must be empty"
assert status["NoNewPrivs"].strip() == "1", "No-new-privileges is missing"
assert status["Seccomp"].strip() == "2", "Seccomp filtering is missing"
assert {name for _, name in socket.if_nameindex()} == {"lo"}, "A network interface is available"
assert not Path("/var/run/docker.sock").exists(), "Host Docker socket is available"
assert not Path("/run/docker.sock").exists(), "Host Docker socket is available"

mounts = {}
cgroup_mounts = []
for line in Path("/proc/self/mountinfo").read_text().splitlines():
    mount, filesystem = line.split(" - ", 1)
    fields = mount.split()
    mounts[fields[4]] = set(fields[5].split(","))
    fs_type, _, options = filesystem.split()
    if fs_type in {"cgroup", "cgroup2"}:
        cgroup_mounts.append((fs_type, Path(fields[3]), Path(fields[4]), options.split(",")))

assert "ro" in mounts["/"], "Root filesystem is writable"
assert "ro" in mounts["/inputs"], "Probe mount is writable"
assert {"rw", "noexec", "nosuid", "nodev"} <= mounts["/tmp"], "Temporary filesystem lacks restrictions"

memberships = {}
for line in Path("/proc/self/cgroup").read_text().splitlines():
    _, controllers, member_path = line.split(":", 2)
    for controller in controllers.split(","):
        memberships[controller] = Path(member_path)


def find_limit(controller, legacy_name, unified_name):
    """Resolve the process's own cgroup using the mount root and membership."""
    legacy = controller in memberships
    member = memberships.get(controller if legacy else "")
    fs_type = "cgroup" if legacy else "cgroup2"
    filename = legacy_name if legacy else unified_name
    if member is not None:
        for kind, root, mountpoint, options in cgroup_mounts:
            if kind != fs_type or (legacy and controller not in options):
                continue
            if member == Path("/"):
                relative = Path(".")  # Private cgroup namespace rooted at the container.
            elif member.is_relative_to(root):
                relative = member.relative_to(root)
            else:
                continue
            candidate = mountpoint / relative / filename
            if candidate.is_file():
                return candidate
    raise AssertionError(f"Cannot verify the {controller} limit: {fs_type} file {filename} is unavailable")


cpu_limit = find_limit("cpu", "cpu.cfs_quota_us", "cpu.max")
if cpu_limit.name == "cpu.max":
    quota, period = map(int, cpu_limit.read_text().split())
else:
    quota = int(cpu_limit.read_text().strip())
    period = int(cpu_limit.with_name("cpu.cfs_period_us").read_text().strip())
assert period > 0 and quota == 2 * period, "CPU quota is not two CPUs"

one_gib = 1024**3
memory_limit = find_limit("memory", "memory.limit_in_bytes", "memory.max")
assert int(memory_limit.read_text().strip()) == one_gib, "Memory quota is not one GiB"
swap_limit = find_limit("memory", "memory.memsw.limit_in_bytes", "memory.swap.max")
expected_swap = one_gib if swap_limit.name == "memory.memsw.limit_in_bytes" else 0
assert int(swap_limit.read_text().strip()) == expected_swap, "Container swap is available"
pid_limit = find_limit("pids", "pids.max", "pids.max")
assert int(pid_limit.read_text().strip()) == 256, "PID quota is not 256"

print("ASRLAB_DOCKER_DESKTOP_SANDBOX_OK")
print("UID:GID=1000:1000; network=loopback only; root and input mounts=read-only")
print("Capabilities=none; no-new-privileges=on; seccomp=filter; Docker socket=absent")
print(f"Limits: 2 CPUs, 1 GiB RAM, no swap, 256 PIDs (CPU cgroup v{1 if 'cpu' in memberships else 2})")
