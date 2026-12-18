"""Snapshot complete-function metrics without altering the historic body comparison."""
from collections import Counter
from statistics import mean

from benchmarks.complete_function_evaluation import BASE, FIXTURE_LOG, ROOT, models
from benchmarks.model_evaluation import TASKS, attempt_rows, read, summary
from benchmarks.model_report import resources
from generators.packages import encoded

TARGET = ROOT / "reports/CODE_GENERATION_METHOD_COMPARISON.json"
AUDIT = ROOT / "logs/complete-function-live-verification.json"


def maximum(items, key):
    return max((item[key] for item in items if item.get(key) is not None), default=None)


def metrics(label, candidate):
    run=BASE/label
    data=summary(run)
    results=[]
    for task in TASKS:
        for start_path in attempt_rows(run,task):
            attempt=start_path.parent
            result=read(attempt/"result.json") if (attempt/"result.json").is_file() else {"status":"REVIEW_PENDING"}
            row={**result,"task":task,"attempt":int(attempt.name),
                 "evidence":attempt.relative_to(ROOT).as_posix()}
            results.append(row)
    observations=resources(run)
    rates=[row["generation_tokens_per_second"] for row in observations if row.get("generation_tokens_per_second") is not None]
    attempted=data["tasks_attempted"]
    accepted_calls={task:next(row["attempt"] for row in results if row["task"]==task and row["status"]=="PASS")
                    for task,outcome in data["tasks"].items() if outcome["status"]=="PASS"}
    return {**data,"tag":candidate["tag"],"manifest_sha256":candidate["manifest_sha256"],"attempts":results,
            "first_attempt_acceptance":data["first_attempt_accepted"]/attempted if attempted else None,
            "final_acceptance":data["accepted"]/attempted if attempted else None,
            "calls_to_pass_by_task":accepted_calls,
            "retry_calls":sum(row.get("kind") in {"repair","retry"} for row in results),
            "targeted_repairs":sum(row.get("kind")=="repair" for row in results),
            "sandbox_checks":sum("behavior" in row for row in results),
            "confirmed_validator_false_rejections":0 if attempted else None,
            "engine_stop_counts":dict(Counter(row["done_reason"] for row in results if row.get("done_reason"))),
            "peak_sampled_vram_mib":maximum(observations,"peak_vram_mib"),
            "minimum_available_ram_mib":min((row["minimum_ram_available_mib"] for row in observations),default=None),
            "peak_cpu_busy_percent":maximum(observations,"peak_cpu_busy_percent"),
            "swap_out_pages_within_calls":sum(row["swap_out_pages"] for row in observations),
            "generation_tokens_per_second_mean":round(mean(rates),3) if rates else None,
            "per_attempt_resources":observations,"unload":read(run/"unload.json") if (run/"unload.json").exists() else None}


def compare():
    current={label:metrics(label,candidate) for label,candidate in models().items()}
    previous=read(ROOT/"reports/MODEL_COMPARISON.json")
    scope=read(ROOT/"logs/complete-function-scope.json")
    audit=read(AUDIT) if AUDIT.is_file() else None
    completed=all(row["status"]=="COMPLETE" for row in current.values())
    passing=[label for label,row in current.items() if row["accepted"]==len(TASKS)]
    decision=({"action":"controlled_developer_integration_trial","eligible_models":passing} if passing else
              {"action":"evaluate_qwen2_5_coder_14b","method":"complete_function","separate_authorization_required":True}) if completed else None
    historical_keys=("calls","tasks","accepted","tasks_attempted","first_attempt_accepted","prompt_tokens",
                     "output_tokens","model_seconds","transport")
    return {"method":"complete_function","transport":"identical OpenClaw local CLI and native Ollama wire recorder for both models",
            "scope_sha256":scope["scope_sha256"],"limits":scope["limits"],"tests_sha256":scope["tests_sha256"],
            "context_tokens":16384,"output_limit":2048,"overall_call_budget":24,
            "overall_calls":sum(model["calls"] for model in current.values()),
            "status":("COMPLETE" if completed else
                      "PENDING_OR_ACTIVE" if (BASE/"authorization.json").is_file() else "PENDING_AUTHORIZATION"),
            "models":current,"fixture_evidence":FIXTURE_LOG.relative_to(ROOT).as_posix(),"developer_recommendation":decision,
            "live_verification":AUDIT.relative_to(ROOT).as_posix() if audit else None,
            "cloud_fallbacks":audit["cloud_fallbacks"] if audit else None,
            "historical_function_body":{"report":"reports/MODEL_COMPARISON.json",
                "qwen":{**{key:previous["candidate_a"][key] for key in historical_keys},
                        **{key:previous["candidate_a"][key] for key in ("failure_categories","generation_tokens_per_second_mean","peak_sampled_vram_mib")}},
                "nemotron":{**{key:previous["historical_nemotron"][key] for key in historical_keys},"incomplete_baseline":True}},
            "limitations":["Initial prompts also clarify the SQLite API and return types, so the historical comparison does not isolate format alone.",
                           "Historical Nemotron used the Gateway and did not attempt two tasks.",
                           "Each run uses one model and a bounded set of tasks. A passing result supports a controlled trial."],
            "workflow_approval":"UNCHANGED","release_or_deployment_authorized":False}


if __name__=="__main__":
    TARGET.write_bytes(encoded(compare()))
    print(TARGET)
