#!/usr/bin/env python3
"""Run sequential Nemotron checks and record the host's measured limits."""

import argparse
import ast
import csv
from datetime import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import threading
import time
from zoneinfo import ZoneInfo


MODEL = "nemotron-3.5-lightning:30b-a3b-q4_K_M"
DIGEST = "e7a64ff15fb174c42b4f463e5c888c4f2c7b9cabf9e8d65a1c0874405426c1b2"
WEIGHTS_BYTES = 25430738944
CONTEXTS = (4096, 8192, 16384, 32768)
MIN_AVAILABLE_RAM = 4 * 1024**3
MIN_FREE_VRAM_MIB = 256
MAX_STAGE_SWAP_BYTES = 256 * 1024**2
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
ROOT = Path(__file__).resolve().parents[1]
ISTANBUL = ZoneInfo("Europe/Istanbul")
GPU_QUERY = [
    "nvidia-smi", "--id=0", "--query-gpu=memory.total,memory.used,memory.free,utilization.gpu",
    "--format=csv,noheader,nounits",
]
SCHEMA = {
    "type": "object",
    "properties": {
        "sku": {"type": "string"},
        "quantity": {"type": "integer"},
        "in_stock": {"type": "boolean"},
    },
    "required": ["sku", "quantity", "in_stock"],
    "additionalProperties": False,
}
REQUIREMENTS = """Write a requirements brief for this inventory tool. Use the Markdown headings Functional requirements,
Non-functional requirements, Acceptance criteria, and Open questions. Number six functional
requirements FR-01 through FR-06. Use SHALL for each requirement and give a testable acceptance
criterion for each ID. Record ambiguities instead of making up policy.

Use these six functional groupings so no part of the specification is omitted:
FR-01 inventory rules for receiving and dispatch
FR-02 durable offline queue and idempotency
FR-03 FIFO replay and handling conflicts
FR-04 location access and the distinct clerk and supervisor permissions
FR-05 adjustment audit events, including every listed field
FR-06 supervisor CSV export and both filters

A small warehouse currently uses paper for receiving and dispatch. Clerks scan a SKU and enter
the count received or dispatched. SKU comparisons are case-sensitive. Counts are positive
integers. Quantity starts at zero and dispatch may never put it below zero. An offline client
assigns a unique operation ID before it writes an adjustment to a durable queue on the
workstation. A repeated submission of the same operation must change inventory at most once.
When the connection comes back, queued operations are replayed in first-in-first-out order.
Detect any replay conflict and send it for review without discarding the original entry.

Clerks can view stock for any assigned location. Supervisors can see and resolve conflicts
for their locations, while clerks can submit adjustments and view their own audit entries.
For each adjustment, capture the operation ID, actor, location, SKU, quantity delta, outcome,
and UTC time. Keep the audit history for at least 30 days and give supervisors a CSV export
filtered by location and range of dates.

The local UI should acknowledge an adjustment within 500 ms at the 95th percentile on a
workstation with 20,000 SKUs, including when offline. After a process crash, the system should
recover queued data and permit operation within 15 minutes. No request should send business
data to an external API. Warehouse leadership has yet to decide how to handle concurrent
dispatch submissions from different workstations, retention beyond the minimum, or whether a
supervisor can reverse a reconciled operation. Include at least two of these as open questions.
Keep the brief within 650 words."""
CODE_PROMPT = """Write plain Python 3 for a small Inventory class. Return only code.
An empty Inventory starts with no items. add(sku, quantity) increases its stock.
remove(sku, quantity) decreases stock, deleting the key when its stock reaches zero.
quantity(sku) returns the current stock or zero for an unknown SKU.
snapshot() returns a new dict of stocked SKUs and quantities.
For add and remove, raise ValueError for quantity <= 0. Also raise ValueError when
removing more than the stock on hand, without modifying inventory. Use case-sensitive
SKU strings and built-in Python types. Provide the class only, with no example execution."""
BASIC = "In one full English sentence, explain why Git helps a team track changes to software. Mention Git."


