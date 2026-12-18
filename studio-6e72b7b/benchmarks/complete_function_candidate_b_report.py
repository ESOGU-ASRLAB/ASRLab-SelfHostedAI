"""Summarize Candidate B beside the two preserved complete-function baselines."""
from collections import Counter

from benchmarks.complete_function_candidate_b import RUN
from benchmarks.complete_function_evaluation import ROOT, TASKS
from benchmarks.complete_function_report import metrics
from benchmarks.model_evaluation import read
from generators.packages import encoded

BASELINE = ROOT / "reports/CODE_GENERATION_METHOD_COMPARISON.json"
TARGET = ROOT / "reports/THREE_MODEL_COMPLETE_FUNCTION_COMPARISON.json"


def comparison():
    baseline = read(BASELINE)
    candidate = read(ROOT / "configs/model_candidates.json")["candidates"]["B"]
    current = metrics("qwen14", candidate)
    current["swap_in_pages_within_calls"] = sum(row["swap_in_pages"] for row in current["per_attempt_resources"])
    utilization = [
        sample["gpu_util_percent"]
        for path in RUN.glob("*/*/resources.json")
        for sample in read(path)
        if "gpu_util_percent" in sample
    ]
    current["peak_sampled_gpu_util_percent"] = max(utilization, default=None)
    wire_receipts = [read(path) for path in RUN.glob("*/*/ollama-response.json")]
    current["native_inference_seconds"] = round(sum(row["total_duration"] for row in wire_receipts) / 1e9, 3)
    current["static_failure_reasons"] = dict(Counter(
        row["error"] for row in current["attempts"]
        if row.get("category") in {"formatting", "interface_or_source_policy", "source_review"}
    ))
    complete = current["status"] == "COMPLETE"
    verification_path = RUN / "verification.json"
    verification = read(verification_path) if verification_path.is_file() else None
    if complete and verification is None:
        raise ValueError("Candidate B requires verified inference and sandbox receipts")
    if verification:
        current["allocation"] = verification["allocation"]
        current["disk"] = verification["disk"]
        current["cloud_fallbacks"] = verification["cloud_fallbacks"]
        current["verification"] = verification_path.relative_to(ROOT).as_posix()
    decision = None
    if complete:
        decision = (
            {"action": "controlled_developer_integration_trial", "candidate": current["tag"]}
            if current["accepted"] == len(TASKS)
            else {"action": "retain_verified_benchmark_artifacts", "candidate_b_trial_eligible": False,
                  "unresolved_tasks": [task for task, outcome in current["tasks"].items() if outcome["status"] != "PASS"]}
        )
    return {
        "status": "COMPLETE" if complete else "INCOMPLETE",
        "method": baseline["method"], "transport": baseline["transport"],
        "context_tokens": baseline["context_tokens"], "output_limit": baseline["output_limit"],
        "tests_sha256": baseline["tests_sha256"], "baseline_scope_sha256": baseline["scope_sha256"],
        "candidate_b_call_budget": 12, "candidate_b_calls": current["calls"],
        "models": {**baseline["models"], "qwen14": current},
        "historical_function_body": baseline["historical_function_body"],
        "prior_complete_function_report": BASELINE.relative_to(ROOT).as_posix(),
        "developer_recommendation": decision,
        "release_or_deployment_authorized": False,
    }


if __name__ == "__main__":
    TARGET.write_bytes(encoded(comparison()))
    print(TARGET)
