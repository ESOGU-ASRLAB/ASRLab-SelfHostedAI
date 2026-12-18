"""Local ASRLab operator CLI. Each execution is manually triggered."""
import argparse
import json
import os
from pathlib import Path
import shutil

from orchestrator.controller import Controller
from orchestrator.pipeline import stage_run
from orchestrator.runner import Uncertain
from validators.structured import REQUIREMENT_GROUPS

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "ASRLAB-EQUIPMENT-001"


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, default=ROOT / "state")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "status"):
        commands.add_parser(command)
    audit = commands.add_parser("audit")
    audit.add_argument("--receipts", action="store_true")
    run = commands.add_parser("run")
    run.add_argument("kind", choices=("requirements", "architecture"))
    approval = commands.add_parser("approve")
    approval.add_argument("kind", choices=("requirements", "architecture"))
    approval.add_argument("--revision", required=True, type=int)
    approval.add_argument("--sha256", required=True)
    approval.add_argument("--reviewer", required=True, help="Declared operator identity, not a signature")
    approval.add_argument("--decision", choices=("APPROVE", "REJECT"), required=True)
    approval.add_argument("--confirm-reviewed", action="store_true")
    revise = commands.add_parser("revise-requirements")
    revise.add_argument("--sha256", required=True)
    revise.add_argument("--batches", nargs="+", required=True, choices=tuple(REQUIREMENT_GROUPS))
    revise.add_argument("--reason", required=True)
    recovery = commands.add_parser("reconcile")
    recovery.add_argument("job")
    recovery.add_argument("--token", required=True)
    recovery.add_argument("--stopped-evidence", required=True)
    recovery.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    root = args.control.resolve()
    if root == ROOT / "agents" or ROOT / "agents" in root.parents:
        parser.error("Agent workspaces cannot contain the controller database")
    runtime = Path.home() / ".local/share/asrlab-openclaw"
    if root == runtime or runtime in root.parents:
        parser.error("OpenClaw state/workspaces cannot contain the controller database")
    db = root / "orchestration.sqlite3"
    if args.command != "init" and not db.is_file():
        parser.error("Initialize the local controller first")
    c = Controller(db)
    try:
        if args.command == "init":
            c.initialize(PROJECT, "ASRLab Equipment Management System")
            result = c.status()
        elif args.command == "status":
            result = c.status()
        elif args.command == "audit":
            result = c.receipts() if args.receipts else c.events()
        elif args.command == "approve":
            c.approve(PROJECT, args.kind, args.revision, args.sha256, args.reviewer,
                      args.decision, args.confirm_reviewed)
            result = c.status()
        elif args.command == "reconcile":
            c.reconcile(args.job, args.token, args.stopped_evidence, resume=args.resume)
            result = c.status()
        elif args.command == "revise-requirements":
            c.revise_requirements(PROJECT, args.sha256, tuple(dict.fromkeys(args.batches)), args.reason)
            result = c.status()
        else:
            installation = json.loads((ROOT / "state/INSTALLATION_STATE.json").read_text())
            if installation["phases"].get("05", {}).get("status") != "complete":
                raise ValueError("Live pilot tasks require completed Phase 05 verification")
            if shutil.disk_usage(root).free < 15 * 1024**3:
                raise ValueError("The internal storage reserve is below 15 GiB")
            if args.kind == "architecture":
                c.release(PROJECT, "architecture_generation", "requirements_approval")
            result = stage_run(c, root, PROJECT, args.kind)
            if result is None:
                raise ValueError("Batch attempt budget exhausted")
    except (OSError, ValueError, Uncertain) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
