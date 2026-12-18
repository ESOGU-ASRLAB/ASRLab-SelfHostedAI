"""Read-only validation of proposed role routing and exact receipt identity."""
import re

ROLES = {"main", "requirements", "architect", "developer", "qa", "security", "devops", "documentation"}
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
TAG = re.compile(r"[a-z0-9._-]+:[a-z0-9._-]+\Z", re.IGNORECASE)


def validate_routing(config):
    if (config["provider"],config["base_url"],config["max_concurrent_jobs"],config["fallbacks"],config["activation"]) != (
            "ollama","http://127.0.0.1:11434",1,[],"example_only"):
        raise ValueError("Expected a local-only single-job routing example")
    if set(config["roles"]) != ROLES:
        raise ValueError("The role roster is incomplete")
    for name, entry in config["roles"].items():
        model, sha = entry["model"],entry["digest"]
        if entry["status"] == "pending_independent_evaluation":
            if model is not None or sha is not None:
                raise ValueError("Pending roles must remain unassigned")
        elif (entry["status"] not in {"retain","pending_live_validation"} or not isinstance(model,str) or
              not TAG.fullmatch(model) or model.endswith("-cloud") or model.endswith(":cloud")
              or not isinstance(sha,str) or not SHA256.fullmatch(sha)):
            raise ValueError(f"Role {name} must be pinned to a local model and digest")
    return config


def verify_model(requested, provider, effective, loaded, digest):
    if not SHA256.fullmatch(digest) or (provider,effective)!=("ollama",requested) or len(loaded)!=1:
        raise ValueError("Cannot verify one exact local model")
    row=loaded[0]
    if (row.get("name"),row.get("digest"))!=(requested,digest):
        raise ValueError("Effective Ollama identity differs from the requested model")
    return row
