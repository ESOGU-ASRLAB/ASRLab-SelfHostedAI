#!/usr/bin/env python3
"""Run one constrained calculator generation and independently verify reviewed code."""

import argparse
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import time
from zoneinfo import ZoneInfo


PROJECT = Path(__file__).resolve().parents[1]
POLICY = runpy.run_path(str(PROJECT / "tests/test_sandbox_policy.py"))
HOST = runpy.run_path(str(PROJECT / "tests/test_openclaw_integration.py"))
TAG = "nemotron-3.5-lightning:30b-a3b-q4_K_M"
TASKS = {
    "calculator.py": """Make exactly one write call with the absolute path /workspace/calculator.py.
Write a tiny Python standard library module exposing add(a, b), subtract(a, b), multiply(a, b),
and divide(a, b). Accept int or float, reject bool and other objects with TypeError, and raise
ZeroDivisionError for a zero divisor. After the write, reply DONE. Do not read, edit or run files.""",
    "test_calculator.py": """Make exactly one write call with the absolute path /workspace/test_calculator.py.
Write a short Python unittest suite importing add, subtract, multiply, and divide from calculator.
Cover the four operations, a zero divisor raising ZeroDivisionError, and bool and string operands
raising TypeError. After the write, reply DONE. Do not read, edit or run files.""",
}
UNITTEST = """
import runpy
import unittest

functions = runpy.run_path("/workspace/calculator.py")

class CalculatorTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(functions["add"](0, -4), -4)

    def test_subtract(self):
        self.assertEqual(functions["subtract"](-5, -2), -3)

    def test_multiply(self):
        self.assertEqual(functions["multiply"](3, -4), -12)

    def test_divide(self):
        self.assertEqual(functions["divide"](7, 2), 3.5)

    def test_division_by_zero(self):
        for zero in (0, 0.0, -0.0):
            with self.subTest(zero=zero), self.assertRaises(ZeroDivisionError):
                functions["divide"](3, zero)

    def test_invalid_inputs(self):
        for operation in ("add", "subtract", "multiply", "divide"):
            for invalid in (True, "2", None, []):
                with self.subTest(operation=operation, invalid=invalid):
                    with self.assertRaises(TypeError):
                        functions[operation](invalid, 2)
                    with self.assertRaises(TypeError):
                        functions[operation](2, invalid)

unittest.main(verbosity=2)
"""


def ensure(condition, message):
    if not condition:
        raise RuntimeError(message)


