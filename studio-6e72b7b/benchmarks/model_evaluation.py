"""Budgeted coding-model evaluation. Review each exact source before trusted sandbox tests."""
import argparse
import ast
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from time import monotonic

from benchmarks.model_transport import CONTEXT, OUTPUT, native, openclaw_call
from benchmarks.model_routing import verify_model
from generators.packages import encoded, write_once
from orchestrator.controller import Controller, digest
from orchestrator.hybrid_recovery import Experiment, ROOT, STATE, SUITE
from orchestrator.hybrid_plan import EXPERIMENT
from orchestrator.pilot_sandbox import run_fixture
from orchestrator.recovery_plan import CONTRACT
from orchestrator.runner import Uncertain
from validators.recovery_code import verify_python
from validators.recovery_normalization import normalize
from framework.scaffolding import compose_function

RUNS = {label: STATE / f"model_evaluation/qwen25-coder-{tag}-body-openclaw" for label,tag in (("A","7b"),("B","14b"))}
RUN = RUNS["A"]
BUDGET = 12
PER_TASK = 4
TASKS = {task["id"]:task for task in EXPERIMENT}


def read(path):
    return json.loads(path.read_bytes())


def now():
    return datetime.now(timezone.utc).isoformat()


class ReadOnlyController(Controller):
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            yield db


def authorized(run, candidate, label):
    row = read(run/"authorization.json")
    if (row["candidate"],row["tag"],row["manifest_sha256"],row["approved"],row["max_calls"],row["max_attempts_per_task"],row["method"]) != (
            label,candidate["tag"],candidate["manifest_sha256"],True,BUDGET,PER_TASK,"function_body_openclaw"):
        raise ValueError(f"Exact Candidate {label} authorization is required")


def record(path, value):
    write_once(path, encoded(value))


def attempt_rows(run, task):
    return sorted((run/task).glob("0*/started.json"))


def next_unit(run):
    total=0
    pending=[]
    chosen=None
    for task in TASKS:
        rows = attempt_rows(run,task)
        total+=len(rows)
        accepted=False
        for info in rows:
            directory=info.parent
            if not (directory/"result.json").is_file():
                pending.append(directory)
            else:
                state=read(directory/"result.json")["status"]
                if state=="UNCERTAIN":
                    raise Uncertain(f"Reconcile {directory.name} before any further model calls")
                accepted |= state=="PASS"
        if chosen is None and not accepted and len(rows)<PER_TASK:
            chosen=task,len(rows)+1
    if pending:
        raise ValueError(f"Existing attempt needs review or reconciliation: {pending[0]}")
    return None if total>=BUDGET else chosen


def prompt_for(task, feedback=None):
    columns=read(CONTRACT)["columns"]
    prompt=("Local Software Developer. Generate just the Python function body. The controller provides the exact "
            "signature and imports below. No imports, def line, tools, markdown, commentary or multiline string literals. "
            "Synthetic SQLite data only.\n" + encoded({"signature":task["signature"],"imports":task["imports"],
            "scope":task["scope"],"columns":{name:columns[name] for name in task["tables"]}}).decode())
    return prompt + ("\nExact previous diagnostic:\n"+feedback[:1500] if feedback else "")


def make_candidate(raw, task):
    unit=normalize(raw,task,response="body",permit_duplicate=False)
    prelude,body=compose_function(task["signature"],task["imports"],"".join(unit.text.splitlines(keepends=True)[1:]))
    verify_python(body,task,())
    return unit, (prelude+body).encode()


def extract_complete_function(raw, task):
    """Validate the original definition and add only the approved import prelude."""
    normalized = normalize(raw, task, response="definition", permit_duplicate=False)
    prelude = "\n".join(task["imports"])
    assembled = ((prelude + "\n\n" if prelude else "") + normalized.text).encode()
    transaction_review(assembled)
    return normalized, assembled


def complete_function_candidate(raw, task):
    return extract_complete_function(raw, task)[1]


