#!/usr/bin/env python3
"""Verify the eight effective role policies without serving or invoking a model."""
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PROFILE = Path.home() / ".local/share/asrlab-openclaw/sdlc"
CLI = [str(ROOT / "scripts/09_configure_sandbox.sh"), "--cli", str(PROFILE)]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def verify():
    roles = json.loads((ROOT / "contracts/roles.json").read_text())
    config = json.loads((PROFILE / "openclaw.json").read_text())
    defaults = config["agents"]["defaults"]
    docker = defaults["sandbox"]["docker"]
    check(docker["network"] == "none" and docker["readOnlyRoot"] and docker["capDrop"] == ["ALL"],
          "Unsafe Docker defaults")
    check(config["tools"]["exec"] == {"host": "sandbox", "security": "deny"}, "Exec must fail closed")
    check(config["agents"]["defaults"]["maxConcurrent"] == 1, "Unexpected agent concurrency")
    valid = subprocess.run([*CLI, "config", "validate"], check=True, capture_output=True, text=True)
    results = {}
    workspaces = set()
    for role, spec in roles.items():
        entry = config["agents"]["entries"][role]
        check(entry["model"] == defaults["model"], f"{role}: unexpected model")
        workspace = PROFILE / role / "work"
        for name in ("AGENTS.md", "IDENTITY.md", "SOUL.md", "USER.md"):
            check((workspace / name).read_bytes() == (ROOT / "agents" / role / name).read_bytes(),
                  f"{role}: instruction file differs")
        result = subprocess.run([*CLI, "sandbox", "explain", "--agent", role, "--json"],
                                check=True, capture_output=True, text=True)
        effective = json.loads(result.stdout)
        sandbox = effective["sandbox"]
        check(effective["agentId"] == role and sandbox["mode"] == "all" and sandbox["scope"] == "agent"
              and sandbox["backend"] == "docker" and sandbox["sessionIsSandboxed"]
              and sandbox["workspaceAccess"] == "none" and not effective["elevated"]["allowedByConfig"],
              f"{role}: unsafe effective sandbox policy")
        check(sandbox["tools"]["allow"] == spec["tools"], f"{role}: unexpected tool allowlist")
        workspace_root = sandbox["effectiveHostWorkspaceRoot"]
        check(workspace_root not in workspaces, f"{role}: shared sandbox")
        workspaces.add(workspace_root)
        mounts = {(row["containerRoot"], row["hostRoot"], row["writable"]) for row in sandbox["workspaceMounts"]}
        check(mounts == {("/workspace", workspace_root, True),
                         ("/workspace/input", str(workspace / "input"), False),
                         ("/workspace/output", str(workspace / "output"), True)}, f"{role}: unexpected mounts")
        results[role] = {"sandbox": sandbox, "elevated": False, "exit_code": result.returncode}
    return {"config_validation_exit_code": valid.returncode, "roles": results}


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
