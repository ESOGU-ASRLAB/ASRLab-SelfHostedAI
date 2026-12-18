"""Run authorized framework recovery using the existing controller and sandbox."""
import argparse
import ast
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
from shutil import disk_usage
import subprocess
from time import monotonic

from benchmarks.model_evaluation import existing_models
from benchmarks.model_transport import native, openclaw_call
from generators.packages import encoded
from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import Controller, digest
from orchestrator.framework_integration import EVIDENCE, JOB, REVISION, reference, require_references
from orchestrator.framework_recovery_plan import PLAN, TASK_GRAPH
from orchestrator.pilot import PROJECT, ROOT, STATE, put
from orchestrator.pilot_sandbox import IMAGE, docker, run_fixture
from orchestrator.recovery import assembled, dependencies, prompt_for, signature_name
from orchestrator.recovery_plan import CONTRACT, TESTS
from orchestrator.runner import DIGEST, TAG, Uncertain
from validators.recovery_code import validate

STAGE = "implementation_recovery/" + REVISION
ATTEMPTS = EVIDENCE / "execution"


def read(path):
    return json.loads(path.read_bytes())


def snapshot(controller):
    temporary = STATE / ".framework-workflow.tmp"
    temporary.write_bytes(encoded(controller.status()))
    os.replace(temporary, STATE / "WORKFLOW_STATUS.json")


def controls(plan):
    if disk_usage("/var/lib").free < plan["controls"]["minimum_disk_reserve_bytes"]:
        raise ValueError("Internal disk is below the 15 GiB reserve")
    service = subprocess.check_output(["systemctl", "show", "ollama", "-p", "Environment", "--value"], text=True)
    needed = {"OLLAMA_NO_CLOUD=1", "OLLAMA_NUM_PARALLEL=1", "OLLAMA_MAX_LOADED_MODELS=1",
              "OLLAMA_HOST=127.0.0.1:11434"}
    if not needed <= set(service.split()) or {row["name"]: row["digest"] for row in native("/api/tags")["models"]}.get(TAG) != DIGEST:
        raise ValueError("The local-only single-model Ollama configuration or Nemotron digest differs")
    existing_models({"tag": TAG, "manifest_sha256": DIGEST})
    for args, required in ((("info", "--format", "{{json .SecurityOptions}}"), "name=rootless"),
                           (("image", "inspect", IMAGE, "--format", "{{.Id}}"), IMAGE.split("@")[1])):
        _, response = docker(*args)
        if response.returncode or required.encode() not in response.stdout:
            raise ValueError("The existing pinned rootless sandbox is unavailable")


def source_guard(code, task):
    if task["kind"] != "function":
        return
    function = ast.parse(code).body[0]
    for node in ast.walk(function):
        if node is not function and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            raise ValueError("Return a single definition without nested definitions")
        if isinstance(node, ast.Attribute) and node.attr in {
            "executescript", "load_extension", "enable_load_extension", "set_authorizer", "set_progress_handler",
            "set_trace_callback", "create_function", "setconfig", "deserialize", "blobopen", "backup",
        }:
            raise ValueError("Connection extension or execution outside the approved task")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"execute", "executemany"}:
            sql = node.args[0].value.strip().rstrip(";")
            operation = sql.split(maxsplit=1)[0].upper()
            allowed = {"SELECT", "UPDATE"} if task["id"] in {"equipment_patch", "equipment_delete"} else {"SELECT"}
            if ";" in sql or operation not in allowed:
                raise ValueError(f"Use one fixed SQL statement from the approved operations {sorted(allowed)}")