def transaction_review(candidate):
    """Keep caller-owned transactions and a small reviewable SQL surface."""
    tree=ast.parse(candidate)
    fn=next(node for node in tree.body if isinstance(node,ast.FunctionDef))
    for node in ast.walk(fn):
        if node is not fn and isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef,ast.Lambda)):
            raise ValueError("The generated body supplies a nested definition")
        if isinstance(node,ast.Attribute) and node.attr in {"commit","rollback","close","executescript","isolation_level",
                "autocommit","set_authorizer","set_trace_callback","__dict__"}:
            raise ValueError("The body can use the transaction but cannot change its ownership or settings")
        if isinstance(node,ast.With) and any(isinstance(item.context_expr,ast.Name) and item.context_expr.id=="db"
                                           for item in node.items):
            raise ValueError("A connection context would own the caller's transaction")
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr in ("execute","executemany"):
            sql=node.args[0].value
            if not re.match(r"(?i)^\s*(SELECT|INSERT)\s",sql) or ";" in sql.rstrip().rstrip(";"):
                raise ValueError("Expected one fixed SELECT or INSERT statement")


def pin_model(candidate):
    tag=candidate["tag"]
    current=native("/api/tags")["models"]
    entry=next((item for item in current if item["name"]==tag),None)
    if not entry or entry["digest"] != candidate["manifest_sha256"]:
        raise ValueError("Installed model does not match the approved registry digest")
    detail=native("/api/show",{"model":tag})
    if detail["details"]["quantization_level"] != candidate["quantization"] or detail["details"]["family"]!="qwen2":
        raise ValueError("Installed model metadata differs")
    by_kind={row["mediaType"]:row for row in candidate["manifest"]["layers"]}
    template_sha=digest(detail["template"].encode())
    license_sha=digest(detail["license"].encode())
    if "sha256:"+template_sha != by_kind["application/vnd.ollama.image.template"]["digest"]:
        raise ValueError("Installed template differs from registry")
    if "sha256:"+license_sha != by_kind["application/vnd.ollama.image.license"]["digest"]:
        raise ValueError("Installed license differs from registry")
    return {"ollama_version":native("/api/version")["version"],"model_manifest":entry["digest"],
            "template_sha256":template_sha,"license_sha256":license_sha,"details":detail["details"],
            "model_parameters":detail.get("parameters",""),"native_runtime":detail["model_info"]}


def existing_models(candidate, *, cold=False):
    current=native("/api/ps")["models"]
    if (cold and current) or len(current)>1 or any(row["name"]!=candidate["tag"] or row["digest"]!=candidate["manifest_sha256"] for row in current):
        raise ValueError("Confirm the prior model is unloaded and the candidate identity is unchanged")
    return current


