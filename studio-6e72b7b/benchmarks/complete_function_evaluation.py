"""Sequential local comparison using complete definitions and unchanged acceptance tests."""
import argparse
import ast
import fcntl
import json
import os
import re
from time import monotonic, sleep

from benchmarks.model_evaluation import (Evaluation, ReadOnlyController, ROOT, STATE, SUITE, TASKS, attempt_rows,
    extract_complete_function, existing_models, read, record, summary)
from benchmarks.model_transport import native
from generators.packages import encoded
from orchestrator.controller import digest
from orchestrator.hybrid_recovery import Experiment
from orchestrator.recovery_plan import CONTRACT
from orchestrator.runner import DIGEST, TAG, Uncertain

BASE = STATE / "model_evaluation" / "complete-function-openclaw"
METHOD = "complete_function"
LIMITS = {"overall": 24, "per_model": 12, "per_task": 4, "targeted_repairs_per_task": 1}
FIXTURE_LOG = ROOT / "logs/complete-function-rootless-fixtures.json"


def models():
    return {"qwen": read(ROOT/"configs/model_candidates.json")["candidates"]["A"],
            "nemotron": {"tag":TAG, "manifest_sha256":DIGEST, "architecture":"nemotron_h_moe", "quantization":"Q4_K_M"}}


def prompt(task, feedback=None):
    contract=read(CONTRACT)
    descriptions = {
        "register":"Return a dict with id, name, description, status, created_at, updated_at, status_changed_at, deleted_at. fields is a dict; access keys with brackets.",
        "history_append":"Return a dict with id, equipment_id, maintenance_date, created_at, description, type, result. fields is a dict; access keys with brackets.",
        "search":"Return a list of dictionaries with the equipment table columns, or an empty list.",
    }
    details = {"signature":task["signature"],"approved_imports_supplied_by_assembler":task["imports"],
               "behavior":task["scope"],"return_contract":descriptions[task["id"]],
               "schema_columns":{name:contract["columns"][name] for name in task["tables"]},
               "approved_table_definitions":[re.search(r"(?m)^CREATE TABLE " + name + r" \([\s\S]+?^\);",
                                                       contract["schema_sql"])[0] for name in task["tables"]]}
    result = ("Return exactly one complete Python function with the exact def signature below, with no annotations, "
              "imports, nested definitions, prose or additional code. Use actual Python line breaks and quotes.\n"
              "The trusted framework opens the SQLite connection and owns commit, rollback and close. Use the db "
              "parameter as a sqlite3.Connection with sqlite3.Row. db.execute takes one fixed inline SQL string and a "
              "binding tuple or dict and returns a cursor. fetchone, fetchall and lastrowid belong to the cursor. "
              "An INSERT without RETURNING has no result row. Do not use transaction statements or connection context managers.\n"
              + encoded(details).decode())
    return result + ("\nPrevious independent diagnostic:\n"+feedback[:1400] if feedback else "")


def extract(raw, task):
    unit, code=extract_complete_function(raw,task)
    function=ast.parse(unit.text).body[0]
    forbidden={"backup","deserialize","serialize","iterdump","blobopen","interrupt","set_progress_handler","setlimit",
               "create_function","create_aggregate","create_window_function","create_collation","row_factory","text_factory",
               "enable_load_extension","load_extension","setconfig","getconfig","__init__"}
    nodes = tuple(ast.walk(function))
    sql_calls = {node.func for node in nodes if isinstance(node,ast.Call)}
    for node in nodes:
        if (isinstance(node,ast.Attribute) and node.attr in forbidden) or isinstance(node,(ast.With,ast.AsyncWith)):
            raise ValueError("Connection extensions, ownership and context managers are outside this task")
        if isinstance(node,ast.Attribute) and node.attr in {"execute","executemany"}:
            # All SQL calls must be visible to the existing literal SQL validator.
            if node not in sql_calls:
                raise ValueError("SQL execution method must be called directly")
    if ast.dump(ast.parse(unit.text).body[0]) != ast.dump(ast.parse(code).body[-1]):
        raise ValueError("Assembly changed the function AST")
    return unit,code


def scope():
    fixture=read(FIXTURE_LOG)
    if (len(fixture["cases"])!=4 or fixture["tests_sha256"]!=digest(SUITE.read_bytes()) or
            not all(digest((ROOT / case["log"]).read_bytes())==case["sha256"] for case in fixture["cases"])):
        raise ValueError("Verified sandbox fixtures are required")
    inputs,checkpoints,_=Experiment(ReadOnlyController(STATE/"orchestration.sqlite3")).inputs()
    return {"method":METHOD,"limits":LIMITS,"transport":"OpenClaw local CLI via native Ollama wire recorder",
            "models":{label:{key:candidate[key] for key in ("tag","manifest_sha256")} for label,candidate in models().items()},
            "fixtures_sha256":digest(FIXTURE_LOG.read_bytes()),"tests_sha256":digest(SUITE.read_bytes()),
            "inputs":{name:digest(data) for name,data in inputs.items()},"checkpoints":checkpoints,
            "initial_prompts":{key:digest(prompt(task).encode()) for key,task in TASKS.items()},
            "code":{key:digest((ROOT/key).read_bytes()) for key in (
                "benchmarks/complete_function_evaluation.py","benchmarks/model_evaluation.py","benchmarks/model_transport.py",
                "validators/recovery_code.py","validators/recovery_normalization.py","orchestrator/pilot_sandbox.py",
                "scripts/18_verify_complete_function.py","tests/complete_function_sandbox_fixture.py")}}


