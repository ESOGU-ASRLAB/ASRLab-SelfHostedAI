"""Supervise the approved r2 scaffold, historical candidate recovery and bounded inference."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time

from generators.packages import encoded
from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import Controller, digest
from orchestrator.pilot import PROJECT, ROOT, STATE, put
from orchestrator.pilot_sandbox import run_fixture
from orchestrator.recovery import assembled, dependencies, fingerprints, prompt_for, signature_name
from orchestrator.recovery_plan import ARCHITECTURE, CONTRACT, GRAPH, REQUIREMENTS, TESTS, derive
from orchestrator.runner import Uncertain, invoke
from validators.recovery_normalization import normalize

REVISION = "phase12-r2"
STAGE = "implementation_recovery/" + REVISION
JOB = f"{PROJECT}:{STAGE}"
PREDECESSOR = f"{PROJECT}:implementation_recovery/phase12-r1"
OLD_EVIDENCE = STATE / "evidence/pilot/recovery/phase12-r1"
EVIDENCE = STATE / "evidence/pilot/recovery" / REVISION
MAX_TOTAL = 100
MAX_PER_TASK = 4
PRESERVED = ("invalid", "missing", "utc_now")
SQLITE_CANDIDATE = ("connect", 2)

SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_budget_limits(project TEXT PRIMARY KEY REFERENCES projects(id), maximum INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS recovery_v2_links(job TEXT PRIMARY KEY REFERENCES implementation_recoveries(job),
 predecessor TEXT NOT NULL REFERENCES implementation_recoveries(job), inputs_sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS recovery_v2_evaluations(job TEXT REFERENCES implementation_recoveries(job), batch TEXT NOT NULL,
 source_sha256 TEXT NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(job,batch,source_sha256));
CREATE TRIGGER IF NOT EXISTS enforce_recovery_budget BEFORE INSERT ON job_attempts
WHEN NEW.job IN (SELECT job FROM implementation_recoveries)
 AND EXISTS (SELECT 1 FROM jobs j JOIN recovery_budget_limits b ON b.project=j.project WHERE j.id=NEW.job)
BEGIN
 SELECT RAISE(ABORT, 'Overall implementation and recovery inference budget exhausted')
 WHERE (SELECT count(*) FROM job_attempts a JOIN jobs j ON j.id=a.job
        WHERE j.project=(SELECT project FROM jobs WHERE id=NEW.job)
          AND (j.stage='implementation' OR a.job IN (SELECT job FROM implementation_recoveries)))
       >= (SELECT b.maximum FROM jobs j JOIN recovery_budget_limits b ON j.project=b.project WHERE j.id=NEW.job);
 SELECT RAISE(ABORT, 'Recovery task lifetime inference budget exhausted')
 WHERE (SELECT count(*) FROM job_attempts a JOIN jobs j ON j.id=a.job
        WHERE j.project=(SELECT project FROM jobs WHERE id=NEW.job) AND a.batch=NEW.batch
          AND a.job IN (SELECT job FROM implementation_recoveries)) >= 4;
 SELECT RAISE(ABORT, 'Recovery task targeted repair budget exhausted')
 WHERE NEW.kind='repair' AND EXISTS(SELECT 1 FROM job_attempts a JOIN jobs j ON j.id=a.job
        WHERE j.project=(SELECT project FROM jobs WHERE id=NEW.job) AND a.batch=NEW.batch AND a.kind='repair'
          AND a.job IN (SELECT job FROM implementation_recoveries));
END;
"""

PINNED = (
    "orchestrator/recovery_v2.py", "orchestrator/recovery.py", "orchestrator/recovery_plan.py",
    "orchestrator/controller.py", "orchestrator/pilot.py", "orchestrator/runner.py",
    "orchestrator/pilot_sandbox.py", "orchestrator/artifacts.py", "generators/packages.py",
    "validators/recovery_code.py", "validators/recovery_normalization.py", "tests/recovery_acceptance.py",
    "tests/test_recovery_v2.py", "scripts/16_verify_recovery_v2.py",
)


def unpack(raw):
    return json.loads(raw)