class Evaluation:
    method = "function_body"
    prompt = staticmethod(prompt_for)
    extract = staticmethod(make_candidate)

    def __init__(self, label="A"):
        self.run=RUNS[label]
        self.label=label
        self.candidate=read(ROOT/"configs/model_candidates.json")["candidates"][label]
        authorized(self.run,self.candidate,label)

    def ready(self):
        with ReadOnlyController(STATE/"orchestration.sqlite3").connection() as db:
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
                raise ValueError("A production job is active or needs reconciliation")
        if shutil.disk_usage("/var/lib").free < read(ROOT/"configs/model_candidates.json")["minimum_free_bytes"]:
            raise ValueError("Internal disk is below the 15 GiB reserve")
        binding=self.run/"model-preflight.json"
        if not binding.exists():
            existing_models(self.candidate,cold=True)
            proof=pin_model(self.candidate)
            record(binding,{**proof,"first_model_loaded":False,"measured_at":now()})
        elif read(binding)["model_manifest"] != self.candidate["manifest_sha256"]:
            raise ValueError("Recorded model preflight drift")
        existing_models(self.candidate)

    def advance(self, call=openclaw_call):
        self.ready()
        while selection:=next_unit(self.run):
            key, seq = selection
            task=TASKS[key]
            previous = [read(path.parent/"result.json") for path in attempt_rows(self.run,key)]
            feedback = previous[-1].get("error") if previous else None
            kind = "repair" if feedback and all(row.get("kind")!="repair" for row in previous) else ("retry" if seq>1 else "initial")
            prompt=self.prompt(task,feedback)
            directory=self.run/key/f"{seq:02d}"
            start={"requested_model":self.candidate["tag"],"manifest_sha256":self.candidate["manifest_sha256"],
                   "context":CONTEXT,"output_limit":OUTPUT,"kind":kind,"started_at":now(),"prompt_sha256":digest(prompt.encode()),
                   "method":self.method,"transport":"OpenClaw local CLI via native Ollama wire recorder"}
            record(directory/"started.json",start)
            write_once(directory/"prompt.txt",prompt.encode())
            begin=monotonic()
            try:
                raw,provider=call(directory,self.candidate["tag"],prompt)
                resident=existing_models(self.candidate)
                active=verify_model(self.candidate["tag"],"ollama",provider["model"],resident,self.candidate["manifest_sha256"])
                if active["context_length"]!=CONTEXT:
                    raise Uncertain("Runtime context cannot be verified")
                record(directory/"runtime.json",active)
            except (Uncertain,OSError,ValueError,KeyError,KeyboardInterrupt) as error:
                record(directory/"result.json",{"status":"UNCERTAIN","kind":kind,"category":"transport_or_runtime","error":str(error)})
                raise
            write_once(directory/"model-original.txt",raw.encode())
            duration=provider["eval_duration"]/1e9
            evidence={**start,"effective_model":provider["model"],"seconds":round(monotonic()-begin,3),
                      "prompt_tokens":provider["prompt_eval_count"],"output_tokens":provider["eval_count"],
                      "load_seconds":provider["load_duration"]/1e9,"generation_tokens_per_second":round(provider["eval_count"]/duration,3) if duration else None,
                      "done_reason":provider.get("done_reason"),"raw_sha256":digest(raw.encode())}
            if evidence["output_tokens"] > OUTPUT:
                record(directory/"result.json",{**evidence,"status":"UNCERTAIN","category":"token_budget"})
                raise Uncertain("Reported model output exceeded the authorized token cap")
            try:
                normalized,source=self.extract(raw,task)
            except (ValueError,SyntaxError) as error:
                category="formatting" if isinstance(error,SyntaxError) or "complete" in str(error) or "definition" in str(error) else "interface_or_source_policy"
                record(directory/"result.json",{**evidence,"status":"FAIL","category":category,"error":str(error)})
                continue
            write_once(directory/"normalized.py.txt",normalized.text.encode())
            write_once(directory/"assembled.py.txt",source)
            try:
                transaction_review(source)
            except ValueError as error:
                record(directory/"result.json",{**evidence,"status":"FAIL","category":"interface_or_source_policy","error":str(error)})
                continue
            info={**evidence,"source_sha256":digest(source),"transformations":normalized.transformations}
            record(directory/"review.json",info)
            return {"task":key,"attempt":seq,"review":str(directory/"assembled.py.txt"),"sha256":info["source_sha256"]}
        return summary(self.run)

    def verify(self, key, seq, source_sha, rejected=None):
        directory=self.run/key/f"{seq:02d}"
        if (directory/"result.json").exists():
            raise ValueError("Attempt already has a durable result")
        receipt=read(directory/"review.json")
        source=(directory/"assembled.py.txt").read_bytes()
        if source_sha!=receipt["source_sha256"] or digest(source)!=source_sha or digest((directory/"model-original.txt").read_bytes())!=receipt["raw_sha256"]:
            raise ValueError("Source or raw model response changed before review")
        transaction_review(source)
        if rejected:
            outcome={**receipt,"status":"FAIL","category":"source_review","error":rejected}
        else:
            inputs,previous,_=Experiment(ReadOnlyController(STATE/"orchestration.sqlite3")).inputs()
            log=directory/"unittest.log"
            try:
                proof=run_fixture({**inputs,TASKS[key]["path"]:source},SUITE.read_bytes(),TASKS[key]["test"],
                                  "model-evaluation-"+self.label,log)
            except (Uncertain,OSError,KeyboardInterrupt) as error:
                record(directory/"result.json",{**receipt,"status":"UNCERTAIN","category":"sandbox","error":str(error)})
                raise
            outcome={**receipt,"status":"FAIL" if proof["exit_code"] else "PASS","behavior":proof,
                     "tests_sha256":digest(SUITE.read_bytes()),"checkpoint_inputs":previous}
            if proof["exit_code"]:
                outcome.update(category="behavioral",error=log.read_text().split("\n",1)[1][-1200:])
        record(directory/"result.json",outcome)
        return outcome


