"""Prepare the offline hybrid acceptance packet without starting implementation."""
from datetime import datetime
import fcntl
import json
import platform
from pathlib import Path
from shutil import disk_usage
from zoneinfo import ZoneInfo

from benchmarks.complete_function_evaluation import BASE, TASKS, extract, scope
from benchmarks.model_evaluation import ReadOnlyController, read, transaction_review
from benchmarks.model_transport import gateway_output, request_policy
from generators.packages import encoded
from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import digest
from orchestrator.hybrid_recovery import Experiment, SUITE
from orchestrator.pilot import PROJECT, ROOT, STATE, put
from orchestrator.pilot_sandbox import IMAGE, run_fixture

REVISION = "phase12-framework"
JOB = f"{PROJECT}:implementation_recovery/{REVISION}"
EVIDENCE = STATE / "evidence/pilot/recovery" / REVISION
ADAPTER = ROOT / "pilot_work/framework_integration/equipment_search.py"
QUERY = ROOT / "framework/query/__init__.py"
QUERY_TEST = ROOT / "tests/framework_query_acceptance.py"
INTEGRATION_TEST = ROOT / "tests/framework_integration_acceptance.py"
INDEX = ROOT / "logs/complete-function-live-verification.json"
CANDIDATE_B_INDEX = BASE / "qwen14/verification.json"
BASELINE = ROOT / "logs/complete-function-scope.json"
ARTIFACTS = (
    ("nemotron", "register", 3),
    ("nemotron", "history_append", 3),
    ("qwen", "history_append", 4),
    ("qwen14", "register", 4),
    ("qwen14", "history_append", 1),
)


def reference(path):
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": digest(path.read_bytes())}


def require_references(items):
    for item in items:
        if reference(ROOT / item["path"]) != item:
            raise ValueError(f"Archived evidence changed: {item['path']}")


def model_source(model, task, attempt, checkpoints, suite, scope_packet, saved):
    candidate = scope_packet["models"][model] if model != "qwen14" else {
        key: saved[key] for key in ("tag", "manifest_sha256")
    }
    tag, manifest = candidate["tag"], candidate["manifest_sha256"]
    directory = BASE / model / task / f"{attempt:02}"
    result = read(directory / "result.json")
    runtime = read(directory / "runtime.json")
    if (result["status"], result["method"], result["effective_model"], result["manifest_sha256"],
            result["tests_sha256"], result["checkpoint_inputs"]) != (
            "PASS", "complete_function", tag, manifest, digest(suite), checkpoints):
        raise ValueError(f"Incompatible benchmark receipt: {directory}")
    if (runtime["name"], runtime["digest"], runtime["context_length"]) != (tag, manifest, 16384):
        raise ValueError(f"Incompatible model runtime: {directory}")
    if (result["behavior"]["image"], result["behavior"]["exit_code"], result["behavior"]["log_sha256"]) != (
            IMAGE, 0, digest((directory / "unittest.log").read_bytes())):
        raise ValueError(f"Original sandbox receipt differs: {directory}")
    prompt = (directory / "prompt.txt").read_bytes()
    raw = (directory / "model-original.txt").read_bytes()
    if (digest(prompt), digest(raw)) != (result["prompt_sha256"], result["raw_sha256"]):
        raise ValueError(f"Original input or output differs: {directory}")
    request_policy(read(directory / "ollama-request.json"), tag, prompt.decode())
    reply = gateway_output(read(directory / "openclaw-response.json"), tag)
    native = read(directory / "ollama-response.json")
    wire = [json.loads(line) for line in (directory / "ollama-stream.ndjson").read_bytes().splitlines()]
    text_from_wire = "".join(row.get("message", {}).get("content", "") for row in wire)
    if (reply != raw.decode() or native["message"]["content"] != reply or text_from_wire != reply
            or native["model"] != tag or native["done"] is not True or wire[-1]["done"] is not True
            or any(row["model"] != tag for row in wire)):
        raise ValueError(f"Original inference receipts disagree: {directory}")
    normalized, source = extract(reply, TASKS[task])
    if (source != (directory / "assembled.py.txt").read_bytes() or digest(source) != result["source_sha256"]
            or normalized.text != (directory / "normalized.py.txt").read_text()):
        raise ValueError(f"Extracted benchmark source differs: {directory}")
    transaction_review(source)
    return source, {
        "model": model, "tag": tag, "manifest_sha256": manifest, "task": task, "attempt": attempt,
        "approved_signature": TASKS[task]["signature"], "checkpoint_inputs": checkpoints,
        "files": {name: reference(directory / name) for name in (
            "prompt.txt", "model-original.txt", "normalized.py.txt", "assembled.py.txt", "result.json", "unittest.log",
            "ollama-request.json", "ollama-response.json", "ollama-stream.ndjson", "openclaw-response.json", "runtime.json",
        )},
    }


def sandbox(files, suite, method, log):
    result = run_fixture(files, suite, method, "framework-integration", log)
    if result["exit_code"] != 0:
        raise ValueError(f"Independent verification failed: {log}")
    return {**result, "log": reference(log), "suite_sha256": digest(suite),
            "subject_sha256": ArtifactSet.capture(files).sha256}


