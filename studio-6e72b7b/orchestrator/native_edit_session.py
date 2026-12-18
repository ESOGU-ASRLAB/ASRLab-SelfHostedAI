"""Reusable project-scoped disposable native Developer edit session.

Distinct from the general read-only structured-proposal Developer stage in
orchestrator.native_worker. This workflow grants rootless-mapped container
UID/GID 0:0 (translated by the rootless user namespace to ordinary host
UID/GID 1000:1000) ONLY to an explicitly authorized per-project Developer
edit session, with shell execution denied and all tests confined to a separate
nonroot (1000:1000) read-only sandbox session.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
from time import time

from benchmarks.model_evaluation import existing_models
from benchmarks.model_transport import native
from generators.packages import encoded, write_once
from orchestrator.artifacts import ArtifactSet
from orchestrator.controller import digest
from orchestrator.native_profile import NATIVE, ROOT, cli, config, explain, preflight, profile_for, read
from orchestrator.native_transport import measured_provider
from orchestrator.native_worker import MIN_WORKSPACE, model_digests, operator_lock, publish_files
from orchestrator.pilot_sandbox import IMAGE, docker, run_fixture
from orchestrator.runner import TAG, Uncertain

OVERLAY = ROOT / "configs/native-edit-mapped-writer.proposed.json"
MAX_EDIT_TURNS = 3


def session_root(project):
    return profile_for(project) / "native_edit_session"


def build_edit_config(profile, session_dir, model, provider=None):
    overlay = read(OVERLAY)["agents"]["entries"]["developer"]["sandbox"]
    settings = config(profile, "edit")
    if provider:
        base, key = provider
        settings["models"]["providers"]["ollama"].update(baseUrl=base, headers={"X-ASRLab-Turn": key})
    defaults = settings["agents"]["defaults"]
    defaults.update(skipBootstrap=True, model={"primary": "ollama/" + model, "fallbacks": []})
    defaults["sandbox"].update(workspaceRoot=str(session_dir / "edit-sandboxes"))
    defaults["sandbox"]["docker"].update(containerPrefix=f"asrlab-edit-{digest(profile.name.encode())[:7]}-")
    dev = settings["agents"]["entries"]["developer"]
    dev.update(workspace=str(session_dir / "workspace"), model={"primary": "ollama/" + model, "fallbacks": []})
    dev["sandbox"].update(overlay)
    dev["tools"]["allow"] = ["read", "write", "edit"]
    dev["tools"]["sandbox"]["tools"]["allow"] = ["read", "write", "edit"]
    settings["agents"]["entries"] = {"developer": dev}
    settings["tools"]["allow"] = ["read", "write", "edit"]
    settings["tools"]["exec"]["security"] = "deny"
    settings["tools"]["elevated"]["enabled"] = False
    return settings


def build_test_config(profile, session_dir, model):
    settings = config(profile, "test", "developer")
    defaults = settings["agents"]["defaults"]
    defaults.update(skipBootstrap=True, model={"primary": "ollama/" + model, "fallbacks": []})
    defaults["sandbox"].update(scope="session", workspaceRoot=str(session_dir / "test-sandboxes"))
    defaults["sandbox"]["docker"].update(containerPrefix=f"asrlab-test-{digest(profile.name.encode())[:7]}-")
    dev = settings["agents"]["entries"]["developer"]
    dev.update(workspace=str(session_dir / "reviewed-tests"), model={"primary": "ollama/" + model, "fallbacks": []})
    # Test session strictly preserves container UID/GID 1000:1000 (never 0:0) and read-only mount.
    dev["sandbox"]["workspaceAccess"] = "ro"
    settings["agents"]["entries"] = {"developer": dev}
    settings["tools"]["exec"]["host"] = "sandbox"
    settings["tools"]["exec"]["security"] = "full"
    settings["tools"]["elevated"]["enabled"] = False
    return settings


def verify_session_policy(edit_cfg, test_cfg):
    dev_edit = edit_cfg["agents"]["entries"]["developer"]
    dev_test = test_cfg["agents"]["entries"]["developer"]
    if list(edit_cfg["agents"]["entries"]) != ["developer"] or list(test_cfg["agents"]["entries"]) != ["developer"]:
        raise ValueError("Disposable native edit workflow must scope strictly to the developer role")
    if dev_edit["sandbox"].get("docker", {}).get("user") != "0:0" or dev_edit["sandbox"].get("scope") != "session":
        raise ValueError("Edit session must use scoped container UID/GID 0:0 mapped to host user")
    if edit_cfg["agents"]["defaults"]["sandbox"]["docker"].get("user") == "0:0":
        raise ValueError("Global container UID 0 is forbidden")
    if edit_cfg["tools"]["exec"]["security"] != "deny" or edit_cfg["tools"]["elevated"]["enabled"]:
        raise ValueError("Edit session must deny shell execution and elevated access")
    if dev_test["sandbox"].get("docker", {}).get("user") == "0:0" or dev_test["sandbox"]["workspaceAccess"] != "ro":
        raise ValueError("Test session must remain nonroot (1000:1000) and read-only")
    if test_cfg["tools"]["exec"]["host"] != "sandbox" or test_cfg["tools"]["elevated"]["enabled"]:
        raise ValueError("Test session must keep execution inside the sandbox without elevation")
    return {
        "mode": "disposable_project_scoped_native_edit",
        "edit_user": dev_edit["sandbox"]["docker"]["user"],
        "edit_exec": edit_cfg["tools"]["exec"]["security"],
        "edit_tools": dev_edit["tools"]["allow"],
        "test_user": test_cfg["agents"]["defaults"]["sandbox"]["docker"]["user"],
        "test_workspace_access": dev_test["sandbox"]["workspaceAccess"],
        "test_exec_host": test_cfg["tools"]["exec"]["host"],
        "global_uid_zero": False,
    }


def prepare_session(project, reviewer, scope, files, model=TAG):
    preflight(MIN_WORKSPACE)
    if not reviewer.strip() or not scope.strip():
        raise ValueError("Explicit reviewer and scope authorization are required")
    if model not in model_digests():
        raise ValueError("Choose an installed local model")
    profile = profile_for(project)
    session_dir = session_root(project)
    if session_dir.exists():
        raise ValueError("Disposable native edit session already exists for this project")
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    (profile / "cli-home").mkdir(mode=0o700, exist_ok=True)
    token_path = profile / "gateway-token"
    if not token_path.exists():
        write_once(token_path, (secrets.token_urlsafe(48) + "\n").encode())
    session_dir.mkdir(mode=0o700, parents=True)
    work = session_dir / "workspace"
    work.mkdir(mode=0o700)
    tests = session_dir / "reviewed-tests"
    tests.mkdir(mode=0o700)
    staged = publish_files(work, {
        "AGENTS.md": b"Use only native read, write, or edit within /workspace. No shell execution or network.\n",
        **files,
    })
    (work / "AGENTS.md").chmod(0o444)
    for name in files:
        (work / name).chmod(0o600)
    auth = {
        "project": project,
        "reviewer": reviewer.strip(),
        "scope": scope.strip(),
        "model": model,
        "overlay_sha256": digest(OVERLAY.read_bytes()),
        "baseline_sha256": staged.sha256,
        "baseline_files": staged.manifest(),
        "edit_container_user": "0:0",
        "expected_host_uid_gid": [os.getuid(), os.getgid()],
        "test_container_user": "1000:1000",
        "max_edit_turns": MAX_EDIT_TURNS,
        "created_at": round(time(), 3),
    }
    write_once(session_dir / "AUTHORIZATION.json", encoded(auth))
    edit_cfg = build_edit_config(profile, session_dir, model)
    test_cfg = build_test_config(profile, session_dir, model)
    policy = verify_session_policy(edit_cfg, test_cfg)
    write_once(profile / "native-edit.json", encoded(edit_cfg))
    write_once(profile / "native-test.json", encoded(test_cfg))
    for mode in ("native-edit", "native-test"):
        check = cli(profile, mode, "config", "validate")
        if check.returncode:
            raise ValueError(f"OpenClaw rejected {mode}: {check.stderr.decode(errors='replace')}")
    write_once(session_dir / "POLICY.json", encoded(policy))
    return {"session_dir": str(session_dir), "authorization": auth, "policy": policy}


def stop_session_containers(session_dir):
    _, listing = docker("ps", "-a", "--filter", "name=asrlab-", "--format", "{{.Names}}")
    if listing.returncode:
        raise Uncertain("Could not inspect session containers")
    stopped = []
    for name in listing.stdout.decode().splitlines():
        _, inspect_proc = docker("inspect", name)
        if inspect_proc.returncode:
            continue
        item, = json.loads(inspect_proc.stdout)
        if not any(m["Source"].startswith(str(session_dir)) for m in item["Mounts"]):
            continue
        if item["State"]["Running"]:
            _, stop_proc = docker("stop", "--time", "3", name)
            if stop_proc.returncode:
                raise Uncertain(f"Container {name} did not stop")
        stopped.append(name)
    return stopped


def run_edit_turn(project, prompt_text):
    preflight(MIN_WORKSPACE)
    profile = profile_for(project)
    session_dir = session_root(project)
    auth = read(session_dir / "AUTHORIZATION.json")
    model = auth["model"]
    turns_dir = session_dir / "turns"
    turns_dir.mkdir(mode=0o700, exist_ok=True)
    turn_index = len(list(turns_dir.glob("turn-*"))) + 1
    if turn_index > auth["max_edit_turns"]:
        raise ValueError("Project native edit turn budget exhausted")
    existing_models({"tag": model, "manifest_sha256": model_digests()[model]})
    if native("/api/ps", timeout=8)["models"]:
        resident = [m["name"] for m in native("/api/ps", timeout=8)["models"]]
        if resident != [model]:
            raise ValueError("Unload the other resident model before native edit")
    turn_area = turns_dir / f"turn-{turn_index:02d}"
    turn_area.mkdir(mode=0o700)
    started = time()
    with operator_lock():
        with measured_provider(model) as (url, key, counts):
            cfg = build_edit_config(profile, session_dir, model, (url, key))
            verify_session_policy(cfg, read(profile / "native-test.json"))
            mode = f"native-edit-turn-{turn_index:02d}"
            write_once(profile / f"{mode}.json", encoded(cfg))
            write_once(turn_area / "prompt.txt", prompt_text.encode())
            counts["agent_turns"] = 1
            try:
                reply = cli(profile, mode, "agent", "--local", "--agent", "developer",
                            "--session-key", f"agent:developer:{project}-edit", "--message-file", "-",
                            "--thinking", "off", "--timeout", "95", "--json",
                            input_bytes=prompt_text.encode(), timeout=110, child_umask=0o022)
            finally:
                summary = {**counts, "request_active": False, "duration_seconds": round(time() - started, 2)}
                write_once(turn_area / "inference.json", encoded(summary))
        write_once(turn_area / "response.json", reply.stdout)
        write_once(turn_area / "stderr.txt", reply.stderr)
        stopped = stop_session_containers(session_dir)
    if reply.returncode:
        raise Uncertain(f"Native edit exited {reply.returncode}")
    work = session_dir / "workspace"
    snapshot = {}
    for item in sorted(work.rglob("*")):
        if item.is_file() and item.name != "AGENTS.md":
            snapshot[item.relative_to(work).as_posix()] = item.read_bytes()
    captured = ArtifactSet.capture(snapshot)
    receipt = {
        "turn": turn_index,
        "inference": summary,
        "workspace_sha256": captured.sha256,
        "files": captured.manifest(),
        "stopped_containers": stopped,
    }
    write_once(turn_area / "receipt.json", encoded(receipt))
    return receipt


def run_reviewed_test(project, test_path, reviewer):
    preflight(MIN_WORKSPACE)
    session_dir = session_root(project)
    work = session_dir / "workspace"
    if test_path.resolve().is_relative_to(NATIVE):
        raise ValueError("Reviewed tests must come from outside native workspaces")
    tests = test_path.read_bytes()
    files = {p.relative_to(work).as_posix(): p.read_bytes()
             for p in sorted(work.rglob("*")) if p.is_file() and p.name != "AGENTS.md"}
    wrapper = ("import sys\nsys.path.insert(0, '/inputs/app')\n"
               f"exec(compile({tests!r}, 'operator-tests.py', 'exec'))\n").encode()
    out_dir = session_dir / "tests" / secrets.token_hex(8)
    with operator_lock():
        proof = run_fixture(files, wrapper, None, f"{project}:native-edit-test", out_dir / "sandbox.log")
    receipt = {
        "project": project,
        "reviewer": reviewer,
        "workspace_sha256": ArtifactSet.capture(files).sha256,
        "tests_sha256": digest(tests),
        "tests": proof,
        "sandbox_user": "1000:1000",
    }
    write_once(out_dir / "receipt.json", encoded(receipt))
    return receipt


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("project")
    prep.add_argument("--reviewer", required=True)
    prep.add_argument("--scope", required=True)
    prep.add_argument("--model", default=TAG)
    edit = sub.add_parser("run-edit")
    edit.add_argument("project")
    edit.add_argument("--prompt", required=True)
    tst = sub.add_parser("run-test")
    tst.add_argument("project")
    tst.add_argument("test", type=Path)
    tst.add_argument("--reviewer", required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        print(json.dumps(prepare_session(args.project, args.reviewer, args.scope, {}, args.model), indent=2))
    elif args.command == "run-edit":
        print(json.dumps(run_edit_turn(args.project, args.prompt), indent=2))
    else:
        print(json.dumps(run_reviewed_test(args.project, args.test, args.reviewer), indent=2))


if __name__ == "__main__":
    main()
