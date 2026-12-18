"""Generate the comparative record from historical and independent live receipts."""
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean

from benchmarks.model_evaluation import RUN, ROOT, TASKS, attempt_rows, read, summary
from generators.packages import encoded

REPORT = ROOT/"reports"


def resources(run):
    result=[]
    for key in TASKS:
        for info in attempt_rows(run,key):
            path=info.parent/"resources.json"
            if not path.is_file():
                continue
            data=read(path)
            if not data:
                continue
            rows=[read(info.parent/"result.json")] if (info.parent/"result.json").exists() else [{}]
            result.append({"task":key,"attempt":int(info.parent.name),"samples":len(data),
                           "minimum_ram_available_mib":round(min(r["available_ram_kib"] for r in data)/1024,2),
                           "peak_vram_mib":max((r["vram_mib"] for r in data if "vram_mib" in r),default=None),
                           "swap_in_pages":data[-1]["pswpin"]-data[0]["pswpin"],
                           "swap_out_pages":data[-1]["pswpout"]-data[0]["pswpout"],
                           "peak_cpu_busy_percent":max((r["cpu_busy_percent"] for r in data if "cpu_busy_percent" in r),default=None),
                           "generation_tokens_per_second":rows[0].get("generation_tokens_per_second"),
                           "load_seconds":rows[0].get("load_seconds"),"output_tokens":rows[0].get("output_tokens")})
    return result


def main():
    current=summary(RUN)
    raw=read(ROOT/"logs/hybrid-r3-execution-summary.json")
    candidates=read(ROOT/"configs/model_candidates.json")["candidates"]
    data={"observed_at":datetime.now(timezone.utc).isoformat(),"status":current["status"],
          "method":"r3 body format and same trusted tests",
          "historical_nemotron":{"tasks":{"register":"FAIL","history_append":"NOT_ATTEMPTED","search":"NOT_ATTEMPTED"},
            "transport":"OpenClaw Gateway","calls":raw["live_calls"],"first_attempt_accepted":0,"accepted":0,
            "tasks_attempted":1,"prompt_tokens":raw["total_prompt_tokens"],"output_tokens":raw["total_output_tokens"],
            "model_seconds":raw["model_seconds"],"controller_seconds_including_interruption":raw["controller_elapsed_seconds_including_interruption"],
            "generation_tokens_per_second":None,"resources":None,"baseline_is_incomplete":True},
          "candidate_a":{**current,"tag":candidates["A"]["tag"],"manifest_sha256":candidates["A"]["manifest_sha256"],
                         "transport":"OpenClaw local CLI via unchanged native Ollama stream",
                         "per_attempt_resources":resources(RUN)},
          "candidate_b":{"tag":candidates["B"]["tag"],"status":"NOT_AUTHORIZED","calls":0}}
    (REPORT/"MODEL_COMPARISON.json").write_bytes(encoded(data))
    print(json.dumps(data["candidate_a"],indent=2))


if __name__=="__main__":
    main()
