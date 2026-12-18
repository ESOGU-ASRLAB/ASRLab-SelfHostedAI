"""Run downstream orchestration against disposable synthetic repositories."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import Controller
from orchestrator.downstream import (
    DeveloperRunner, DevelopmentTask, DocumentationRunner, Evidence,
    PackagingRunner, QARunner, SecurityReviewRunner,
)
from orchestrator.release import ReleaseApprovalManager


class DownstreamTests(unittest.TestCase):
    def setUp(self):
        stage = tempfile.TemporaryDirectory(prefix="asrlab-downstream-")
        self.addCleanup(stage.cleanup)
        self.root = Path(stage.name)
        repo = self.root / "synthetic"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / ".asrlab-synthetic-fixture").write_text("synthetic")
        (repo / "README.md").write_text("# Fixture\n")
        self.runner = DeveloperRunner(repo)
        self.runner.git("add", "--", ".asrlab-synthetic-fixture", "README.md")
        self.runner.git("-c", "user.name=Fixture", "-c", "user.email=fixture@invalid", "commit", "-m", "fixture")
        self.base = self.runner.git("rev-parse", "HEAD")
        self.architecture = "a" * 64

    def handoff(self):
        task = DevelopmentTask("rename-fixture", ("FR-001",), ("README.md",))
        return self.runner.run(task, self.base, {"README.md": b"# Synthetic handoff\n"},
                               architecture_sha256=self.architecture, approved_ids=("FR-001",))

    def test_isolated_git_branch_and_immutable_qa(self):
        handoff = self.handoff()
        self.assertEqual(self.runner.git("rev-parse", "HEAD^"), self.base)
        self.assertEqual(self.runner.git("branch", "--show-current"), "asrlab/rename-fixture")
        self.assertEqual(self.runner.git("show", f"{self.base}:README.md"), "# Fixture")
        def verify(received):
            self.assertIsInstance(received.files[0][1], bytes)
            self.assertEqual(received.files, (("README.md", b"# Synthetic handoff\n"),))
            return Evidence("qa", received.sha256, ("Exact synthetic content matched",), 0)
        self.assertEqual(QARunner().run(handoff, handoff.artifacts.sha256, verify).exit_code, 0)
        self.assertEqual(self.runner.git("status", "--porcelain"), "")

    def test_handoff_rejects_scope_escape(self):
        task = DevelopmentTask("checked-paths", ("FR-001",), ("README.md",))
        with self.assertRaises(ValueError):
            self.runner.run(task, self.base, {"outside.txt": b"x"}, architecture_sha256=self.architecture,
                            approved_ids=("FR-001",))
        self.assertEqual(self.runner.git("rev-parse", "HEAD"), self.base)
        for name in ("../outside.txt", ".env", "docker.sock", "key.pem"):
            with self.subTest(path=name), self.assertRaises(ValueError):
                ArtifactSet.capture({name: b"fixture"})

    def test_packaging_and_documentation_verify_subject(self):
        handoff = self.handoff()
        files, sha = handoff.artifacts, handoff.artifacts.sha256
        qa = Evidence("qa", sha, ("Fixture match",), 0)
        security = SecurityReviewRunner().run(files, sha, network="none", mounts=(), privileged=False, credentials=False)
        with self.assertRaises(ValueError):
            SecurityReviewRunner().run(files, sha, network="none", mounts=("unexpected",), privileged=False, credentials=False)
        packager = PackagingRunner()
        archive, proof = packager.run(files, sha, qa, security)
        self.assertEqual(packager.run(files, sha, qa, security)[0], archive)
        self.assertIn(proof.subject_sha256.encode(), DocumentationRunner().run(files, archive, qa, security, proof))
        with self.assertRaises(ValueError):
            DocumentationRunner().run(files, archive, Evidence("qa", sha, ("Failed",), 1), security, proof)

    def test_release_requires_approved_architecture_and_exact_human_decision(self):
        class ApprovedFixtureController(Controller):
            def _approved(self, db, project, kind):
                if not self.active_digest:
                    raise ValueError("Fixture architecture pending")
                return self.active_digest
        control = ApprovedFixtureController(self.root / "fixture.sqlite3")
        control.initialize("fixture", "Synthetic project")
        control.active_digest = None
        manager = ReleaseApprovalManager(control)
        handoff = self.handoff()
        files, sha = handoff.artifacts, handoff.artifacts.sha256
        qa = Evidence("qa", sha, ("Fixture match",), 0)
        security = SecurityReviewRunner().run(files, sha, network="none", mounts=(), privileged=False, credentials=False)
        archive, proof = PackagingRunner().run(files, sha, qa, security)
        doc = DocumentationRunner().run(files, archive, qa, security, proof)
        with self.assertRaises(ValueError):
            manager.prepare("fixture", files, archive, qa, security, proof, doc, handoff.architecture_sha256)
        control.active_digest = handoff.architecture_sha256
        candidate = manager.prepare("fixture", files, archive, qa, security, proof, doc, handoff.architecture_sha256)
        self.assertEqual(manager.status("fixture")["decision"], "PENDING")
        with self.assertRaises(ValueError):
            manager.decide("fixture", "0" * 64, reviewer="Synthetic reviewer", decision="APPROVE", confirmed=True)
        with self.assertRaises(ValueError):
            manager.decide("fixture", candidate, reviewer="Synthetic reviewer", decision="APPROVE", confirmed=False)
        result = manager.decide("fixture", candidate, reviewer="Synthetic reviewer", decision="APPROVE", confirmed=True)
        self.assertEqual(result["decision"], "APPROVE")
        self.assertFalse(result["deployment_authorized"])
        control.active_digest = "b" * 64
        with self.assertRaises(ValueError):
            manager.status("fixture")


if __name__ == "__main__":
    unittest.main()