def api(path, payload=None, timeout=10):
    connection = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
    try:
        if payload is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read()
    finally:
        connection.close()
    if response.status != 200:
        raise RuntimeError(f"{path} returned HTTP {response.status}: {data[:1200].decode(errors='replace')}")
    return json.loads(data)


def available_memory():
    memory = {
        key: int(value.split()[0]) * 1024
        for key, value in (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        if key in {"MemAvailable", "SwapTotal", "SwapFree"}
    }
    return memory["MemAvailable"], memory["SwapTotal"] - memory["SwapFree"]


class HostSampler:
    def __init__(self):
        self.samples = []
        self.error = None
        self.stop = threading.Event()
        self.previous_cpu_times = None
        self.started = time.monotonic()
        self.thread = threading.Thread(target=self._poll, daemon=True)

    def _sample(self):
        available, swap_used = available_memory()
        cpu_fields = Path("/proc/stat").read_text().splitlines()[0].split()
        times = [int(field) for field in cpu_fields[1:9]]
        idle = times[3] + times[4]
        total = sum(times)
        cpu_percent = None
        if self.previous_cpu_times is not None:
            previous_idle, previous_total = self.previous_cpu_times
            elapsed = total - previous_total
            cpu_percent = round(100 * (elapsed - (idle - previous_idle)) / elapsed, 1) if elapsed else None
        self.previous_cpu_times = idle, total
        swap_out = next(
            int(line.split()[1]) for line in Path("/proc/vmstat").read_text().splitlines()
            if line.startswith("pswpout ")
        )
        gpu_rows = list(csv.reader(subprocess.check_output(GPU_QUERY, text=True, timeout=5).splitlines()))
        if len(gpu_rows) != 1 or len(gpu_rows[0]) != 4:
            raise ValueError("nvidia-smi did not report the four expected readings for GPU 0.")
        gpu_total, gpu_used, gpu_free, gpu_percent = map(int, gpu_rows[0])
        self.samples.append({
            "elapsed_seconds": round(time.monotonic() - self.started, 2),
            "ram_available_bytes": available,
            "swap_used_bytes": swap_used,
            "swap_out_pages": swap_out,
            "host_cpu_percent": cpu_percent,
            "gpu_memory_total_mib": gpu_total,
            "gpu_memory_used_mib": gpu_used,
            "gpu_memory_free_mib": gpu_free,
            "gpu_percent": gpu_percent,
        })

    def _poll(self):
        while not self.stop.wait(1):
            try:
                self._sample()
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                self.error = str(error)
                return

    def __enter__(self):
        self._sample()
        self.thread.start()
        return self

    def __exit__(self, *exception):
        self.stop.set()
        self.thread.join()
        if self.error is None:
            try:
                self._sample()
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                self.error = str(error)

    def summary(self):
        cpu = [sample["host_cpu_percent"] for sample in self.samples if sample["host_cpu_percent"] is not None]
        gpu = [sample["gpu_percent"] for sample in self.samples]
        page_outs = self.samples[-1]["swap_out_pages"] - self.samples[0]["swap_out_pages"]
        return {
            "sample_count": len(self.samples),
            "min_available_ram_bytes": min(sample["ram_available_bytes"] for sample in self.samples),
            "max_swap_used_bytes": max(sample["swap_used_bytes"] for sample in self.samples),
            "swap_growth_bytes": max(sample["swap_used_bytes"] for sample in self.samples)
            - self.samples[0]["swap_used_bytes"],
            "swap_out_pages_delta": page_outs,
            "swap_out_bytes": page_outs * PAGE_SIZE,
            "host_cpu_mean_percent": round(statistics.mean(cpu), 1) if cpu else None,
            "host_cpu_peak_percent": max(cpu) if cpu else None,
            "gpu_mean_percent": round(statistics.mean(gpu), 1),
            "gpu_peak_percent": max(gpu),
            "peak_gpu_memory_used_mib": max(sample["gpu_memory_used_mib"] for sample in self.samples),
            "min_gpu_memory_free_mib": min(sample["gpu_memory_free_mib"] for sample in self.samples),
        }


def unload():
    models = api("/api/ps")["models"]
    if any(model["name"] != MODEL for model in models):
        raise RuntimeError("Another model is loaded. Run the benchmark on an idle Ollama service.")
    if not models:
        return
    api("/api/generate", {"model": MODEL, "keep_alive": 0})
    for _ in range(20):
        if not api("/api/ps")["models"]:
            return
        time.sleep(0.5)
    raise RuntimeError("Ollama did not unload the previous context.")


def chat(prompt, context, num_predict, timeout, schema=None):
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "keep_alive": "3m",
        "options": {"num_ctx": context, "num_predict": num_predict, "temperature": 0, "seed": 42},
    }
    if schema is not None:
        payload["format"] = schema
    started = time.perf_counter()
    response = api("/api/chat", payload, timeout)
    wall = time.perf_counter() - started
    if response.get("done") is not True or response.get("model") != MODEL:
        raise RuntimeError("The local API did not return a completed response for the exact tag.")
    generated = response.get("eval_count", 0)
    generation_ns = response.get("eval_duration", 0)
    if not response.get("message") or generated <= 0 or generation_ns <= 0:
        raise RuntimeError("The local API returned no measured generation.")
    return {
        "response": response["message"]["content"],
        "stop_reason": response.get("done_reason"),
        "prompt_eval_tokens": response.get("prompt_eval_count"),
        "cached_prompt_tokens": response.get("prompt_eval_cached_count"),
        "generated_tokens": generated,
        "model_load_seconds": response["load_duration"] / 1e9,
        "prompt_eval_seconds": response.get("prompt_eval_duration", 0) / 1e9,
        "generation_seconds": generation_ns / 1e9,
        "tokens_per_second": generated * 1e9 / generation_ns,
        "server_total_seconds": response["total_duration"] / 1e9,
        "client_latency_seconds": wall,
    }