class Execution:
    def __init__(self):
        self.plan = read(PLAN)
        self.sha = digest(PLAN.read_bytes())
        self.c = Controller(STATE / "orchestration.sqlite3")
        self.tasks = read(TASK_GRAPH)["tasks"]
        self.numbered = {task["id"]: task for task in self.tasks}
        self.contract = read(CONTRACT)
        require_references([self.plan[key] for key in ("contract", "task_graph", "artifact_provenance",
                                                       "public_search_verification")] + self.plan["operator_inputs"])
        self.provenance = read(ROOT / self.plan["artifact_provenance"]["path"])
        folder = ROOT / self.provenance["candidate_directory"]
        self.base = {name: (folder / name).read_bytes() for name in self.provenance["candidate_files"]}
        ArtifactSet.capture(self.base).require(self.plan["hybrid_candidate_sha256"])
        for evidence in self.provenance["evidence"].values():
            require_references([evidence["log"]])
        for item in self.provenance["revalidated_model_artifacts"]:
            require_references([*item["files"].values(), item["independent_revalidation"]["log"]])
        with self.c.connection() as db:
            self.c._verify_architecture_files(self.c._artifact(db, PROJECT, "architecture"))
            self.c._recovery_authorized(db, PROJECT, JOB, plan_sha=self.sha)

    def claim(self):
        controls(self.plan)
        with self.c.connection() as db:
            state, token = db.execute("SELECT status,token FROM jobs WHERE id=?", (JOB,)).fetchone()
        if state == "READY":
            _, token = self.c.claim(PROJECT, STAGE)
            return token
        if state == "RUNNING":
            return token
        raise ValueError(f"Implementation gate state is {state}")

    def bindings(self, task_id):
        needed = dependencies(self.numbered[task_id], self.numbered)
        with self.c.connection() as db:
            rows = {row["batch"]: row for row in db.execute("SELECT * FROM checkpoints WHERE job=?", (JOB,))}
        if not needed <= rows.keys():
            raise ValueError(f"{task_id} still needs {', '.join(sorted(needed - rows.keys()))}")
        bindings = {}
        for name in sorted(needed):
            checkpoint = rows[name]
            item = json.loads(checkpoint["payload"])
            if digest(checkpoint["payload"]) != checkpoint["sha256"] or digest(item["source"].encode()) != item["source_sha256"]:
                raise ValueError(f"Checkpoint source hash differs for {name}")
            require_references([item["test_log"]])
            bindings[name] = item["source"]
        return bindings

    def fixture(self, code):
        tasks = [
            {**task, "imports": [*task["imports"], "from framework.transactions import transaction"]}
            if task["id"] in {"equipment_patch", "equipment_delete"} else task
            for task in self.tasks
        ]
        return {**self.base, **assembled(tasks, code, self.contract["schema_sql"])}

    def checkpoint(self, task_id, source, deps, log, provenance):
        baseline = digest(encoded({"plan": self.sha, "task": self.numbered[task_id],
                                   "dependencies": {name: digest(raw.encode()) for name, raw in deps.items()}}))
        packet = {"source": source, "source_sha256": digest(source.encode()), "test_log": reference(log),
                  "tests_sha256": digest(TESTS.read_bytes()), "provenance": provenance}
        return baseline, encoded(packet)

    def adopt(self, token, task_id, source_path):
        task = self.numbered[task_id]
        source_path = source_path.resolve(strict=True)
        if task["category"] not in {"A", "B"}:
            raise ValueError("Semantic work requires a Nemotron attempt")
        deps = self.bindings(task_id)
        source = source_path.read_text()
        subject = ArtifactSet.capture(self.fixture({**deps, task_id: source}))
        log = ATTEMPTS / "adoption" / f"{task_id}-{subject.sha256}.log"
        if not log.exists():
            proof = run_fixture(self.fixture({**deps, task_id: source}), TESTS.read_bytes(),
                                task["independent_fixture"], "framework-adoption", log)
            if proof["exit_code"]:
                raise ValueError(f"Deterministic adoption did not pass the original fixture for {task_id}")
        elif not log.read_bytes().rstrip().endswith(b"[exit 0]"):
            raise ValueError(f"A failed adoption transcript exists for {task_id}")
        baseline, packet = self.checkpoint(task_id, source, deps, log, {
            "category": task["category"], "origin": reference(source_path),
            "reuse": task["implementation"],
        })
        with self.c.transaction() as db:
            self.c._running(db, JOB, token)
            existing = db.execute("SELECT sha256,baseline FROM checkpoints WHERE job=? AND batch=?",
                                  (JOB, task_id)).fetchone()
            if existing:
                if tuple(existing) != (digest(packet), baseline):
                    raise ValueError("Existing adopted checkpoint differs")
                return
            db.execute("INSERT INTO checkpoints VALUES(?,?,?,?,?)", (JOB, task_id, digest(packet), baseline, packet))
            self.c.event(db, JOB, "FRAMEWORK_CHECKPOINT_VERIFIED", f"{task_id}:{digest(packet)}")

    def generate(self, token, task_id):
        task = self.numbered[task_id]
        if task["category"] != "C":
            raise ValueError("Only approved semantic tasks can use the Developer model")
        deps = self.bindings(task_id)
        with self.c.connection() as db:
            if db.execute("SELECT 1 FROM checkpoints WHERE job=? AND batch=?", (JOB, task_id)).fetchone():
                raise ValueError("This task already passed verification")
            if db.execute("SELECT 1 FROM job_attempts WHERE job=? AND state IN ('STARTED','UNCERTAIN')", (JOB,)).fetchone():
                raise ValueError("Review or reconcile the active inference before scheduling another")
            old = db.execute("SELECT a.kind,r.data FROM job_attempts a JOIN execution_receipts r USING(job,batch,seq) "
                             "WHERE a.job=? AND a.batch=? ORDER BY a.seq", (JOB, task_id)).fetchall()
            count = db.execute("SELECT count(*) FROM job_attempts WHERE job=?", (JOB,)).fetchone()[0]
        if len(old) >= task["max_new_calls"] or count >= self.plan["budgets"]["new_implementation_calls"]:
            self.c.complete(JOB, token, "FAILED", f"Exhausted implementation inference budget for {task_id}")
            raise ValueError(f"Exhausted implementation inference budget for {task_id}")
        repair = bool(old and task["max_new_targeted_repairs"] and all(row["kind"] != "repair" for row in old))
        previous = json.loads(old[-1]["data"])["error"] if repair else None
        prompt = prompt_for(task, self.contract, self.numbered, previous).decode()
        if task["kind"] == "function":
            prompt += ("\nImplement the full behavior, including each rejection case. "
                       "Use the first line shown below verbatim with no annotations. "
                       "Use the supplied imports and dependent functions without adding imports. "
                       "Return executable code, not a placeholder.\n"
                       "def " + task["signature"] + ":\n")
        if task_id == "maintenance_input":
            prompt += ("\nReturn a dictionary with those same four keys. Require a dict with exactly those keys "
                       "and string values. Raise Invalid for every invalid case. Keep the calendar date string "
                       "unchanged, check its exact spelling and compare against today's UTC date. "
                       "Trim the other three fields and reject empty or overlong values without truncating them.")
        if task["tables"]:
            prompt += ("\nApproved SQLite DDL:\n" + self.contract["schema_sql"] +
                       "\nConnections yield sqlite3.Row. Execute SQL as a fixed inline literal with bound values. "
                       "fetchone, fetchall and lastrowid belong to the returned cursor.")
        if task_id in {"equipment_patch", "equipment_delete"}:
            prompt += ("\nController also supplies from framework.transactions import transaction. "
                       "Use with transaction(db, write=True) at this public write boundary. It commits or rolls back.")
        if len(prompt.encode()) > 8000:
            raise ValueError("Prompt exceeds its approved conservative size")
        seq = self.c.begin(JOB, token, task_id, repair=repair)
        folder = ATTEMPTS / task_id / f"{seq:02}"
        started = monotonic()
        try:
            put(folder / "prompt.txt", prompt.encode())
            raw, provider = openclaw_call(folder, TAG, prompt)
            put(folder / "model-original.txt", raw.encode())
            runtime, = existing_models({"tag": TAG, "manifest_sha256": DIGEST})
            if runtime["context_length"] != 16384 or provider["eval_count"] > 2048:
                raise Uncertain("Provider exceeded the pinned context or output budget")
            put(folder / "runtime.json", encoded(runtime))
            receipt = {"role": "developer", "model": TAG, "manifest_sha256": DIGEST, "kind": "repair" if repair else "generation",
                       "prompt_sha256": digest(prompt.encode()), "raw_sha256": digest(raw.encode()),
                       "prompt_tokens": provider["prompt_eval_count"], "output_tokens": provider["eval_count"],
                       "call_seconds": round(monotonic() - started, 3), "transport": self.plan["controls"]["transport"]}
        except (OSError, ValueError, KeyError, Uncertain, KeyboardInterrupt) as error:
            self.c.receipt(JOB, token, task_id, seq, "UNCERTAIN", {"error": str(error)})
            raise
        allowed = [signature_name(self.numbered[name]) for name in deps
                   if self.numbered[name]["path"] == task["path"]]
        if task_id in {"equipment_patch", "equipment_delete"}:
            allowed.append("transaction")
        try:
            source = validate(raw, task, allowed)
            source_guard(source, task)
        except (ValueError, SyntaxError) as error:
            return self.invalid(token, task, seq, receipt, "source_policy", str(error))
        put(folder / "candidate.txt", source.encode())
        put(folder / "review.json", encoded({**receipt, "source_sha256": digest(source.encode()),
                                              "dependencies": {name: digest(raw.encode()) for name, raw in deps.items()}}))
        return {"task": task_id, "attempt": seq, "candidate": reference(folder / "candidate.txt")}

    def invalid(self, token, task, seq, receipt, category, error):
        self.c.receipt(JOB, token, task["id"], seq, "INVALID", {**receipt, "category": category, "error": error})
        if seq >= task["max_new_calls"]:
            self.c.complete(JOB, token, "FAILED", f"{task['id']} exhausted its bounded recovery budget")
        return {"task": task["id"], "attempt": seq, "status": "FAIL", "category": category, "error": error}

    def verify(self, token, task_id, seq, sha, rejected):
        task = self.numbered[task_id]
        folder = ATTEMPTS / task_id / f"{seq:02}"
        receipt = read(folder / "review.json")
        source = (folder / "candidate.txt").read_text()
        deps = self.bindings(task_id)
        if (sha != receipt["source_sha256"] or sha != digest(source.encode()) or
                receipt["raw_sha256"] != digest((folder / "model-original.txt").read_bytes()) or
                receipt["prompt_sha256"] != digest((folder / "prompt.txt").read_bytes()) or
                receipt["dependencies"] != {name: digest(raw.encode()) for name, raw in deps.items()}):
            raise ValueError("Candidate review evidence differs")
        if rejected:
            return self.invalid(token, task, seq, receipt, "source_review", rejected)
        log = folder / "unittest.log"
        try:
            proof = run_fixture(self.fixture({**deps, task_id: source}), TESTS.read_bytes(),
                                task["independent_fixture"], "framework-semantic-review", log)
        except (OSError, Uncertain, KeyboardInterrupt) as error:
            self.c.receipt(JOB, token, task_id, seq, "UNCERTAIN", {**receipt, "error": str(error)})
            raise
        if proof["exit_code"]:
            output = log.read_text().splitlines()[1:]
            diagnostic = "\n".join(line for line in output if "Error:" in line or "Exception:" in line)
            return self.invalid(token, task, seq, receipt, "behavior", diagnostic or "Independent task fixture failed")
        baseline, payload = self.checkpoint(task_id, source, deps, log, {"category": "C", "receipt": receipt})
        self.c.receipt(JOB, token, task_id, seq, "VALID", {**receipt, "test": proof}, payload=payload, baseline=baseline)
        return {"task": task_id, "attempt": seq, "status": "PASS", "test": proof}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    adopt = commands.add_parser("adopt")
    adopt.add_argument("task")
    adopt.add_argument("source", type=Path)
    generate = commands.add_parser("generate")
    generate.add_argument("task")
    verify = commands.add_parser("verify")
    verify.add_argument("task")
    verify.add_argument("sequence", type=int)
    verify.add_argument("sha")
    verify.add_argument("--reject")
    args = parser.parse_args()
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run = Execution()
        try:
            if args.command == "status":
                with run.c.connection() as db:
                    result = {"status": db.execute("SELECT status FROM jobs WHERE id=?", (JOB,)).fetchone()[0],
                              "checkpoints": [row[0] for row in db.execute("SELECT batch FROM checkpoints WHERE job=?", (JOB,))],
                              "attempts_by_state": dict(Counter(row[0] for row in db.execute(
                                  "SELECT state FROM job_attempts WHERE job=?", (JOB,))))}
            else:
                token = run.claim()
                if args.command == "adopt":
                    run.adopt(token, args.task, args.source)
                    result = {"task": args.task, "status": "PASS"}
                elif args.command == "generate":
                    result = run.generate(token, args.task)
                else:
                    result = run.verify(token, args.task, args.sequence, args.sha, args.reject)
            print(json.dumps(result, indent=2))
        finally:
            snapshot(run.c)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, Uncertain) as error:
        raise SystemExit(str(error)) from None
