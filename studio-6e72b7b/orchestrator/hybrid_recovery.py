"""Prepare and supervise the bounded hybrid experiment on the existing controller."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
from time import monotonic

from generators.packages import encoded
from orchestrator.controller import Controller, digest
from orchestrator.hybrid_plan import EXPERIMENT, REUSE, classify
from orchestrator.pilot import PROJECT, ROOT, STATE, put
from orchestrator.pilot_sandbox import run_fixture
from orchestrator.recovery import assembled
from orchestrator.recovery_plan import ARCHITECTURE, CONTRACT, GRAPH, REQUIREMENTS
from orchestrator.recovery_v2 import log_intact
from orchestrator.runner import Uncertain, invoke
from validators.recovery_code import verify_python
from validators.recovery_normalization import normalize
from framework.scaffolding import compose_function
from framework.testing import inputs_digest

REVISION = "phase12-r3"
STAGE = "implementation_recovery/" + REVISION
JOB = f"{PROJECT}:{STAGE}"
PREDECESSOR = f"{PROJECT}:implementation_recovery/phase12-r2"
EVIDENCE = STATE / "evidence/pilot/recovery" / REVISION
SUITE = ROOT / "tests/hybrid_experiment_acceptance.py"
REGRESSION = ROOT / "logs/hybrid-regression.log"
FIXTURE = ROOT / "logs/hybrid-rootless-framework-final.log"
PLAN = EVIDENCE / "RECOVERY_PLAN.json"
ROUTES = EVIDENCE / "HYBRID_TASK_GRAPH.json"
PER_TASK = 4
LIMIT = 12
UNITS = {task["id"]: task for task in EXPERIMENT}

SCHEMA = """
CREATE TABLE IF NOT EXISTS hybrid_experiments(
 job TEXT PRIMARY KEY REFERENCES implementation_recoveries(job),
 predecessor TEXT NOT NULL REFERENCES implementation_recoveries(job),
 plan_sha256 TEXT NOT NULL, max_calls INTEGER NOT NULL CHECK(max_calls=12));
CREATE TRIGGER IF NOT EXISTS hybrid_experiment_limit BEFORE INSERT ON job_attempts
WHEN NEW.job IN (SELECT job FROM hybrid_experiments)
BEGIN
 SELECT RAISE(ABORT, 'Hybrid experiment inference limit exhausted')
 WHERE (SELECT count(*) FROM job_attempts WHERE job=NEW.job)
    >= (SELECT max_calls FROM hybrid_experiments WHERE job=NEW.job);
 SELECT RAISE(ABORT, 'Unknown hybrid experiment unit')
 WHERE NEW.batch NOT IN ('register','history_append','search');