def record_case(report, stage, name, prompt, limit, timeout, validate, schema=None):
    print(f"[{stage['requested_context']}] {name}", flush=True)
    try:
        result = chat(prompt, stage["requested_context"], limit, timeout, schema)
    except (OSError, RuntimeError, http.client.HTTPException, ValueError, KeyError) as error:
        stage["cases"].append({"name": name, "status": "error", "error": str(error)})
        raise RuntimeError(f"{name}: {error}") from error

    result["name"] = name
    try:
        validation_note = validate(result["response"])
        result["status"] = "pass"
        if validation_note:
            result["status"] = "awaiting_code_review"
            result["generated_code"] = validation_note
    except (ValueError, SyntaxError) as error:
        result["status"] = "fail"
        result["error"] = str(error)
    stage["cases"].append(result)
    print(f"  {result['status']} | {result['client_latency_seconds']:.2f}s | {result['tokens_per_second']:.2f} tok/s", flush=True)
    write_report(report)
    return result


def english(text):
    words = re.findall(r"[a-z]+", text.casefold())
    if len(words) < 7 or "git" not in words or not re.search(r"track|change|histor", text, re.IGNORECASE):
        raise ValueError("Response omitted Git or the requested version-history idea.")


def structured(text):
    expected = {"sku": "ASR-42", "quantity": 7, "in_stock": True}
    actual = json.loads(text)
    if actual != expected or type(actual["quantity"]) is not int or type(actual["in_stock"]) is not bool:
        raise ValueError("Response did not match the inventory JSON values and types.")


def save_python(text, workspace):
    fence = chr(96) * 3
    fenced = re.fullmatch(rf"\s*{fence}(?:python|py)?\s*\n(.*?)\n{fence}\s*", text, re.DOTALL | re.IGNORECASE)
    source = (fenced.group(1) if fenced else text).strip() + "\n"
    parsed = ast.parse(source, filename="inventory.py")
    if not any(isinstance(node, ast.ClassDef) and node.name == "Inventory" for node in parsed.body):
        raise ValueError("Generated Python did not define Inventory.")
    path = workspace / "inventory.py"
    with path.open("x", encoding="utf-8") as generated:
        generated.write(source)
    return {"path": str(path), "sha256": hashlib.sha256(source.encode()).hexdigest()}


