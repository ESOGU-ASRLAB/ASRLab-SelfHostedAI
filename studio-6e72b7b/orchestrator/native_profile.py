"""Build project-scoped native OpenClaw profiles from existing ASRLab contracts."""
import argparse
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
from shutil import disk_usage
import subprocess

from generators.packages import encoded, write_once
from orchestrator.pilot import ROOT, STATE
from orchestrator.pilot_sandbox import IMAGE, RUNTIME as DOCKER
from orchestrator.runner import TAG

OPENCLAW = Path.home() / ".local/share/asrlab-openclaw"
NATIVE = STATE / "native_openclaw"
RESERVE = 15 * 1024**3
PROJECT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,45}")


def read(path):
    return json.loads(path.read_bytes())


def role_specs():
    return read(ROOT / "contracts/roles.json")


def profile_for(project):
    if not PROJECT_ID.fullmatch(project):
        raise ValueError("Expected a simple local project identifier")
    profile = NATIVE / project
    if profile.resolve() != profile:
        raise ValueError("Project profile cannot traverse symlinks")
    return profile


def preflight(increment=32 * 1024**2):
    if disk_usage(ROOT).free < RESERVE + increment:
        raise ValueError("Internal disk cannot preserve the 15 GiB reserve for this native agent step")


def config(profile, mode, role=None):
    result = read(ROOT / "configs/openclaw.example.json")
    result["gateway"]["auth"]["token"] = (profile / "gateway-token").read_text().strip()
    ollama = result["models"]["providers"]["ollama"]
    primary = ollama["models"][0]
    primary["reasoning"] = False
    model_tags = [item["tag"] for item in read(ROOT / "configs/model_candidates.json")["candidates"].values()]
    ollama["models"].extend({**deepcopy(primary), "id": tag, "name": tag} for tag in model_tags)
    defaults = result["agents"]["defaults"]
    defaults.pop("workspace")
    defaults.update(maxConcurrent=1, timeoutSeconds=160, skipBootstrap=False,
                    models={f"ollama/{tag}": {} for tag in (TAG, *model_tags)})
    sandbox = read(ROOT / "configs/sandbox.example.json")["agents"]["defaults"]["sandbox"]
    sandbox.update(workspaceAccess="rw", workspaceRoot=str(profile / "sandboxes"))
    if mode == "test":
        sandbox.update(scope="session", workspaceRoot=str(profile / "test-sandboxes"))
    sandbox["docker"].update(image=IMAGE, containerPrefix=f"asrlab-native-{profile.name}-")
    defaults["sandbox"] = sandbox
    entries = {}
    allowed = ["read", "exec"] if mode == "test" else ["read", "write", "edit"]
    denied = ["apply_patch", "view_image", "process"]
    for key, spec in role_specs().items():
        tools = [tool for tool in spec["tools"] if tool in allowed]
        access = "rw"
        # Testing is a separate session. It mounts the reviewed source read-only.
        if mode == "test":
            tools = ["read", "exec"] if key == role and "exec" in spec["tools"] else ["read"]
            access = "ro"
        entries[key] = {
            "name": spec["name"], "workspace": str(profile / "workspaces" / key),
            "agentDir": str(profile / "agent-state" / key),
            "model": {"primary": f"ollama/{TAG}", "fallbacks": []},
            "sandbox": {"workspaceAccess": access},
            "tools": {"allow": tools, "sandbox": {"tools": {"allow": tools, "deny": denied}}},
        }
    result["agents"].update(entries=entries, ownership="explicit")
    result["tools"] = {
        "allow": allowed, "deny": [*denied, "group:openclaw"], "elevated": {"enabled": False},
        "codeMode": False,
        "exec": {"host": "sandbox", "security": "full" if mode == "test" else "deny",
                 "ask": "off", "timeoutSeconds": 20, "notifyOnExit": False, "applyPatch": {"enabled": False}},
        "fs": {"workspaceOnly": True},
    }
    return result


