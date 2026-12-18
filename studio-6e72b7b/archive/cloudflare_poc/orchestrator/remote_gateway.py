"""Minimally privileged, strictly read-only Cloudflare Access remote gateway for ASRLab Studio.

Listens exclusively on 127.0.0.1:19010 behind Cloudflare Tunnel (`asrlab-casper`).
Validates Cloudflare Access RS256 JWTs against the official team JWKS endpoint,
enforces the approved public hostname, binds secure gateway sessions and CSRF
tokens, rejects all state-changing requests and internal runtime paths, reads
SQLite strictly with `?mode=ro` + `PRAGMA query_only=ON`, never touches
`dashboard.key`, and writes redacted structured JSONL audit logs.
"""
import argparse
from collections import OrderedDict, deque
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import ssl
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic, time
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

import jwt
from jwt.algorithms import RSAAlgorithm

from generators.packages import encoded
from orchestrator.controller import digest
from orchestrator.endurance_monitor import (
    endurance_monitor_payload,
    list_endurance_runs,
    read_final_report,
)
from orchestrator.native_dashboard import (
    ASSETS,
    FILES,
    build_deliverable_zip,
    list_verifications,
    office_state,
    project_artifact,
    read_resources,
    stage_diff,
)
from orchestrator.native_policy import (
    DEFAULT_ROLE_OUTPUT_BUDGETS,
    EXECUTION_MODES,
    model_timeout_policy,
)
from orchestrator.native_profile import RESERVE, ROOT, profile_for
from orchestrator.native_worker import (
    ATTEMPTS,
    MAX_PACKET,
    ORCHESTRATION_MODES,
    PREFIX,
    STAGES,
    STORE,
    imported_bytes,
    model_digests,
)
from orchestrator.runner import TAG

DEFAULT_CONFIG_PATH = ROOT / "configs" / "remote_gateway.json"
LOOPBACK_HOST = "127.0.0.1"
DEFAULT_PORT = 19010
MAX_JWT_BYTES = 8192
MAX_JWKS_BYTES = 262144
KID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
EMAIL_RE = re.compile(r"^[^\s@<>\"']+@[^\s@<>\"']+\.[^\s@<>\"']+$")

VALID_FETCH_SITES = frozenset({"same-origin", "same-site", "cross-site", "none"})
BLOCKED_FETCH_DESTS = frozenset({"iframe", "frame", "embed", "object", "fencedframe"})
STATIC_ASSET_DESTS = {
    "/app.js": frozenset({"script"}),
    "/office.js": frozenset({"script"}),
    "/vendor/star-office/layout.js": frozenset({"script"}),
    "/style.css": frozenset({"style"}),
    "/logo.png": frozenset({"image"}),
}

# Explicit allowlist of read-only remote API routes.
ALLOWED_API_GET_PATHS = frozenset({
    "/health",
    "/api/remote-session",
    "/agents",
    "/status",
    "/api/overview",
    "/api/endurance/runs",
    "/api/endurance",
    "/api/endurance/report",
    "/api/verifications",
    "/api/diff",
    "/api/artifact",
    "/api/file",
    "/api/package",
})

# Explicit deny list of local mutation routes (rejected even on GET).
DENIED_MUTATION_PATHS = frozenset({
    "/api/intake",
    "/api/control",
    "/api/approve",
    "/api/execution-mode",
    "/api/test-spec",
    "/api/role-model",
    "/api/continue",
    "/api/imports",
})

# Explicit deny prefixes for Ollama, OpenClaw, and Docker runtime APIs.
DENIED_INTERNAL_PREFIXES = (
    "/api/tags",
    "/api/ps",
    "/api/generate",
    "/api/chat",
    "/api/embed",
    "/api/embeddings",
    "/api/pull",
    "/api/push",
    "/api/delete",
    "/api/show",
    "/api/create",
    "/api/copy",
    "/api/version",
    "/v1/",
    "/v1",
    "/rpc",
    "/ws",
    "/docker",
    "/containers",
    "/images",
    "/volumes",
    "/networks",
    "/_ping",
)


class GatewayError(Exception):
    def __init__(self, status, reason, message):
        super().__init__(message)
        self.status = int(status)
        self.reason = str(reason)
        self.message = str(message)


@dataclass(frozen=True)
class VerifiedIdentity:
    email: str
    sub: str
    exp: int
    iat: int
    kid: str
    token_type: str


@dataclass
class GatewaySession:
    sid: str
    email: str
    sub: str
    csrf_token: str
    created_at: float
    last_seen: float
    expires_at: float


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sanitize_filename(name, fallback="download.bin"):
    cleaned = SAFE_FILENAME_RE.sub("_", str(name or "").strip()).strip("._")
    return cleaned[:120] if cleaned else fallback


def sanitize_log_str(value, limit=160):
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def load_gateway_config(path=DEFAULT_CONFIG_PATH):
    cfg = json.loads(Path(path).read_bytes())
    bind_host = str(cfg.get("bind_host") or LOOPBACK_HOST).strip()
    if bind_host != LOOPBACK_HOST:
        raise ValueError(f"Remote gateway must bind exclusively to {LOOPBACK_HOST}, got {bind_host!r}")
    port = int(cfg.get("bind_port", DEFAULT_PORT))
    if not (1024 <= port <= 65535):
        raise ValueError("Invalid gateway bind_port")
    if str(cfg.get("mode", "read_only")) != "read_only":
        raise ValueError("Remote gateway currently enforces strict read_only mode")
    cf = cfg.get("cloudflare_access") or {}
    jwks_url = str(cf.get("jwks_url") or "").strip()
    issuer = str(cf.get("expected_issuer") or "").strip()
    audience = str(cf.get("expected_audience") or "").strip()
    if not jwks_url.startswith("https://"):
        raise ValueError("Cloudflare Access JWKS endpoint must use HTTPS")
    if not issuer.startswith("https://") or not audience:
        raise ValueError("Expected issuer and audience must be configured")
    allowed_hosts = [str(h).strip().lower() for h in cfg.get("allowed_hosts") or () if str(h).strip()]
    if not allowed_hosts:
        raise ValueError("At least one approved public hostname is required")
    return cfg


class ReadOnlyWorkflow:
    """Strictly read-only SQLite + artifact reader; cannot mutate DB or hold write locks."""

    def __init__(self, path=STORE):
        self.path = Path(path)

    @contextmanager
    def connection(self):
        if self.path.is_symlink() or not self.path.is_file():
            raise FileNotFoundError("Controller database unavailable")
        uri = f"file:{self.path}?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only = ON")
        try:
            yield db
        finally:
            db.close()

    def role_models(self, project):
        with self.connection() as db:
            rows = db.execute(
                "SELECT role,model,declared_by FROM native_role_models WHERE project=?",
                (project,),
            ).fetchall()
        return {row["role"]: {"model": row["model"], "declared_by": row["declared_by"]} for row in rows}

    def packet(self, project, role, sha):
        if role not in STAGES:
            raise ValueError("Unknown role")
        path = profile_for(project) / "handoffs" / role / "packet.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError("Handoff packet unavailable")
        raw = path.read_bytes()
        if len(raw) > MAX_PACKET or digest(raw) != sha:
            raise ValueError("Handoff SHA-256 differs")
        bundle = json.loads(raw)
        allowed_projects = {project}
        if bundle.get("project") != project:
            with self.connection() as db:
                cur = project
                for _ in range(8):
                    row = db.execute(
                        "SELECT parent_project FROM native_continuations WHERE project=?",
                        (cur,),
                    ).fetchone()
                    if not row:
                        break
                    allowed_projects.add(row["parent_project"])
                    cur = row["parent_project"]
        if bundle.get("project") not in allowed_projects or bundle.get("role") != role:
            raise ValueError("Handoff does not belong to this stage")
        imported_bytes(path.parent / "files", bundle.get("files", {}))
        return bundle