def log_intact(proof):
    return proof["exit_code"] == 0 and proof["tests_sha256"] == digest(TESTS.read_bytes()) and \
        digest((ROOT / proof["log"]).read_bytes()) == proof["log_sha256"]


class Recovery:
    def __init__(self, controller):
        self.c = controller
        with self.c.connection() as db:
            db.executescript(SCHEMA)
            paths = [Path(self.c._artifact(db, PROJECT, kind)["path"]) for kind in ("architecture", "requirements")]
        self.contract, self.graph = derive(*paths)
        if CONTRACT.read_bytes() != encoded(self.contract) or GRAPH.read_bytes() != encoded(self.graph):
            raise ValueError("Approved-baseline contract or task graph differs")
        self.tasks = self.graph["tasks"]
        self.numbered = {t["id"]: t for t in self.tasks}

    def lineage(self):
        with self.c.connection() as db:
            prior = db.execute("SELECT r.plan_sha256,j.status FROM implementation_recoveries r JOIN jobs j ON j.id=r.job WHERE r.job=?",
                               (PREDECESSOR,)).fetchone()
            if not prior or prior["status"] != "FAILED":
                raise ValueError("Failed r1 execution must be present")
            saved = {r["batch"]: dict(r) for r in db.execute("SELECT * FROM checkpoints WHERE job=?", (PREDECESSOR,))}
            row = db.execute("SELECT a.state,r.data FROM job_attempts a JOIN execution_receipts r USING(job,batch,seq) "
                             "WHERE a.job=? AND a.batch=? AND a.seq=?", (PREDECESSOR, *SQLITE_CANDIDATE)).fetchone()
        if set(saved) != set(PRESERVED) or not row or row["state"] != "INVALID":
            raise ValueError("Historical checkpoint or candidate is missing")
        if any(digest(r["payload"]) != r["sha256"] or not log_intact(unpack(r["payload"])["behavior"]) for r in saved.values()):
            raise ValueError("Historical checkpoints or evidence changed")
        receipt = unpack(row["data"])
        directory = OLD_EVIDENCE / SQLITE_CANDIDATE[0] / f"{SQLITE_CANDIDATE[1]:02}"
        raw = (directory / "model-output.txt").read_bytes()
        gateway = (directory / "gateway.stdout.json").read_bytes()
        if (receipt["output_sha256"] != digest(raw) or receipt.get("error") != "Only controller-declared imports are allowed"
                or "".join(out["text"] for out in unpack(gateway)["outputs"]).encode() != raw):
            raise ValueError("Historical candidate does not match the independently recorded receipt")
        return prior["plan_sha256"], saved, receipt, raw, gateway

    def preview(self):
        previous, saved, receipt, raw, envelope = self.lineage()
        normalized = normalize(raw.decode(), self.numbered["connect"], permit_duplicate=True)
        folder = EVIDENCE / "preflight"
        components = {"model-original.txt": raw, "normalized.py.txt": normalized.text.encode(),
                      "scaffold.py.txt": normalized.scaffold.encode(), "gateway-original.json": envelope,
                      "receipt-original.json": encoded(receipt)}
        for name, data in components.items():
            put(folder / name, data)
        manifest = {"origin": {"job": PREDECESSOR, "task": "connect", "attempt": 2},
                    "transformations": normalized.transformations, "files": ArtifactSet.capture(components).manifest(),
                    "normalized_sha256": digest(normalized.text.encode()), "structural_validation": "PASS",
                    "behavior": "PENDING_AUTHORIZED_SANDBOX_TEST", "new_model_calls": 0}
        put(folder / "CANDIDATE_PROVENANCE.json", encoded(manifest))
        packet = {"revision": REVISION, "architecture_sha256": ARCHITECTURE, "requirements_sha256": REQUIREMENTS,
                  "predecessor": {"job": PREDECESSOR, "plan_sha256": previous, "status": "FAILED"},
                  "checkpoints": {key: item["sha256"] for key, item in saved.items()},
                  "candidate_manifest_sha256": digest(encoded(manifest)),
                  "method": "Trusted exact scaffold plus model-written function body. Narrow audited source normalization.",
                  "workflow": "Reuse three passing checkpoints, review and test the historical connect candidate, then generate only missing units.",
                  "budgets": {"global_historical_inference_limit": MAX_TOTAL, "per_task_lifetime_limit": MAX_PER_TASK,
                              "targeted_repairs_per_task": 1, "response_tokens": 2048, "context_tokens": 16384,
                              "automatic_new_revisions": False},
                  "files": {name: digest((ROOT / name).read_bytes()) for name in PINNED},
                  "contract_sha256": digest(CONTRACT.read_bytes()), "task_graph_sha256": digest(GRAPH.read_bytes()),
                  "remaining_units": [t["id"] for t in self.tasks if t["id"] not in PRESERVED and t["id"] != "connect"]}
        put(folder / "RECOVERY_PLAN.json", encoded(packet))
        return digest(encoded(packet)), manifest, packet

    def prepare(self, evidence_path):
        sha, _, packet = self.preview()
        evidence = unpack(evidence_path.read_bytes())
        if evidence["plan_sha256"] != sha or set(evidence["suites"]) != {"controller", "downstream", "r1", "r2", "rootless_fixture"}:
            raise ValueError("Passing regression evidence for the exact plan is required")
        for record in evidence["suites"].values():
            raw = (ROOT / record["path"]).read_bytes()
            if digest(raw) != record["sha256"] or not raw.rstrip().endswith(b"[exit 0]"):
                raise ValueError("A required fixture did not pass")
        self.c.prepare_recovery(PROJECT, REVISION, ARCHITECTURE, REQUIREMENTS, sha, digest(evidence_path.read_bytes()))
        with self.c.transaction() as db:
            db.execute("INSERT OR IGNORE INTO recovery_budget_limits VALUES(?,?)", (PROJECT, MAX_TOTAL))
            db.execute("INSERT OR IGNORE INTO recovery_v2_links VALUES(?,?,?)", (JOB, PREDECESSOR, sha))
            if tuple(db.execute("SELECT predecessor,inputs_sha256 FROM recovery_v2_links WHERE job=?", (JOB,)).fetchone()) != (PREDECESSOR, sha):
                raise ValueError("Recovery execution linkage changed")
            if db.execute("SELECT maximum FROM recovery_budget_limits WHERE project=?", (PROJECT,)).fetchone()[0] != MAX_TOTAL:
                raise ValueError("Cumulative budget differs from the prepared plan")
        return {"plan_sha256": sha, "authorization": "PENDING", "remaining_units": len(packet["remaining_units"])}

    def require(self, sha):
        with self.c.connection() as db:
            self.c._recovery_authorized(db, PROJECT, JOB, plan_sha=sha)
            linked = db.execute("SELECT inputs_sha256 FROM recovery_v2_links WHERE job=?", (JOB,)).fetchone()
            if not linked or linked[0] != sha:
                raise ValueError("An authorized, linked recovery is required")

    def record_reuse(self, token, task, sha, prior, origin):
        proof, fingerprint = fingerprints(sha, task, self.contract, {})
        checkpoint = {**prior, "binding": proof, "provenance": origin}
        raw = encoded(checkpoint)
        with self.c.transaction() as db:
            self.c._running(db, JOB, token)
            self.c._recovery_authorized(db, PROJECT, JOB, plan_sha=sha)
            current = db.execute("SELECT sha256 FROM checkpoints WHERE job=? AND batch=?", (JOB, task["id"])).fetchone()
            if current:
                if current[0] != digest(raw):
                    raise ValueError("Existing reused checkpoint differs")
                return
            db.execute("INSERT INTO checkpoints VALUES(?,?,?,?,?)", (JOB, task["id"], digest(raw), fingerprint, raw))
            self.c.event(db, JOB, "CHECKPOINT_REUSED" if origin["kind"] == "historical_checkpoint" else "CANDIDATE_REVALIDATED",
                         task["id"] + ":" + digest(raw))

    def transfer(self, token, sha):
        _, old, *_ = self.lineage()
        for task_id in PRESERVED:
            row = old[task_id]
            prior = unpack(row["payload"])
            if (prior["binding"]["task_sha256"] != digest(encoded(self.numbered[task_id]))
                    or prior["source_sha256"] != digest(prior["code"].encode()) or prior["binding"]["dependencies"]):
                raise ValueError(f"Transferred checkpoint differs: {task_id}")
            self.record_reuse(token, self.numbered[task_id], sha, prior,
                              {"kind": "historical_checkpoint", "job": PREDECESSOR, "checkpoint_sha256": row["sha256"]})

    def recover_connect(self, token, sha, source_sha, receipt, run=run_fixture):
        candidate = EVIDENCE / "preflight"
        source = (candidate / "normalized.py.txt").read_bytes()
        if digest(source) != source_sha:
            raise ValueError("Review must identify the exact normalized source")
        self.require(sha)
        with self.c.transaction() as db:
            self.c._running(db, JOB, token)
            prior = db.execute("SELECT state FROM recovery_v2_evaluations WHERE job=? AND batch='connect' AND source_sha256=?",
                               (JOB, source_sha)).fetchone()
            if prior:
                raise ValueError(f"Historical candidate evaluation already {prior['state']}")
            db.execute("INSERT INTO recovery_v2_evaluations(job,batch,source_sha256,state) VALUES(?, 'connect', ?, 'STARTED')", (JOB, source_sha))
            self.c.event(db, JOB, "HISTORICAL_CANDIDATE_TEST_STARTED", source_sha)
        folder = EVIDENCE / "connect/historical-attempt-02"
        code = source.decode()
        try:
            behavior = run(assembled(self.tasks, {"connect": code}, self.contract["schema_sql"]), TESTS.read_bytes(),
                           "TaskTests.test_connect", token, folder / "unittest.log")
        except (OSError, Uncertain, KeyboardInterrupt) as error:
            self.c.complete(JOB, token, "RECONCILIATION_REQUIRED", f"Historical candidate test: {error}")
            raise
        behavior.update(log=(folder/"unittest.log").relative_to(ROOT).as_posix(), tests_sha256=digest(TESTS.read_bytes()))
        if behavior["exit_code"]:
            with self.c.transaction() as db:
                db.execute("UPDATE recovery_v2_evaluations SET state='FAILED',detail=? WHERE job=? AND source_sha256=?",
                           (json.dumps(behavior), JOB, source_sha))
            self.c.complete(JOB, token, "FAILED", "Historical SQLite candidate failed behavior and its inference budget is exhausted")
            return {"connect": "FAILED", "new_model_calls": 0, "behavior": behavior}
        origin = {"kind": "deterministic_revalidation", "job": PREDECESSOR, "attempt": 2,
                  "candidate_manifest_sha256": digest((candidate/"CANDIDATE_PROVENANCE.json").read_bytes()),
                  "new_model_calls": 0}
        self.record_reuse(token, self.numbered["connect"], sha,
                          {"code": code, "source_sha256": source_sha, "behavior": behavior, "execution_receipt": receipt}, origin)
        with self.c.transaction() as db:
            db.execute("UPDATE recovery_v2_evaluations SET state='PASSED',detail=? WHERE job=? AND source_sha256=?",
                       (json.dumps(behavior), JOB, source_sha))
        return {"connect": "PASSED", "new_model_calls": 0, "behavior": behavior}

    def verified(self, token, sha):
        accepted = {}
        for task in self.tasks:
            task_id = task["id"]
            upstream = dependencies(task, self.numbered)
            with self.c.connection() as db:
                row = db.execute("SELECT * FROM checkpoints WHERE job=? AND batch=?", (JOB, task_id)).fetchone()
            if not row:
                continue
            derived = {name: accepted[name]["code"] for name in upstream if name in accepted}
            proof, fingerprint = fingerprints(sha, task, self.contract, derived)
            try:
                item = unpack(row["payload"])
                valid = (len(derived) == len(upstream) and row["baseline"] == fingerprint
                         and digest(row["payload"]) == row["sha256"] and item["binding"] == proof
                         and item["source_sha256"] == digest(item["code"].encode()) and log_intact(item["behavior"]))
            except (KeyError, OSError, ValueError):
                valid = False
            if valid:
                accepted[task_id] = item
            else:
                # Reused records have no local inference attempt to rewrite. Preserve
                # their evidence and fail closed rather than regenerating them.
                if task_id in (*PRESERVED, "connect"):
                    raise ValueError(f"Reused checkpoint changed: {task_id}")
                self.c.flag_checkpoint(JOB, token, task_id, "Recovery dependency or behavioral proof changed")
        return accepted

    def record_failure(self, token, task_id, seq, receipt, category, reason):
        self.c.receipt(JOB, token, task_id, seq, "INVALID", {**receipt, "failure_category": category, "error": reason})
        if seq == MAX_PER_TASK:
            self.c.complete(JOB, token, "FAILED", f"{task_id} exhausted its inference budget")
            raise ValueError(f"{task_id} exhausted its inference budget")

    def active_candidate(self):
        with self.c.connection() as db:
            return db.execute("SELECT batch,seq FROM job_attempts WHERE job=? AND state='STARTED'", (JOB,)).fetchone()

    def generate(self, token, sha, call=invoke):
        if self.active_candidate():
            raise ValueError("Review the pending candidate or reconcile the active attempt")
        accepted = self.verified(token, sha)
        if "connect" not in accepted:
            return {"action":"review_historical_connect", "candidate": str(EVIDENCE/"preflight/normalized.py.txt")}
        task = next((t for t in self.tasks if t["id"] not in accepted), None)
        if task is None:
            return {"action":"finish", "verified_units":len(accepted)}
        task_id = task["id"]
        upstream = dependencies(task, self.numbered)
        deps = {name: accepted[name]["code"] for name in upstream}
        proof, fingerprint = fingerprints(sha, task, self.contract, deps)
        local = [signature_name(self.numbered[name]) for name in upstream if self.numbered[name]["path"] == task["path"]]
        response = "body" if task["kind"] == "function" else "definition"
        while True:
            with self.c.connection() as db:
                old = db.execute("SELECT a.kind,a.state,r.data FROM job_attempts a LEFT JOIN execution_receipts r "
                                 "USING(job,batch,seq) WHERE a.job=? AND a.batch=? ORDER BY a.seq", (JOB, task_id)).fetchall()
            last_error = unpack(old[-1]["data"])["error"] if old and old[-1]["state"] == "INVALID" else None
            prompt = prompt_for(task, self.contract, self.numbered).decode()
            if response == "body":
                prompt = prompt.replace("Return exactly one plain Python def with the exact signature, no annotations, no imports.",
                                        "Return only the Python function body, beginning with its first statement. "
                                        "The controller supplies the def line and imports. No def line, annotations or imports. "
                                        "Use single-line string literals.")
            if last_error:
                prompt += "\nExact independent rejection diagnostic:\n" + last_error[:1500]
            repair = bool(last_error and not any(item["kind"] == "repair" for item in old))
            try:
                seq = self.c.begin(JOB, token, task_id, repair=repair)
            except (sqlite3.IntegrityError, ValueError) as error:
                self.c.complete(JOB, token, "FAILED", str(error))
                raise ValueError(str(error)) from error
            start = time.monotonic()
            directory = EVIDENCE/task_id/f"{seq:02}"
            try:
                put(directory/"prompt.txt", prompt.encode())
                output, receipt = call(directory/"prompt.txt", directory)
                put(directory/"model-original.txt", output.encode())
            except (OSError, Uncertain, KeyboardInterrupt) as error:
                self.c.receipt(JOB, token, task_id, seq, "UNCERTAIN",
                               {"failure_category":"uncertain_inference_or_transport", "error":str(error)})
                raise
            receipt.update(role="developer", seconds=round(time.monotonic()-start, 3),
                           output_sha256=digest(output.encode()), tools=0, tool_failures=0)
            try:
                result = normalize(output, task, local, response=response, permit_duplicate=True)
            except (SyntaxError, ValueError) as error:
                kind = "output_syntax" if isinstance(error, SyntaxError) else "output_interface_or_policy"
                self.record_failure(token, task_id, seq, receipt, kind, str(error))
                continue
            put(directory/"normalized.txt", result.text.encode())
            put(directory/"scaffold.txt", result.scaffold.encode())
            candidate = {"token":token, "task":task_id, "seq":seq, "binding":proof, "baseline":fingerprint,
                         "source_sha256":digest(result.text.encode()), "scaffold_sha256":digest(result.scaffold.encode()),
                         "transformations":result.transformations, "execution_receipt":receipt}
            raw = encoded(candidate)
            put(directory/"CANDIDATE_PROVENANCE.json", raw)
            with self.c.transaction() as db:
                self.c._running(db, JOB, token)
                self.c.event(db, JOB, "CANDIDATE_AWAITING_REVIEW", f"{task_id}:{seq}:{digest(raw)}")
            return {"action":"review", "source_sha256":candidate["source_sha256"], "candidate":str(directory/"normalized.txt")}

    def review(self, token, sha, source_sha, reason=None):
        active = self.active_candidate()
        if not active:
            raise ValueError("No pending inference candidate")
        task_id, seq = active["batch"], active["seq"]
        directory = EVIDENCE/task_id/f"{seq:02}"
        raw = (directory/"CANDIDATE_PROVENANCE.json").read_bytes()
        code = (directory/"normalized.txt").read_bytes()
        packet = unpack(raw)
        with self.c.connection() as db:
            event = db.execute("SELECT detail FROM workflow_events WHERE job=? AND action='CANDIDATE_AWAITING_REVIEW' "
                               "ORDER BY seq DESC LIMIT 1", (JOB,)).fetchone()
        if (event is None or event["detail"] != f"{task_id}:{seq}:{digest(raw)}" or packet["token"] != token
                or digest(code) != source_sha or packet["source_sha256"] != source_sha
                or digest((directory/"scaffold.txt").read_bytes()) != packet["scaffold_sha256"]
                or digest((directory/"model-original.txt").read_bytes()) != packet["execution_receipt"]["output_sha256"]):
            raise ValueError("Reviewed candidate or its evidence changed")
        receipt = packet["execution_receipt"]
        if reason:
            self.record_failure(token, task_id, seq, receipt, "supervisor_review", reason)
            return {"accepted": False}
        task = self.numbered[task_id]
        accepted = self.verified(token, sha)
        deps = {name: accepted[name]["code"] for name in dependencies(task, self.numbered)}
        proof, fingerprint = fingerprints(sha, task, self.contract, deps)
        if (packet["binding"], packet["baseline"]) != (proof, fingerprint):
            raise ValueError("Dependencies changed before the test")
        deps[task_id] = code.decode()
        log = directory/"unittest.log"
        try:
            result = run_fixture(assembled(self.tasks, deps, self.contract["schema_sql"]), TESTS.read_bytes(),
                                 "TaskTests."+task["test"], token, log)
        except (OSError, Uncertain, KeyboardInterrupt) as error:
            category = "sandbox_execution_uncertain" if isinstance(error, (Uncertain, KeyboardInterrupt)) else "sandbox_infrastructure"
            self.c.receipt(JOB, token, task_id, seq, "UNCERTAIN", {**receipt, "error":str(error), "failure_category":category})
            raise
        result.update(log=log.relative_to(ROOT).as_posix(), tests_sha256=digest(TESTS.read_bytes()))
        if result["exit_code"]:
            self.record_failure(token, task_id, seq, {**receipt,"behavior":result}, "behavioral_validation", log.read_text()[-1200:])
            return {"accepted":False, "behavior":result}
        accepted_packet = {"binding":proof, "code":code.decode(), "source_sha256":source_sha,
                           "behavior":result, "execution_receipt":receipt,
                           "provenance":{"kind":"model_body_with_deterministic_scaffold", "candidate_sha256":digest(raw)}}
        self.c.receipt(JOB, token, task_id, seq, "VALID", {**receipt, "behavior":result},
                       payload=encoded(accepted_packet), baseline=fingerprint)
        return {"accepted":True, "task":task_id, "behavior":result}

    def finish(self, token, sha):
        accepted = self.verified(token, sha)
        if set(accepted) != set(self.numbered):
            raise ValueError("Every task must pass before integrated verification")
        code = {key:item["code"] for key,item in accepted.items()}
        artifacts = ArtifactSet.capture(assembled(self.tasks, code, self.contract["schema_sql"]))
        log = EVIDENCE/f"integration-{token}.log"
        try:
            proof = run_fixture(dict(artifacts.files), TESTS.read_bytes(), None, token, log)
        except (OSError, Uncertain, KeyboardInterrupt) as error:
            self.c.complete(JOB, token, "RECONCILIATION_REQUIRED", str(error))
            raise
        if proof["exit_code"]:
            self.c.complete(JOB, token, "FAILED", f"Integrated checks failed: {log}")
            raise ValueError("Integrated checks failed")
        directory = EVIDENCE/"integrated"/artifacts.sha256
        for name, data in artifacts.files:
            put(directory/"source"/name, data)
        baselines = {t["id"]:fingerprints(sha,t,self.contract,{key:code[key] for key in dependencies(t,self.numbered)})[1]
                     for t in self.tasks}
        manifest = directory/"manifest.json"
        put(manifest, encoded({"plan_sha256":sha, "source_files":artifacts.manifest(), "source_sha256": artifacts.sha256,
                               "checkpoints":baselines, "integration":{**proof,"log":log.relative_to(ROOT).as_posix()}}))
        self.c.complete_recovery(PROJECT, JOB, token, manifest, self.numbered, baselines)
        return {"implementation_verified":True, "manifest":str(manifest)}