def requirements(text):
    normalised = text.casefold()
    for phrase in ("functional requirements", "non-functional requirements", "acceptance criteria",
                   "open questions", "clerk", "supervisor", "csv", "audit", "utc", "actor",
                   "location", "delta", "outcome", "operation id"):
        if phrase not in normalised:
            raise ValueError(f"Requirements brief omitted {phrase!r}.")
    for limit in (r"500[\s-]*ms\b", r"30[\s-]*days?\b", r"15[\s-]*minutes?\b"):
        if not re.search(limit, normalised):
            raise ValueError(f"Requirements brief omitted the numeric limit {limit!r}.")
    for index in range(1, 7):
        if f"fr-{index:02d}" not in normalised:
            raise ValueError(f"Requirements brief omitted FR-{index:02d}.")


def expect_token(text, expected):
    if text.strip().strip("\"'").casefold() != expected.casefold():
        raise ValueError(f"Expected {expected!r}, received {text.strip()[:160]!r}.")


def context_prompt(context):
    rows = context // 48
    target = rows // 2
    records = "\n".join(
        f"Location Z{index:04d} product P{index + 3500} quantity {index % 50 + 1} "
        f"state {'HOLD' if index == target else 'READY'}."
        for index in range(rows)
    )
    return (
        f"Read this warehouse table. Find location Z{target:04d}. "
        "Reply with the state word only, exactly as shown.\n"
        f"{records}\nWhat is the state of location Z{target:04d}? Reply with one word."
    )


def running_model(context):
    matches = [model for model in api("/api/ps")["models"] if model["name"] == MODEL]
    if len(matches) != 1 or matches[0].get("context_length") != context:
        raise RuntimeError(f"Ollama did not report the requested context of {context}: {matches}")
    environment = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434")
    command = ["ollama", "ps"]
    print("$ OLLAMA_HOST=127.0.0.1:11434 ollama ps", flush=True)
    completed = subprocess.run(command, env=environment, check=False, capture_output=True, text=True, timeout=10)
    print(completed.stdout or completed.stderr, end="", flush=True)
    print(f"[exit {completed.returncode}]", flush=True)
    completed.check_returncode()
    return {"api": matches[0], "ollama_ps": completed.stdout}


def write_report(report):
    path = Path(report["report_path"])
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        json.dump(report, output, indent=2, ensure_ascii=False)
        output.write("\n")
    os.replace(output.name, path)