def read_resources_readonly(workflow):
    """Read worker-published resources from SQLite without touching Ollama or spawning subprocesses."""
    fresh = read_resources(workflow)
    if fresh:
        return fresh
    with workflow.connection() as db:
        row = db.execute("SELECT sampled_at,payload FROM native_resources WHERE id=1").fetchone()
    if not row:
        return {}
    resources = json.loads(row["payload"])
    resources["sampled_at"] = row["sampled_at"]
    resources["telemetry_source"] = "worker_stale"
    free = resources.get("disk_free_bytes")
    if isinstance(free, (int, float)):
        resources["disk_reserve_bytes"] = RESERVE
        resources["disk_headroom_bytes"] = free - RESERVE
    return resources


def readonly_overview(workflow, selected, authenticated_email):
    """Build Workspace overview strictly read-only without probing Ollama or exposing staged imports."""
    actors, worker_resources = office_state(workflow, selected, authenticated=True)
    resources = worker_resources or read_resources_readonly(workflow)
    with workflow.connection() as db:
        projects = [dict(row) for row in db.execute("""
            SELECT r.project,p.title,r.model,r.control,r.submitted,r.orchestration_mode,r.execution_mode,
            (SELECT sha256 FROM native_submissions WHERE project=r.project) AS task_sha256,
            (SELECT sha256 FROM native_test_specs WHERE project=r.project) AS test_spec_sha256,
            (SELECT declared_by FROM native_test_specs WHERE project=r.project) AS test_spec_by,
            (SELECT source_label FROM native_test_specs WHERE project=r.project) AS test_spec_label,
            (SELECT origin FROM native_test_specs WHERE project=r.project) AS test_spec_origin
            FROM native_runs r
            JOIN projects p ON p.id=r.project ORDER BY p.rowid DESC LIMIT 100
            """)]
        for proj_item in projects:
            freeze_path = profile_for(proj_item["project"]) / "policy/TEST_SPEC_FREEZE.json"
            if freeze_path.is_file() and not freeze_path.is_symlink():
                with suppress(OSError, ValueError):
                    proj_item["test_spec_freeze"] = json.loads(freeze_path.read_bytes())
            cont_row = db.execute(
                "SELECT parent_project,reviewer,reused_stages_json,resume_stage,at FROM native_continuations WHERE project=?",
                (proj_item["project"],),
            ).fetchone()
            if cont_row:
                proj_item["continuation"] = {
                    "parent_project": cont_row["parent_project"],
                    "reviewer": cont_row["reviewer"],
                    "reused_stages": json.loads(cont_row["reused_stages_json"]),
                    "resume_stage": cont_row["resume_stage"],
                    "at": cont_row["at"],
                }
        raw_jobs = db.execute("""
            SELECT j.id,j.stage,j.status,n.orchestration_mode,n.execution_mode,o.packet_sha256,o.accepted,
            r.reviewer,r.evidence_sha256,
            (SELECT data FROM execution_receipts WHERE job=j.id ORDER BY rowid DESC LIMIT 1) AS last_receipt,
            (SELECT payload FROM native_turn_usage WHERE job=j.id ORDER BY attempt DESC LIMIT 1) AS last_usage,
            (SELECT count(*) FROM job_attempts WHERE job=j.id) AS attempts
            FROM jobs j
            JOIN native_runs n ON n.project=j.project LEFT JOIN native_outputs o ON o.job=j.id
            LEFT JOIN native_reviews r ON r.job=j.id WHERE j.project=? ORDER BY j.rowid
            """, (selected,)).fetchall()
        jobs = []
        human_interventions = []
        for row in raw_jobs:
            item = dict(row)
            receipt = json.loads(item.pop("last_receipt")) if item.get("last_receipt") else {}
            usage = json.loads(item.pop("last_usage")) if item.get("last_usage") else {}
            inference = receipt.get("inference") or usage
            role = item["stage"].removeprefix(PREFIX)
            val_rows = db.execute(
                """SELECT attempt,packet_sha256,decision,approval_source,checks_json,cross_review_json,
                   diagnostics_json,evidence_sha256,at FROM native_validations WHERE job=? ORDER BY id DESC LIMIT 5""",
                (item["id"],),
            ).fetchall()
            validations = []
            for vr in val_rows:
                validations.append({
                    "attempt": vr["attempt"],
                    "packet_sha256": vr["packet_sha256"],
                    "decision": vr["decision"],
                    "approval_source": vr["approval_source"],
                    "checks": json.loads(vr["checks_json"]),
                    "cross_review": json.loads(vr["cross_review_json"]) if vr["cross_review_json"] else None,
                    "diagnostics": json.loads(vr["diagnostics_json"]),
                    "evidence_sha256": vr["evidence_sha256"],
                    "at": vr["at"],
                })
            latest_val = validations[0] if validations else None
            item["validations"] = validations
            item["latest_validation"] = latest_val
            item["max_attempts"] = ATTEMPTS
            item["repair_attempts"] = max(0, (item["attempts"] or 0) - 1)
            item["controller_driven"] = bool(
                (role == "main" and item.get("orchestration_mode") == "deterministic")
                or receipt.get("controller_driven")
                or inference.get("controller_driven")
            )
            item["llm_invoked"] = False if item["controller_driven"] else bool(inference.get("agent_turns", 0))
            if item["controller_driven"]:
                item["approval_source"] = "CONTROLLER_DETERMINISTIC"
            elif item.get("reviewer") == "POLICY_VALIDATED":
                item["approval_source"] = "POLICY_VALIDATED"
            elif item.get("reviewer"):
                item["approval_source"] = f"HUMAN:{item['reviewer']}"
            elif latest_val and latest_val["decision"] == "POLICY_BLOCKED":
                item["approval_source"] = "POLICY_BLOCKED"
            elif item.get("accepted") == 0:
                item["approval_source"] = "PENDING_HUMAN_REVIEW"
            else:
                item["approval_source"] = None
            item["policy_blocked"] = bool(
                item.get("accepted") == 0 and latest_val and latest_val["decision"] == "POLICY_BLOCKED"
            )
            if item.get("accepted") == 0:
                human_interventions.append({
                    "stage": role,
                    "packet_sha256": item.get("packet_sha256"),
                    "reason": "policy_blocked" if item["policy_blocked"] else "human_review_gate",
                    "diagnostics": latest_val["diagnostics"] if latest_val else ["Awaiting operator SHA-256 review"],
                })
            elif latest_val and latest_val["decision"] == "POLICY_BLOCKED" and item["status"] in {"READY", "BLOCKED"}:
                human_interventions.append({
                    "stage": role,
                    "packet_sha256": None,
                    "reason": "policy_blocked",
                    "diagnostics": latest_val["diagnostics"],
                })
            elif item["status"] == "RECONCILIATION_REQUIRED":
                human_interventions.append({
                    "stage": role,
                    "packet_sha256": None,
                    "reason": "reconciliation_required",
                    "diagnostics": [receipt.get("error") or "Uncertain execution requires operator reconciliation"],
                })
            item["last_error"] = receipt.get("error")
            item["execution_strategy"] = receipt.get("execution_strategy") or ("tool_free_local_llm" if usage.get("tool_free") else None)
            item["model_routing"] = receipt.get("model_routing")
            item["effective_model"] = receipt.get("model") or usage.get("model")
            item["agent_turns"] = 0 if item["controller_driven"] else inference.get("agent_turns", 0)
            item["model_requests"] = 0 if item["controller_driven"] else inference.get("model_requests", 0)
            item["completed_model_requests"] = 0 if item["controller_driven"] else inference.get("completed_model_requests", 0)
            item["prompt_tokens"] = 0 if item["controller_driven"] else inference.get("prompt_tokens", 0)
            item["output_tokens"] = 0 if item["controller_driven"] else inference.get("output_tokens", 0)
            item["done_reason"] = None if item["controller_driven"] else inference.get("done_reason")
            item["truncated"] = False if item["controller_driven"] else bool(inference.get("truncated"))
            item["output_token_budget"] = None if item["controller_driven"] else inference.get("output_token_budget")
            item["cloud_fallbacks"] = inference.get("cloud_fallbacks", 0)
            item["duration_seconds"] = inference.get("duration_seconds")
            if role == "developer" and item.get("packet_sha256"):
                item["verifications"] = list_verifications(selected, item["packet_sha256"])
            else:
                item["verifications"] = []
            jobs.append(item)
        events = [dict(row) for row in db.execute("""
            SELECT e.seq, e.at, e.action, e.detail, j.stage FROM workflow_events e JOIN jobs j ON j.id=e.job
            JOIN native_runs n ON n.project=j.project
            WHERE j.project=? ORDER BY seq DESC LIMIT 60
            """, (selected,))]
    active_actor = next((a for a in actors if a["office_state"] in {
        "planning", "reading", "coding", "testing", "reviewing", "packaging", "documenting"
    }), None)
    active_summary = None
    if active_actor:
        active_summary = {
            "role": active_actor["agentId"],
            "name": active_actor["name"],
            "project": active_actor.get("project"),
            "stage": active_actor["stage"],
            "office_state": active_actor["office_state"],
            "office_label": active_actor["office_label"],
            "elapsed_seconds": active_actor.get("elapsed_seconds"),
            "model": active_actor.get("model"),
            "agent_turns": active_actor.get("agent_turns", 0),
            "model_requests": active_actor.get("model_requests", 0),
        }
    edit_session_authorized = bool(selected and (profile_for(selected) / "native_edit_session/AUTHORIZATION.json").is_file())
    return {
        "projects": projects,
        "jobs": jobs,
        "events": events,
        "actors": actors,
        "active_summary": active_summary,
        "resources": resources,
        "models": list(model_digests()),
        "model_timeouts": {tag: model_timeout_policy(tag) for tag in model_digests()},
        "role_output_budgets": {
            r: model_timeout_policy(TAG, r)["output_token_budget"]
            for r in DEFAULT_ROLE_OUTPUT_BUDGETS if r != "default"
        },
        "role_models": workflow.role_models(selected) if selected else {},
        "orchestration_modes": list(ORCHESTRATION_MODES),
        "execution_modes": list(EXECUTION_MODES),
        "human_interventions": human_interventions,
        "imports": [],
        "developer_workflow": {
            "general_mode": "read_only_snapshot_structured_proposal",
            "disposable_native_edit_authorized": edit_session_authorized,
        },
        "read_only_mode": True,
        "remote_gateway": True,
        "authenticated_user": authenticated_email,
    }


