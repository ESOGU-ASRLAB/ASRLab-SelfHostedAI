"""Immutable, checksum-addressed handoffs for isolated runner tasks."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from generators.packages import encoded
from orchestrator.controller import digest


def safe_path(name):
    path = PurePosixPath(name)
    if (str(path) != name or path.is_absolute() or not path.parts or
            any(part in (".", "..") or part.startswith(".") or
                not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part) for part in path.parts)):
        raise ValueError(f"Unsafe artifact path: {name}")
    filenames = {"docker.sock", "credentials", "credentials.json", "id_rsa", "id_ed25519"}
    if path.name.lower() in filenames or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
        raise ValueError(f"Reserved credential or socket path: {name}")
    return name


@dataclass(frozen=True)
class ArtifactSet:
    files: tuple

    @classmethod
    def capture(cls, mapping):
        records = tuple(sorted((safe_path(name), bytes(raw)) for name, raw in mapping.items()))
        if not records:
            raise ValueError("At least one artifact is required")
        return cls(records)

    def __post_init__(self):
        names = set()
        for name, raw in self.files:
            if safe_path(name) in names or type(raw) is not bytes:
                raise ValueError("Artifact files require unique paths and immutable bytes")
            names.add(name)
        if not self.files or tuple(sorted(self.files)) != self.files:
            raise ValueError("Artifact files must be sorted and nonempty")

    def manifest(self):
        return {name: {"bytes": len(raw), "sha256": digest(raw)} for name, raw in self.files}

    @property
    def sha256(self):
        return digest(encoded(self.manifest()))

    def require(self, expected):
        if self.sha256 != expected:
            raise ValueError("Artifact handoff SHA-256 differs")