@contextmanager
def operator_lock():
    EVIDENCE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (EVIDENCE/"operator.lock").open("a") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("A recovery operator command is already active") from error
        yield


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    modes.add_parser("preview")
    modes.add_parser("next")
    modes.add_parser("finish")
    prepare = modes.add_parser("prepare")
    prepare.add_argument("--fixture-evidence", type=Path, required=True)
    auth = modes.add_parser("authorize")
    auth.add_argument("--plan-sha256", required=True)
    auth.add_argument("--reviewer", required=True)
    historical = modes.add_parser("recover-connect")
    historical.add_argument("--reviewed-sha256", required=True)
    review = modes.add_parser("verify")
    review.add_argument("--reviewed-sha256", required=True)
    review.add_argument("--reject-with-reason")
    args = parser.parse_args()
    try:
        recovery = Recovery(Controller(STATE/"orchestration.sqlite3"))
        sha, manifest, _ = recovery.preview()
        if args.command == "preview":
            result = {"plan_sha256":sha, "historical_candidate":manifest}
        elif args.command == "prepare":
            result = recovery.prepare(args.fixture_evidence)
        elif args.command == "authorize":
            if args.plan_sha256 != sha:
                raise ValueError("Authorization must name the exact prepared plan")
            recovery.c.authorize_recovery(PROJECT, JOB, sha, args.reviewer)
            result = {"plan_sha256":sha, "authorization":"RECORDED"}
        else:
            recovery.require(sha)
            if shutil.disk_usage(STATE).free < 15 * 1024**3:
                raise ValueError("Internal disk reserve below 15 GiB")
            with operator_lock():
                with recovery.c.connection() as db:
                    row = db.execute("SELECT status,token FROM jobs WHERE id=?", (JOB,)).fetchone()
                token = row["token"]
                if row["status"] == "READY" and args.command == "recover-connect":
                    _, token = recovery.c.claim(PROJECT, STAGE)
                elif row["status"] != "RUNNING":
                    raise ValueError(f"Recovery is {row['status']}")
                if args.command == "recover-connect":
                    recovery.transfer(token, sha)
                    archived = unpack((EVIDENCE/"preflight/receipt-original.json").read_bytes())
                    result = recovery.recover_connect(token, sha, args.reviewed_sha256, archived)
                elif args.command == "next":
                    result = recovery.generate(token, sha)
                elif args.command == "verify":
                    result = recovery.review(token, sha, args.reviewed_sha256, args.reject_with_reason)
                else:
                    result = recovery.finish(token, sha)
    except (OSError, Uncertain, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result,indent=2))


if __name__ == "__main__":
    main()