def _default_jwks_fetch(jwks_url, timeout):
    if not jwks_url.startswith("https://"):
        raise ValueError("JWKS URL must use HTTPS")
    ctx = ssl.create_default_context()
    if hasattr(ssl, "TLSVersion"):
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    req = Request(
        jwks_url,
        headers={"Accept": "application/json", "User-Agent": "ASRLab-RemoteGateway/1.0"},
        method="GET",
    )
    with urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read(MAX_JWKS_BYTES + 1)
    if len(raw) > MAX_JWKS_BYTES:
        raise ValueError("JWKS payload exceeds safety limit")
    return json.loads(raw.decode("utf-8"))


class JWKSCache:
    """Thread-safe RSA JWKS cache with bounded TTL and cooldown-protected kid rotation refresh."""

    def __init__(self, jwks_url, ttl_seconds=600, cooldown_seconds=30, timeout_seconds=6, fetcher=None):
        self.jwks_url = jwks_url
        self.ttl_seconds = max(30, int(ttl_seconds))
        self.cooldown_seconds = max(1, int(cooldown_seconds))
        self.timeout_seconds = max(1, int(timeout_seconds))
        self._fetcher = fetcher or _default_jwks_fetch
        self._lock = Lock()
        self._keys = {}
        self._fetched_at = 0.0
        self._last_attempt_at = 0.0

    @staticmethod
    def _parse_jwks(payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise ValueError("JWKS payload missing 'keys' list")
        parsed = {}
        for jwk in payload["keys"]:
            if not isinstance(jwk, dict):
                continue
            kid = jwk.get("kid")
            if not isinstance(kid, str) or not KID_RE.fullmatch(kid):
                continue
            if jwk.get("kty") != "RSA":
                continue
            if jwk.get("alg") not in (None, "RS256"):
                continue
            if jwk.get("use") not in (None, "sig"):
                continue
            if not jwk.get("n") or not jwk.get("e"):
                continue
            parsed[kid] = RSAAlgorithm.from_jwk(json.dumps(jwk))
        if not parsed:
            raise ValueError("JWKS contained no usable RS256 public keys")
        return parsed

    def _refresh_locked(self, now):
        self._last_attempt_at = now
        payload = self._fetcher(self.jwks_url, self.timeout_seconds)
        self._keys = self._parse_jwks(payload)
        self._fetched_at = now

    def get_key(self, kid):
        now = monotonic()
        with self._lock:
            cache_fresh = bool(self._keys) and (now - self._fetched_at) < self.ttl_seconds
            if cache_fresh and kid in self._keys:
                return self._keys[kid]
            should_refresh = (not cache_fresh) or (
                kid not in self._keys and (now - self._last_attempt_at) >= self.cooldown_seconds
            )
            if should_refresh:
                try:
                    self._refresh_locked(now)
                except (OSError, URLError, ValueError, KeyError, jwt.PyJWTError) as exc:
                    if not self._keys:
                        raise GatewayError(503, "jwks_unavailable", "Unable to load Access verification keys") from exc
                    # Fail closed if the requested kid is not already cached.
                    if kid not in self._keys:
                        raise GatewayError(503, "jwks_unavailable", "Unable to refresh Access verification keys") from exc
            key = self._keys.get(kid)
            if key is None:
                raise GatewayError(401, "unknown_kid", "Signing key not recognized")
            return key


class CloudflareAccessVerifier:
    """Strict RS256 Cloudflare Access JWT verifier (signature, iss, aud, exp, nbf, iat, type, identity)."""

    def __init__(self, cf_cfg, jwks_cache=None):
        self.expected_issuer = str(cf_cfg["expected_issuer"]).strip()
        self.expected_audience = str(cf_cfg["expected_audience"]).strip()
        self.required_token_type = str(cf_cfg.get("required_token_type", "app")).strip()
        allowed_algs = [str(a).strip() for a in cf_cfg.get("allowed_algorithms") or ("RS256",)]
        if allowed_algs != ["RS256"]:
            raise ValueError("Only RS256 is permitted for Cloudflare Access JWT verification")
        self.allowed_algorithms = allowed_algs
        self.clock_skew_seconds = max(0, min(120, int(cf_cfg.get("clock_skew_seconds", 30))))
        self.require_email = bool(cf_cfg.get("require_email", True))
        self.allowed_emails = frozenset(
            str(e).strip().lower() for e in (cf_cfg.get("allowed_emails") or ()) if str(e).strip()
        )
        self.jwks = jwks_cache or JWKSCache(
            jwks_url=str(cf_cfg["jwks_url"]).strip(),
            ttl_seconds=int(cf_cfg.get("jwks_cache_ttl_seconds", 600)),
            cooldown_seconds=int(cf_cfg.get("jwks_refresh_cooldown_seconds", 30)),
            timeout_seconds=int(cf_cfg.get("jwks_fetch_timeout_seconds", 6)),
        )

    @staticmethod
    def extract_token(headers):
        raw_header = headers.get("Cf-Access-Jwt-Assertion")
        if raw_header is not None:
            header_token = raw_header.strip()
            if not header_token:
                raise GatewayError(401, "missing_jwt", "Cloudflare Access JWT required")
            return header_token
        raw_cookie = headers.get("Cookie") or ""
        if raw_cookie:
            jar = SimpleCookie()
            with suppress(CookieError):
                jar.load(raw_cookie)
            if "CF_Authorization" in jar:
                cookie_token = (jar["CF_Authorization"].value or "").strip()
                if cookie_token:
                    return cookie_token
        raise GatewayError(401, "missing_jwt", "Cloudflare Access JWT required")

    def verify(self, headers, now_epoch=None):
        token = self.extract_token(headers)
        if not token.isascii() or len(token) > MAX_JWT_BYTES or token.count(".") != 2:
            raise GatewayError(401, "malformed_jwt", "Malformed authentication token")
        try:
            unverified_header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise GatewayError(401, "malformed_jwt", "Malformed token header") from exc
        if not isinstance(unverified_header, dict):
            raise GatewayError(401, "malformed_jwt", "Invalid token header")
        alg = unverified_header.get("alg")
        if alg not in self.allowed_algorithms:
            raise GatewayError(401, "disallowed_alg", "Unsupported token signing algorithm")
        kid = unverified_header.get("kid")
        if not isinstance(kid, str) or not KID_RE.fullmatch(kid):
            raise GatewayError(401, "missing_kid", "Invalid token key identifier")

        public_key = self.jwks.get_key(kid)
        now = float(time() if now_epoch is None else now_epoch)

        try:
            claims = jwt.decode(
                token,
                key=public_key,
                algorithms=self.allowed_algorithms,
                audience=self.expected_audience,
                issuer=self.expected_issuer,
                leeway=self.clock_skew_seconds,
                options={
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iat": True,
                    "verify_aud": True,
                    "verify_iss": True,
                    "require": ["exp", "iat", "iss", "aud", "sub"],
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise GatewayError(401, "expired_jwt", "Authentication token expired") from exc
        except jwt.ImmatureSignatureError as exc:
            raise GatewayError(401, "immature_jwt", "Authentication token not yet valid") from exc
        except jwt.InvalidIssuerError as exc:
            raise GatewayError(403, "invalid_issuer", "Token issuer is not authorized") from exc
        except jwt.InvalidAudienceError as exc:
            raise GatewayError(403, "invalid_audience", "Token audience is not authorized") from exc
        except jwt.InvalidSignatureError as exc:
            raise GatewayError(401, "invalid_jwt_signature", "Invalid authentication token signature") from exc
        except jwt.PyJWTError as exc:
            raise GatewayError(401, "invalid_jwt", "Authentication token verification failed") from exc

        # Explicit defense-in-depth claim checks beyond PyJWT defaults.
        if claims.get("iss") != self.expected_issuer:
            raise GatewayError(403, "invalid_issuer", "Token issuer mismatch")
        aud = claims.get("aud")
        aud_ok = (aud == self.expected_audience) or (
            isinstance(aud, list) and self.expected_audience in aud
        )
        if not aud_ok:
            raise GatewayError(403, "invalid_audience", "Token audience mismatch")

        exp = claims.get("exp")
        iat = claims.get("iat")
        nbf = claims.get("nbf")
        if not isinstance(exp, (int, float)) or exp <= (now - self.clock_skew_seconds):
            raise GatewayError(401, "expired_jwt", "Authentication token expired")
        if not isinstance(iat, (int, float)) or iat > (now + self.clock_skew_seconds):
            raise GatewayError(401, "invalid_iat", "Token issued-at timestamp is invalid")
        if nbf is not None and (not isinstance(nbf, (int, float)) or nbf > (now + self.clock_skew_seconds)):
            raise GatewayError(401, "immature_jwt", "Authentication token not yet valid")

        token_type = claims.get("type")
        if token_type != self.required_token_type:
            raise GatewayError(403, "invalid_token_type", "Application user token type required")

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip() or len(sub) > 256:
            raise GatewayError(403, "missing_subject", "Authenticated subject claim required")

        raw_email = claims.get("email")
        email = raw_email.strip().lower() if isinstance(raw_email, str) else ""
        if self.require_email:
            if not email or len(email) > 254 or not EMAIL_RE.fullmatch(email):
                raise GatewayError(403, "missing_email", "Authenticated user email required")
        if self.allowed_emails and email not in self.allowed_emails:
            raise GatewayError(403, "email_not_allowed", "User identity is not allowlisted")

        hdr_email = (headers.get("Cf-Access-Authenticated-User-Email") or "").strip().lower()
        if hdr_email and email and hdr_email != email:
            raise GatewayError(403, "identity_header_mismatch", "Authenticated identity header mismatch")

        return VerifiedIdentity(
            email=email,
            sub=sub.strip(),
            exp=int(exp),
            iat=int(iat),
            kid=kid,
            token_type=str(token_type),
        )


class SessionManager:
    """In-memory, HMAC-signed secure gateway sessions bound to verified Cloudflare Access identity."""

    def __init__(self, cookie_name="asrlab_gw_sid", idle_timeout=1800, max_lifetime=28800, max_sessions=128):
        self.cookie_name = str(cookie_name)
        self.idle_timeout = max(60, int(idle_timeout))
        self.max_lifetime = max(300, int(max_lifetime))
        self.max_sessions = max(8, int(max_sessions))
        self._secret = secrets.token_bytes(32)
        self._lock = Lock()
        self._sessions = OrderedDict()

    def _sign(self, sid):
        sig = hmac.new(self._secret, sid.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{sid}.{sig}"

    def _verify_cookie_value(self, raw_val):
        if not raw_val or "." not in raw_val or len(raw_val) > 200:
            return None
        sid, provided_sig = raw_val.split(".", 1)
        expected = hmac.new(self._secret, sid.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(provided_sig, expected):
            return None
        return sid

    def _extract_sid(self, headers):
        raw_cookie = headers.get("Cookie") or ""
        if not raw_cookie:
            return None
        jar = SimpleCookie()
        with suppress(CookieError):
            jar.load(raw_cookie)
        morsel = jar.get(self.cookie_name)
        if not morsel:
            return None
        return self._verify_cookie_value(morsel.value)

    def _prune_locked(self, now):
        expired = [
            sid for sid, sess in self._sessions.items()
            if now >= sess.expires_at or (now - sess.last_seen) > self.idle_timeout
        ]
        for sid in expired:
            self._sessions.pop(sid, None)
        while len(self._sessions) > self.max_sessions:
            self._sessions.popitem(last=False)

    def resolve_or_create(self, headers, identity):
        now = time()
        incoming_sid = self._extract_sid(headers)
        with self._lock:
            self._prune_locked(now)
            if incoming_sid and incoming_sid in self._sessions:
                sess = self._sessions[incoming_sid]
                if sess.email == identity.email and sess.sub == identity.sub:
                    sess.last_seen = now
                    sess.expires_at = min(sess.expires_at, float(identity.exp))
                    self._sessions.move_to_end(incoming_sid)
                    return sess, None
                # Identity changed: drop old session to prevent session fixation.
                self._sessions.pop(incoming_sid, None)

            sid = secrets.token_urlsafe(24)
            expires_at = min(float(identity.exp), now + self.max_lifetime)
            sess = GatewaySession(
                sid=sid,
                email=identity.email,
                sub=identity.sub,
                csrf_token=secrets.token_urlsafe(32),
                created_at=now,
                last_seen=now,
                expires_at=expires_at,
            )
            self._sessions[sid] = sess
            self._prune_locked(now)
            max_age = max(1, int(expires_at - now))
            set_cookie = (
                f"{self.cookie_name}={self._sign(sid)}; Path=/; "
                f"HttpOnly; Secure; SameSite=Lax; Max-Age={max_age}"
            )
            return sess, set_cookie


class RateLimiter:
    """Bounded sliding-window rate limiter protecting workstation stability."""

    def __init__(self, window_seconds=60, max_requests=180, max_keys=512):
        self.window_seconds = max(1, int(window_seconds))
        self.max_requests = max(1, int(max_requests))
        self.max_keys = max(16, int(max_keys))
        self._lock = Lock()
        self._buckets = OrderedDict()

    def allow(self, key):
        now = monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                while len(self._buckets) >= self.max_keys:
                    self._buckets.popitem(last=False)
                bucket = deque()
                self._buckets[key] = bucket
            else:
                self._buckets.move_to_end(key)
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0


class AuditLogger:
    """Append-only, size-rotated JSONL audit logger with strict credential redaction."""

    def __init__(self, path, max_bytes=5 * 1024 * 1024, backup_count=3):
        self.path = Path(path)
        self.max_bytes = max(65536, int(max_bytes))
        self.backup_count = max(1, int(backup_count))
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with suppress(OSError):
            self.path.parent.chmod(0o700)

    def _rotate_locked(self):
        if not self.path.exists():
            return
        try:
            if self.path.stat().st_size < self.max_bytes:
                return
        except OSError:
            return
        for idx in range(self.backup_count, 0, -1):
            src = self.path if idx == 1 else self.path.with_name(f"{self.path.name}.{idx - 1}")
            dst = self.path.with_name(f"{self.path.name}.{idx}")
            if src.exists():
                with suppress(OSError):
                    src.replace(dst)

    def record(self, *, decision, reason, method, path, status, user_email=None,
               cf_ray=None, client_ip=None, duration_ms=0.0,
               sec_fetch_site=None, sec_fetch_mode=None, sec_fetch_dest=None):
        entry = {
            "timestamp_utc": utc_now_iso(),
            "decision": sanitize_log_str(decision, 24),
            "reason": sanitize_log_str(reason, 64),
            "method": sanitize_log_str(method, 16),
            "path": sanitize_log_str(path, 200),
            "status": int(status),
            "user_email": sanitize_log_str(user_email, 160),
            "cf_ray": sanitize_log_str(cf_ray, 64),
            "client_ip": sanitize_log_str(client_ip, 64),
            "sec_fetch_site": sanitize_log_str(sec_fetch_site, 32),
            "sec_fetch_mode": sanitize_log_str(sec_fetch_mode, 32),
            "sec_fetch_dest": sanitize_log_str(sec_fetch_dest, 32),
            "duration_ms": round(float(duration_ms), 2),
        }
        line = (json.dumps(entry, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
        with self._lock:
            with suppress(OSError):
                self._rotate_locked()
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    os.write(fd, line)
                finally:
                    os.close(fd)


class RemoteGatewayServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class GatewayHandler(BaseHTTPRequestHandler):
    server_version = "ASRLabGateway"
    sys_version = ""

    def setup(self):
        super().setup()
        timeout = float(self.server.limits.get("socket_timeout_seconds", 5))
        self.connection.settimeout(timeout)

    def log_message(self, *_):
        # Never emit default stderr request logs that could leak URLs or headers.
        return

    def _client_ip(self):
        cf_ip = (self.headers.get("CF-Connecting-IP") or "").strip()
        if cf_ip and len(cf_ip) <= 64:
            return cf_ip
        return self.client_address[0] if self.client_address else "unknown"

    def _safe_path(self):
        return urlsplit(self.path).path if isinstance(self.path, str) else "/"

    def _audit(self, started, decision, reason, status, user_email=None):
        self.server.audit.record(
            decision=decision,
            reason=reason,
            method=getattr(self, "command", "UNKNOWN"),
            path=self._safe_path(),
            status=status,
            user_email=user_email,
            cf_ray=self.headers.get("CF-Ray") if self.headers else None,
            client_ip=self._client_ip() if self.headers else None,
            sec_fetch_site=self.headers.get("Sec-Fetch-Site") if self.headers else None,
            sec_fetch_mode=self.headers.get("Sec-Fetch-Mode") if self.headers else None,
            sec_fetch_dest=self.headers.get("Sec-Fetch-Dest") if self.headers else None,
            duration_ms=(monotonic() - started) * 1000.0,
        )

    def _respond(self, status, body, kind="application/json", extra_headers=(), head_only=False):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, private")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("Vary", "Cf-Access-Jwt-Assertion, Cookie, Host")
        self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'",
        )
        for key, value in extra_headers:
            self.send_header(key, value)
        self.end_headers()
        if not head_only and body:
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body)

    def _json(self, status, data, extra_headers=(), head_only=False):
        self._respond(status, encoded(data), "application/json; charset=utf-8", extra_headers, head_only=head_only)

    def _check_request_limits(self):
        lim = self.server.limits
        if len(self.path.encode("utf-8", errors="ignore")) > int(lim.get("max_request_line_bytes", 2048)):
            raise GatewayError(414, "uri_too_long", "Request URI exceeds limit")
        raw_headers = self.headers.items() if self.headers else []
        if len(raw_headers) > int(lim.get("max_headers_count", 64)):
            raise GatewayError(431, "too_many_headers", "Header count exceeds limit")
        total_hdr_bytes = sum(len(k) + len(v) + 4 for k, v in raw_headers)
        if total_hdr_bytes > int(lim.get("max_headers_bytes", 16384)):
            raise GatewayError(431, "headers_too_large", "Header size exceeds limit")
        if self.headers.get("Transfer-Encoding"):
            raise GatewayError(400, "transfer_encoding_rejected", "Transfer-Encoding is not permitted")
        content_len = self.headers.get("Content-Length")
        if content_len is not None:
            try:
                size = int(content_len)
            except ValueError as exc:
                raise GatewayError(400, "invalid_content_length", "Invalid Content-Length header") from exc
            if size < 0 or size > int(lim.get("max_body_bytes", 16384)):
                raise GatewayError(413, "payload_too_large", "Request payload exceeds limit")

    def _referer_origin(self):
        raw_ref = (self.headers.get("Referer") or "").strip()
        if not raw_ref:
            return None
        parsed = urlsplit(raw_ref)
        if not parsed.scheme or not parsed.netloc:
            return ""
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

    def _check_host_and_origin(self, method, path):
        raw_host = (self.headers.get("Host") or "").strip().lower()
        host_clean = raw_host[:-4] if raw_host.endswith(":443") else raw_host
        if host_clean not in self.server.allowed_hosts:
            raise GatewayError(403, "invalid_host", "Approved public hostname required")

        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        sec_fetch_mode = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower()
        sec_fetch_dest = (self.headers.get("Sec-Fetch-Dest") or "").strip().lower()
        origin = (self.headers.get("Origin") or "").strip()

        # Unconditionally block embedded framing (iframes, frames, objects, embeds).
        if sec_fetch_dest in BLOCKED_FETCH_DESTS:
            raise GatewayError(403, "framing_blocked", "Embedded framing is not permitted")

        is_safe_method = method in {"GET", "HEAD"}
        is_entry_document = is_safe_method and path == "/"
        is_top_level_entry_nav = (
            is_entry_document
            and sec_fetch_mode == "navigate"
            and sec_fetch_dest == "document"
        )

        # Validate Fetch Metadata when any Sec-Fetch-* header is supplied by a browser.
        has_fetch_metadata = bool(sec_fetch_site or sec_fetch_mode or sec_fetch_dest)
        if has_fetch_metadata:
            if sec_fetch_site and sec_fetch_site not in VALID_FETCH_SITES:
                raise GatewayError(403, "invalid_fetch_metadata", "Invalid Fetch Metadata header")

            if is_entry_document:
                # Top-level document navigation to `/` is permitted for direct URL loads
                # (`none`), same-origin reloads (`same-origin`), and legitimate external
                # links or Cloudflare Access redirects (`cross-site`, `same-site`) ONLY
                # when `Sec-Fetch-Mode: navigate` and `Sec-Fetch-Dest: document`.
                if sec_fetch_site in {"cross-site", "same-site"}:
                    if not is_top_level_entry_nav:
                        raise GatewayError(403, "cross_site_blocked", "Cross-site request blocked")
                elif sec_fetch_site == "none":
                    if sec_fetch_mode not in {"", "navigate"} or sec_fetch_dest not in {"", "document"}:
                        raise GatewayError(403, "invalid_navigation_metadata", "Invalid document navigation metadata")
                elif sec_fetch_site == "same-origin":
                    if sec_fetch_mode not in {"", "navigate", "same-origin", "cors"} or sec_fetch_dest not in {"", "document", "empty"}:
                        raise GatewayError(403, "invalid_navigation_metadata", "Invalid document navigation metadata")
                else:
                    # Missing Sec-Fetch-Site while other Sec-Fetch-* headers are present.
                    if not is_top_level_entry_nav:
                        raise GatewayError(403, "invalid_fetch_metadata", "Incomplete Fetch Metadata headers")
            elif path == "/favicon.ico" and is_safe_method:
                if sec_fetch_site not in {"same-origin", "none"}:
                    raise GatewayError(403, "cross_site_blocked", "Cross-site request blocked")
                if sec_fetch_dest not in {"", "image"}:
                    raise GatewayError(403, "invalid_fetch_metadata", "Invalid favicon destination")
            elif path in STATIC_ASSET_DESTS and is_safe_method:
                if sec_fetch_site != "same-origin":
                    raise GatewayError(403, "cross_site_blocked", "Cross-site static asset request blocked")
                if sec_fetch_dest and sec_fetch_dest not in STATIC_ASSET_DESTS[path]:
                    raise GatewayError(403, "invalid_fetch_metadata", "Invalid asset destination")
                if sec_fetch_mode not in {"", "no-cors", "same-origin", "cors"}:
                    raise GatewayError(403, "invalid_fetch_metadata", "Invalid asset fetch mode")
            elif path == "/health" and is_safe_method:
                if sec_fetch_site not in {"same-origin", "none"}:
                    raise GatewayError(403, "cross_site_blocked", "Cross-site request blocked")
                if sec_fetch_dest not in {"", "empty", "document"}:
                    raise GatewayError(403, "invalid_fetch_metadata", "Invalid health fetch destination")
            else:
                # Strict same-origin enforcement for all APIs, data routes, and non-GET requests.
                if sec_fetch_site != "same-origin":
                    raise GatewayError(403, "cross_site_blocked", "Cross-site request blocked")
                if is_safe_method:
                    if sec_fetch_mode not in {"", "same-origin", "cors"} or sec_fetch_dest not in {"", "empty"}:
                        raise GatewayError(403, "invalid_api_fetch_metadata", "Same-origin API fetch metadata required")

        # Validate Origin header.
        if origin:
            # Per Fetch spec, cross-origin POST->302 redirect chains (e.g. Cloudflare Access
            # PIN form submit redirecting back to `/`) may send `Origin: null` on the GET `/`.
            if is_top_level_entry_nav and origin in {self.server.allowed_origin, "null"}:
                pass
            elif origin != self.server.allowed_origin:
                raise GatewayError(403, "origin_mismatch", "Request origin not permitted")

        # Defense-in-depth Referer origin check on API / data endpoints (when Referer is sent).
        if path != "/" and path != "/favicon.ico":
            ref_origin = self._referer_origin()
            if ref_origin is not None and ref_origin != self.server.allowed_origin:
                raise GatewayError(403, "referer_mismatch", "Same-origin referer required")

    def _validate_csrf(self, session):
        origin = (self.headers.get("Origin") or "").strip()
        if origin != self.server.allowed_origin:
            raise GatewayError(403, "csrf_origin_required", "Same-origin header required")
        token = (self.headers.get("X-ASRLab-CSRF") or "").strip()
        if not token or not hmac.compare_digest(token, session.csrf_token):
            raise GatewayError(403, "csrf_token_invalid", "Valid CSRF token required")

    def _is_denied_internal(self, path):
        norm = path.rstrip("/") or "/"
        for prefix in DENIED_INTERNAL_PREFIXES:
            p = prefix.rstrip("/")
            if norm == p or norm.startswith(p + "/"):
                return True
        return False

    def _dispatch_request(self, method):
        started = monotonic()
        head_only = method == "HEAD"
        if not self.server.concurrency.acquire(blocking=False):
            self._json(503, {"error": "Gateway busy; retry shortly"}, head_only=head_only)
            self._audit(started, "deny", "concurrency_limit", 503)
            return
        user_email = None
        try:
            self._check_request_limits()
            url = urlsplit(self.path)
            path = url.path
            self._check_host_and_origin(method, path)

            ip_ok, retry_after = self.server.preauth_limiter.allow(self._client_ip())
            if not ip_ok:
                self._json(
                    429,
                    {"error": "Rate limit exceeded"},
                    extra_headers=(("Retry-After", str(retry_after)),),
                    head_only=head_only,
                )
                self._audit(started, "deny", "rate_limited_preauth", 429)
                return

            identity = self.server.verifier.verify(self.headers)
            user_email = identity.email

            user_ok, retry_after = self.server.auth_limiter.allow(user_email)
            if not user_ok:
                self._json(
                    429,
                    {"error": "Rate limit exceeded"},
                    extra_headers=(("Retry-After", str(retry_after)),),
                    head_only=head_only,
                )
                self._audit(started, "deny", "rate_limited_user", 429, user_email=user_email)
                return

            session, set_cookie = self.server.sessions.resolve_or_create(self.headers, identity)
            extra_headers = (("Set-Cookie", set_cookie),) if set_cookie else ()

            if method not in {"GET", "HEAD"}:
                # Enforce strict read-only policy and reject all state-changing HTTP methods.
                # Also validate CSRF presence in audit reason for full visibility.
                csrf_reason = "method_not_allowed"
                try:
                    self._validate_csrf(session)
                except GatewayError as csrf_err:
                    csrf_reason = f"method_not_allowed_{csrf_err.reason}"
                self._json(
                    405,
                    {"error": "Remote gateway is strictly read-only; mutations are disabled"},
                    extra_headers=extra_headers + (("Allow", "GET, HEAD"),),
                    head_only=head_only,
                )
                self._audit(started, "deny", csrf_reason, 405, user_email=user_email)
                return

            if self._is_denied_internal(path):
                self._json(403, {"error": "Internal runtime endpoint forbidden"}, extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "deny", "internal_runtime_blocked", 403, user_email=user_email)
                return

            if path in DENIED_MUTATION_PATHS:
                self._json(403, {"error": "Endpoint not permitted for remote read-only access"}, extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "deny", "mutation_endpoint_blocked", 403, user_email=user_email)
                return

            if path == "/favicon.ico":
                icon_path = (ASSETS / "favicon.ico")
                if icon_path.is_file() and not icon_path.is_symlink():
                    resolved = icon_path.resolve(strict=True)
                    if not resolved.is_relative_to(ASSETS.resolve(strict=True)):
                        raise GatewayError(403, "asset_escape", "Asset unavailable")
                    self._respond(200, resolved.read_bytes(), "image/x-icon", extra_headers=extra_headers, head_only=head_only)
                    self._audit(started, "allow", "ok", 200, user_email=user_email)
                else:
                    self._respond(204, b"", "image/x-icon", extra_headers=extra_headers, head_only=True)
                    self._audit(started, "allow", "ok", 204, user_email=user_email)
                return

            if path in FILES:
                filename, kind = FILES[path]
                asset_path = (ASSETS / filename).resolve(strict=True)
                if not asset_path.is_relative_to(ASSETS.resolve(strict=True)):
                    raise GatewayError(403, "asset_escape", "Asset unavailable")
                ctype = kind + "; charset=utf-8" if kind.startswith("text/") else kind
                self._respond(200, asset_path.read_bytes(), ctype, extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "allow", "ok", 200, user_email=user_email)
                return

            if path not in ALLOWED_API_GET_PATHS:
                self._json(404, {"error": "Endpoint unavailable"}, extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "deny", "not_found", 404, user_email=user_email)
                return

            self._handle_allowed_get(path, url.query, identity, session, extra_headers, head_only, started)
        except GatewayError as err:
            self._json(err.status, {"error": err.message}, head_only=head_only)
            self._audit(started, "deny", err.reason, err.status, user_email=user_email)
        except Exception:
            self._json(500, {"error": "Internal gateway error"}, head_only=head_only)
            self._audit(started, "deny", "internal_error", 500, user_email=user_email)
        finally:
            self.server.concurrency.release()

    def _handle_allowed_get(self, path, query_string, identity, session, extra_headers, head_only, started):
        if path == "/health":
            self._json(
                200,
                {"ok": True, "service": "asrlab-remote-gateway", "mode": "read_only"},
                extra_headers=extra_headers,
                head_only=head_only,
            )
            self._audit(started, "allow", "ok", 200, user_email=identity.email)
            return

        if path == "/api/remote-session":
            self._json(
                200,
                {
                    "authenticated": True,
                    "mode": "read_only",
                    "read_only": True,
                    "user": {"email": identity.email},
                    "csrf_token": session.csrf_token,
                    "session_expires_at": int(session.expires_at),
                },
                extra_headers=extra_headers,
                head_only=head_only,
            )
            self._audit(started, "allow", "ok", 200, user_email=identity.email)
            return

        workflow = self.server.workflow
        if path in {"/agents", "/status"}:
            actors, _ = office_state(workflow, authenticated=True)
            if path == "/agents":
                self._json(200, actors, extra_headers=extra_headers, head_only=head_only)
            else:
                active = next((a for a in actors if a["office_state"] in {
                    "planning", "reading", "coding", "testing", "reviewing", "packaging", "documenting"
                }), actors[0])
                self._json(200, active, extra_headers=extra_headers, head_only=head_only)
            self._audit(started, "allow", "ok", 200, user_email=identity.email)
            return

        args = parse_qs(query_string, keep_blank_values=False, max_num_fields=16)
        try:
            project = args.get("project", [None])[0]
            if project:
                profile_for(project)

            if path == "/api/overview":
                data = readonly_overview(workflow, project, identity.email)
                self._json(200, data, extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "allow", "ok", 200, user_email=identity.email)
                return

            if path == "/api/endurance/runs":
                self._json(
                    200,
                    {"runs": list_endurance_runs(extra_roots=getattr(self.server, "endurance_roots", None))},
                    extra_headers=extra_headers,
                    head_only=head_only,
                )
                self._audit(started, "allow", "ok", 200, user_email=identity.email)
                return

            if path == "/api/endurance":
                req_run_id = args.get("run_id", [None])[0]
                payload = endurance_monitor_payload(
                    run_id=req_run_id or None,
                    read_only_mode=True,
                    extra_roots=getattr(self.server, "endurance_roots", None),
                )
                payload["remote_gateway"] = True
                self._json(200, payload, extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "allow", "ok", 200, user_email=identity.email)
                return

            if path == "/api/endurance/report":
                req_run_id = args.get("run_id", [None])[0]
                fmt = args.get("format", ["md"])[0]
                download = args.get("download", ["0"])[0] == "1"
                try:
                    raw, mime, fname = read_final_report(
                        fmt=fmt,
                        run_id=req_run_id or None,
                        extra_roots=getattr(self.server, "endurance_roots", None),
                    )
                except FileNotFoundError:
                    self._json(404, {"error": "Final endurance report is not yet available"}, extra_headers=extra_headers, head_only=head_only)
                    self._audit(started, "allow", "report_not_ready", 404, user_email=identity.email)
                    return
                safe_name = sanitize_filename(fname, f"endurance-report.{fmt}")
                hdrs = extra_headers + ((("Content-Disposition", f'attachment; filename="{safe_name}"'),) if download else ())
                self._respond(200, raw, mime, extra_headers=hdrs, head_only=head_only)
                self._audit(started, "allow", "ok", 200, user_email=identity.email)
                return

            if path == "/api/verifications":
                if not project:
                    raise ValueError("Project required")
                sha = args["sha256"][0]
                if not SHA256_RE.fullmatch(sha):
                    raise ValueError("Invalid SHA-256 digest")
                self._json(200, {"verifications": list_verifications(project, sha)}, extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "allow", "ok", 200, user_email=identity.email)
                return

            if path == "/api/diff":
                if not project:
                    raise ValueError("Project required")
                role = args["role"][0]
                sha = args["sha256"][0]
                if not SHA256_RE.fullmatch(sha):
                    raise ValueError("Invalid SHA-256 digest")
                self._json(200, stage_diff(workflow, project, role, sha), extra_headers=extra_headers, head_only=head_only)
                self._audit(started, "allow", "ok", 200, user_email=identity.email)
                return

            if path in {"/api/artifact", "/api/file", "/api/package"}:
                if not project:
                    raise ValueError("Project required")
                role = args["role"][0]
                sha = args["sha256"][0]
                if not SHA256_RE.fullmatch(sha):
                    raise ValueError("Invalid SHA-256 digest")
                bundle = project_artifact(workflow, project, role, sha)
                if path == "/api/artifact":
                    self._json(200, bundle, extra_headers=extra_headers, head_only=head_only)
                    self._audit(started, "allow", "ok", 200, user_email=identity.email)
                    return
                if path == "/api/file":
                    name = args["name"][0]
                    entry = bundle["files"][name]
                    max_file = int(self.server.limits.get("max_artifact_file_bytes", 49152))
                    if entry["bytes"] > max_file or name.endswith(".zip"):
                        raise ValueError("Preview supports bounded text artifacts only")
                    folder = profile_for(project) / "handoffs" / role / "files"
                    body = imported_bytes(folder, {name: entry})[name]
                    self._respond(200, body, "text/plain; charset=utf-8", extra_headers=extra_headers, head_only=head_only)
                    self._audit(started, "allow", "ok", 200, user_email=identity.email)
                    return
                body, download_name = build_deliverable_zip(workflow, project, role, sha)
                max_pkg = int(self.server.limits.get("max_package_bytes", 20 * 1024 * 1024))
                if len(body) > max_pkg:
                    raise ValueError("Deliverable package exceeds remote download limit")
                safe_name = sanitize_filename(download_name, "deliverable.zip")
                hdrs = extra_headers + (("Content-Disposition", f'attachment; filename="{safe_name}"'),)
                self._respond(200, body, "application/zip", extra_headers=hdrs, head_only=head_only)
                self._audit(started, "allow", "ok", 200, user_email=identity.email)
                return
        except (ValueError, KeyError, TypeError, OSError):
            self._json(400, {"error": "Invalid request or artifact unavailable"}, extra_headers=extra_headers, head_only=head_only)
            self._audit(started, "deny", "bad_request", 400, user_email=identity.email)

    def do_GET(self):
        self._dispatch_request("GET")

    def do_HEAD(self):
        self._dispatch_request("HEAD")

    def do_POST(self):
        self._dispatch_request("POST")

    def do_PUT(self):
        self._dispatch_request("PUT")

    def do_PATCH(self):
        self._dispatch_request("PATCH")

    def do_DELETE(self):
        self._dispatch_request("DELETE")

    def do_OPTIONS(self):
        self._dispatch_request("OPTIONS")


def create_gateway_server(
    cfg,
    *,
    workflow=None,
    verifier=None,
    audit_logger=None,
    endurance_roots=None,
    bind_port_override=None,
):
    bind_host = str(cfg.get("bind_host", LOOPBACK_HOST))
    if bind_host != LOOPBACK_HOST:
        raise ValueError(f"Gateway must bind exclusively to {LOOPBACK_HOST}")
    bind_port = int(cfg.get("bind_port", DEFAULT_PORT) if bind_port_override is None else bind_port_override)
    limits = dict(cfg.get("limits") or {})
    sess_cfg = dict(cfg.get("session") or {})
    audit_cfg = dict(cfg.get("audit_log") or {})

    server = RemoteGatewayServer((bind_host, bind_port), GatewayHandler)
    server.allowed_hosts = frozenset(str(h).strip().lower() for h in cfg["allowed_hosts"])
    server.allowed_origin = str(cfg["allowed_origin"]).strip()
    server.limits = limits
    server.concurrency = BoundedSemaphore(max(1, int(limits.get("max_concurrent_requests", 24))))
    server.verifier = verifier or CloudflareAccessVerifier(cfg["cloudflare_access"])
    server.sessions = SessionManager(
        cookie_name=sess_cfg.get("cookie_name", "asrlab_gw_sid"),
        idle_timeout=sess_cfg.get("idle_timeout_seconds", 1800),
        max_lifetime=sess_cfg.get("max_lifetime_seconds", 28800),
        max_sessions=sess_cfg.get("max_sessions", 128),
    )
    win = int(limits.get("rate_limit_window_seconds", 60))
    mx = int(limits.get("rate_limit_max_requests", 180))
    server.preauth_limiter = RateLimiter(window_seconds=win, max_requests=mx)
    server.auth_limiter = RateLimiter(window_seconds=win, max_requests=mx)
    server.audit = audit_logger or AuditLogger(
        path=audit_cfg.get("path", "/srv/asrlab-data/qwen4-evaluation/remote-gateway/audit.jsonl"),
        max_bytes=int(audit_cfg.get("max_bytes", 5 * 1024 * 1024)),
        backup_count=int(audit_cfg.get("backup_count", 3)),
    )
    server.workflow = workflow or ReadOnlyWorkflow()
    server.endurance_roots = endurance_roots
    return server


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to remote_gateway.json")
    parser.add_argument("--port", type=int, default=None, help="Optional loopback port override")
    args = parser.parse_args()
    cfg = load_gateway_config(args.config)
    with create_gateway_server(cfg, bind_port_override=args.port) as server:
        signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        signal.signal(signal.SIGINT, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        server.serve_forever()


if __name__ == "__main__":
    main()
