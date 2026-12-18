"""Run authorized equipment pilot handoffs on the existing single-job controller."""
import argparse
import ast
import json
import os
from pathlib import Path
import re
import shutil
import time

from generators.packages import encoded, write_once
from orchestrator.artifacts import ArtifactSet, safe_path
from orchestrator.controller import Controller, digest
from orchestrator.pilot_plan import TASKS, PYTHON
from orchestrator.runner import invoke, Uncertain
from validators.structured import parse

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"
PROJECT = "ASRLAB-EQUIPMENT-001"
WORK = ROOT / "pilot_work"
ROLES = {"implementation": "developer", "qa": "qa", "security_review": "security",
         "packaging": "devops", "documentation": "documentation"}
ROLE_CONTRACT = json.loads((ROOT / "contracts/roles.json").read_text())


def put(path, raw):
    if path.exists():
        if path.is_symlink() or path.read_bytes() != raw:
            raise ValueError(f"Existing artifact differs: {path}")
    else:
        write_once(path, raw)


def validate_files(output, filenames):
    files = parse(output)
    if not isinstance(files, dict) or set(files) != set(filenames):
        raise ValueError(f"Expected exact filename keys: {', '.join(filenames)}")
    for name, value in files.items():
        safe_path(name)
        if type(value) is not str or not value.strip() or len(value.encode()) > 14000 or "\x00" in value:
            raise ValueError(f"Expected nonempty bounded UTF-8 text in {name}")
        if name.endswith(".py"):
            ast.parse(value, filename=name)
        if name.endswith(".js") and re.search(r"innerHTML|outerHTML|document\.write\s*\(|\beval\s*\(", value):
            raise ValueError(f"{name} must render user text via textContent")
    return files


def role_call(c, job, token, stage, batch, baseline, prompt, files, check=None):
    role = ROLES[stage]
    fingerprint = digest(encoded({"subject": baseline, "prompt": prompt, "files": files}))
    saved = c.checkpoint(job, batch, fingerprint)
    if saved is not None:
        result = validate_files(saved.decode(), files)
        if check:
            check(result)
        return result
    while True:
        with c.connection() as db:
            history = db.execute(
                "SELECT a.kind,a.state,r.data,f.reason FROM job_attempts a LEFT JOIN execution_receipts r "
                "USING(job,batch,seq) LEFT JOIN checkpoint_feedback f USING(job,batch,seq) "
                "WHERE a.job=? AND a.batch=? ORDER BY a.seq", (job, batch)).fetchall()
        if len(history) >= 4:
            raise ValueError(f"{stage}/{batch} exhausted the four-attempt budget")
        reason = history[-1]["reason"] if history else None
        if history and history[-1]["state"] == "INVALID":
            reason = json.loads(history[-1]["data"])["error"]
        repair = (bool(reason)
                  and not any(row["kind"] == "repair" for row in history))
        full = (f"Role: {ROLE_CONTRACT[role]['name']}. {ROLE_CONTRACT[role]['instructions']} "
                "Project ASRLAB-EQUIPMENT-001 synthetic local pilot. Follow the approved design. "
                "One bounded standalone OpenClaw request.\n" + prompt)
        if reason:
            full += "\nPrevious deterministic validation failure: " + reason[:1000]
            full += "\nReturn the complete corrected file."
        seq = c.begin(job, token, batch, repair=repair)
        attempt = STATE / "evidence" / "pilot" / stage / batch / f"{seq:02}"
        prompt_path = attempt / "prompt.txt"
        started = time.monotonic()
        try:
            put(prompt_path, full.encode())
            result, receipt = invoke(prompt_path, attempt)
            put(attempt / "model-output.txt", result.encode())
        except (Uncertain, OSError) as error:
            c.receipt(job, token, batch, seq, "UNCERTAIN", {"role": role, "error": str(error),
                      "seconds": round(time.monotonic()-started, 3)})
            raise
        receipt.update(role=role, seconds=round(time.monotonic()-started, 3),
                       tools_used=0, tool_failures=0, output_sha256=digest(result.encode()))
        try:
            output = validate_files(result, files)
            if check:
                check(output)
        except (ValueError, SyntaxError) as error:
            c.receipt(job, token, batch, seq, "INVALID", {**receipt, "error": str(error)})
            print(f"{stage}/{batch} attempt {seq}: invalid ({error})", flush=True)
            continue
        c.receipt(job, token, batch, seq, "VALID", receipt, payload=encoded(output), baseline=fingerprint)
        print(f"{stage}/{batch} attempt {seq}: verified output", flush=True)
        return output


