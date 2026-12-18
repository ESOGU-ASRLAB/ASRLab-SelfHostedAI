#!/usr/bin/env python3
"""Run inference-only OpenClaw acceptance checks against the Ubuntu host."""

import argparse
import concurrent.futures
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
from urllib.request import ProxyHandler, build_opener
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path.home() / ".local/share/asrlab-openclaw"
CONFIG = RUNTIME / "state/openclaw.json"
CLI = [str(ROOT / "scripts/06_configure_openclaw.sh"), "--cli"]
UNIT = "asrlab-openclaw-phase04.service"
TAG = "nemotron-3.5-lightning:30b-a3b-q4_K_M"
MODEL = f"ollama/{TAG}"
DIGEST = "e7a64ff15fb174c42b4f463e5c888c4f2c7b9cabf9e8d65a1c0874405426c1b2"
ZONE = ZoneInfo("Europe/Istanbul")
HTTP = build_opener(ProxyHandler({}))
CHECKS = {
    "01": "Ollama health", "02": "Gateway health", "03": "Exact model selection",
    "04": "Basic local inference", "05": "Structured JSON", "06": "Effective provider",
    "07": "No fallback", "08": "Actual runtime context", "09": "Resource utilization",
    "10": "Repeated inference", "11": "Local-only exposure", "12": "Security configuration",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def shell(*command, timeout=20, input_text=None):
    print("$", *command, flush=True)
    result = subprocess.run(command, text=True, input=input_text, capture_output=True, timeout=timeout)
    print(f"[exit {result.returncode}]", flush=True)
    return result


def output(*command, timeout=20, input_text=None):
    result = shell(*command, timeout=timeout, input_text=input_text)
    require(result.returncode == 0, f"{Path(command[0]).name} exited {result.returncode}")
    return result.stdout


def cli(*args):
    return json.loads(output(*CLI, *args, "--json"))


def ollama(route):
    with HTTP.open(f"http://127.0.0.1:11434/api/{route}", timeout=8) as response:
        return json.load(response)


def properties(*args):
    return dict(line.split("=", 1) for line in output("systemctl", *args).splitlines() if "=" in line)


def record(report, number, action):
    try:
        details = action()
        status = "pass"
        if number == "12" and details["deep"]["gateway"].get("ok") is not True:
            status = "warning"
        report["checks"][number] = {"name": CHECKS[number], "status": status, "evidence": details}
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        report["checks"][number] = {"name": CHECKS[number], "status": "fail", "error": str(error)}
    status = report["checks"][number]["status"]
    print(f"{number} {CHECKS[number]}: {status}", flush=True)
    return status != "fail"


def health():
    require(output("systemctl", "is-active", "ollama.service").strip() == "active", "Ollama is inactive.")
    version = ollama("version")["version"]
    require(version == "0.40.19", "Unexpected Ollama version.")
    listing = ollama("tags")["models"]
    matches = [model for model in listing if model["name"] == TAG and model["digest"] == DIGEST]
    require(len(matches) == 1, "Exact local model is missing.")
    return {"version": version, "manifest": matches[0]["digest"], "bytes": matches[0]["size"]}


def gateway():
    service = properties("--user", "show", UNIT, "-p", "MainPID,ActiveState,SubState,Transient,Restart,ControlGroup")
    require(service["ActiveState"] == "active" and service["Transient"] == "yes" and service["Restart"] == "no",
            "Unexpected Gateway service state.")
    status = cli("gateway", "status")
    connected = cli("status")
    health_report = cli("gateway", "health")
    require(status["rpc"]["ok"] and connected["gateway"]["reachable"] and health_report["ok"],
            "Gateway did not pass authenticated status and health.")
    return {**service, "port": status["port"]["port"], "rpc_ok": status["rpc"]["ok"], "health_ok": health_report["ok"]}


def exact_model(config):
    selected = config["agents"]["defaults"]["model"]
    providers = config["models"]["providers"]
    require(set(providers) == {"ollama"}, "More than one provider declared.")
    provider = providers["ollama"]
    catalog = cli("models", "list", "--provider", "ollama")
    row, = catalog["models"]
    model, = provider["models"]
    require(selected == {"primary": MODEL, "fallbacks": []}, "Unexpected default model or fallback.")
    require(model["id"] == TAG and row["key"] == MODEL and row["local"] and row["available"],
            "The CLI did not list the exact local model as available.")
    require(provider["api"] == "ollama" and provider["baseUrl"] == "http://127.0.0.1:11434",
            "Native Ollama endpoint does not match.")
    require(provider["timeoutSeconds"] == 300 and model["maxTokens"] == 2048
            and model["params"] == {"num_ctx": 16384, "num_predict": 2048}, "Unexpected inference budgets.")
    return {"configured_model": selected, "catalog_entry": row, "api": provider["api"],
            "base_url": provider["baseUrl"], "timeout_seconds": provider["timeoutSeconds"],
            "runtime_options": model["params"]}


def proc_value(path, key):
    return next((int(line.split()[1]) for line in path.read_text().splitlines() if line.startswith(key)), None)


def sample(gateway_pid, ollama_pids, elapsed):
    meminfo = Path("/proc/meminfo")
    gpu = subprocess.check_output(
        ["nvidia-smi", "--id=0", "--query-gpu=memory.used,memory.free,utilization.gpu", "--format=csv,noheader,nounits"],
        text=True, timeout=5,
    )
    used, free, utilization = (int(value) for value in gpu.strip().split(","))
    rss = {}
    for pid in ollama_pids.read_text().split():
        try:
            rss[pid] = proc_value(Path(f"/proc/{pid}/status"), "VmRSS:")
        except FileNotFoundError:
            continue
    return {
        "elapsed_seconds": round(elapsed, 3),
        "gateway_pid": int(gateway_pid),
        "gateway_rss_kib": proc_value(Path(f"/proc/{gateway_pid}/status"), "VmRSS:"),
        "ollama_rss_kib_by_pid": rss,
        "ram_available_kib": proc_value(meminfo, "MemAvailable:"),
        "swap_used_kib": proc_value(meminfo, "SwapTotal:") - proc_value(meminfo, "SwapFree:"),
        "swap_out_pages": proc_value(Path("/proc/vmstat"), "pswpout "),
        "gpu_used_mib": used, "gpu_free_mib": free, "gpu_utilization_percent": utilization,
        "disk_free_bytes": shutil.disk_usage(ROOT).free,
    }


def infer(name, prompt, gateway_pid, ollama_pids):
    command = [*CLI, "infer", "model", "run", "--gateway", "--thinking", "off", "--prompt-stdin", "--json"]
    samples = [sample(gateway_pid, ollama_pids, 0)]
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(shell, *command, timeout=325, input_text=prompt)
        while True:
            try:
                result = pending.result(timeout=1)
                break
            except concurrent.futures.TimeoutError:
                samples.append(sample(gateway_pid, ollama_pids, time.monotonic() - started))
    latency = time.monotonic() - started
    samples.append(sample(gateway_pid, ollama_pids, latency))
    require(result.returncode == 0, f"Gateway inference {name} exited {result.returncode}")
    response = json.loads(result.stdout)
    require(response["ok"] and response["transport"] == "gateway", "Inference did not complete through the Gateway.")
    text = "".join(item["text"] for item in response["outputs"])
    return {
        "name": name, "exit_code": result.returncode, "duration_seconds": round(latency, 3),
        "response": text, "provider": response["provider"], "model": response["model"],
        "transport": response["transport"], "attempts": response["attempts"],
        "usage": response.get("usage"), "last_call_usage": response.get("lastCallUsage"), "samples": samples,
    }


def expect(run, expected):
    value = run["response"].strip()
    if isinstance(expected, dict):
        value = json.loads(value)
        require(isinstance(value, dict) and value.keys() == expected.keys(), "Wrong JSON fields.")
        require(all(type(value[key]) is type(expected[key]) for key in expected), "Wrong JSON field types.")
    require(value == expected, "Unexpected inference response.")
    return {"request": run["name"], "validated_value": value}


def verify_route(config, runs):
    require(set(config["models"]["providers"]) == {"ollama"}, "More than one provider declared.")
    require(config["agents"]["defaults"]["model"]["fallbacks"] == [], "Fallbacks are configured.")
    require(all(run["attempts"] == [] for run in runs), "An inference fallback attempt was reported.")
    require(all(run["provider"] == "ollama" and run["model"] == TAG for run in runs), "Effective route differs.")
    return {"configured_providers": ["ollama"], "fallbacks": [], "runs_without_reported_attempts": len(runs)}


def context():
    data = ollama("ps")["models"]
    require(len(data) == 1 and data[0]["digest"] == DIGEST and data[0]["context_length"] == 16384,
            "Ollama did not report this exact model at 16384 tokens.")
    ps = output("env", "OLLAMA_HOST=127.0.0.1:11434", "ollama", "ps")
    require(TAG in ps and "16384" in ps, "Ollama CLI does not corroborate runtime context.")
    return {"allocated_tokens": data[0]["context_length"], "runner_bytes": data[0]["size"],
            "runner_gpu_bytes": data[0]["size_vram"], "ollama_ps": ps}


def resource_summary(runs, ollama_main_pid):
    samples = [sample for run in runs for sample in run["samples"]]
    require(any(len(run["samples"]) > 2 for run in runs), "No intermediate samples were collected.")
    require(all(entry["gateway_rss_kib"] and entry["ollama_rss_kib_by_pid"].get(ollama_main_pid)
                for entry in samples), "Resource samples omitted a server process.")
    return {
        "sample_count": len(samples),
        "gateway_pid": samples[0]["gateway_pid"],
        "gateway_peak_rss_kib": max(entry["gateway_rss_kib"] for entry in samples),
        "ollama_main_pid": int(ollama_main_pid),
        "ollama_server_peak_rss_kib": max(entry["ollama_rss_kib_by_pid"][ollama_main_pid] for entry in samples),
        "ollama_runner_peak_rss_kib": max(
            (rss or 0 for entry in samples for pid, rss in entry["ollama_rss_kib_by_pid"].items()
             if pid != ollama_main_pid), default=0,
        ),
        "minimum_available_ram_kib": min(entry["ram_available_kib"] for entry in samples),
        "peak_swap_used_kib": max(entry["swap_used_kib"] for entry in samples),
        "new_swap_page_outs": samples[-1]["swap_out_pages"] - samples[0]["swap_out_pages"],
        "page_size_bytes": os.sysconf("SC_PAGE_SIZE"),
        "peak_gpu_utilization_percent": max(entry["gpu_utilization_percent"] for entry in samples),
        "peak_gpu_memory_mib": max(entry["gpu_used_mib"] for entry in samples),
        "minimum_free_gpu_memory_mib": min(entry["gpu_free_mib"] for entry in samples),
        "available_disk_bytes": samples[-1]["disk_free_bytes"],
    }


def sockets(gateway_pid):
    raw = output("ss", "-H", "-lntp", "( sport = :18789 or sport = :11434 )")
    rows = [line.split(None, 5) for line in raw.splitlines()]
    endpoints = {row[3] for row in rows}
    require(endpoints in ({"127.0.0.1:11434", "127.0.0.1:18789"},
                          {"127.0.0.1:11434", "127.0.0.1:18789", "[::1]:18789"}), "Unexpected listeners.")
    require(all(f"pid={gateway_pid}," in row[5] for row in rows if row[3].endswith(":18789")),
            "Gateway listeners do not belong to one process.")
    return {"local_endpoints": sorted(endpoints), "gateway_pid": int(gateway_pid)}


def security(config):
    auth = config["gateway"]["auth"]
    require(auth["mode"] == "token" and len(auth["token"]) >= 43, "Strong token auth is missing.")
    require(stat.S_IMODE(CONFIG.stat().st_mode) == 0o600 and
            stat.S_IMODE(RUNTIME.stat().st_mode) == 0o700, "Config or runtime permissions are too broad.")
    tools = config["tools"]
    require(tools["deny"] == ["*"] and not tools["elevated"]["enabled"] and tools["exec"]["security"] == "deny",
            "Inference-only tool policy is missing.")
    require(not config["channels"] and not config["cron"]["enabled"] and not config["memory"]["search"]["enabled"],
            "An optional background or remote feature is configured.")
    gateway_policy = config["gateway"]
    require(gateway_policy["tailscale"]["mode"] == "off" and not gateway_policy["terminal"]["enabled"]
            and not gateway_policy["controlUi"]["enabled"] and "publicOrigin" not in gateway_policy
            and not gateway_policy["openclawId"]["enabled"], "Unexpected Gateway exposure configuration.")
    audit = cli("security", "audit", "--deep")
    require(audit["summary"]["critical"] == 0, "OpenClaw reported critical audit findings.")
    safe_audit = {key: audit[key] for key in ("summary", "findings", "deep")}
    require(auth["token"] not in json.dumps(safe_audit), "Audit output contained the authentication secret.")
    return safe_audit


def run_suite(report, config):
    output(*CLI, "config", "validate")
    for number, check in (("01", health), ("02", gateway), ("03", lambda: exact_model(config))):
        if not record(report, number, check):
            return
    gateway_pid = report["checks"]["02"]["evidence"]["MainPID"]
    if not record(report, "11", lambda: sockets(gateway_pid)):
        return
    if not record(report, "12", lambda: security(config)):
        return
    ollama_service = properties("show", "ollama.service", "-p", "MainPID,ControlGroup")
    cgroup_procs = Path("/sys/fs/cgroup" + ollama_service["ControlGroup"]) / "cgroup.procs"
    cases = [
        ("basic", "Reply with exactly ASRLAB-READY and nothing else.", "ASRLAB-READY"),
        ("structured", 'Return only this JSON object: {"phase": 4, "local": true, "model": "Nemotron"}. '
                       "Use JSON booleans and an integer. No markdown.", {"phase": 4, "local": True, "model": "Nemotron"}),
        *((f"repeat_{i}", f"Reply with exactly ASRLAB-REPEAT-{i} and nothing else.", f"ASRLAB-REPEAT-{i}") for i in range(1, 4)),
    ]
    repeat_values = []
    for name, prompt, expected in cases:
        try:
            run = infer(name, prompt, gateway_pid, cgroup_procs)
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
            number = {"basic": "04", "structured": "05"}.get(name, "10")
            report["checks"][number] = {
                "name": CHECKS[number], "status": "fail", "request": name, "error": str(error),
            }
            print(f"{number} {CHECKS[number]}: fail", flush=True)
            return
        report["requests"].append(run)
        if name == "basic":
            if not record(report, "04", lambda: expect(run, expected)):
                return
            if not record(report, "08", context):
                return
        elif name == "structured":
            if not record(report, "05", lambda: expect(run, expected)):
                return
        else:
            repeat_values.append((run, expected))
    routes = [{"provider": run["provider"], "model": run["model"], "transport": run["transport"]} for run in report["requests"]]

    def effective():
        require(all(route == {"provider": "ollama", "model": TAG, "transport": "gateway"} for route in routes),
                "Effective Gateway route is incorrect.")
        return {"requested": MODEL, "execution_metadata": routes}

    def repeats():
        replies = [expect(run, expected) for run, expected in repeat_values]
        health_report = gateway()
        require(health_report["MainPID"] == gateway_pid, "Gateway restarted during sequential inference.")
        return {"replies": replies, "stable_gateway_pid": int(gateway_pid)}

    record(report, "06", effective)
    record(report, "07", lambda: verify_route(config, report["requests"]))
    record(report, "09", lambda: resource_summary(report["requests"], ollama_service["MainPID"]))
    record(report, "10", repeats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/OPENCLAW_BENCHMARK.json")
    args = parser.parse_args()
    report = {"started_at": datetime.now(ZONE).isoformat(timespec="seconds"), "checks": {}, "requests": []}
    try:
        config = json.loads(CONFIG.read_text())
        run_suite(report, config)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        report["error"] = str(error)
    for number, name in CHECKS.items():
        report["checks"].setdefault(number, {"name": name, "status": "not_run"})
    report["checks"] = dict(sorted(report["checks"].items()))
    report["finished_at"] = datetime.now(ZONE).isoformat(timespec="seconds")
    report["summary"] = {
        status: sum(check["status"] == status for check in report["checks"].values())
        for status in ("pass", "warning", "fail", "not_run")
    }
    report["measurement_notes"] = {
        "generation_speed": "Gateway reports token usage but does not expose isolated generation duration.",
        "context_pressure": "Raw inference excludes the full agent system prompt and tools.",
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"]), flush=True)
    return int(bool(report["summary"]["fail"] or report["summary"]["not_run"] or "error" in report))


if __name__ == "__main__":
    raise SystemExit(main())