def bootstrap(project, *, synthetic=False):
    preflight()
    profile = profile_for(project)
    profile.mkdir(parents=True, mode=0o700)
    (profile / "cli-home").mkdir(mode=0o700)
    write_once(profile / "gateway-token", (secrets.token_urlsafe(48) + "\n").encode())
    for key, spec in role_specs().items():
        work = profile / "workspaces" / key
        # The container's non-root subordinate UID can write inside this private parent.
        work.mkdir(parents=True, mode=0o700)
        work.chmod(0o777)
        instruction = (f"# {spec['name']}\n\n"
                       "Work only on the current approved project inputs. Keep proposals and handoffs inside this workspace. "
                       "Report concrete evidence and uncertainty. The controller owns approvals and independent verification.\n"
                       "Security work is limited to defensive review of the supplied local project. "
                       "Do not use network services, access host data, or execute on the host.\n")
        write_once(work / "AGENTS.md", instruction.encode())
        (work / "AGENTS.md").chmod(0o444)
        if synthetic and key == "developer":
            task = ("# Duration utility\n\n"
                    "Implement a Python module duration.py. Its public function total_minutes(intervals) receives a "
                    "list of (start, end) integer-minute pairs within a day. Return the sum of durations. "
                    "An empty list returns 0. A reversed interval raises ValueError. Zero length is allowed.\n")
            write_once(work / "README.md", task.encode())
            (work / "README.md").chmod(0o666)
    for mode, role in (("edit", None), ("test", "developer")):
        write_once(profile / f"{mode}.json", encoded(config(profile, mode, role)))
    return profile


def cli(profile, mode, *args, timeout=25, input_bytes=None, child_umask=-1):
    policy = profile / f"{mode}.json"
    if mode == "test" and (profile / "test-separated.json").is_file():
        policy = profile / "test-separated.json"
    env = {
        "HOME": str(profile / "cli-home"), "PATH": f"{DOCKER}/bin:{OPENCLAW}/node/bin:/usr/bin:/bin",
        "OPENCLAW_CONFIG_PATH": str(policy), "OPENCLAW_STATE_DIR": str(profile / "openclaw-state"),
        "OPENCLAW_DISABLE_BONJOUR": "1", "DOCKER_CONFIG": str(DOCKER / "cli"),
        "DOCKER_HOST": f"unix:///run/user/{os.getuid()}/asrlab-docker/docker.sock",
        "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", "TZ": "Europe/Istanbul",
    }
    command = [str(OPENCLAW / "app/bin/openclaw"), *args]
    return subprocess.run(command, env=env, input=input_bytes, capture_output=True, timeout=timeout, umask=child_umask)


def explain(profile, mode, key):
    reply = cli(profile, mode, "sandbox", "explain", "--agent", key, "--json")
    if reply.returncode:
        raise ValueError(f"Sandbox inspection failed for {key}")
    result = json.loads(reply.stdout)
    box = result["sandbox"]
    wanted = next(spec["tools"] for agent_id, spec in role_specs().items() if agent_id == key)
    expected = [x for x in wanted if x != "exec"] if mode == "edit" else (
        ["read", "exec"] if key == "developer" else ["read"])
    if (box["mode"] != "all" or box["backend"] != "docker" or not box["sessionIsSandboxed"]
            or box["workspaceAccess"] != ("rw" if mode == "edit" else "ro")
            or set(box["tools"]["allow"]) != set(expected)
            or not {"apply_patch", "view_image", "process"} <= set(box["tools"]["deny"])
            or result["elevated"]["allowedByConfig"] is not False):
        raise ValueError(f"Sandbox tools or access differ for {key}")
    return {"agent": key, "mode": mode, "backend": box["backend"], "workspace_access": box["workspaceAccess"],
            "tools": box["tools"]["allow"], "elevated": False}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "verify"))
    parser.add_argument("project")
    args = parser.parse_args()
    preflight()
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        profile = bootstrap(args.project, synthetic=args.project == "duration-pilot") if args.command == "prepare" else profile_for(args.project)
        for mode in ("edit", "test"):
            if cli(profile, mode, "config", "validate").returncode:
                raise ValueError(f"The installed CLI rejected {mode} profile")
        report = [explain(profile, "edit", key) for key in role_specs()]
        report.append(explain(profile, "test", "developer"))
        path = profile / "POLICY_VERIFICATION.json"
        if not path.exists():
            write_once(path, encoded(report))
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
