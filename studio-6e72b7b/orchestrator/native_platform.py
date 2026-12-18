"""Project intake and queue inspection over the existing ASRLab Controller."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat

from generators.packages import encoded, write_once
from orchestrator.artifacts import ArtifactSet, safe_path
from orchestrator.controller import Controller
from orchestrator.native_profile import NATIVE, bootstrap, preflight, profile_for
from orchestrator.pilot import STATE

INPUT_LIMIT = 32 * 1024**2
PRIVATE_TEXT = re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|(?i:authorization:\s*bearer\s+[a-z0-9_.-]{20,})")


def import_files(source, paths):
    if not paths:
        raise ValueError("Repository import requires an explicit source file list")
    source = source.resolve(strict=True)
    files = {}
    remaining = INPUT_LIMIT
    for name in dict.fromkeys(paths):
        path = source / safe_path(name)
        if path.resolve(strict=True) != path:
            raise ValueError(f"Repository import rejects symbolic links: {name}")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > remaining:
                raise ValueError("Import exceeds the bound or is not a regular file")
            content = stream.read(remaining + 1)
        remaining -= len(content)
        if remaining < 0 or PRIVATE_TEXT.search(content):
            raise ValueError("Imported file exceeded the budget or appears to contain private access material")
        files[name] = content
    return ArtifactSet.capture(files)


def prepare(project, title, brief, source=None, names=()):
    profile = profile_for(project)
    if profile.exists() or not title.strip():
        raise ValueError("Intake requires a new project ID and a nonempty title")
    with brief.open("rb") as stream:
        message = stream.read(8193)
    if not message.strip() or len(message) > 8192 or PRIVATE_TEXT.search(message):
        raise ValueError("Submit a project brief of up to 8192 bytes without credentials")
    intake = import_files(source, names) if source else ArtifactSet.capture({"PROJECT_BRIEF.md": message})
    if "AGENTS.md" in {name for name, _ in intake.files}:
        raise ValueError("Use the controller-managed workspace instructions for imported projects")
    preflight(INPUT_LIMIT * 2)
    profile = bootstrap(project)
    write_once(profile / "intake/PROJECT_BRIEF.md", message)
    write_once(profile / "workspaces/requirements/PROJECT_BRIEF.md", message)
    for name, raw in intake.files:
        write_once(profile / "intake/source" / name, raw)
    manifest = {"project": project, "title": title, "mode": "existing_repository" if source else "new_project",
                "input_sha256": intake.sha256, "inputs": intake.manifest()}
    write_once(profile / "intake/MANIFEST.json", encoded(manifest))
    controller = Controller(NATIVE / "orchestration.sqlite3")
    controller.initialize(project, title)
    return manifest


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    intake = commands.add_parser("intake")
    intake.add_argument("project")
    intake.add_argument("--title", required=True)
    intake.add_argument("--brief", type=Path, required=True)
    intake.add_argument("--source", type=Path)
    intake.add_argument("--file", action="append", default=[])
    commands.add_parser("status")
    args = parser.parse_args()
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == "intake":
            if bool(args.source) != bool(args.file):
                parser.error("Use --source with one or more explicit --file paths")
            result = prepare(args.project, args.title, args.brief, args.source, args.file)
        else:
            from benchmarks.model_evaluation import ReadOnlyController

            control = ReadOnlyController(NATIVE / "orchestration.sqlite3")
            result = control.status()
            for job in result["jobs"]:
                job.pop("token", None)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