END;
"""


def framework_sources():
    return {path.relative_to(ROOT).as_posix(): path.read_bytes() for path in sorted((ROOT / "framework").glob("*.py"))}


class Experiment:
    def __init__(self, controller):
        self.c = controller

    def inputs(self):
        with self.c.connection() as db:
            if (self.c._implementation_authorized(db, PROJECT), self.c._approved(db, PROJECT, "requirements")) != (ARCHITECTURE, REQUIREMENTS):
                raise ValueError("Approved baselines changed")
            schema = Path(self.c._artifact(db, PROJECT, "architecture")["path"]).parent / "DATABASE_SCHEMA.sql"
            previous = db.execute("SELECT j.status,r.plan_sha256 FROM jobs j JOIN implementation_recoveries r ON r.job=j.id WHERE j.id=?",
                                  (PREDECESSOR,)).fetchone()
            checkpoint_rows = db.execute("SELECT batch,payload,sha256 FROM checkpoints WHERE job=?", (PREDECESSOR,))
            prior = {row["batch"]: dict(row) for row in checkpoint_rows}
        if not previous or previous["status"] != "FAILED" or set(prior) != set(REUSE):
            raise ValueError("Recorded r2 history and four checkpoints are required")
        contract = json.loads(CONTRACT.read_bytes())
        graph = json.loads(GRAPH.read_bytes())
        if digest(schema.read_bytes()) != contract["schema_sha256"]:
            raise ValueError("Approved schema bytes changed")
        tasks = {task["id"]: task for task in graph["tasks"]}
        code = {}
        for key, row in prior.items():
            record = json.loads(row["payload"])
            binding = record["binding"]
            if (digest(row["payload"]) != row["sha256"] or digest(record["code"].encode()) != record["source_sha256"]
                    or binding["architecture_sha256"] != ARCHITECTURE or binding["contract_sha256"] != digest(CONTRACT.read_bytes())
                    or binding["task_sha256"] != digest(encoded(tasks[key])) or binding["dependencies"] or not log_intact(record["behavior"])):
                raise ValueError(f"Historical checkpoint is incompatible: {key}")
            code[key] = record["code"]
        fixture = assembled(graph["tasks"], code, schema.read_text())
        return {**framework_sources(), **fixture}, {k: v["sha256"] for k, v in prior.items()}, previous["plan_sha256"]

    def packet(self):
        files, checkpoints, previous = self.inputs()
        routes = classify()
        if set(routes["requirements_traceability"]) != {*[f"FR-{i:03d}" for i in range(1, 13)],
                                                         *[f"NFR-{i:03d}" for i in range(1, 7)]}:
            raise ValueError("Original requirements coverage differs")
        for evidence in (REGRESSION, FIXTURE):
            if not evidence.read_bytes().rstrip().endswith(b"[exit 0]"):
                raise ValueError(f"Passing evidence required: {evidence.name}")
        tracked = ("orchestrator/hybrid_recovery.py", "orchestrator/hybrid_plan.py", "orchestrator/controller.py",
                   "orchestrator/pilot_sandbox.py", "orchestrator/runner.py", "orchestrator/recovery.py",
                   "orchestrator/recovery_v2.py", "validators/recovery_code.py", "validators/recovery_normalization.py",
                   "tests/hybrid_experiment_acceptance.py", "tests/hybrid_framework_acceptance.py",
                   "scripts/17_verify_hybrid_framework.py", "tests/test_hybrid_plan.py")
        packet = {
            "project": PROJECT, "revision": REVISION, "architecture": ARCHITECTURE, "requirements": REQUIREMENTS,
            "schema_sha256": digest(files["DATABASE_SCHEMA.sql"]),
            "predecessor": {"job": PREDECESSOR, "plan_sha256": previous},
            "contract_sha256": digest(CONTRACT.read_bytes()), "original_graph_sha256": digest(GRAPH.read_bytes()),
            "hybrid_graph_sha256": digest(encoded(routes)), "reused_checkpoints": checkpoints,
            "fixture_inputs": {name: digest(data) for name, data in files.items()},
            "methods": {"implementation": "framework + model semantic bodies + deterministic assembly",
                        "verification": "human or Codex source review, pinned rootless sandbox and independent fixtures",
                        "approval": "exact plan sha with named human; final release separately gated"},
            "provenance": {"framework/*": "Codex-authored generic infrastructure",
                           "DATABASE_SCHEMA.sql": "Exact approved architecture attachment",
                           "reused units": "Nemotron source from independently verified historical checkpoints",
                           "new semantic units": "Original Nemotron body and pinned transport receipt, combined with trusted scaffold",
                           "assembled implementation": "Hybrid with per-unit author and evidence hashes"},
            "limits": {"experiment_calls": LIMIT, "per_task_lifetime": PER_TASK, "repair_per_task_lifetime": 1,
                       "cumulative_implementation_and_recovery_calls": 100, "context_tokens": 16384, "response_tokens": 2048},
            "metrics": ["first-attempt acceptance", "final acceptance", "calls per accepted task",
                        "context and output tokens", "duration", "semantic defects", "validator rejections", "review intervention"],
            "scope_after_success": "All three units must pass. Carry their verified results into the remaining original graph, "
                                   "then verify compatibility and conduct QA, defensive review, offline packaging and documentation. "
                                   "Stop at any blocking gate, exhaustion or uncertain run. No automatic revision or production deployment.",
            "evidence": {p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in (REGRESSION,FIXTURE)},
            "operators": {name: digest((ROOT / name).read_bytes()) for name in tracked},
        }
        return packet, routes

    def prepare(self):
        packet, routes = self.packet()
        blob = encoded(packet)
        sha = digest(blob)
        put(ROUTES, encoded(routes))
        put(PLAN, blob)
        self.c.prepare_recovery(PROJECT, REVISION, ARCHITECTURE, REQUIREMENTS, sha, digest(encoded(packet["evidence"])))
        with self.c.transaction() as db:
            limit = db.execute("SELECT maximum FROM recovery_budget_limits WHERE project=?", (PROJECT,)).fetchone()
            if not limit or limit[0] != 100:
                raise ValueError("Original cumulative inference budget must remain intact")
            db.execute("INSERT OR IGNORE INTO hybrid_experiments VALUES(?,?,?,?)", (JOB, PREDECESSOR, sha, LIMIT))
        return {"plan_sha256":sha, "authorization":"PENDING", "inference_calls":0}

    def require(self, sha):
        with self.c.connection() as db:
            self.c._recovery_authorized(db, PROJECT, JOB, plan_sha=sha)
            if tuple(db.execute("SELECT predecessor,plan_sha256,max_calls FROM hybrid_experiments WHERE job=?", (JOB,)).fetchone() or ()) != (PREDECESSOR, sha, LIMIT):
                raise ValueError("Persisted experiment policy differs")

    def checkpoint_inputs(self, sha, task):
        files, checkpoint_hashes, _ = self.inputs()
        test = SUITE.read_bytes()
        binding = {"plan":sha, "task":digest(encoded(task)), **checkpoint_hashes}
        dependencies = {**binding, **{name:digest(raw) for name,raw in files.items()}}
        return files, test, dependencies

    def attempts(self, batch):
        with self.c.connection() as db:
            rows = db.execute("SELECT a.job,a.seq,a.kind,a.state,r.data FROM job_attempts a JOIN jobs j ON j.id=a.job "
                              "LEFT JOIN execution_receipts r USING(job,batch,seq) "
                              "WHERE j.project=? AND j.stage LIKE 'implementation_recovery/%' AND a.batch=? "
                              "ORDER BY a.rowid", (PROJECT,batch)).fetchall()
        return rows

    def next(self, token, sha, call=invoke):
        with self.c.connection() as db:
            pending = db.execute("SELECT batch FROM job_attempts WHERE job=? AND state='STARTED'", (JOB,)).fetchone()
        if pending:
            raise ValueError("Review or reconcile the active candidate before advancing")
        task = next((unit for unit in EXPERIMENT if self.c.checkpoint(JOB,unit["id"],sha) is None), None)
        if task is None:
            return self.result(token, sha)
        key = task["id"]
        while True:
            history = self.attempts(key)
            if len(history) >= PER_TASK:
                self.c.complete(JOB,token,"FAILED",f"Hybrid feasibility unit {key} exhausted its lifetime budget")
                return self.result(token,sha,terminal=True)
            recent = history[-1] if history else None
            feedback = json.loads(recent["data"]).get("error") if recent and recent["state"] == "INVALID" else None
            repair = bool(feedback and recent["job"] == JOB and not any(r["kind"] == "repair" for r in history))
            columns = json.loads(CONTRACT.read_bytes())["columns"]
            prompt = ("Local Software Developer. Generate just the Python function body. The controller provides the exact "
                      "signature and imports below. No imports, def line, tools, markdown, commentary or multiline string literals. "
                      "Synthetic SQLite data only.\n" + encoded({"signature":task["signature"],"imports":task["imports"],
                      "scope":task["scope"],"columns":{name:columns[name] for name in task["tables"]}}).decode())
            if feedback:
                prompt += "\nExact previous diagnostic:\n" + feedback[:1500]
            try:
                seq = self.c.begin(JOB,token,key,repair=repair)
            except sqlite3.IntegrityError as error:
                self.c.complete(JOB,token,"FAILED",str(error))
                raise ValueError(str(error)) from error
            directory = EVIDENCE/key/f"{seq:02}"
            started = monotonic()
            try:
                put(directory/"prompt.txt",prompt.encode())
                raw, receipt = call(directory/"prompt.txt",directory)
                put(directory/"model-original.txt",raw.encode())
            except (Uncertain, OSError, KeyboardInterrupt) as error:
                self.c.receipt(JOB,token,key,seq,"UNCERTAIN",{"category":"uncertain_transport","error":str(error)})
                raise
            receipt.update(seconds=round(monotonic()-started,3), role="developer", output_sha256=digest(raw.encode()))
            try:
                unit = normalize(raw,task,response="body",permit_duplicate=False)
                lines = unit.text.splitlines(keepends=True)
                prelude, body = compose_function(task["signature"],task["imports"],"".join(lines[1:]))
                verify_python(body,task,())
            except (ValueError,SyntaxError) as error:
                self.c.receipt(JOB,token,key,seq,"INVALID",{**receipt,"category":"source_policy_or_format","error":str(error)})
                continue
            candidate = (prelude + body).encode()
            put(directory/"candidate.py.txt",candidate)
            review = {"task":key,"seq":seq,"token":token,"source_sha256":digest(candidate),
                      "transformations":unit.transformations,"receipt":receipt}
            put(directory/"provenance.json",encoded(review))
            with self.c.transaction() as db:
                self.c._running(db,JOB,token)
                self.c.event(db,JOB,"HYBRID_REVIEW_PENDING",digest(encoded(review)))
            return {"review":str(directory/"candidate.py.txt"),"sha256":digest(candidate),"task":key}

    def verify(self, token, sha, source_sha, reason=None):
        with self.c.connection() as db:
            pending = db.execute("SELECT batch,seq FROM job_attempts WHERE job=? AND state='STARTED'",(JOB,)).fetchone()
            event = db.execute("SELECT detail FROM workflow_events WHERE job=? AND action='HYBRID_REVIEW_PENDING' ORDER BY seq DESC LIMIT 1",(JOB,)).fetchone()
        if not pending or not event:
            raise ValueError("No reviewable attempt")
        key, seq = pending
        directory = EVIDENCE/key/f"{seq:02}"
        provenance = (directory/"provenance.json").read_bytes()
        candidate = (directory/"candidate.py.txt").read_bytes()
        info = json.loads(provenance)
        if ((event[0],info["task"],info["seq"],info["token"]) != (digest(provenance),key,seq,token)
                or source_sha != info["source_sha256"] or digest(candidate) != source_sha
                or digest((directory/"model-original.txt").read_bytes()) != info["receipt"]["output_sha256"]):
            raise ValueError("Review must identify the exact model source and provenance")
        if reason:
            self.c.receipt(JOB,token,key,seq,"INVALID",{**info["receipt"],"category":"supervisor_review","error":reason})
            return {"accepted":False}
        task = UNITS[key]
        files, fixtures, binding = self.checkpoint_inputs(sha,task)
        proof_sha = inputs_digest(source_sha,binding,digest(fixtures))
        log = directory/"unittest.log"
        try:
            result = run_fixture({**files,task["path"]:candidate},fixtures,task["test"],token,log)
        except (OSError,Uncertain,KeyboardInterrupt) as error:
            self.c.receipt(JOB,token,key,seq,"UNCERTAIN",{"category":"sandbox_uncertain","error":str(error)})
            raise
        behavior = {**result,"input_sha256":proof_sha,"log":log.relative_to(ROOT).as_posix(),"tests_sha256":digest(fixtures)}
        evidence = {**info["receipt"],"behavior":behavior}
        if behavior["exit_code"]:
            self.c.receipt(JOB,token,key,seq,"INVALID",{**evidence,"category":"behavioral","error":log.read_text()[-1200:]})
            return {"accepted":False,"behavior":behavior}
        result = {"source_sha256":source_sha,"binding":binding,"code":candidate.decode(),"behavior":behavior,
                  "provenance":info,"authorship":"Nemotron body with deterministic scaffold"}
        self.c.receipt(JOB,token,key,seq,"VALID",evidence,payload=encoded(result),baseline=sha)
        return {"accepted":True,"task":key,"behavior":behavior}

    def result(self, token, sha, terminal=False):
        passes = {}
        for unit in EXPERIMENT:
            raw = self.c.checkpoint(JOB,unit["id"],sha)
            if raw:
                data = json.loads(raw)
                _, fixture, deps = self.checkpoint_inputs(sha,unit)
                if (digest(data["code"].encode()) != data["source_sha256"] or data["binding"] != deps
                        or data["behavior"]["input_sha256"] != inputs_digest(data["source_sha256"],deps,digest(fixture))
                        or digest((ROOT/data["behavior"]["log"]).read_bytes()) != data["behavior"]["log_sha256"]
                        or data["behavior"]["exit_code"] != 0):
                    raise ValueError("Experiment checkpoint drift")
                passes[unit["id"]] = data
        attempts = {unit["id"]:[row for row in self.attempts(unit["id"]) if row["job"] == JOB] for unit in EXPERIMENT}
        receipts = [json.loads(row["data"]) for rows in attempts.values() for row in rows if row["data"]]
        count = sum(len(rows) for rows in attempts.values())
        result = {"status":"FAILED" if terminal else "ALL_THREE_PASS", "accepted":list(passes), "model_calls":count,
                  "first_attempt_acceptance":sum(bool(rows) and rows[0]["state"] == "VALID" for rows in attempts.values())/len(EXPERIMENT),
                  "final_acceptance":len(passes)/len(EXPERIMENT), "calls_per_accepted":count/len(passes) if passes else None,
                  "model_seconds":round(sum(row.get("seconds",0) for row in receipts),3),
                  "outputs":receipts, "application_acceptance":"NOT_RUN"}
        put(EVIDENCE/"EXPERIMENT_RESULT.json",encoded(result))
        if not terminal:
            with self.c.transaction() as db:
                self.c._running(db,JOB,token)
                self.c.event(db,JOB,"HYBRID_FEASIBILITY_VERIFIED",digest(encoded(result)))
            self.c.complete(JOB,token,"READY","Three feasibility units accepted. Full integration is pending.")
        return result


@contextmanager
def lock_operator():
    with (EVIDENCE/"operator.lock").open("a") as stream:
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode",required=True)
    commands.add_parser("prepare")
    commands.add_parser("next")
    auth = commands.add_parser("authorize")
    auth.add_argument("--plan-sha256", required=True)
    auth.add_argument("--reviewer", required=True)
    check = commands.add_parser("verify")
    check.add_argument("--source-sha256",required=True)
    check.add_argument("--reject")
    args = parser.parse_args()
    exp = Experiment(Controller(STATE/"orchestration.sqlite3"))
    if args.mode == "prepare":
        with exp.c.connection() as db:
            db.executescript(SCHEMA)
        result = exp.prepare()
    else:
        packet, _ = exp.packet()
        payload = encoded(packet)
        if PLAN.read_bytes() != payload:
            raise ValueError("Prepared methodology or evidence changed")
        sha = digest(payload)
        if args.mode == "authorize":
            if args.plan_sha256 != sha:
                raise ValueError("Authorization must name the exact r3 recovery plan")
            exp.c.authorize_recovery(PROJECT,JOB,sha,args.reviewer)
            result = {"authorization":"RECORDED","plan_sha256":sha}
        else:
            exp.require(sha)
            with lock_operator():
                with exp.c.connection() as db:
                    row = db.execute("SELECT status,token FROM jobs WHERE id=?",(JOB,)).fetchone()
                token = row["token"]
                if row["status"] == "READY" and (EVIDENCE/"EXPERIMENT_RESULT.json").is_file():
                    raise ValueError("Feasibility result is already recorded. Use it as input to full integration.")
                if row["status"] == "READY" and args.mode == "next":
                    _, token = exp.c.claim(PROJECT,STAGE)
                elif row["status"] != "RUNNING":
                    raise ValueError(f"Experiment job is {row['status']}")
                result = exp.next(token,sha) if args.mode == "next" else exp.verify(token,sha,args.source_sha256,args.reject)
    print(json.dumps(result,indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError,Uncertain,ValueError,sqlite3.Error) as error:
        raise SystemExit(str(error)) from None