class CompleteEvaluation(Evaluation):
    method=METHOD
    prompt=staticmethod(prompt)
    extract=staticmethod(extract)

    def __init__(self,label):
        self.label=label
        self.run=BASE/label
        self.candidate=models()[label]
        try:
            authority=read(BASE/"authorization.json")
        except FileNotFoundError as error:
            raise ValueError("Separate explicit approval for the complete-function comparison is required") from error
        if (authority["approved"],authority["scope_sha256"])!=(True,digest(encoded(scope()))):
            raise ValueError("Matching explicit comparison authorization is required")

    def ready(self):
        ledger=[path for label in models() for task in TASKS for path in attempt_rows(BASE/label,task)]
        own_count=sum(len(attempt_rows(self.run,key)) for key in TASKS)
        if len(ledger)-own_count>12:
            raise ValueError("Other model exceeded its permitted budget")
        if self.label=="nemotron" and (summary(BASE/"qwen")["status"]!="COMPLETE" or
                                      not read(BASE/"qwen"/"unload.json")["confirmed_empty"]):
            raise ValueError("Complete Qwen and verify unloading before switching")
        with ReadOnlyController(STATE/"orchestration.sqlite3").connection() as db:
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
                raise ValueError("An existing workflow job is active")
        from shutil import disk_usage
        if disk_usage("/var/lib").free < 15*1024**3:
            raise ValueError("Internal reserve has fallen below 15 GiB")
        proof=self.run/"model-preflight.json"
        current=existing_models(self.candidate,cold=not proof.exists())
        tags=native("/api/tags")["models"]
        candidate=self.candidate
        if len([m for m in tags if (m["name"],m["digest"])==(candidate["tag"],candidate["manifest_sha256"])])!=1:
            raise ValueError("Installed digest differs")
        if not proof.exists():
            info=native("/api/show",{"model":candidate["tag"]})
            if (info["details"]["family"],info["details"]["quantization_level"])!=(candidate["architecture"],candidate["quantization"]):
                raise ValueError("Installed model metadata differs")
            record(proof,{"manifest_sha256":candidate["manifest_sha256"],"template_sha256":digest(info["template"].encode()),
                          "details":info["details"],"first_resident_models":current,"ollama_version":native("/api/version")["version"]})

    def unload(self):
        if summary(self.run)["status"]!="COMPLETE":
            raise ValueError("Model evaluation is incomplete")
        path=self.run/"unload.json"
        if path.is_file():
            return read(path)
        resident=existing_models(self.candidate)
        start=monotonic()
        if resident:
            unload=native("/api/generate",{"model":self.candidate["tag"],"keep_alive":0,"stream":False})
            if unload.get("done_reason")!="unload":
                raise Uncertain("Ollama did not verify unloading")
            for _ in range(20):
                if not native("/api/ps")["models"]:
                    break
                sleep(.2)
        if native("/api/ps")["models"]:
            raise Uncertain("An Ollama model remains resident after unloading")
        result={"confirmed_empty":True,"was_resident":bool(resident),"elapsed_seconds":round(monotonic()-start,3)}
        record(path,result)
        return result


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",choices=models(),default="qwen")
    sub=parser.add_subparsers(dest="command",required=True)
    for command in ("scope","next","status","unload"):
        sub.add_parser(command)
    verify=sub.add_parser("verify")
    verify.add_argument("task",choices=TASKS)
    verify.add_argument("attempt",type=int,choices=range(1,5))
    verify.add_argument("--sha256",required=True)
    verify.add_argument("--reject")
    args=parser.parse_args()
    if args.command=="scope":
        payload=scope()
        answer={"scope_sha256":digest(encoded(payload)),**payload}
    elif args.command=="status":
        answer={key:summary(BASE/key) for key in models()}
    else:
        evaluation=CompleteEvaluation(args.model)
        with (STATE/"model_evaluation/operator.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            answer=(evaluation.advance() if args.command=="next" else evaluation.unload() if args.command=="unload" else
                    evaluation.verify(args.task,args.attempt,args.sha256,args.reject))
    print(json.dumps(answer,indent=2))


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,OSError,Uncertain) as error:
        raise SystemExit(str(error)) from None
