"""Prepare, authorize and advance one reviewed equipment recovery unit at a time."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import time

from generators.packages import encoded
from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import Controller, digest
from orchestrator.pilot import PROJECT, ROOT, STATE, put
from orchestrator.pilot_sandbox import run_fixture
from orchestrator.recovery_plan import (
    ARCHITECTURE, CONTRACT, GRAPH, REQUIREMENTS, REVISION, TESTS, derive, plan_packet,
)
from orchestrator.runner import Uncertain, invoke
from validators.recovery_code import validate
from validators.structured import parse

STAGE = "implementation_recovery/" + REVISION
JOB = f"{PROJECT}:{STAGE}"
EVIDENCE = STATE / "evidence" / "pilot" / "recovery" / REVISION
REQUIRED_FIXTURES = {"controller", "downstream", "recovery", "rootless_harness"}


def read(path):
    return parse(Path(path).read_text(encoding="utf-8"))


def signature_name(task):
    sig = task["signature"].removeprefix("class ")
    return sig.split("(")[0]


def dependencies(task, numbered):
    selected = set(task["depends_on"])
    pending = list(selected)
    while pending:
        upstream = pending.pop()
        for item in numbered[upstream]["depends_on"]:
            if item not in selected:
                selected.add(item)
                pending.append(item)
    return selected


def fingerprints(plan_sha, task, contract, deps):
    payload = {"architecture_sha256": ARCHITECTURE, "contract_sha256": digest(encoded(contract)),
               "plan_sha256": plan_sha, "task_sha256": digest(encoded(task)),
               "dependencies": {key: digest(value.encode()) for key, value in sorted(deps.items())}}
    return payload, digest(encoded(payload))


def checkpoint_data(c, task, plan_sha, contract, deps):
    proof, baseline = fingerprints(plan_sha, task, contract, deps)
    raw = c.checkpoint(JOB, task["id"], baseline)
    if raw is None:
        return None
    checkpoint = parse(raw.decode())
    if (checkpoint["binding"] != proof or checkpoint["source_sha256"] != digest(checkpoint["code"].encode())
            or checkpoint["behavior"]["exit_code"] != 0):
        raise ValueError("Recovery checkpoint proof changed")
    test_log = ROOT / checkpoint["behavior"]["log"]
    actual = test_log.resolve(strict=True)
    if not actual.is_relative_to(EVIDENCE.resolve()) or digest(actual.read_bytes()) != checkpoint["behavior"]["log_sha256"]:
        raise ValueError("Independent checkpoint evidence changed")
    return checkpoint


def checkpoint_set(c, token, plan_sha, contract, tasks):
    numbered = {task["id"]: task for task in tasks}
    accepted = {}
    for task in tasks:
        task_id = task["id"]
        required = dependencies(task, numbered)
        if not required <= set(accepted):
            if has_checkpoint(c, task_id):
                c.flag_checkpoint(JOB, token, task_id, "Upstream checkpoint invalidated")
            continue
        deps = {name: accepted[name]["code"] for name in required}
        try:
            item = checkpoint_data(c, task, plan_sha, contract, deps)
        except (ValueError, OSError, KeyError) as error:
            if not has_checkpoint(c, task_id):
                raise
            c.flag_checkpoint(JOB, token, task_id, str(error))
            continue
        if item is not None:
            accepted[task_id] = item
    return accepted


def has_checkpoint(c, task_id):
    with c.connection() as db:
        return db.execute("SELECT 1 FROM checkpoints WHERE job=? AND batch=?", (JOB, task_id)).fetchone() is not None


def assembled(tasks, code, schema):
    files = {"DATABASE_SCHEMA.sql": schema.encode()}
    per_module = {}
    for task in tasks:
        if task["id"] not in code:
            continue
        if task["kind"] in {"class", "function"}:
            imports, body = per_module.setdefault(task["path"], ([], []))
            imports.extend(task["imports"])
            body.append(code[task["id"]].rstrip())
        else:
            files[task["path"]] = code[task["id"]].encode()
    for path, (imports, body) in per_module.items():
        source = "\n".join(dict.fromkeys(imports)) + "\n\n" + "\n\n\n".join(body) + "\n"
        if path == "app.py":
            source += '\nif __name__ == "__main__":\n    main()\n'
        files[path] = source.encode()
    return files


def prompt_for(task, contract, numbered, previous=None):
    ts = task["tables"]
    scope = {"signature": task["signature"], "returns": task["returns"], "rules": task["rules"],
             "dependencies": [numbered[name]["signature"] for name in task["depends_on"]],
             "controller_imports": task["imports"], "table_columns": {name: contract["columns"][name] for name in ts}}
    if task["id"] in {"route_inventory", "route_item"}:
        item = task["id"] == "route_item"
        scope["routes"] = [r for r in contract["api"]["routes"] if ("{id}" in r["path"]) == item]
    if task["kind"] == "function":
        form = "Return exactly one plain Python def with the exact signature, no annotations, no imports."
    elif task["kind"] == "class":
        form = "Return exactly one plain Python class definition containing pass, no imports."
    else:
        form = f"Return only the complete local {task['kind']} content."
    msg = f"Local pilot Software Developer. {form} No JSON wrapper, file name, tool calls, or explanation. "
    msg += "The controller adds declared imports. Do not invent database objects.\n"
    msg += encoded(scope).decode()
    if previous:
        msg += "\nCorrect this observed failure in the new complete unit: " + previous[:550]
    if len(msg.encode()) > 4500:
        raise ValueError("Task exceeds its prompt size limit")
    return msg.encode()


def history(c, task):
    with c.connection() as db:
        return db.execute("SELECT a.*,r.data,f.reason FROM job_attempts a LEFT JOIN execution_receipts r "
                          "USING(job,batch,seq) LEFT JOIN checkpoint_feedback f USING(job,batch,seq) "
                          "WHERE a.job=? AND a.batch=? ORDER BY a.seq", (JOB, task)).fetchall()


def exhausted(c, token, task, seq):
    if seq >= 4:
        reason = f"Recovery task {task} exhausted its four-attempt budget"
        c.complete(JOB, token, "FAILED", reason)
        raise ValueError(reason)


def record_failure(c, token, task, seq, receipt, reason):
    c.receipt(JOB, token, task, seq, "INVALID", {**receipt, "error": reason})
    exhausted(c, token, task, seq)


def evidence_path(task, seq):
    return EVIDENCE / task / f"{seq:02}"


def generate(c, token, plan_sha, contract, tasks, call=invoke):
    with c.connection() as db:
        active = db.execute("SELECT batch,seq FROM job_attempts WHERE job=? AND state='STARTED'", (JOB,)).fetchone()
    if active:
        return {"action": "review_or_reconcile", "task": active["batch"], "attempt": active["seq"],
                "evidence": str(evidence_path(active["batch"], active["seq"]))}
    accepted = checkpoint_set(c, token, plan_sha, contract, tasks)
    task = next((item for item in tasks if item["id"] not in accepted), None)
    if task is None:
        return {"action": "finish", "accepted_tasks": len(accepted)}
    numbered = {item["id"]: item for item in tasks}
    scope = dependencies(task, numbered)
    deps = {key: accepted[key]["code"] for key in scope}
    task_id = task["id"]
    proof, baseline = fingerprints(plan_sha, task, contract, deps)
    local = [signature_name(numbered[key]) for key in scope if numbered[key]["path"] == task["path"]]
    while True:
        old = history(c, task_id)
        exhausted(c, token, task_id, len(old))
        last = old[-1] if old else None
        failure = last["reason"] if last else None
        if last and last["state"] == "INVALID":
            failure = json.loads(last["data"])["error"]
        repair = bool(failure and not any(row["kind"] == "repair" for row in old))
        prompt = prompt_for(task, contract, numbered, failure)
        seq = c.begin(JOB, token, task_id, repair=repair)
        directory = evidence_path(task_id, seq)
        start = time.monotonic()
        try:
            put(directory / "prompt.txt", prompt)
            raw, receipt = call(directory / "prompt.txt", directory)
            put(directory / "model-output.txt", raw.encode())
        except (OSError, Uncertain, KeyboardInterrupt) as error:
            c.receipt(JOB, token, task_id, seq, "UNCERTAIN", {"error": str(error)})
            raise
        receipt.update(role="developer", seconds=round(time.monotonic()-start, 3),
                       output_sha256=digest(raw.encode()), tools=0, tool_failures=0)
        try:
            code = validate(raw, task, local)
        except (ValueError, SyntaxError) as error:
            record_failure(c, token, task_id, seq, receipt, str(error))
            continue
        candidate = {"binding": proof, "baseline": baseline, "task": task_id, "seq": seq, "token": token,
                     "source_sha256": digest(code.encode()), "receipt": receipt, "code": code}
        packet = encoded(candidate)
        put(directory / "candidate.json", packet)
        with c.transaction() as db:
            c._running(db, JOB, token)
            c.event(db, JOB, "CANDIDATE_AWAITING_REVIEW", f"{task_id}:{seq}:{digest(packet)}")
        return {"action": "review", "task": task_id, "attempt": seq, "source_sha256": candidate["source_sha256"],
                "candidate": str(directory / "candidate.json")}


def review(c, token, plan_sha, contract, tasks, source_sha, rejection=None, run=run_fixture):
    with c.connection() as db:
        item = db.execute("SELECT batch,seq FROM job_attempts WHERE job=? AND state='STARTED'", (JOB,)).fetchone()
        if not item:
            raise ValueError("No active candidate needs review")
        event = db.execute("SELECT detail FROM workflow_events WHERE job=? AND action='CANDIDATE_AWAITING_REVIEW' "
                           "ORDER BY seq DESC LIMIT 1", (JOB,)).fetchone()
    task_id, seq = item["batch"], item["seq"]
    directory = evidence_path(task_id, seq)
    raw = (directory / "candidate.json").read_bytes()
    candidate = parse(raw.decode())
    if (event is None or event["detail"] != f"{task_id}:{seq}:{digest(raw)}" or candidate["token"] != token
            or candidate["source_sha256"] != source_sha or digest(candidate["code"].encode()) != source_sha):
        raise ValueError("Review must identify the active candidate and exact source hash")
    receipt = candidate["receipt"]
    if rejection:
        record_failure(c, token, task_id, seq, receipt, "Supervisor source review: " + rejection)
        return {"task": task_id, "accepted": False}
    numbered = {t["id"]: t for t in tasks}
    task = numbered[task_id]
    verified = checkpoint_set(c, token, plan_sha, contract, tasks)
    selected = {key: verified[key]["code"] for key in dependencies(task, numbered)}
    proof, baseline = fingerprints(plan_sha, task, contract, selected)
    if (proof, baseline) != (candidate["binding"], candidate["baseline"]):
        raise ValueError("Candidate dependencies changed before review")
    selected[task_id] = candidate["code"]
    log = directory / "unittest.log"
    try:
        result = run(assembled(tasks, selected, contract["schema_sql"]), TESTS.read_bytes(),
                     "TaskTests." + task["test"], token, log)
    except (Uncertain, OSError, KeyboardInterrupt) as error:
        c.receipt(JOB, token, task_id, seq, "UNCERTAIN", {**receipt, "error": str(error)})
        raise
    result.update(log=log.relative_to(ROOT).as_posix(), tests_sha256=digest(TESTS.read_bytes()))
    if result["exit_code"]:
        record_failure(c, token, task_id, seq, {**receipt, "behavior": result},
                       "Independent test failed: " + log.read_text()[-650:])
        return {"task": task_id, "accepted": False, "behavior": result}
    checkpoint = {"binding": proof, "source_sha256": source_sha, "behavior": result, "execution_receipt": receipt,
                  "code": candidate["code"]}
    c.receipt(JOB, token, task_id, seq, "VALID", {**receipt, "behavior": result},
              payload=encoded(checkpoint), baseline=baseline)
    return {"task": task_id, "accepted": True, "behavior": result, "source_sha256": source_sha}


def finish(c, token, plan_sha, contract, tasks):
    accepted = checkpoint_set(c, token, plan_sha, contract, tasks)
    if len(accepted) != len(tasks):
        raise ValueError("Every recovery unit must pass its independent checks")
    code = {key: value["code"] for key, value in accepted.items()}
    files = assembled(tasks, code, contract["schema_sql"])
    manifest = ArtifactSet.capture(files)
    out = EVIDENCE / "integrated" / manifest.sha256
    log = EVIDENCE / f"integration-{token}.log"
    try:
        proof = run_fixture(files, TESTS.read_bytes(), None, token, log)
    except (Uncertain, OSError, KeyboardInterrupt):
        c.complete(JOB, token, "RECONCILIATION_REQUIRED", "Confirm integration test sandbox termination")
        raise
    if proof["exit_code"]:
        c.complete(JOB, token, "FAILED", f"Independent integrated test failed: {log.relative_to(ROOT)}")
        raise ValueError("Independent integrated tests failed")
    for filename, data in manifest.files:
        put(out / "source" / filename, data)
    numbered = {task["id"]: task for task in tasks}
    baselines = {task["id"]: fingerprints(plan_sha, task, contract, {key: code[key] for key in dependencies(task, numbered)})[1]
                 for task in tasks}
    path = out / "manifest.json"
    put(path, encoded({"plan_sha256": plan_sha, "source_files": manifest.manifest(), "source_sha256": manifest.sha256,
                       "integration": {**proof, "log": log.relative_to(ROOT).as_posix()}, "checkpoints": baselines}))
    c.complete_recovery(PROJECT, JOB, token, path, numbered, baselines)
    return {"action": "recovery_verified", "source_sha256": manifest.sha256, "manifest": str(path)}


def verified_plan(c):
    with c.connection() as db:
        arch = Path(c._artifact(db, PROJECT, "architecture")["path"])
        req = Path(c._artifact(db, PROJECT, "requirements")["path"])
    contract, graph = derive(arch, req)
    if (CONTRACT.read_bytes(), GRAPH.read_bytes()) != (encoded(contract), encoded(graph)):
        raise ValueError("Recovery contract or task graph differs from the approved-baseline derivation")
    return digest(encoded(plan_packet())), contract, graph["tasks"]


@contextmanager
def operator_lock():
    EVIDENCE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (EVIDENCE / "operator.lock").open("a") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("A recovery operator command is already active") from error
        yield


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    prep = modes.add_parser("prepare")
    prep.add_argument("--fixture-evidence", type=Path, required=True)
    auth = modes.add_parser("authorize")
    auth.add_argument("--plan-sha256", required=True)
    auth.add_argument("--reviewer", required=True)
    modes.add_parser("next")
    approval = modes.add_parser("verify")
    approval.add_argument("--reviewed-sha256", required=True)
    approval.add_argument("--reject-with-reason")
    modes.add_parser("finish")
    args = parser.parse_args()
    controller = Controller(STATE/"orchestration.sqlite3")
    try:
        plan_sha, contract, tasks = verified_plan(controller)
        if args.command == "prepare":
            record = read(args.fixture_evidence)
            if record.get("plan_sha256") != plan_sha or set(record.get("suites", {})) != REQUIRED_FIXTURES:
                raise ValueError("Passing fixture evidence for the exact plan is required")
            for name, evidence in record["suites"].items():
                path = ROOT / evidence["path"]
                if (evidence["exit_code"] != 0 or digest(path.read_bytes()) != evidence["sha256"]
                        or not path.read_bytes().rstrip().endswith(b"[exit 0]")):
                    raise ValueError(f"Passing fixture evidence required: {name}")
            job = controller.prepare_recovery(PROJECT, REVISION, ARCHITECTURE, REQUIREMENTS, plan_sha,
                                              digest(args.fixture_evidence.read_bytes()))
            result = {"recovery_job": job, "plan_sha256": plan_sha, "authorization": "PENDING"}
        elif args.command == "authorize":
            if args.plan_sha256 != plan_sha:
                raise ValueError("Authorization must identify the current exact plan SHA-256")
            controller.authorize_recovery(PROJECT, JOB, plan_sha, args.reviewer)
            result = {"recovery_job": JOB, "plan_sha256": plan_sha, "authorization": "RECORDED"}
        else:
            with controller.connection() as db:
                controller._recovery_authorized(db, PROJECT, JOB, plan_sha=plan_sha)
            if shutil.disk_usage(STATE).free < 15 * 1024**3:
                raise ValueError("Internal disk reserve below 15 GiB")
            with operator_lock():
                with controller.connection() as db:
                    job = db.execute("SELECT status,token FROM jobs WHERE id=?", (JOB,)).fetchone()
                token = job["token"]
                if job["status"] == "READY" and args.command == "next":
                    _, token = controller.claim(PROJECT, STAGE)
                elif job["status"] != "RUNNING":
                    raise ValueError(f"Recovery is {job['status']}")
                if args.command == "next":
                    result = generate(controller, token, plan_sha, contract, tasks)
                elif args.command == "verify":
                    result = review(controller, token, plan_sha, contract, tasks,
                                    args.reviewed_sha256, args.reject_with_reason)
                else:
                    result = finish(controller, token, plan_sha, contract, tasks)
    except (Uncertain, ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