def run_context(report, context, timeout, workspace):
    stage = {"requested_context": context, "status": "running", "cases": []}
    report["contexts"].append(stage)
    write_report(report)
    sampler = HostSampler()
    try:
        unload()
        with sampler:
            idle = sampler.samples[0]
            combined_headroom = idle["ram_available_bytes"] + idle["gpu_memory_free_mib"] * 1024**2
            if combined_headroom < WEIGHTS_BYTES + MIN_AVAILABLE_RAM:
                raise RuntimeError("Current RAM and VRAM are below the weights size plus the host reserve.")
            record_case(report, stage, "basic_english", BASIC, 96, timeout, english)
            stage["runner"] = running_model(context)
            if context == CONTEXTS[0]:
                record_case(
                    report, stage, "structured_json",
                    f"Return an object with sku ASR-42, quantity 7, and in_stock true. Schema: {json.dumps(SCHEMA)}",
                    160, timeout, structured, SCHEMA,
                )
                record_case(
                    report, stage, "python_inventory", CODE_PROMPT, 900, timeout,
                    lambda text: save_python(text, workspace),
                )
                record_case(report, stage, "requirements_engineering", REQUIREMENTS, 1600, timeout, requirements)
                for index in range(1, 4):
                    expected = f"LOCAL-RUN-{index}"
                    record_case(
                        report, stage, f"local_repeat_{index}",
                        f"Print exactly {expected} with no other text.", 45, timeout,
                        lambda text, token=expected: expect_token(text, token),
                    )
            record_case(
                report, stage, "context_lookup", context_prompt(context), 64, timeout,
                lambda text: expect_token(text, "HOLD"),
            )
    except (OSError, RuntimeError, http.client.HTTPException, subprocess.SubprocessError, ValueError) as error:
        stage.update(status="error", stop_reason=str(error))
    finally:
        if sampler.samples:
            memory = sampler.summary()
            stage["resource_summary"] = memory
            stage["samples"] = sampler.samples
    if stage["status"] == "running":
        if sampler.error:
            stage.update(status="error", stop_reason=f"Host sampling failed: {sampler.error}")
        elif memory["min_available_ram_bytes"] < MIN_AVAILABLE_RAM:
            stage.update(status="limited", stop_reason="Available system RAM fell below 4 GiB.")
        elif memory["min_gpu_memory_free_mib"] < MIN_FREE_VRAM_MIB:
            stage.update(status="limited", stop_reason="Free VRAM fell below 256 MiB.")
        elif max(memory["swap_out_bytes"], memory["swap_growth_bytes"]) > MAX_STAGE_SWAP_BYTES:
            stage.update(status="limited", stop_reason="Swap growth or page-outs exceeded 256 MiB during the test.")
        elif stage["cases"][-1]["status"] != "pass":
            stage.update(status="limited", stop_reason="The context lookup response failed verification.")
        else:
            stage["status"] = "stable"
            report["recommended_safe_context_tokens"] = context
    print(f"[{context}] {stage['status']}: {stage.get('stop_reason', 'context and memory checks passed')}", flush=True)
    write_report(report)
    return stage["status"] == "stable"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-context", choices=CONTEXTS, type=int, default=CONTEXTS[-1])
    parser.add_argument("--timeout", type=float, default=300, help="HTTP inactivity timeout in seconds")
    parser.add_argument("--output", type=Path, default=ROOT / "reports/NEMOTRON_BENCHMARK.json")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    workspace = Path(tempfile.mkdtemp(prefix="asrlab-nemotron-"))
    report = {
        "model": MODEL,
        "endpoint": "http://127.0.0.1:11434",
        "started_at": datetime.now(ISTANBUL).isoformat(timespec="seconds"),
        "temporary_workspace": str(workspace),
        "report_path": str(args.output.resolve()),
        "minimum_free_ram_bytes": MIN_AVAILABLE_RAM,
        "minimum_free_gpu_memory_mib": MIN_FREE_VRAM_MIB,
        "maximum_stage_swap_bytes": MAX_STAGE_SWAP_BYTES,
        "contexts": [],
        "recommended_safe_context_tokens": None,
    }
    write_report(report)
    status = 0
    benchmark_started = False
    try:
        print(f"Temporary workspace: {workspace}", flush=True)
        report["ollama_version"] = api("/api/version")["version"]
        models = api("/api/tags")["models"]
        matches = [model for model in models if model["name"] == MODEL and model["digest"] == DIGEST]
        if len(matches) != 1:
            raise RuntimeError("The pinned model manifest is not present.")
        report["local_model"] = matches[0]
        benchmark_started = True
        for context in CONTEXTS:
            if context > args.max_context or not run_context(report, context, args.timeout, workspace):
                break
        status = int(any(
            stage["status"] == "error" or any(case["status"] in {"fail", "error"} for case in stage["cases"])
            for stage in report["contexts"]
        ) or report["recommended_safe_context_tokens"] is None)
    except (OSError, RuntimeError, http.client.HTTPException, ValueError, KeyError) as error:
        report["error"] = str(error)
        print(f"Benchmark stopped: {error}", flush=True)
        status = 1
    finally:
        if benchmark_started:
            try:
                unload()
                report["model_unloaded_after_benchmark"] = True
            except (OSError, RuntimeError, http.client.HTTPException, ValueError, KeyError) as error:
                report["cleanup_error"] = str(error)
                status = 1
        report["finished_at"] = datetime.now(ISTANBUL).isoformat(timespec="seconds")
        report["benchmark_exit_code"] = status
        write_report(report)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
