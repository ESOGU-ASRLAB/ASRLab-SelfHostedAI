"""Evidence binding for independent tests."""
import json

from .scaffolding import fingerprint


def inputs_digest(artifact_sha256, dependencies, tests_sha256):
    packet = {"artifact": artifact_sha256, "dependencies": dict(dependencies), "tests": tests_sha256}
    return fingerprint(json.dumps(packet, sort_keys=True, separators=(",", ":")).encode())


def checkpoint_matches(evidence, *, artifact_sha256, dependencies, tests_sha256):
    return evidence.get("exit_code") == 0 and evidence.get("input_sha256") == inputs_digest(
        artifact_sha256, dependencies, tests_sha256)
