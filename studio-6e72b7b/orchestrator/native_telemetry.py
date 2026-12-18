"""Bounded local resource readings. Missing counters remain unknown."""
import csv
import os
from pathlib import Path
import subprocess


def _read_cpu_and_nvme_temps():
    """Read real CPU package and NVMe temperatures from sysfs without fabricating missing sensors."""
    cpu_temp = None
    cpu_source = None
    nvme_temp = None
    hwmon_root = Path("/sys/class/hwmon")
    if hwmon_root.is_dir():
        for entry in sorted(hwmon_root.iterdir()):
            try:
                name = (entry / "name").read_text(encoding="utf-8").strip().lower()
            except OSError:
                continue
            if name in {"coretemp", "k10temp", "zenpower"} and cpu_temp is None:
                # Prefer explicit Package id 0 / Tctl label, else temp1_input.
                chosen = None
                for label_file in sorted(entry.glob("temp*_label")):
                    try:
                        label = label_file.read_text(encoding="utf-8").strip()
                    except OSError:
                        continue
                    if label.startswith(("Package id", "Tctl", "Tdie")):
                        input_file = entry / label_file.name.replace("_label", "_input")
                        if input_file.is_file():
                            chosen = (input_file, f"{name}:{label}")
                            break
                if chosen is None and (entry / "temp1_input").is_file():
                    chosen = (entry / "temp1_input", f"{name}:temp1")
                if chosen is not None:
                    try:
                        raw = int(chosen[0].read_text(encoding="utf-8").strip())
                        cpu_temp = round(raw / 1000.0, 1)
                        cpu_source = chosen[1]
                    except (OSError, ValueError):
                        pass
            elif name == "nvme" and nvme_temp is None:
                input_file = entry / "temp1_input"
                if input_file.is_file():
                    try:
                        nvme_temp = round(int(input_file.read_text(encoding="utf-8").strip()) / 1000.0, 1)
                    except (OSError, ValueError):
                        pass
    if cpu_temp is None:
        tz_root = Path("/sys/class/thermal")
        if tz_root.is_dir():
            for zone in sorted(tz_root.glob("thermal_zone*")):
                try:
                    ztype = (zone / "type").read_text(encoding="utf-8").strip()
                    if ztype in {"x86_pkg_temp", "TCPU", "cpu-thermal"}:
                        raw = int((zone / "temp").read_text(encoding="utf-8").strip())
                        cpu_temp = round(raw / 1000.0, 1)
                        cpu_source = f"thermal_zone:{ztype}"
                        break
                except (OSError, ValueError):
                    continue
    return cpu_temp, cpu_source, nvme_temp


def system_resources(root, previous):
    volume = os.statvfs(root)
    result = {"disk_free_bytes": volume.f_bavail * volume.f_frsize,
              "disk_total_bytes": volume.f_blocks * volume.f_frsize}
    try:
        uptime_raw = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        result["uptime_seconds"] = round(float(uptime_raw), 1)
    except (OSError, ValueError, IndexError):
        pass
    try:
        line = Path("/proc/stat").read_text().splitlines()[0]
        counters = [int(value) for value in line.split()[1:9]]
        ticks = [sum(counters), counters[3] + counters[4]]
        old = previous.get("cpu_ticks")
        result["cpu_ticks"] = ticks
        if old and ticks[0] > old[0] and ticks[1] >= old[1]:
            result["cpu_percent"] = round(100 * (1 - (ticks[1] - old[1]) / (ticks[0] - old[0])), 1)
        memory = Path("/proc/meminfo").read_text().splitlines()
        result.update({key: int(line.split()[1]) * 1024 for field, key in
                       (("MemAvailable:", "ram_available_bytes"),
                        ("MemTotal:", "ram_total_bytes"),
                        ("SwapTotal:", "swap_total_bytes"),
                        ("SwapFree:", "swap_free_bytes"))
                       for line in memory if line.startswith(field)})
        if "ram_total_bytes" in result and "ram_available_bytes" in result:
            result["ram_used_bytes"] = max(0, result["ram_total_bytes"] - result["ram_available_bytes"])
        if "swap_total_bytes" in result and "swap_free_bytes" in result:
            result["swap_used_bytes"] = max(0, result["swap_total_bytes"] - result["swap_free_bytes"])
    except (OSError, ValueError, IndexError):
        pass
    cpu_temp, cpu_source, nvme_temp = _read_cpu_and_nvme_temps()
    if cpu_temp is not None:
        result["cpu_temp_c"] = cpu_temp
        result["cpu_temp_source"] = cpu_source
    if nvme_temp is not None:
        result["nvme_temp_c"] = nvme_temp
    try:
        query = subprocess.run(
            ["/usr/bin/nvidia-smi",
             "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2, check=True,
        )
        gpus = []
        for row in csv.reader(query.stdout.splitlines()):
            if len(row) < 4:
                continue
            item = {
                "name": row[0].strip(),
                "percent": int(row[1]),
                "used_bytes": int(row[2]) * 2**20,
                "total_bytes": int(row[3]) * 2**20,
            }
            if len(row) >= 5:
                try:
                    item["temp_c"] = float(row[4].strip())
                except ValueError:
                    item["temp_c"] = None
            gpus.append(item)
        if gpus:
            result["gpus"] = gpus
            result["gpu_percent"] = gpus[0]["percent"]
            result["gpu_temp_c"] = gpus[0].get("temp_c")
            result["vram_used_bytes"] = gpus[0]["used_bytes"]
            result["vram_total_bytes"] = gpus[0]["total_bytes"]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return result