def summary(run):
    rows={key:[read(p.parent/"result.json") if (p.parent/"result.json").exists() else {"status":"REVIEW_PENDING"}
               for p in attempt_rows(run,key)] for key in TASKS}
    accepted=sum(any(a["status"]=="PASS" for a in attempts) for attempts in rows.values())
    calls=sum(map(len,rows.values()))
    attempted=sum(bool(a) for a in rows.values())
    tasks={key:{"attempts":len(attempts),"status":"PASS" if any(a["status"]=="PASS" for a in attempts) else
                "FAIL" if len(attempts)==PER_TASK and all(a["status"]=="FAIL" for a in attempts) else
                attempts[-1]["status"] if attempts else "NOT_ATTEMPTED"} for key,attempts in rows.items()}
    all_rows=[row for attempts in rows.values() for row in attempts]
    timestamps=[read(p)["started_at"] for key in TASKS for p in attempt_rows(run,key)]
    complete=all(t["status"] in ("PASS","FAIL") for t in tasks.values())
    completed_at=(datetime.fromtimestamp(max(p.stat().st_mtime for p in run.glob("*/*/result.json")),timezone.utc)
                  if complete else datetime.now(timezone.utc))
    return {"status":"COMPLETE" if complete else "INCOMPLETE",
            "tasks":tasks,"tasks_attempted":attempted,"calls":calls,"accepted":accepted,
            "first_attempt_accepted":sum(bool(a) and a[0]["status"]=="PASS" for a in rows.values()),
            "calls_per_accepted":calls/accepted if accepted else None,
            "failure_categories":dict(Counter(row["category"] for row in all_rows if row.get("category"))),
            "model_seconds":round(sum(row.get("seconds",0) for row in all_rows),3),
            "prompt_tokens":sum(row.get("prompt_tokens",0) for row in all_rows),"output_tokens":sum(row.get("output_tokens",0) for row in all_rows),
            "controller_elapsed_seconds":round((completed_at-datetime.fromisoformat(min(timestamps))).total_seconds(),3) if timestamps else None,
            "first_load_seconds":next((row["load_seconds"] for row in all_rows if "load_seconds" in row),None)}


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate",choices=RUNS,default="A")
    commands=parser.add_subparsers(dest="command",required=True)
    commands.add_parser("next")
    commands.add_parser("status")
    verify=commands.add_parser("verify")
    verify.add_argument("task",choices=TASKS)
    verify.add_argument("attempt",type=int,choices=range(1,5))
    verify.add_argument("--sha256",required=True)
    verify.add_argument("--reject")
    args=parser.parse_args()
    evaluation=Evaluation(args.candidate)
    with (STATE/"model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        result=(evaluation.advance() if args.command=="next" else
                evaluation.verify(args.task,args.attempt,args.sha256,args.reject) if args.command=="verify" else summary(evaluation.run))
    print(json.dumps(result,indent=2))


if __name__=="__main__":
    try:
        main()
    except (KeyError,ValueError,OSError,Uncertain) as error:
        raise SystemExit(str(error)) from None
