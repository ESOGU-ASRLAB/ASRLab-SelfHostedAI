"""Fixture-tested downstream stages. Live pilot release remains owned by the controller."""
from dataclasses import dataclass
import io
import os
from pathlib import Path
import re
import subprocess
import zipfile

from orchestrator.artifacts import ArtifactSet, safe_path
from orchestrator.controller import digest

SHA = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class DevelopmentTask:
    name: str
    requirement_ids: tuple
    paths: tuple

    def __post_init__(self):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", self.name):
            raise ValueError("A short task identifier is required")
        if not 1 <= len(self.paths) <= 8 or len(set(self.paths)) != len(self.paths):
            raise ValueError("A task must declare one to eight distinct file paths")
        if not 1 <= len(self.requirement_ids) <= 4 or len(set(self.requirement_ids)) != len(self.requirement_ids):
            raise ValueError("A task must cover one to four distinct requirements")
        for name in self.paths:
            safe_path(name)


@dataclass(frozen=True)
class Handoff:
    task: DevelopmentTask
    branch: str
    commit: str
    architecture_sha256: str
    artifacts: ArtifactSet


@dataclass(frozen=True)
class Evidence:
    stage: str
    subject_sha256: str
    checks: tuple
    exit_code: int

    def require(self, stage, subject):
        if ((self.stage, self.subject_sha256, self.exit_code) != (stage, subject, 0)
                or not self.checks or any(type(x) is not str or not x.strip() for x in self.checks)):
            raise ValueError(f"{stage} requires successful independent evidence for the exact subject")


class DeveloperRunner:
    """Apply a reviewed file handoff to a disposable synthetic Git repository."""

    def __init__(self, repo):
        self.repo = Path(repo).resolve(strict=True)
        if not (self.repo / ".git").is_dir() or not (self.repo / ".asrlab-synthetic-fixture").is_file():
            raise ValueError("A disposable synthetic repository is required")
        self.env = {"PATH": os.defpath, "HOME": str(self.repo),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}

    def git(self, *args, raw=False):
        run = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
                             cwd=self.repo, env=self.env, capture_output=True, check=True, timeout=15)
        return run.stdout if raw else run.stdout.decode("utf-8").strip()

    def run(self, task, base_commit, changes, *, architecture_sha256, approved_ids):
        if not SHA.fullmatch(architecture_sha256) or not re.fullmatch(r"[0-9a-f]{40,64}", base_commit):
            raise ValueError("Pinned architecture and full Git base commit are required")
        if not set(task.requirement_ids) <= set(approved_ids) or not changes or not set(changes) <= set(task.paths):
            raise ValueError("Handoff exceeds the approved task scope")
        if self.git("status", "--porcelain", "--untracked-files=all") or self.git("rev-parse", "HEAD") != base_commit:
            raise ValueError("A clean synthetic repository at the expected commit is required")
        planned = ArtifactSet.capture(changes)
        paths = {}
        for name, raw in planned.files:
            path = self.repo / name
            if any(item.is_symlink() for item in (path, *path.parents) if item != self.repo):
                raise ValueError("Git handoff cannot write through a symlink")
            if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                raise ValueError("Git handoff requires a regular unshared file")
            paths[name] = path
        branch = f"asrlab/{task.name}"
        self.git("switch", "--create", branch, base_commit)
        for name, raw in planned.files:
            paths[name].parent.mkdir(parents=True, exist_ok=True)
            paths[name].write_bytes(raw)
        names = tuple(paths)
        self.git("add", "--", *names)
        staged = set(self.git("diff", "--cached", "--name-only").splitlines())
        if staged != set(names):
            raise ValueError("Staged changes differ from the reviewed handoff")
        self.git("-c", "user.name=ASRLab Fixture", "-c", "user.email=fixture@invalid",
                 "commit", "-m", f"Synthetic task {task.name}")
        commit = self.git("rev-parse", "HEAD")
        content = ArtifactSet.capture({name: self.git("show", f"{commit}:{name}", raw=True) for name in names})
        content.require(planned.sha256)
        return Handoff(task, branch, commit, architecture_sha256, content)


class QARunner:
    """Call an independent fixture verifier with immutable file bytes."""

    def run(self, handoff, expected_sha256, verify):
        handoff.artifacts.require(expected_sha256)
        result = verify(handoff.artifacts)
        result.require("qa", expected_sha256)
        return result


class SecurityReviewRunner:
    """Review selected local configuration and path metadata against defensive policy."""

    def run(self, artifacts, expected_sha256, *, network, mounts, privileged, credentials):
        artifacts.require(expected_sha256)
        if network != "none" or mounts or privileged or credentials:
            raise ValueError("Review fixture requests resources outside the local defensive scope")
        return Evidence("security", expected_sha256,
                        ("Artifact paths passed scope checks", "No external network, mounts or credentials requested"), 0)


class PackagingRunner:
    """Create a deterministic local ZIP from the explicitly reviewed artifact set."""

    def run(self, artifacts, expected_sha256, qa, security):
        artifacts.require(expected_sha256)
        qa.require("qa", expected_sha256)
        security.require("security", expected_sha256)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, payload in artifacts.files:
                archive.writestr(zipfile.ZipInfo(name), payload)
        blob = buffer.getvalue()
        verify_package(blob, expected_sha256)
        return blob, Evidence("packaging", digest(blob), ("ZIP payload round-trips to the source manifest",), 0)


def verify_package(package, expected):
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Package contains duplicate paths")
        ArtifactSet.capture({name: archive.read(name) for name in names}).require(expected)


class DocumentationRunner:
    """Render only facts established by exact-subject runner evidence."""

    def run(self, artifacts, package, qa, security, packaging):
        sha = artifacts.sha256
        qa.require("qa", sha)
        security.require("security", sha)
        packaging.require("packaging", digest(package))
        verify_package(package, sha)
        text = ["# Verified handoff", "", f"Source artifact SHA-256 `{sha}`",
                f"Package SHA-256 `{digest(package)}`", ""]
        for proof in (qa, security, packaging):
            text += [f"## {proof.stage}", "", *[f"- {check}" for check in proof.checks], ""]
        return ("\n".join(text) + "\n").encode()
