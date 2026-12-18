"""Bind Candidate B to the completed, unchanged complete-function benchmark."""
import argparse
import fcntl
import json
import os
from pathlib import Path
from shutil import disk_usage

from benchmarks.complete_function_evaluation import BASE, CompleteEvaluation, ROOT, STATE, TASKS, scope
from benchmarks.model_evaluation import Evaluation, digest, read, record, summary
from benchmarks.model_transport import native, openclaw_call
from generators.packages import encoded
from orchestrator.runner import Uncertain

RUN = BASE / "qwen14"
RESERVE_BYTES = 15 * 1024**3
MINIMUM_RAM_KIB = 2 * 1024**2


def resource_snapshot():
    memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    return {
        "available_ram_kib": int(memory["MemAvailable"].split()[0]),
        "available_swap_kib": int(memory["SwapFree"].split()[0]),
        "internal_free_bytes": disk_usage("/var/lib/ollama").free,
    }


def check_resources(snapshot):
    if snapshot["internal_free_bytes"] < RESERVE_BYTES:
        raise Uncertain("Internal disk is below the 15 GiB reserve")
    if snapshot["available_ram_kib"] < MINIMUM_RAM_KIB:
        raise Uncertain("Less than 2 GiB of host RAM is available")


class CandidateBEvaluation(CompleteEvaluation):
    def __init__(self):
        self.run = RUN
        self.label = "qwen14"
        self.candidate = read(ROOT / "configs/model_candidates.json")["candidates"]["B"]
        baseline = read(ROOT / "logs/complete-function-scope.json")["scope_sha256"]
        expected = {
            "reviewer": "BKANBER", "approved": True, "tag": self.candidate["tag"],
            "manifest_sha256": self.candidate["manifest_sha256"], "method": self.method,
            "baseline_scope_sha256": baseline, "max_calls": 12, "max_attempts_per_task": 4,
            "max_targeted_repairs_per_task": 1,
        }
        if read(RUN / "authorization.json") != expected or digest(encoded(scope())) != baseline:
            raise ValueError("Candidate B requires exact authorization and the unchanged complete-function scope")

    def ready(self):
        preflight = read(RUN / "download-preflight.json")
        installed = read(RUN / "installed-verification.json")
        if (preflight["manifest_sha256"], installed["model_manifest"]) != (self.candidate["manifest_sha256"],) * 2:
            raise ValueError("Candidate B manifest verification differs")
        if {row["name"]: row["digest"] for row in native("/api/tags")["models"]} != {
            **preflight["preexisting_tags"], self.candidate["tag"]: self.candidate["manifest_sha256"],
        }:
            raise ValueError("Installed model inventory differs from Candidate B preflight")
        check_resources(resource_snapshot())
        Evaluation.ready(self)

    def call(self, folder, model, prompt):
        before = resource_snapshot()
        check_resources(before)
        answer = openclaw_call(folder, model, prompt)
        after = resource_snapshot()
        record(folder / "host-resources.json", {"before": before, "after": after})
        check_resources(after)
        samples = read(folder / "resources.json")
        if samples and min(sample["available_ram_kib"] for sample in samples) < MINIMUM_RAM_KIB:
            raise Uncertain("Host RAM fell below 2 GiB during Candidate B inference")
        return answer


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("next", "status", "unload"):
        commands.add_parser(name)
    verify = commands.add_parser("verify")
    verify.add_argument("task", choices=TASKS)
    verify.add_argument("attempt", type=int, choices=range(1, 5))
    verify.add_argument("--sha256", required=True)
    verify.add_argument("--reject")
    args = parser.parse_args()

    evaluation = CandidateBEvaluation()
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == "next":
            result = evaluation.advance(call=evaluation.call)
        elif args.command == "verify":
            result = evaluation.verify(args.task, args.attempt, args.sha256, args.reject)
        elif args.command == "unload":
            result = evaluation.unload()
        else:
            result = summary(RUN)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, Uncertain) as error:
        raise SystemExit(str(error)) from None
