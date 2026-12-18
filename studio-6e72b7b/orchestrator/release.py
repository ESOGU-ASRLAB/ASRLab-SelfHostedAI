"""Record an explicit exact-artifact review decision without releasing a deployment."""
import json

from generators.packages import encoded
from orchestrator.controller import digest
from orchestrator.downstream import DocumentationRunner, SHA

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS release_candidates(project TEXT PRIMARY KEY REFERENCES projects(id),"
    "sha256 TEXT NOT NULL, data BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS release_reviews(seq INTEGER PRIMARY KEY,project TEXT NOT NULL REFERENCES projects(id),"
    "sha256 TEXT NOT NULL, reviewer TEXT NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('APPROVE','REJECT')),"
    "at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
)


class ReleaseApprovalManager:
    def __init__(self, controller):
        self.controller = controller
        with controller.transaction() as db:
            for statement in SCHEMA:
                db.execute(statement)

    def prepare(self, project, source, package, qa, security, packaging, documentation, architecture_sha256):
        if not SHA.fullmatch(architecture_sha256):
            raise ValueError("An exact architecture digest is required")
        if documentation != DocumentationRunner().run(source, package, qa, security, packaging):
            raise ValueError("Documentation differs from verified runner evidence")
        manifest = encoded({"project": project, "architecture_sha256": architecture_sha256,
                            "source_sha256": source.sha256, "package_sha256": digest(package),
                            "documentation_sha256": digest(documentation),
                            "deployment_authorized": False})
        sha = digest(manifest)
        with self.controller.transaction() as db:
            if self.controller._approved(db, project, "architecture") != architecture_sha256:
                raise ValueError("Release requires the approved architecture")
            db.execute("INSERT INTO release_candidates VALUES(?,?,?) ON CONFLICT(project) DO UPDATE "
                       "SET sha256=excluded.sha256,data=excluded.data", (project, sha, manifest))
        return sha

    def status(self, project):
        with self.controller.connection() as db:
            row = db.execute("SELECT sha256,data FROM release_candidates WHERE project=?", (project,)).fetchone()
            if row is None:
                return {"decision": "UNPREPARED", "deployment_authorized": False}
            sha = self._verify(db, project, row)
            decision = db.execute("SELECT decision,reviewer,at FROM release_reviews WHERE project=? AND sha256=? "
                                  "ORDER BY seq DESC LIMIT 1", (project, sha)).fetchone()
            return {"sha256": sha, **(dict(decision) if decision else {"decision": "PENDING"}),
                    "deployment_authorized": False}

    def _verify(self, db, project, row):
        if row is None or row["sha256"] != digest(row["data"]):
            raise ValueError("Release candidate missing or changed")
        architecture = self.controller._approved(db, project, "architecture")
        if json.loads(row["data"])["architecture_sha256"] != architecture:
            raise ValueError("Release candidate refers to a superseded architecture")
        return row["sha256"]

    def decide(self, project, sha, *, reviewer, decision, confirmed):
        if not confirmed or not reviewer.strip() or len(reviewer) > 120 or decision not in {"APPROVE", "REJECT"}:
            raise ValueError("Explicit human confirmation, reviewer identity and decision are required")
        with self.controller.transaction() as db:
            row = db.execute("SELECT sha256,data FROM release_candidates WHERE project=?", (project,)).fetchone()
            if self._verify(db, project, row) != sha:
                raise ValueError("Review decision requires the exact current release digest")
            db.execute("INSERT INTO release_reviews(project,sha256,reviewer,decision) VALUES(?,?,?,?)",
                       (project, sha, reviewer.strip(), decision))
        return self.status(project)
