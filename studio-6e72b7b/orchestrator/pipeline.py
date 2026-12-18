"""Run small batches, retaining each attempt and validated checkpoint."""
import json
from pathlib import Path

from generators.packages import architecture_contract, encoded, package_architecture, package_requirements, write_once
from orchestrator.architecture_review import check_coverage
from orchestrator.controller import digest
from orchestrator.ported.workflow import REVISIONS
from orchestrator.runner import invoke, Uncertain
from validators.structured import ARCHITECTURE_GROUPS, FIELDS, IDS, REQUIREMENT_GROUPS, validate


def prompt_for(kind, ids, source, repair=None):
    fields = FIELDS[kind]
    example = {key: ("ID" if key == "id" else "nonempty string") for key in fields}
    intro = ("Act as the Requirements Engineer." if kind == "requirements" else "Act as the Software Architect.")
    framing = (
        "The system manages synthetic equipment. Use Python standard library, SQLite, HTML/CSS, vanilla JavaScript, "
        "local REST, and offline operation.\n"
        "Emit JSON only, as an array in the exact ID order. Every item uses the same keys as the example. "
        "No nulls, duplicate keys, extra fields, markdown, or tool calls. Use short testable strings.\n"
    )
    source_text = "\n".join(f"{rid}: {source[rid]}" for rid in ids)
    prompt = f"{intro}\n{framing}Example: {json.dumps([example])}\nExact IDs and scope:\n{source_text}"
    if kind == "architecture":
        proposals = architecture_contract()["proposals"]
        policies = {rid: {"design": proposals[rid][0], "verification": proposals[rid][1]} for rid in ids}
        prompt += "\nFollow these reviewed-as-proposals design constraints:\n" + json.dumps(policies)
        prompt += ("\nKeep the explicit technical predicates in each supplied design. Verification describes planned "
                   "checks only. Use open_questions to surface remaining human decisions, as a nonempty string.")
    else:
        prompt += (
            "\nTreat the supplied requirement and given/when/then examples as binding scope. Preserve every measurable "
            "outcome and expected rejection. Keep all six fields as complete meaningful statements. For combined search, "
            "require (name OR description) AND optional exact status and exclude soft deletion. Order maintenance by "
            "maintenance date then ID. CSV quoting preserves syntax. Formula-like inputs need an independently tested "
            "text transformation, such as a leading apostrophe for formula-like fields only, and supported import modes. "
            "Write the 100-request p95 workload, loopback-only network check, and separate backup restore test explicitly "
            "where covered by the supplied IDs. Use status_changed_at, and use ACTIVE as the status default."
        )
        if "NFR-006" in ids:
            prompt += (
                " For NFR-004 use four representative operator scenarios and record completion and errors. "
                "For NFR-005 describe inspection and core-operation test traceability. For NFR-006 use a preloaded "
                "digest-pinned image without naming an unverified tag. Test no external network separately from "
                "local REST CRUD, then restart the container with the same volume and compare committed records."
            )
    if repair is not None:
        prompt += f"\nCorrect a validation failure in the previous attempt: {repair[:500]}. Return the complete batch."
    return prompt.encode()


def stage_run(controller, root, project, kind, call=invoke):
    stage = f"{kind}_generation"
    source = {rid: json.dumps(dict(zip(FIELDS["requirements"][1:], fields)), ensure_ascii=False)
              for rid, fields in REVISIONS.items()}
    baseline = "pilot-scope-v1"  # Retains the original Ubuntu scope and its validated independent batches.
    package_baseline = baseline
    if kind == "architecture":
        with controller.connection() as db:
            package_baseline = controller._approved(db, project, "requirements")
            row = controller._artifact(db, project, "requirements")
            requirements = validate(Path(row["path"]).read_text(), "requirements", IDS, semantics=True)
            check_coverage(line["id"] for line in requirements)
            source = {line["id"]: json.dumps({key: line[key] for key in FIELDS["requirements"][1:]}, ensure_ascii=False)
                      for line in requirements}
        baseline = digest(encoded({"requirements": package_baseline, "contract": architecture_contract()}))
    root = Path(root)
    job, token = controller.claim(project, stage)
    groups = REQUIREMENT_GROUPS if kind == "requirements" else ARCHITECTURE_GROUPS
    locations = {}
    rows = []
    try:
        for batch, ids in groups.items():
            payload = controller.checkpoint(job, batch, baseline)
            last_error = None
            if payload is None:
                for _ in range(4):
                    with controller.connection() as db:
                        attempts = db.execute(
                            "SELECT a.kind,a.state,r.data FROM job_attempts a LEFT JOIN execution_receipts r "
                            "USING(job,batch,seq) WHERE a.job=? AND a.batch=? ORDER BY a.seq",
                            (job, batch)).fetchall()
                    if len(attempts) >= 4:
                        break
                    if attempts and attempts[-1]["state"] == "INVALID":
                        last_error = json.loads(attempts[-1]["data"]).get("error")
                    use_repair = bool(last_error and attempts and attempts[-1]["state"] == "INVALID"
                                      and not any(row["kind"] == "repair" for row in attempts))
                    prompt = prompt_for(kind, ids, source, last_error if use_repair else None)
                    if len(prompt) > 8000:
                        raise ValueError("Batch exceeds its conservative byte budget before execution")
                    seq = controller.begin(job, token, batch, repair=use_repair)
                    attempt = root / "evidence" / kind / batch / f"{seq:02}"
                    prompt_path = attempt / "prompt.txt"
                    try:
                        write_once(prompt_path, prompt)
                        raw, receipt = call(prompt_path, attempt)
                        write_once(attempt / "model-output.txt", raw.encode())
                    except (Uncertain, OSError) as error:
                        controller.receipt(job, token, batch, seq, "UNCERTAIN", {"error": str(error)})
                        raise
                    try:
                        valid = validate(raw, kind, ids, semantics=True)
                    except ValueError as error:
                        last_error = str(error)
                        controller.receipt(job, token, batch, seq, "INVALID",
                                           {**receipt, "output_sha256": digest(raw.encode()), "error": last_error})
                        continue
                    payload = encoded(valid)
                    controller.receipt(job, token, batch, seq, "VALID",
                                       {**receipt, "output_sha256": digest(raw.encode())},
                                       payload=payload, baseline=baseline)
                    break
            if payload is None:
                controller.complete(job, token, "FAILED", f"{batch} exhausted its four-call budget")
                return None
            rows.extend(validate(payload.decode(), kind, ids))
            locations[batch] = digest(payload)
        output = root / "artifacts" / kind / token
        if kind == "architecture":
            with controller.connection() as db:
                if controller._approved(db, project, "requirements") != package_baseline:
                    raise ValueError("Requirements baseline changed before packaging")
            if digest(encoded({"requirements": package_baseline, "contract": architecture_contract()})) != baseline:
                raise ValueError("Architecture contract changed during the run")
            path = package_architecture(output, rows, package_baseline, locations, requirements=requirements)
        else:
            path = package_requirements(output, rows, locations)
        revision, sha = controller.publish(project, kind, job, token, path)
        return {"path": str(path), "sha256": sha, "revision": revision, "approval": "PENDING"}
    except BaseException:
        with controller.connection() as db:
            active = db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0]
        if active == "RUNNING":
            controller.complete(job, token, "RECONCILIATION_REQUIRED", "Inspect interruption before retry")
        raise