def baseline(c):
    with c.connection() as db:
        exact = c._implementation_authorized(db, PROJECT)
        arch = c._artifact(db, PROJECT, "architecture")
        req = c._artifact(db, PROJECT, "requirements")
    return exact, Path(arch["path"]), Path(req["path"])


def develop(c, job, token, exact, arch, _req):
    prepare = WORK / "source"
    put(prepare / "DATABASE_SCHEMA.sql", (arch.parent / "DATABASE_SCHEMA.sql").read_bytes())
    for i, (name, requirements, instructions) in enumerate(TASKS, 1):
        output = role_call(c, job, token, "implementation", f"{i:02}-{Path(name).stem}", exact,
                           PYTHON + f" Filename {name}. Requirements {requirements}.\n{instructions}",
                           (name,))
        put(prepare / name, output[name].encode())
    snapshot = ArtifactSet.capture({str(p.relative_to(prepare)): p.read_bytes() for p in prepare.rglob("*") if p.is_file()})
    put(WORK / "implementation-manifest.json", encoded(snapshot.manifest()))
    return snapshot.sha256


def active_files(c, arch):
    with c.connection() as db:
        rows = db.execute("SELECT sha256,payload FROM checkpoints WHERE job=?",
                          (f"{PROJECT}:implementation",)).fetchall()
    files = {"DATABASE_SCHEMA.sql": (arch.parent / "DATABASE_SCHEMA.sql").read_bytes()}
    for row in rows:
        if digest(row["payload"]) != row["sha256"]:
            raise ValueError("Implementation checkpoint failed digest verification")
        files.update({name: text.encode() for name, text in json.loads(row["payload"]).items()})
    if set(files) != {"DATABASE_SCHEMA.sql", *(task[0] for task in TASKS)}:
        raise ValueError("The complete implementation checkpoint is required")
    return ArtifactSet.capture(files)


def repair_files(c, job, token, exact, arch, details):
    for i, (name, requirements, instructions) in enumerate(TASKS, 1):
        if name not in details:
            continue
        batch = f"{i:02}-{Path(name).stem}"
        c.flag_checkpoint(job, token, batch, details[name])
        role_call(c, job, token, "implementation", batch, exact,
                  PYTHON + f" Filename {name}. Requirements {requirements}.\n{instructions}", (name,))
    return active_files(c, arch).sha256


def run_stage(c, stage, execute, *, defer=False):
    prior = {
        "implementation":"architecture_approval", "qa":"implementation", "security_review":"qa",
        "packaging":"security_review", "documentation":"packaging",
    }[stage]
    if shutil.disk_usage(STATE).free < 15 * 1024**3:
        raise ValueError("Internal disk is below the 15 GiB reserve")
    authority = baseline(c)
    c.release(PROJECT, stage, prior)
    job, token = c.claim(PROJECT, stage)
    try:
        evidence = execute(c, job, token, *authority)
        c.complete(job, token, "READY" if defer else "SUCCEEDED", evidence)
    except (OSError, ValueError, Uncertain) as error:
        current = next(item["status"] for item in c.status()["jobs"] if item["id"] == job)
        if current == "RUNNING":
            c.complete(job, token, "FAILED", str(error))
        raise
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("develop", "repair"))
    parser.add_argument("--feedback", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    c = Controller(STATE / "orchestration.sqlite3")
    try:
        if args.stage == "repair":
            details = parse(args.feedback.read_text())
            if not details or not set(details) <= {task[0] for task in TASKS}:
                raise ValueError("Feedback must target an existing implementation task")
            print(run_stage(c, "implementation", lambda c, j, t, sha, a, r: repair_files(c, j, t, sha, a, details),
                            defer=True))
        else:
            print(run_stage(c, "implementation", develop, defer=True))
    except (OSError, ValueError, Uncertain) as error:
        parser.exit(1, f"{error}\n")
