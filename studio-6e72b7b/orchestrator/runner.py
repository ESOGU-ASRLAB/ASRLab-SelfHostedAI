"""Linux OpenClaw transport with strict response and provenance checks."""
import json
from pathlib import Path
import re
import subprocess
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from validators.structured import parse

ROOT = Path(__file__).resolve().parents[1]
TAG = "nemotron-3.5-lightning:30b-a3b-q4_K_M"
DIGEST = "e7a64ff15fb174c42b4f463e5c888c4f2c7b9cabf9e8d65a1c0874405426c1b2"
HTTP = build_opener(ProxyHandler({}))


class Uncertain(RuntimeError):
    pass


def ollama_runtime():
    with HTTP.open("http://127.0.0.1:11434/api/ps", timeout=8) as reply:
        row, = json.load(reply)["models"]
    if row["name"] != TAG or row["digest"] != DIGEST or row["context_length"] != 16384:
        raise Uncertain("Runtime model or context differs from the pinned route")
    return {"digest": row["digest"], "context": row["context_length"]}


def validate_receipt(result):
    if result.get("ok") is not True or result.get("transport") != "gateway":
        raise Uncertain("Gateway did not provide a terminal success envelope")
    if (result.get("provider"), result.get("model"), result.get("attempts")) != ("ollama", TAG, []):
        raise Uncertain("Unexpected model, provider or fallback attempts")
    if not result.get("outputs") or any(set(row) - {"text", "mediaUrl"} or row.get("mediaUrl")
                                        or type(row.get("text")) is not str for row in result["outputs"]):
        raise Uncertain("Unexpected output or attached media")
    usage = result.get("lastCallUsage", {}).get("contextUsage", {})
    if type(usage.get("promptTokens")) is not int or type(usage.get("totalTokens")) is not int:
        raise Uncertain("The Gateway did not report token usage")
    if usage["promptTokens"] + 2048 > 16384 or usage["totalTokens"] > 16384:
        raise Uncertain("The reported context was over budget")
    return "".join(row["text"] for row in result["outputs"])


def invoke(prompt_path, attempt_directory):
    prompt = Path(prompt_path).read_bytes()
    if not prompt or len(prompt) > 8000:
        raise ValueError("Batch input exceeds the 8,000-byte conservative prompt cap")
    command = [str(ROOT / "scripts/06_configure_openclaw.sh"), "--cli", "infer", "model", "run",
               "--gateway", "--thinking", "off", "--prompt-stdin", "--json"]
    try:
        result = subprocess.run(command, input=prompt, capture_output=True, timeout=315)
    except subprocess.TimeoutExpired as error:
        (attempt_directory / "stdout.partial").write_bytes(error.stdout or b"")
        raise Uncertain("Gateway timeout. The controller requires reconciliation.") from error
    (attempt_directory / "gateway.stdout.json").write_bytes(result.stdout)
    if result.returncode:
        # Stderr can include provider diagnostics. Keep only a receipt code in the reportable path.
        raise Uncertain(f"Gateway client exited {result.returncode}")
    try:
        body = parse(result.stdout.decode("utf-8"))
        response = validate_receipt(body)
        runtime = ollama_runtime()
    except (OSError, TypeError, ValueError, KeyError, Uncertain) as error:
        raise Uncertain(str(error)) from error
    return response, {
        "invocation_id": uuid4().hex, "provider": "ollama", "model": TAG, "transport": "gateway",
        "execution": "terminal CLI exit 0 and successful raw Gateway envelope", "fallback_attempts": [],
        "tool_scope": "raw inference has no agent tools", "actual_runtime": runtime,
        "usage": body["lastCallUsage"]["contextUsage"],
    }
