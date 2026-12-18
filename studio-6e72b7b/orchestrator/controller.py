"""Ubuntu workflow controller. One active claim per controller database."""
import hashlib
import json
import re
import sqlite3
import uuid
from pathlib import Path

from orchestrator.ported.queue_core import Queue

STAGES = ("requirements_generation", "requirements_validation", "requirements_approval",
          "architecture_generation", "architecture_validation", "architecture_approval",
          "implementation", "qa", "security_review", "packaging", "documentation", "release_approval")
PILOT_STAGES = STAGES[6:]
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), stage TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('BLOCKED','READY','RUNNING','SUCCEEDED','FAILED','INTERRUPTED','RECONCILIATION_REQUIRED')),
 token TEXT UNIQUE, UNIQUE(project,stage));
CREATE UNIQUE INDEX IF NOT EXISTS active_controller_job ON jobs((1))
 WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED');
CREATE TABLE IF NOT EXISTS workflow_events(
 seq INTEGER PRIMARY KEY, job TEXT REFERENCES jobs(id), action TEXT NOT NULL, detail TEXT NOT NULL,
 at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS job_attempts(
 job TEXT REFERENCES jobs(id), batch TEXT NOT NULL, seq INTEGER NOT NULL, token TEXT NOT NULL,
 kind TEXT CHECK(kind IN ('initial','retry','repair')), state TEXT NOT NULL DEFAULT 'STARTED',
 PRIMARY KEY(job,batch,seq));
CREATE TABLE IF NOT EXISTS execution_receipts(
 job TEXT NOT NULL, batch TEXT NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL,
 PRIMARY KEY(job,batch,seq), FOREIGN KEY(job,batch,seq) REFERENCES job_attempts(job,batch,seq));
CREATE TABLE IF NOT EXISTS checkpoints(
 job TEXT REFERENCES jobs(id), batch TEXT NOT NULL, sha256 TEXT NOT NULL, baseline TEXT NOT NULL,
 payload BLOB NOT NULL, PRIMARY KEY(job,batch));
CREATE TABLE IF NOT EXISTS artifacts(
 project TEXT REFERENCES projects(id), kind TEXT, revision INTEGER, path TEXT NOT NULL, sha256 TEXT NOT NULL,
 PRIMARY KEY(project,kind,revision));
CREATE TABLE IF NOT EXISTS approvals(
 seq INTEGER PRIMARY KEY, project TEXT, kind TEXT, revision INTEGER, sha256 TEXT NOT NULL,
 reviewer TEXT NOT NULL, decision TEXT CHECK(decision IN ('APPROVE','REJECT')),
 at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 FOREIGN KEY(project,kind,revision) REFERENCES artifacts(project,kind,revision));
CREATE TABLE IF NOT EXISTS implementation_authorizations(
 project TEXT PRIMARY KEY REFERENCES projects(id), architecture_revision INTEGER NOT NULL,
 architecture_sha256 TEXT NOT NULL, reviewer TEXT NOT NULL, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS checkpoint_feedback(
 job TEXT NOT NULL,batch TEXT NOT NULL,seq INTEGER NOT NULL,reason TEXT NOT NULL,
 baseline TEXT NOT NULL,sha256 TEXT NOT NULL,payload BLOB NOT NULL,
 PRIMARY KEY(job,batch,seq), FOREIGN KEY(job,batch,seq) REFERENCES job_attempts(job,batch,seq));
CREATE TABLE IF NOT EXISTS implementation_recoveries(
 job TEXT PRIMARY KEY REFERENCES jobs(id), original_job TEXT NOT NULL REFERENCES jobs(id),
 original_token TEXT NOT NULL, architecture_sha256 TEXT NOT NULL, requirements_sha256 TEXT NOT NULL,
 plan_sha256 TEXT NOT NULL, fixture_sha256 TEXT NOT NULL, prepared_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 reviewer TEXT, authorized_at TEXT, result_manifest TEXT, result_sha256 TEXT);
"""


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


class Controller(Queue):
    """Reuse the prototype's connection and immediate transaction boundaries."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("Controller database must be a regular private file")
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        self.path.chmod(0o600)

    @staticmethod
    def event(db, job, action, detail=""):
        db.execute("INSERT INTO workflow_events(job,action,detail) VALUES(?,?,?)", (job, action, detail))

    def initialize(self, project, title):
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO projects VALUES(?,?)", (project, title))
            if db.execute("SELECT title FROM projects WHERE id=?", (project,)).fetchone()[0] != title:
                raise ValueError("Project title differs from its registered definition")
            for stage in STAGES:
                db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,NULL)",
                           (f"{project}:{stage}", project, stage,
                            "READY" if stage == STAGES[0] else "BLOCKED"))

    @staticmethod
    def _artifact(db, project, kind):
        row = db.execute("SELECT * FROM artifacts WHERE project=? AND kind=? ORDER BY revision DESC LIMIT 1",
                         (project, kind)).fetchone()
        if row is None or not Path(row["path"]).is_file():
            raise ValueError(f"Missing {kind} artifact")
        if digest(Path(row["path"]).read_bytes()) != row["sha256"]:
            raise ValueError(f"{kind} artifact changed")
        return row

    def _approved(self, db, project, kind):
        row = self._artifact(db, project, kind)
        decision = db.execute(
            "SELECT decision FROM approvals WHERE project=? AND kind=? AND revision=? AND sha256=? ORDER BY seq DESC LIMIT 1",
            (project, kind, row["revision"], row["sha256"])).fetchone()
        if decision is None or decision[0] != "APPROVE":
            raise ValueError(f"Human approval is pending for {kind}")
        if kind == "architecture":
            self._verify_architecture_files(row)
            req_sha = self._approved(db, project, "requirements")
            if json.loads(Path(row["path"]).read_text())["requirements_sha256"] != req_sha:
                raise ValueError("Approved architecture refers to a superseded requirements revision")
        return row["sha256"]

    @staticmethod
    def _verify_architecture_files(row):
        canonical = Path(row["path"])
        packet = json.loads(canonical.read_text())
        for name, expected in packet.get("review_file_sha256", {}).items():
            path = canonical.parent / name
            if Path(name).name != name or not path.is_file() or digest(path.read_bytes()) != expected:
                raise ValueError(f"Architecture review attachment changed: {name}")

    def publish_architecture_review(self, project, previous_sha, path):
        path = Path(path).resolve(strict=True)
        sha = digest(path.read_bytes())
        stage = f"{project}:architecture_approval"
        with self.transaction() as db:
            previous = self._artifact(db, project, "architecture")
            state = db.execute("SELECT status FROM jobs WHERE id=?", (stage,)).fetchone()[0]
            active = db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone()
            packet = json.loads(path.read_text())
            if (previous["sha256"] != previous_sha or previous_sha == sha or state != "READY" or active or
                    self._approved(db, project, "requirements") != packet["requirements_sha256"] or
                    packet["previous_review_sha256"] != previous_sha):
                raise ValueError("An idle architecture review against the exact approved baseline is required")
            self._verify_architecture_files({"path": path})
            revision = self._register(db, project, "architecture", path, sha)
            db.execute("UPDATE jobs SET status='READY' WHERE id=?", (stage,))
            self.event(db, stage, "SEMANTIC_REVISION_PENDING", f"{revision}:{sha}")
            return revision, sha

    def claim(self, project, stage):
        with self.transaction() as db:
            job = db.execute("SELECT * FROM jobs WHERE project=? AND stage=?", (project, stage)).fetchone()
            if job is None or job["status"] != "READY":
                raise ValueError("Requested stage is not ready")
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
                raise ValueError("A controller job is active or needs reconciliation")
            if stage.startswith("architecture_"):
                self._approved(db, project, "requirements")
            if stage in PILOT_STAGES:
                self._implementation_authorized(db, project)
                if stage == "qa":
                    original = db.execute("SELECT status FROM jobs WHERE project=? AND stage='implementation'", (project,)).fetchone()
                    if original["status"] != "SUCCEEDED":
                        self._verify_recovered_result(db, project)
                if stage == "release_approval":
                    raise ValueError("Release approval requires a human decision")
            if stage.startswith("implementation_recovery/"):
                self._recovery_authorized(db, project, job["id"])
            token = uuid.uuid4().hex
            db.execute("UPDATE jobs SET status='RUNNING',token=? WHERE id=?", (token, job["id"]))
            self.event(db, job["id"], "CLAIMED", token)
            return job["id"], token

    @staticmethod
    def _running(db, job, token, states=("RUNNING",)):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if row is None or not token or row["token"] != token or row["status"] not in states:
            raise ValueError("Stale execution token or unexpected state")
        return row

    def begin(self, job, token, batch, repair=False):
        with self.transaction() as db:
            self._running(db, job, token)
            if db.execute("SELECT 1 FROM job_attempts WHERE job=? AND state='STARTED'", (job,)).fetchone():
                raise ValueError("Another batch attempt is still active")
            old = db.execute("SELECT * FROM job_attempts WHERE job=? AND batch=? ORDER BY seq",
                             (job, batch)).fetchall()
            if any(row["state"] in {"STARTED", "UNCERTAIN"} for row in old):
                raise ValueError("Previous attempt requires reconciliation")
            feedback = old and db.execute("SELECT 1 FROM checkpoint_feedback WHERE job=? AND batch=? AND seq=?",
                                          (job, batch, old[-1]["seq"])).fetchone()
            if len(old) >= 4 or (repair and (not old or (old[-1]["state"] != "INVALID" and not feedback)
                                              or any(row["kind"] == "repair" for row in old))):
                raise ValueError("Batch execution budget exhausted or repair unavailable")
            seq = len(old) + 1
            kind = "repair" if repair else ("initial" if seq == 1 else "retry")
            db.execute("INSERT INTO job_attempts(job,batch,seq,token,kind) VALUES(?,?,?,?,?)",
                       (job, batch, seq, token, kind))
            self.event(db, job, "ATTEMPT", f"{batch}:{seq}:{kind}")
            return seq

    def flag_checkpoint(self, job, token, batch, reason):
        if not reason.strip():
            raise ValueError("Deterministic review feedback is required")
        with self.transaction() as db:
            self._running(db, job, token)
            source = db.execute("SELECT * FROM checkpoints WHERE job=? AND batch=?", (job, batch)).fetchone()
            last = db.execute("SELECT seq,state FROM job_attempts WHERE job=? AND batch=? ORDER BY seq DESC LIMIT 1",
                              (job, batch)).fetchone()
            if source is None or last is None or last["state"] != "VALID":
                raise ValueError(f"There is no accepted checkpoint to invalidate: {batch}")
            db.execute("INSERT INTO checkpoint_feedback VALUES(?,?,?,?,?,?,?)",
                       (job, batch, last["seq"], reason, source["baseline"], source["sha256"], source["payload"]))
            db.execute("DELETE FROM checkpoints WHERE job=? AND batch=?", (job, batch))
            self.event(db, job, "INDEPENDENT_VALIDATION_FAILED", batch + ": " + reason)

    def prepare_recovery(self, project, revision, architecture, requirements, plan_sha, fixture_sha):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", revision):
            raise ValueError("Invalid recovery revision identifier")
        if not all(re.fullmatch(r"[0-9a-f]{64}", value) for value in (plan_sha, fixture_sha)):
            raise ValueError("Exact recovery plan and fixture evidence hashes are required")
        original = f"{project}:implementation"
        stage = "implementation_recovery/" + revision
        job = f"{project}:{stage}"
        with self.transaction() as db:
            if (self._implementation_authorized(db, project), self._approved(db, project, "requirements")) != (architecture, requirements):
                raise ValueError("Recovery inputs differ from the approved baselines")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (original,)).fetchone()
            latest = db.execute("SELECT detail FROM workflow_events WHERE job=? AND action='CLAIMED' ORDER BY seq DESC LIMIT 1",
                                (original,)).fetchone()
            if row is None or row["status"] != "FAILED" or latest is None:
                raise ValueError("A recorded failed implementation execution is required")
            prior = db.execute("SELECT plan_sha256,fixture_sha256 FROM implementation_recoveries WHERE job=?", (job,)).fetchone()
            if prior:
                if tuple(prior) != (plan_sha, fixture_sha):
                    raise ValueError("Recovery revision already identifies different immutable inputs")
                return job
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,NULL)", (job, project, stage, "BLOCKED"))
            db.execute("INSERT INTO implementation_recoveries(job,original_job,original_token,architecture_sha256,"
                       "requirements_sha256,plan_sha256,fixture_sha256) VALUES(?,?,?,?,?,?,?)",
                       (job, original, latest["detail"], architecture, requirements, plan_sha, fixture_sha))
            self.event(db, job, "RECOVERY_PREPARED", plan_sha)
        return job

    def _recovery_authorized(self, db, project, job, *, plan_sha=None):
        row = db.execute("SELECT * FROM implementation_recoveries WHERE job=?", (job,)).fetchone()
        if not row or row["authorized_at"] is None or (plan_sha and row["plan_sha256"] != plan_sha):
            raise ValueError("Separate exact-plan recovery authorization is required")
        if (self._implementation_authorized(db, project), self._approved(db, project, "requirements")) != (
                row["architecture_sha256"], row["requirements_sha256"]):
            raise ValueError("Authorized recovery baselines changed")
        return row

    def authorize_recovery(self, project, job, plan_sha, reviewer):
        reviewer = reviewer.strip()
        if not reviewer or len(reviewer) > 120:
            raise ValueError("Declared recovery authorizer is required")
        with self.transaction() as db:
            row = db.execute("SELECT r.*,j.project,j.status FROM implementation_recoveries r JOIN jobs j ON j.id=r.job "
                             "WHERE r.job=?", (job,)).fetchone()
            if not row or row["project"] != project or row["plan_sha256"] != plan_sha:
                raise ValueError("Recovery authorization must name the exact prepared plan")
            if row["reviewer"] == reviewer and row["authorized_at"]:
                return
            if row["status"] != "BLOCKED" or row["authorized_at"]:
                raise ValueError("Only the blocked prepared recovery can be authorized")
            if self._implementation_authorized(db, project) != row["architecture_sha256"]:
                raise ValueError("Recovery architecture changed")
            db.execute("UPDATE implementation_recoveries SET reviewer=?,authorized_at=CURRENT_TIMESTAMP WHERE job=?", (reviewer, job))
            db.execute("UPDATE jobs SET status='READY' WHERE id=?", (job,))
            self.event(db, job, "RECOVERY_AUTHORIZED", f"{plan_sha}:{reviewer}")

    @staticmethod
    def _recovered_result(db, project):
        return db.execute("SELECT r.job,r.result_manifest,r.result_sha256 FROM implementation_recoveries r "
                          "JOIN jobs j ON j.id=r.job WHERE j.project=? AND j.status='SUCCEEDED' "
                          "ORDER BY r.rowid DESC LIMIT 1", (project,)).fetchone()

    def _verify_recovered_result(self, db, project):
        result = self._recovered_result(db, project)
        if result is None:
            raise ValueError("Prerequisite stage did not succeed")
        approved = self._recovery_authorized(db, project, result["job"])
        path = Path(result["result_manifest"])
        if not path.is_file() or digest(path.read_bytes()) != result["result_sha256"]:
            raise ValueError("Recovery integration manifest changed")
        manifest = json.loads(path.read_bytes())
        if manifest["plan_sha256"] != approved["plan_sha256"]:
            raise ValueError("Recovery result is bound to a different plan")
        source = path.parent / "source"
        for name, record in manifest["source_files"].items():
            item = source / name
            if not item.resolve().is_relative_to(source.resolve()) or not item.is_file():
                raise ValueError(f"Recovery source missing: {name}")
            payload = item.read_bytes()
            if record != {"bytes": len(payload), "sha256": digest(payload)}:
                raise ValueError(f"Recovery source changed: {name}")

    def complete_recovery(self, project, job, token, manifest, required_batches, baselines):
        manifest = Path(manifest).resolve(strict=True)
        sha = digest(manifest.read_bytes())
        with self.transaction() as db:
            self._running(db, job, token)
            self._recovery_authorized(db, project, job)
            if not required_batches or set(required_batches) != set(baselines):
                raise ValueError("Complete recovery task coverage is required")
            if db.execute("SELECT 1 FROM job_attempts WHERE job=? AND state='STARTED'", (job,)).fetchone():
                raise ValueError("A recovery attempt still awaits verification")
            rows = db.execute("SELECT batch,sha256,baseline,payload FROM checkpoints WHERE job=?", (job,)).fetchall()
            if {r["batch"]: r["baseline"] for r in rows if digest(r["payload"]) == r["sha256"]} != baselines:
                raise ValueError("A recovery checkpoint is incomplete or stale")
            db.execute("UPDATE implementation_recoveries SET result_manifest=?,result_sha256=? WHERE job=?",
                       (str(manifest), sha, job))
            db.execute("UPDATE jobs SET status='SUCCEEDED', token=NULL WHERE id=?", (job,))
            self.event(db, job, "RECOVERY_SUCCEEDED", sha)

    def receipt(self, job, token, batch, seq, state, data, *, payload=None, baseline=""):
        if state not in {"VALID", "INVALID", "UNCERTAIN"} or (state == "VALID") != (payload is not None):
            raise ValueError("Invalid attempt receipt")
        with self.transaction() as db:
            self._running(db, job, token)
            updated = db.execute(
                "UPDATE job_attempts SET state=? WHERE job=? AND batch=? AND seq=? AND token=? AND state='STARTED'",
                (state, job, batch, seq, token))
            if updated.rowcount != 1:
                raise ValueError("Attempt receipt is stale")
            db.execute("INSERT INTO execution_receipts VALUES(?,?,?,?)",
                       (job, batch, seq, json.dumps(data, ensure_ascii=False)))
            if state == "VALID":
                db.execute("INSERT INTO checkpoints VALUES(?,?,?,?,?)",
                           (job, batch, digest(payload), baseline, payload))
            elif state == "UNCERTAIN":
                db.execute("UPDATE jobs SET status='RECONCILIATION_REQUIRED' WHERE id=?", (job,))
            self.event(db, job, state, f"{batch}:{seq}")

    def checkpoint(self, job, batch, baseline):
        with self.connection() as db:
            row = db.execute("SELECT * FROM checkpoints WHERE job=? AND batch=?", (job, batch)).fetchone()
        if row is None:
            return None
        if row["baseline"] != baseline or digest(row["payload"]) != row["sha256"]:
            raise ValueError(f"Checkpoint {batch} changed")
        return row["payload"]

    def complete(self, job, token, status, detail=""):
        if status not in {"SUCCEEDED", "FAILED", "READY", "RECONCILIATION_REQUIRED"}:
            raise ValueError("Invalid completion status")
        with self.transaction() as db:
            active = self._running(db, job, token)
            if status == "SUCCEEDED" and active["stage"].startswith("implementation_recovery/"):
                raise ValueError("A verified recovery manifest is required")
            if status != "RECONCILIATION_REQUIRED" and db.execute(
                "SELECT 1 FROM job_attempts WHERE job=? AND state='STARTED'", (job,)
            ).fetchone():
                raise ValueError("Still waiting for an attempt receipt")
            db.execute("UPDATE jobs SET status=?,token=? WHERE id=?",
                       (status, token if status == "RECONCILIATION_REQUIRED" else None, job))
            self.event(db, job, status, detail)

    def reconcile(self, job, token, evidence, *, resume=False):
        if not evidence.strip():
            raise ValueError("Record evidence that the prior execution stopped")
        with self.transaction() as db:
            row = self._running(db, job, token, ("RUNNING", "RECONCILIATION_REQUIRED", "INTERRUPTED"))
            if row["status"] == "INTERRUPTED" and not resume:
                raise ValueError("Job interruption is already recorded")
            db.execute("UPDATE job_attempts SET state='INTERRUPTED' WHERE job=? AND token=? AND state IN ('STARTED','UNCERTAIN')",
                       (job, token))
            self.event(db, job, "INTERRUPTED", evidence)
            db.execute("UPDATE jobs SET status=?,token=? WHERE id=?",
                       ("READY" if resume else "INTERRUPTED", None if resume else token, job))

    def publish(self, project, kind, job, token, path):
        """Publish validated files and release the human gate in one commit."""
        path = Path(path).resolve(strict=True)
        sha = digest(path.read_bytes())
        with self.transaction() as db:
            active = self._running(db, job, token)
            if (active["project"], active["stage"]) != (project, f"{kind}_generation"):
                raise ValueError("Publication does not belong to the active job")
            if db.execute("SELECT 1 FROM job_attempts WHERE job=? AND state='STARTED'", (job,)).fetchone():
                raise ValueError("Publication still has an active attempt")
            if kind == "architecture":
                exact = self._approved(db, project, "requirements")
                if json.loads(path.read_text())["requirements_sha256"] != exact:
                    raise ValueError("Architecture input approval changed")
            revision = self._register(db, project, kind, path, sha)
            self._artifact(db, project, kind)
            for phase, state in (("generation", "SUCCEEDED"), ("validation", "SUCCEEDED"), ("approval", "READY")):
                stage_job = f"{project}:{kind}_{phase}"
                db.execute("UPDATE jobs SET status=?,token=NULL WHERE id=?", (state, stage_job))
                self.event(db, stage_job, state, sha)
            return revision, sha

    def revise_requirements(self, project, sha, batches, reason):
        """Reopen only the affected checkpoints of an unapproved draft."""
        if not batches or not reason.strip():
            raise ValueError("Select checkpoints and record the reason")
        with self.transaction() as db:
            row = self._artifact(db, project, "requirements")
            if row["sha256"] != sha or db.execute("SELECT 1 FROM approvals WHERE project=? AND kind='requirements'",
                                                   (project,)).fetchone():
                raise ValueError("Revision requires the exact draft before any recorded approval decision")
            job = f"{project}:requirements_generation"
            if db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] != "SUCCEEDED":
                raise ValueError("A published draft is required")
            for batch in batches:
                attempts = db.execute("SELECT count(*) FROM job_attempts WHERE job=? AND batch=?", (job, batch)).fetchone()[0]
                removed = db.execute("DELETE FROM checkpoints WHERE job=? AND batch=?", (job, batch)).rowcount
                if not removed or attempts >= 4:
                    raise ValueError(f"Checkpoint unavailable or execution budget exhausted: {batch}")
            db.execute("UPDATE jobs SET status='READY' WHERE id=?", (job,))
            db.execute("UPDATE jobs SET status='BLOCKED' WHERE project=? AND stage IN ('requirements_validation','requirements_approval')",
                       (project,))
            self.event(db, job, "REVISION_REQUESTED", f"{sha}: {', '.join(batches)}: {reason}")

    def publish_requirements_review(self, project, source_sha, path, changed_ids):
        """Register a controller-authored correction without modifying model receipts."""
        path = Path(path).resolve(strict=True)
        sha = digest(path.read_bytes())
        stage = f"{project}:requirements_approval"
        with self.transaction() as db:
            source = self._artifact(db, project, "requirements")
            current = db.execute("SELECT status FROM jobs WHERE id=?", (stage,)).fetchone()
            active = db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone()
            if source["sha256"] != source_sha or source_sha == sha or active or current[0] != "READY":
                raise ValueError("An idle, current requirements draft awaiting review is required")
            revision = self._register(db, project, "requirements", path, sha)
            db.execute("UPDATE jobs SET status='READY' WHERE id=?", (stage,))
            self.event(db, stage, "SEMANTIC_REVISION_PENDING", json.dumps({
                "source_sha256": source_sha, "sha256": sha, "revision": revision, "changed_ids": changed_ids,
            }))
        return revision, sha

    def register(self, project, kind, path):
        path = Path(path).resolve(strict=True)
        sha = digest(path.read_bytes())
        with self.transaction() as db:
            return self._register(db, project, kind, path, sha), sha

    @staticmethod
    def _register(db, project, kind, path, sha):
        row = db.execute("SELECT * FROM artifacts WHERE project=? AND kind=? ORDER BY revision DESC LIMIT 1",
                         (project, kind)).fetchone()
        revision = row["revision"] + 1 if row else 1
        if row and row["sha256"] == sha and row["path"] == str(path):
            return row["revision"]
        db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?)", (project, kind, revision, str(path), sha))
        db.execute("UPDATE jobs SET status='BLOCKED' WHERE project=? AND stage=? AND status IN ('READY','SUCCEEDED')",
                   (project, f"{kind}_approval"))
        if kind == "requirements":
            db.execute("UPDATE jobs SET status='BLOCKED' WHERE project=? AND stage='architecture_generation' AND status='READY'", (project,))
        return revision

    def release(self, project, stage, prerequisite):
        if stage not in STAGES[1:] or STAGES[STAGES.index(stage) - 1] != prerequisite:
            raise ValueError("Unexpected workflow predecessor")
        with self.transaction() as db:
            prior = db.execute("SELECT status FROM jobs WHERE project=? AND stage=?", (project, prerequisite)).fetchone()
            if prior is None or prior[0] != "SUCCEEDED":
                if stage != "qa":
                    raise ValueError("Prerequisite stage did not succeed")
                self._verify_recovered_result(db, project)
            if stage.startswith("architecture_"):
                self._approved(db, project, "requirements")
            if stage in PILOT_STAGES:
                self._implementation_authorized(db, project)
            if stage == "release_approval":
                candidate = db.execute("SELECT 1 FROM artifacts WHERE project=? AND kind='release_candidate'", (project,)).fetchone()
                if not candidate:
                    raise ValueError("A validated release candidate is required")
            db.execute("UPDATE jobs SET status='READY' WHERE project=? AND stage=? AND status='BLOCKED'",
                       (project, stage))
            self.event(db, f"{project}:{stage}", "RELEASE_CHECKED", prerequisite)

    def _implementation_authorized(self, db, project):
        row = db.execute("SELECT * FROM implementation_authorizations WHERE project=?", (project,)).fetchone()
        if row is None:
            raise ValueError("This deployment has no implementation authorization")
        if row["architecture_sha256"] != self._approved(db, project, "architecture"):
            raise ValueError("Implementation authorization refers to a superseded architecture")
        return row["architecture_sha256"]

    def authorize_implementation(self, project, revision, sha, reviewer):
        reviewer = reviewer.strip()
        if not reviewer or len(reviewer) > 120:
            raise ValueError("Declared implementation authorizer is required")
        with self.transaction() as db:
            approved = self._approved(db, project, "architecture")
            row = self._artifact(db, project, "architecture")
            if (row["revision"], approved) != (revision, sha):
                raise ValueError("Implementation authorization must match the approved architecture")
            existing = db.execute("SELECT architecture_revision,architecture_sha256,reviewer FROM implementation_authorizations "
                                  "WHERE project=?", (project,)).fetchone()
            if existing and tuple(existing) == (revision, sha, reviewer):
                return
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
                raise ValueError("Resolve the active controller job before recording authorization")
            db.execute("INSERT INTO implementation_authorizations(project,architecture_revision,architecture_sha256,reviewer) "
                       "VALUES(?,?,?,?) ON CONFLICT(project) DO UPDATE SET architecture_revision=excluded.architecture_revision,"
                       "architecture_sha256=excluded.architecture_sha256,reviewer=excluded.reviewer,at=CURRENT_TIMESTAMP",
                       (project, revision, sha, reviewer))
            self.event(db, f"{project}:implementation", "IMPLEMENTATION_AUTHORIZED", f"{revision}:{sha}:{reviewer}")

    def approve(self, project, kind, revision, sha, reviewer, decision, confirmed):
        if kind not in {"requirements", "architecture"} or not confirmed or not reviewer.strip() or len(reviewer) > 120:
            raise ValueError("Exact baseline and explicitly declared reviewer confirmation are required")
        if decision not in {"APPROVE", "REJECT"}:
            raise ValueError("Unknown decision")
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
                raise ValueError("Resolve the active controller job before recording approval")
            row = self._artifact(db, project, kind)
            if kind == "architecture":
                approved_baseline = self._approved(db, project, "requirements")
                if json.loads(Path(row["path"]).read_text())["requirements_sha256"] != approved_baseline:
                    raise ValueError("Architecture was prepared against a different requirements baseline")
                self._verify_architecture_files(row)
            job = f"{project}:{kind}_approval"
            stage = db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()
            if stage is None or stage[0] not in {"READY", "SUCCEEDED"} or (row["revision"], row["sha256"]) != (revision, sha):
                raise ValueError("Approval requires a validated artifact and exact registered revision/digest")
            db.execute("INSERT INTO approvals(project,kind,revision,sha256,reviewer,decision) VALUES(?,?,?,?,?,?)",
                       (project, kind, revision, sha, reviewer.strip(), decision))
            db.execute("UPDATE jobs SET status=? WHERE id=?", ("SUCCEEDED" if decision == "APPROVE" else "READY", job))
            if kind == "requirements" and decision == "REJECT":
                db.execute("UPDATE jobs SET status='BLOCKED' WHERE project=? AND stage='architecture_generation' AND status='READY'", (project,))
            self.event(db, job, decision, f"{revision}:{sha}")

    def status(self):
        with self.connection() as db:
            answer = {table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                      for table in ("projects", "jobs", "artifacts", "approvals", "job_attempts", "implementation_authorizations",
                                    "implementation_recoveries")}
            for row in answer["artifacts"]:
                path = Path(row["path"])
                row["intact"] = path.is_file() and digest(path.read_bytes()) == row["sha256"]
        return answer

    def events(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM workflow_events ORDER BY seq")]

    def receipts(self):
        with self.connection() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM execution_receipts ORDER BY rowid")]
        for row in rows:
            row["data"] = json.loads(row["data"])
        return rows