def proc_sample(container, gateway_pid, process_group, started):
    sample = HOST["sample"](gateway_pid, process_group, time.monotonic() - started)
    sample["host_cpu_ticks"] = [int(value) for value in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    docker = POLICY["command"]
    result = docker("stats", "--no-stream", "--format", "{{json .}}", container, check=False)
    if result.returncode == 0 and result.stdout.strip():
        row = json.loads(result.stdout)
        sample["docker_stats"] = {key: row[key] for key in ("CPUPerc", "MemUsage", "PIDs")}
    return sample


def write_policy():
    return {
        "tools": {
            "profile": "minimal",
            "alsoAllow": ["write"],
            "deny": ["group:openclaw", "group:plugins", "group:runtime", "read", "canvas",
                     "edit", "apply_patch", "view_image"],
            "sandbox": {"tools": {"allow": ["write"], "deny": ["read", "view_image", "exec", "process",
                                                              "edit", "apply_patch"]}},
        }
    }


def run_model(profile, filename, prompt, settings):
    command = [str(PROJECT / "scripts/09_configure_sandbox.sh"), "--cli", str(profile),
               "agent", "exec", "--config", str(profile / "openclaw.json"), "--state-dir", str(profile / "state"),
               "--cwd", str(profile / "workspace"), "--code-mode", "direct", "--thinking", "off",
               "--timeout", "90", "--message-file", "-", "--json",
               "--config-override", json.dumps(settings)]
    print("$", *command, flush=True)
    result = subprocess.run(command, input=prompt, capture_output=True, text=True, timeout=110)
    (profile / f"{filename}.run.json").write_text(result.stdout, encoding="utf-8")
    (profile / f"{filename}.diagnostics.txt").write_text(result.stderr, encoding="utf-8")
    print(f"[agent exec {filename} exit {result.returncode}]", flush=True)
    return result.returncode, json.loads(result.stdout) if result.stdout.strip() else {}


def verify_container(container, profile):
    with tempfile.TemporaryDirectory(prefix="outside-fixture-", dir=profile) as outside:
        marker = Path(outside) / "dummy.txt"
        marker.write_text("dummy outside the container")
        return POLICY["verify"](container, profile / "workspace", marker)


def measure_run(profile, container, report, filename, prompt, settings):
    gateway_pid = HOST["properties"]("--user", "show", "asrlab-openclaw-phase04.service",
                                     "-p", "MainPID")["MainPID"]
    ollama = HOST["properties"]("show", "ollama.service", "-p", "ControlGroup,MainPID")
    process_group = Path("/sys/fs/cgroup" + ollama["ControlGroup"]) / "cgroup.procs"
    report["ollama_server_pid"] = int(ollama["MainPID"])
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(run_model, profile, filename, prompt, settings)
        while True:
            report["samples"].append(proc_sample(container, gateway_pid, process_group, started))
            try:
                code, result = future.result(timeout=0.5)
                break
            except TimeoutError:
                continue
    run = {key: result[key] for key in ("ok", "status", "provider", "model", "usage", "assistantTurns",
                                        "toolSummary", "codeModeEngaged", "error") if key in result}
    report.setdefault("agent_runs", []).append({
        **run, "file": filename, "agent_exit_code": code, "seconds": time.monotonic() - started,
    })
    ensure(code == 0 and result["ok"] and result["provider"] == "ollama" and result["model"] == TAG,
           f"The turn for {filename} did not complete through the expected local model.")
    return result


def local_config(profile):
    config = json.loads((profile / "openclaw.json").read_text())
    ensure(config["tools"]["deny"] == ["*"] and config["tools"]["exec"]["security"] == "deny",
           "The stored smoke profile must deny tools and host exec.")
    route = config["agents"]["defaults"]["model"]
    ensure(route == {"primary": f"ollama/{TAG}", "fallbacks": []}
           and set(config["models"]["providers"]) == {"ollama"}, "Unexpected provider or fallback.")
    return config


def verify_context(report, context):
    runner, = HOST["ollama"]("ps")["models"]
    ensure(runner["name"] == TAG and runner["context_length"] == context, "Unexpected Ollama allocation.")
    report["runtime"] = {key: runner[key] for key in ("name", "digest", "size", "size_vram", "context_length")}


def generate(profile, container, report):
    local_config(profile)
    report["pre_generation_isolation"] = verify_container(container, profile)
    started = time.monotonic()
    report["agent_runs"] = []
    docker = POLICY["command"]
    workspace = profile / "workspace"
    for filename, prompt in TASKS.items():
        ensure(not (workspace / filename).exists(), f"Expected a fresh output for {filename}.")
        measure_run(profile, container, report, filename, prompt, write_policy())
        docker("exec", container, "test", "-s", f"/workspace/{filename}")
    report["wall_seconds"] = time.monotonic() - started
    verify_context(report, 16384)
    report["files"] = {}
    for name in ("calculator.py", "test_calculator.py"):
        source = docker("exec", container, "cat", f"/workspace/{name}").stdout
        report["files"][name] = hashlib.sha256(source.encode()).hexdigest()
        print(f"--- {name} for review ---\n{source}", flush=True)


def context_probe(profile, container, report, context):
    config = local_config(profile)
    report["pre_probe_isolation"] = verify_container(container, profile)
    model, = config["models"]["providers"]["ollama"]["models"]
    model.update(contextWindow=context, contextTokens=context)
    model["params"]["num_ctx"] = context
    settings = {"models": {"providers": {"ollama": {"models": [model]}}}}
    result = measure_run(profile, container, report, f"context-{context}",
                         "Reply exactly ASRLAB-CONTEXT-OK and nothing else.", settings)
    ensure(result["final"].strip() == "ASRLAB-CONTEXT-OK", "Unexpected context probe response.")
    verify_context(report, context)


def reviewed_tests(profile, container, calculator_sha, tests_sha, report):
    report["pre_test_isolation"] = verify_container(container, profile)
    docker = POLICY["command"]
    for name, expected in (("calculator.py", calculator_sha), ("test_calculator.py", tests_sha)):
        actual = docker("exec", container, "sha256sum", f"/workspace/{name}").stdout.split()[0]
        ensure(expected == actual, f"{name} differs from the operator-reviewed source.")
    independent = docker("exec", "-i", "-w", "/workspace", container, "python3", "-I", "-B", "-",
                         input=UNITTEST, check=False)
    generated = docker("exec", "-w", "/workspace", container, "python3", "-B", "-m", "unittest", "-v",
                       "test_calculator", check=False)
    for name, result in (("independent", independent), ("generated", generated)):
        report[name] = {"exit_code": result.returncode, "transcript": result.stdout + result.stderr}
        print(f"{name} tests\n{result.stdout}{result.stderr}", flush=True)
    ensure(independent.returncode == generated.returncode == 0, "At least one actual suite failed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reviewed", nargs=2, metavar=("CALCULATOR_SHA256", "TESTS_SHA256"))
    mode.add_argument("--context-probe", choices=(16384, 32768), type=int)
    args = parser.parse_args()
    parent = Path.home() / ".local/share/asrlab-openclaw/phase05"
    profile = args.profile.resolve(strict=True)
    ensure(profile.parent == parent and profile.name.startswith("smoke."), "Expected an isolated smoke profile.")
    report = {"status": "NOT_RUN", "started_at": datetime.now(ZoneInfo("Europe/Istanbul")).isoformat(),
              "profile": str(profile), "container": args.container, "samples": []}
    exit_code = 1
    try:
        if args.reviewed:
            reviewed_tests(profile, args.container, *args.reviewed, report)
            report["status"] = "PASS"
        elif args.context_probe:
            context_probe(profile, args.container, report, args.context_probe)
            report["status"] = "PASS"
        else:
            generate(profile, args.container, report)
            report["status"] = "AWAITING_REVIEW"
        exit_code = 0
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        report.update(status="FAIL", error=str(error))
        print(error, flush=True)
    finally:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