def prepare(run):
    previous_scope = read(BASELINE)
    current_scope = scope()
    if digest(encoded(current_scope)) != previous_scope["scope_sha256"]:
        raise ValueError("Complete-function baseline changed")
    controller = ReadOnlyController(STATE / "orchestration.sqlite3")
    with controller.connection() as db:
        if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
            raise ValueError("A controller job is active or needs reconciliation")
        controller._verify_architecture_files(controller._artifact(db, PROJECT, "architecture"))
    if disk_usage("/var/lib").free < 15 * 1024**3:
        raise ValueError("Internal disk is below the 15 GiB reserve")

    original, checkpoints, predecessor = Experiment(controller).inputs()
    suite = SUITE.read_bytes()
    query_files = {
        **original,
        QUERY.relative_to(ROOT).as_posix(): QUERY.read_bytes(),
        "search_unit.py": ADAPTER.read_bytes(),
        "equipment.py": original["equipment.py"] + b"\nfrom search_unit import listing\n",
    }
    proofs = {
        "original_search": sandbox(query_files, suite, TASKS["search"]["test"], run / "original-search.log"),
        "query_regressions": sandbox(query_files, QUERY_TEST.read_bytes(), None, run / "query-regressions.log"),
    }
    print("The original search fixture and new query regressions passed.", flush=True)

    audit, candidate_b = read(INDEX), read(CANDIDATE_B_INDEX)
    accepted = {}
    revalidated = []
    for model, task, attempt in ARTIFACTS:
        if model == "qwen14":
            entry = next(row for row in candidate_b["attempts"] if row["task"] == task and row["attempt"] == attempt)
            require_references(entry["files"].values())
        else:
            entry = next(row for row in audit["attempts"] if (row["model"], row["task"], row["attempt"]) ==
                         (model, task, attempt))
            require_references(value for value in entry.values() if isinstance(value, dict))
        if entry["status"] != "PASS":
            raise ValueError("The historical audit does not attest to acceptance")
        source, provenance = model_source(model, task, attempt, checkpoints, suite, current_scope, candidate_b)
        module = TASKS[task]["path"]
        rerun = sandbox({**original, module: source}, suite, TASKS[task]["test"], run / f"{model}-{task}.log")
        accepted[model, task] = source
        revalidated.append({**provenance, "independent_revalidation": rerun})

    files = {**query_files, **{TASKS[task]["path"]: accepted["nemotron", task] for task in ("register", "history_append")}}
    candidate = ArtifactSet.capture(files)
    proofs["original_composite"] = sandbox(files, suite, None, run / "original-composite.log")
    proofs["composite_lifecycle"] = sandbox(files, INTEGRATION_TEST.read_bytes(), None, run / "composite-lifecycle.log")
    for name, raw in candidate.files:
        put(run / "candidate" / name, raw)
    timing_record = next(line.partition("QUERY_TIMINGS ")[2] for line in
                         (run / "query-regressions.log").read_text().splitlines() if "QUERY_TIMINGS " in line)
    timings = json.loads(timing_record)
    timings["host_cpu"] = next((line.partition(":")[2].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                                if line.startswith("model name")), platform.machine())
    timings["sandbox_cpu_limit"] = 2
    timings["sandbox_memory_limit_mib"] = 1024
    put(run / "query-timings.json", encoded(timings))
    manifest = {
        "project": PROJECT, "revision": REVISION, "baseline_scope_sha256": previous_scope["scope_sha256"],
        "candidate_sha256": candidate.sha256, "candidate_files": candidate.manifest(),
        "candidate_directory": (run / "candidate").relative_to(ROOT).as_posix(),
        "historical_checkpoints": checkpoints, "checkpoint_predecessor_plan_sha256": predecessor,
        "historical_input_hashes": current_scope["inputs"],
        "query_framework": reference(QUERY), "project_search_adapter": reference(ADAPTER),
        "original_acceptance_suite": reference(SUITE),
        "source_ownership": {
            "query_and_listing": "Codex-authored deterministic framework and project adapter",
            "register_and_history_append": "Unmodified accepted Nemotron complete functions",
            "historical_checkpoints": "Previously verified and unchanged",
        },
        "evidence": proofs, "revalidated_model_artifacts": revalidated,
        "workload": reference(run / "query-timings.json"), "inference_calls": 0,
        "historical_audits": [reference(INDEX), reference(CANDIDATE_B_INDEX)],
        "standalone_model_qualification": "UNCHANGED",
        "hybrid_acceptance": "PASS", "production_checkpoint_promotion": False,
    }
    put(EVIDENCE / "ARTIFACT_PROVENANCE.json", encoded(manifest))
    return manifest


if __name__ == "__main__":
    stamp = datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%Y%m%dT%H%M%S%f")
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (EVIDENCE / "ARTIFACT_PROVENANCE.json").exists():
            raise SystemExit("Verified preparation already exists")
        record = prepare(EVIDENCE / f"verification-{stamp}")
    print(json.dumps({"hybrid_acceptance": record["hybrid_acceptance"],
                      "candidate_sha256": record["candidate_sha256"], "inference_calls": 0}, indent=2))
