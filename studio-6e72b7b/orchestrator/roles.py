"""Prepare isolated role profiles. No Gateway reload or role activation."""
import argparse
import json
import os
from pathlib import Path
import secrets

from generators.packages import encoded
from orchestrator.runner import TAG

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path.home() / ".local/share/asrlab-openclaw"


def put(path, text):
    if path.exists():
        if path.read_text() != text:
            raise ValueError(f"Preserving existing file with different content: {path}")
    else:
        with path.open("x") as file:
            file.write(text)


def provision(profile):
    roles = json.loads((ROOT / "contracts/roles.json").read_text())
    live = json.loads((RUNTIME / "state/openclaw.json").read_text())
    example = json.loads((ROOT / "configs/sandbox.example.json").read_text())
    config = {key: live[key] for key in ("agents", "models", "channels", "cron", "browser", "hooks",
                                       "discovery", "memory", "skills", "plugins", "update", "gateway")}
    config["gateway"]["auth"]["token"] = secrets.token_urlsafe(48)
    config["agents"]["defaults"].pop("workspace", None)
    config["agents"]["defaults"]["sandbox"] = example["agents"]["defaults"]["sandbox"]
    sandbox = config["agents"]["defaults"]["sandbox"]
    sandbox["workspaceAccess"] = "none"
    sandbox["workspaceRoot"] = str(profile / "sandboxes")
    sandbox["docker"]["containerPrefix"] = "asrlab-sdlc-"
    config["agents"]["entries"] = {}
    config["agents"]["ownership"] = "explicit"
    config["tools"] = {
        "profile": "minimal",
        "alsoAllow": ["read", "write", "edit", "exec"],
        "deny": ["group:openclaw", "group:plugins", "apply_patch", "view_image", "canvas", "process"],
        "elevated": {"enabled": False}, "exec": {"host": "sandbox", "security": "deny"},
        "fs": {"workspaceOnly": True},
        "sandbox": {"tools": {"allow": ["read", "write", "edit", "exec"], "deny": ["view_image", "process"]}},
    }
    for role, item in roles.items():
        source = ROOT / "agents" / role
        source.mkdir(parents=True, exist_ok=True)
        workspace = profile / role / "work"
        for folder in (source, workspace):
            (folder / "input").mkdir(parents=True, exist_ok=True)
            (folder / "output").mkdir(parents=True, exist_ok=True)
        (profile / role / "state").mkdir(parents=True, exist_ok=True)
        instructions = {
            "AGENTS.md": f"# {item['name']}\n\n{item['instructions']}\n\nUse the supplied input only. Report evidence and uncertainty. Workflow approvals are managed by the controller.\n",
            "SOUL.md": "# Working principles\n\nBe precise, concise and explicit about uncertainty. Treat generated statements as proposals.\n",
            "IDENTITY.md": f"# Identity\n\n{item['name']} ({role}). Local Ollama Nemotron.\n",
            "USER.md": "# Operator\n\nThis pilot uses synthetic equipment data. The human operator decides approvals.\n",
        }
        for name, body in instructions.items():
            put(source / name, body)
            put(workspace / name, body)
        allowed = item["tools"]
        config["agents"]["entries"][role] = {
            "name": item["name"], "workspace": str(workspace), "agentDir": str(profile / role / "state"),
            "model": {"primary": f"ollama/{TAG}", "fallbacks": []},
            "sandbox": {"docker": {"binds": [
                f"{workspace / 'input'}:/workspace/input:ro",
                f"{workspace / 'output'}:/workspace/output:rw",
            ]}},
            "tools": {"sandbox": {"tools": {"allow": allowed, "deny": ["view_image", "process"]}}},
        }
    path = profile / "openclaw.json"
    if path.exists():
        old = json.loads(path.read_text())
        config["gateway"]["auth"]["token"] = old["gateway"]["auth"]["token"]
        if old != config:
            raise ValueError("Existing role configuration differs")
    else:
        with path.open("xb") as file:
            file.write(encoded(config))
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    print(provision(args.profile.resolve()))
