"""Run the ASRLab dashboard on Windows with the existing read-only controls."""

import argparse
import ctypes
from ctypes import wintypes
import errno
import msvcrt
import os
from pathlib import Path
from secrets import token_urlsafe
from shutil import disk_usage, which
import signal
import sys
from threading import Thread
from types import ModuleType


def install_windows_lock_adapter():
    adapter = ModuleType("fcntl")
    adapter.LOCK_EX, adapter.LOCK_NB, adapter.LOCK_UN = 2, 4, 8

    def flock(file, mode):
        if mode == adapter.LOCK_UN:
            operation = msvcrt.LK_UNLCK
        elif mode == (adapter.LOCK_EX | adapter.LOCK_NB):
            operation = msvcrt.LK_NBLCK
        else:
            raise OSError(errno.ENOTSUP, "Unsupported file lock mode")
        fd = file if isinstance(file, int) else file.fileno()
        cursor = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, operation, 1)
        finally:
            os.lseek(fd, cursor, os.SEEK_SET)

    adapter.flock = flock
    sys.modules.setdefault("fcntl", adapter)


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD),
        ("load", wintypes.DWORD),
        ("total_phys", ctypes.c_ulonglong),
        ("avail_phys", ctypes.c_ulonglong),
        ("total_page", ctypes.c_ulonglong),
        ("avail_page", ctypes.c_ulonglong),
        ("total_virtual", ctypes.c_ulonglong),
        ("avail_virtual", ctypes.c_ulonglong),
        ("avail_extended_virtual", ctypes.c_ulonglong),
    ]


def windows_resources(root, previous):
    import csv
    import subprocess

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetTickCount64.restype = ctypes.c_ulonglong
    disk = disk_usage(root)
    result = {
        "disk_free_bytes": disk.free,
        "disk_total_bytes": disk.total,
        "uptime_seconds": round(kernel.GetTickCount64() / 1000, 1),
    }
    memory = MemoryStatus()
    memory.length = ctypes.sizeof(memory)
    if kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
        result.update(
            ram_total_bytes=memory.total_phys,
            ram_available_bytes=memory.avail_phys,
            ram_used_bytes=memory.total_phys - memory.avail_phys,
        )

    idle, system, user = (wintypes.FILETIME() for _ in range(3))
    if kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(system), ctypes.byref(user)):
        idle_ticks, system_ticks, user_ticks = (
            (counter.dwHighDateTime << 32) + counter.dwLowDateTime
            for counter in (idle, system, user)
        )
        ticks = [system_ticks + user_ticks, idle_ticks]
        result["cpu_ticks"] = ticks
        past = previous.get("cpu_ticks")
        if past and ticks[0] > past[0] and ticks[1] >= past[1]:
            result["cpu_percent"] = round(100 * (1 - (ticks[1] - past[1]) / (ticks[0] - past[0])), 1)

    nvidia = which("nvidia-smi")
    if nvidia:
        try:
            output = subprocess.check_output(
                [
                    nvidia,
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            gpus = [
                {
                    "name": name.strip(),
                    "percent": int(use),
                    "used_bytes": int(used) * 2**20,
                    "total_bytes": int(total) * 2**20,
                    "temp_c": float(temperature),
                }
                for name, use, used, total, temperature in csv.reader(output.splitlines())
            ]
            if gpus:
                result.update(
                    gpus=gpus,
                    gpu_percent=gpus[0]["percent"],
                    gpu_temp_c=gpus[0]["temp_c"],
                    vram_used_bytes=gpus[0]["used_bytes"],
                    vram_total_bytes=gpus[0]["total_bytes"],
                )
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--port", type=int, default=19001)
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    sys.path.insert(0, str(source))
    install_windows_lock_adapter()

    from orchestrator import native_dashboard as dashboard

    dashboard.system_resources = windows_resources
    private = Path(os.environ["LOCALAPPDATA"]) / "ASRLabStudio" / "dashboard-windows"
    private.mkdir(parents=True, exist_ok=True)
    key = private / "dashboard.key"
    try:
        with key.open("x", encoding="ascii") as stream:
            stream.write(token_urlsafe(48) + "\n")
    except FileExistsError:
        pass

    with dashboard.DashboardServer((dashboard.HOST, args.port), dashboard.Handler) as server:
        server.read_only = True
        server.local_browser_access = True
        server.token = key.read_text(encoding="ascii").strip()
        server.workflow = dashboard.Workflow(private / "orchestration.sqlite3")
        for kind in (signal.SIGINT, signal.SIGTERM):
            signal.signal(kind, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        print(f"ASRLab Windows dashboard on http://{dashboard.HOST}:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
