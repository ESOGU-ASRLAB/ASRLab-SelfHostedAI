"""Security and functional tests for ASRLab Studio Cloudflare Access remote gateway."""
from copy import deepcopy
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Thread
from time import time
import unittest

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from jwt.algorithms import RSAAlgorithm

from orchestrator.native_worker import Workflow
from archive.cloudflare_poc.orchestrator.remote_gateway import (
    AuditLogger,
    CloudflareAccessVerifier,
    JWKSCache,
    ReadOnlyWorkflow,
    create_gateway_server,
    load_gateway_config,
)


def _generate_rsa_pair(kid):
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    jwk["kid"] = kid
    jwk["alg"] = "RS256"
    jwk["use"] = "sig"
    return priv, jwk


EXAMPLE_HOST = "studio.example.com"
EXAMPLE_ORIGIN = f"https://{EXAMPLE_HOST}"
EXAMPLE_ISSUER = "https://example-team.cloudflareaccess.com"
EXAMPLE_JWKS = f"{EXAMPLE_ISSUER}/cdn-cgi/access/certs"
EXAMPLE_AUD = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def _build_base_config(audit_path, **overrides):
    cfg = {
        "bind_host": "127.0.0.1",
        "bind_port": 0,
        "allowed_hosts": [EXAMPLE_HOST],
        "allowed_origin": EXAMPLE_ORIGIN,
        "cloudflare_access": {
            "team_domain": EXAMPLE_ISSUER,
            "jwks_url": EXAMPLE_JWKS,
            "expected_issuer": EXAMPLE_ISSUER,
            "expected_audience": EXAMPLE_AUD,
            "required_token_type": "app",
            "allowed_algorithms": ["RS256"],
            "clock_skew_seconds": 30,
            "jwks_cache_ttl_seconds": 600,
            "jwks_refresh_cooldown_seconds": 1,
            "jwks_fetch_timeout_seconds": 3,
            "require_email": True,
            "allowed_emails": [],
        },
        "mode": "read_only",
        "session": {
            "cookie_name": "asrlab_gw_sid",
            "idle_timeout_seconds": 1800,
            "max_lifetime_seconds": 28800,
            "max_sessions": 32,
        },
        "limits": {
            "max_request_line_bytes": 2048,
            "max_headers_count": 64,
            "max_headers_bytes": 16384,
            "max_body_bytes": 4096,
            "max_artifact_file_bytes": 49152,
            "max_package_bytes": 20971520,
            "max_concurrent_requests": 12,
            "socket_timeout_seconds": 5,
            "rate_limit_window_seconds": 60,
            "rate_limit_max_requests": 120,
        },
        "audit_log": {
            "path": str(audit_path),
            "max_bytes": 262144,
            "backup_count": 2,
        },
    }
    for k, v in overrides.items():
        cfg[k] = v
    return cfg


class RemoteGatewayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "controller.db"
        # Initialize empty valid controller schema, then open strictly read-only.
        Workflow(self.db_path)
        self.ro_workflow = ReadOnlyWorkflow(self.db_path)

        # Create a minimal synthetic endurance directory for read-only Endurance tests.
        self.end_root = self.root / "endurance"
        run_dir = self.end_root / "endurance-test-01"
        run_dir.mkdir(parents=True)
        (run_dir / "SUMMARY.json").write_text(json.dumps({
            "run_id": "endurance-test-01",
            "status": "RUNNING",
            "started_at_utc": "2026-12-04T15:00:00Z",
            "expected_end_utc": "2026-12-05T15:00:00Z",
            "updated_at_utc": "2026-12-04T16:00:00Z",
            "planned_hours": 24,
            "interval_seconds": 60,
            "primary_model": "qwen4:35b-a3b-q4_K_M",
            "authorized_by": "BKANBER",
            "samples_recorded": 1,
        }), encoding="utf-8")
        (run_dir / "FINAL_REPORT.md").write_text("# Synthetic Final Report\nOK\n", encoding="utf-8")

        self.priv1, self.jwk1 = _generate_rsa_pair("kid-primary-1")
        self.priv2, self.jwk2 = _generate_rsa_pair("kid-rotated-2")
        self.attacker_priv, _ = _generate_rsa_pair("kid-primary-1")

        self.jwks_keys = [self.jwk1]
        self.jwks_fetch_count = 0

        def fake_fetch(_url, _timeout):
            self.jwks_fetch_count += 1
            return {"keys": list(self.jwks_keys)}

        self.audit_path = self.root / "audit.jsonl"
        self.cfg = _build_base_config(self.audit_path)
        self.jwks_cache = JWKSCache(
            jwks_url=self.cfg["cloudflare_access"]["jwks_url"],
            ttl_seconds=600,
            cooldown_seconds=1,
            timeout_seconds=3,
            fetcher=fake_fetch,
        )
        self.verifier = CloudflareAccessVerifier(self.cfg["cloudflare_access"], jwks_cache=self.jwks_cache)
        self.server = create_gateway_server(
            self.cfg,
            workflow=self.ro_workflow,
            verifier=self.verifier,
            audit_logger=AuditLogger(self.audit_path),
            endurance_roots=(self.end_root,),
            bind_port_override=0,
        )
        self.port = self.server.server_address[1]
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _sign_jwt(self, priv=None, kid="kid-primary-1", alg="RS256", **claim_overrides):
        now = int(time())
        claims = {
            "iss": EXAMPLE_ISSUER,
            "aud": [EXAMPLE_AUD],
            "sub": "user-sub-001",
            "email": "operator@example.com",
            "type": "app",
            "iat": now - 10,
            "nbf": now - 10,
            "exp": now + 3600,
        }
        claims.update(claim_overrides)
        for k in list(claims.keys()):
            if claims[k] is None:
                claims.pop(k)
        return jwt.encode(claims, priv or self.priv1, algorithm=alg, headers={"kid": kid})

    def _request(self, method, path, headers=None, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            hdrs = {"Host": EXAMPLE_HOST}
            if headers:
                hdrs.update(headers)
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def test_production_config_loads_and_enforces_loopback(self):
        example_cfg_path = Path(__file__).resolve().parent.parent / "configs" / "remote_gateway.example.json"
        prod = load_gateway_config(example_cfg_path)
        self.assertEqual(prod["bind_host"], "127.0.0.1")
        self.assertEqual(prod["bind_port"], 19010)
        self.assertEqual(prod["allowed_hosts"], [EXAMPLE_HOST])
        self.assertEqual(prod["mode"], "read_only")

        bad_path = self.root / "bad.json"
        bad = deepcopy(prod)
        bad["bind_host"] = "0.0.0.0"
        bad_path.write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_gateway_config(bad_path)

    def test_readonly_workflow_forbids_sqlite_writes(self):
        with self.ro_workflow.connection() as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("INSERT INTO projects VALUES('x','y')")

    def test_host_and_origin_enforcement(self):
        token = self._sign_jwt()
        status, _, _ = self._request("GET", "/health", headers={"Host": "127.0.0.1:19010", "Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 403)
        status, _, _ = self._request("GET", "/health", headers={"Host": "evil.example", "Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 403)
        status, _, _ = self._request("GET", "/health", headers={"Host": f"{EXAMPLE_HOST}:443", "Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 200)
        status, _, _ = self._request("GET", "/api/overview", headers={"Sec-Fetch-Site": "cross-site", "Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 403)
        status, _, _ = self._request("GET", "/api/overview", headers={"Origin": "https://evil.example", "Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 403)

    def test_missing_jwt_rejected_everywhere(self):
        for path in ("/", "/health", "/api/remote-session", "/agents", "/status", "/api/overview", "/api/endurance"):
            status, _, _ = self._request("GET", path)
            self.assertEqual(status, 401, f"Expected 401 for {path}")

    def test_forged_and_malformed_jwts_rejected(self):
        forged = self._sign_jwt(priv=self.attacker_priv, kid="kid-primary-1")
        status, _, _ = self._request("GET", "/api/overview", headers={"Cf-Access-Jwt-Assertion": forged})
        self.assertEqual(status, 401)

        # alg=none forgery
        none_tok = jwt.encode(
            {
                "iss": EXAMPLE_ISSUER,
                "aud": [EXAMPLE_AUD],
                "sub": "u1",
                "email": "operator@example.com",
                "type": "app",
                "iat": int(time()),
                "exp": int(time()) + 3600,
            },
            key="",
            algorithm="none",
            headers={"kid": "kid-primary-1"},
        )
        status, _, _ = self._request("GET", "/api/overview", headers={"Cf-Access-Jwt-Assertion": none_tok})
        self.assertEqual(status, 401)

        # HS256 confusion attack
        hs_tok = jwt.encode(
            {
                "iss": EXAMPLE_ISSUER,
                "aud": [EXAMPLE_AUD],
                "sub": "u1",
                "email": "operator@example.com",
                "type": "app",
                "iat": int(time()),
                "exp": int(time()) + 3600,
            },
            key="shared-secret",
            algorithm="HS256",
            headers={"kid": "kid-primary-1"},
        )
        status, _, _ = self._request("GET", "/api/overview", headers={"Cf-Access-Jwt-Assertion": hs_tok})
        self.assertEqual(status, 401)

        # Malformed string
        status, _, _ = self._request("GET", "/api/overview", headers={"Cf-Access-Jwt-Assertion": "not-a-jwt"})
        self.assertEqual(status, 401)

    def test_issuer_audience_expiration_type_identity_checks(self):
        wrong_iss = self._sign_jwt(iss="https://wrong-team.cloudflareaccess.com")
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": wrong_iss})[0], 403)

        wrong_aud = self._sign_jwt(aud=["0000000000000000000000000000000000000000000000000000000000000000"])
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": wrong_aud})[0], 403)

        expired = self._sign_jwt(iat=int(time()) - 7200, nbf=int(time()) - 7200, exp=int(time()) - 120)
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": expired})[0], 401)

        immature = self._sign_jwt(nbf=int(time()) + 600)
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": immature})[0], 401)

        wrong_type = self._sign_jwt(type="service_token")
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": wrong_type})[0], 403)

        no_email = self._sign_jwt(email=None)
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": no_email})[0], 403)

        valid = self._sign_jwt()
        status, _, _ = self._request(
            "GET",
            "/health",
            headers={
                "Cf-Access-Jwt-Assertion": valid,
                "Cf-Access-Authenticated-User-Email": "other@example.com",
            },
        )
        self.assertEqual(status, 403)

    def test_valid_jwt_session_headers_and_read_only_endpoints(self):
        token = self._sign_jwt()
        status, hdrs, raw = self._request("GET", "/api/remote-session", headers={"Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self.assertTrue(body["authenticated"])
        self.assertTrue(body["read_only"])
        self.assertEqual(body["user"]["email"], "operator@example.com")
        self.assertTrue(body["csrf_token"])

        # Security and no-cache headers (and never wildcard CORS)
        self.assertIn("no-store", hdrs["Cache-Control"])
        self.assertIn("private", hdrs["Cache-Control"])
        self.assertEqual(hdrs["X-Frame-Options"], "DENY")
        self.assertEqual(hdrs["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)
        self.assertIn("HttpOnly", hdrs["Set-Cookie"])
        self.assertIn("Secure", hdrs["Set-Cookie"])
        self.assertIn("SameSite=Lax", hdrs["Set-Cookie"])

        # Cookie fallback also works when CF_Authorization is valid
        status, _, raw_ov = self._request("GET", "/api/overview", headers={"Cookie": f"CF_Authorization={token}"})
        self.assertEqual(status, 200)
        ov = json.loads(raw_ov)
        self.assertTrue(ov["read_only_mode"])
        self.assertTrue(ov["remote_gateway"])
        self.assertEqual(ov["imports"], [])

        # Endurance read-only routes work
        status, _, raw_runs = self._request("GET", "/api/endurance/runs", headers={"Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw_runs)["runs"][0]["run_id"], "endurance-test-01")

        status, _, raw_end = self._request("GET", "/api/endurance?run_id=endurance-test-01", headers={"Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw_end)["available"])

        status, _, raw_rep = self._request("GET", "/api/endurance/report?run_id=endurance-test-01&format=md", headers={"Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 200)
        self.assertIn(b"Synthetic Final Report", raw_rep)

        # Static dashboard assets served (HTML, logo PNG, favicon ICO)
        status, hdrs_html, raw_html = self._request("GET", "/", headers={"Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 200)
        self.assertIn("text/html", hdrs_html["Content-Type"])
        self.assertIn(b"ASRLab Studio", raw_html)
        self.assertIn(b'href="/favicon.ico"', raw_html)
        self.assertIn(b'src="/logo.png"', raw_html)

        status, hdrs_logo, raw_logo = self._request("GET", "/logo.png", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Dest": "image",
        })
        self.assertEqual(status, 200)
        self.assertEqual(hdrs_logo["Content-Type"], "image/png")
        self.assertTrue(raw_logo.startswith(b"\x89PNG\r\n\x1a\n"))

        status, hdrs_ico, raw_ico = self._request("GET", "/favicon.ico", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Dest": "image",
        })
        self.assertEqual(status, 200)
        self.assertEqual(hdrs_ico["Content-Type"], "image/x-icon")
        self.assertGreater(len(raw_ico), 100)

        # Cross-site logo image hotlinking blocked
        status, _, _ = self._request("GET", "/logo.png", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Dest": "image",
        })
        self.assertEqual(status, 403)

    def test_mutations_and_internal_runtime_routes_rejected(self):
        token = self._sign_jwt()
        hdrs = {
            "Cf-Access-Jwt-Assertion": token,
            "Origin": EXAMPLE_ORIGIN,
            "Content-Type": "application/json",
        }
        for path in ("/api/intake", "/api/control", "/api/approve", "/api/execution-mode", "/api/test-spec", "/api/role-model", "/api/continue", "/api/endurance"):
            status, rhdrs, _ = self._request("POST", path, headers=hdrs, body=b'{"project":"x"}')
            self.assertEqual(status, 405, f"POST {path} must return 405")
            self.assertEqual(rhdrs.get("Allow"), "GET, HEAD")
            status_get, _, _ = self._request("GET", path, headers={"Cf-Access-Jwt-Assertion": token})
            if path != "/api/endurance":
                self.assertEqual(status_get, 403, f"GET {path} must return 403")

        for method in ("PUT", "PATCH", "DELETE"):
            status, _, _ = self._request(method, "/api/overview", headers=hdrs)
            self.assertEqual(status, 405)

        for internal in ("/api/tags", "/api/ps", "/api/generate", "/api/chat", "/v1/chat/completions", "/rpc", "/ws", "/docker/info", "/containers/json"):
            status, _, _ = self._request("GET", internal, headers={"Cf-Access-Jwt-Assertion": token})
            self.assertEqual(status, 403, f"Internal path {internal} must be forbidden")

    def test_jwks_key_rotation_and_audit_log_redaction(self):
        # Prime cache with kid-1
        tok1 = self._sign_jwt(priv=self.priv1, kid="kid-primary-1")
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": tok1})[0], 200)

        # Rotate key on JWKS endpoint and verify kid-2 succeeds after cooldown
        self.jwks_keys.append(self.jwk2)
        self.jwks_cache._last_attempt_at -= 5
        tok2 = self._sign_jwt(priv=self.priv2, kid="kid-rotated-2")
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": tok2})[0], 200)

        # Verify audit log contains records and ZERO raw JWT strings
        log_text = self.audit_path.read_text(encoding="utf-8")
        lines = [json.loads(line) for line in log_text.strip().splitlines()]
        self.assertGreaterEqual(len(lines), 2)
        self.assertNotIn(tok1, log_text)
        self.assertNotIn(tok2, log_text)
        self.assertEqual(self.audit_path.stat().st_mode & 0o777, 0o600)

    def test_top_level_navigation_redirects_and_session_continuity(self):
        token = self._sign_jwt()

        # 1. Direct URL / bookmark navigation (`Sec-Fetch-Site: none`)
        status, hdrs, raw = self._request("GET", "/", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        })
        self.assertEqual(status, 200)
        self.assertIn(b"ASRLab Studio", raw)
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

        # 2. External link navigation (e.g. from external site with query params)
        status, hdrs_ext, raw_ext = self._request("GET", "/?utm_source=chatgpt.com", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-User": "?1",
            "Referer": "https://chatgpt.com/",
        })
        self.assertEqual(status, 200)
        self.assertIn(b"ASRLab Studio", raw_ext)
        self.assertIn("SameSite=Lax", hdrs_ext["Set-Cookie"])

        # 3. Cloudflare Access redirect back to `/` (may include Origin: null after cross-origin POST->302)
        status, hdrs_cf, _ = self._request("GET", "/", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
            "Origin": "null",
            "Referer": f"{EXAMPLE_ISSUER}/cdn-cgi/access/login/{EXAMPLE_HOST}",
        })
        self.assertEqual(status, 200)
        cookie_pair = hdrs_cf["Set-Cookie"].split(";", 1)[0]
        self.assertTrue(cookie_pair.startswith("asrlab_gw_sid="))

        # 4. Subsequent same-origin static assets & API requests reuse session cleanly without churn
        status, hdrs_js, _ = self._request("GET", "/app.js", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Cookie": cookie_pair,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Dest": "script",
        })
        self.assertEqual(status, 200)
        self.assertNotIn("Set-Cookie", hdrs_js)

        status, hdrs_sess, raw_sess = self._request("GET", "/api/remote-session", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Cookie": cookie_pair,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty",
        })
        self.assertEqual(status, 200)
        self.assertNotIn("Set-Cookie", hdrs_sess)
        csrf_1 = json.loads(raw_sess)["csrf_token"]

        # Workspace & Endurance APIs work under strict same-origin Fetch Metadata
        for api_path in ("/api/overview", "/api/endurance/runs", "/api/endurance?run_id=endurance-test-01"):
            status, hdrs_api, _ = self._request("GET", api_path, headers={
                "Cf-Access-Jwt-Assertion": token,
                "Cookie": cookie_pair,
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "same-origin",
                "Sec-Fetch-Dest": "empty",
            })
            self.assertEqual(status, 200, f"Same-origin {api_path} failed")
            self.assertNotIn("Set-Cookie", hdrs_api)

        # 5. Subsequent Cloudflare Access redirect carrying SameSite=Lax cookie preserves session & CSRF token
        status, hdrs_redir, _ = self._request("GET", "/", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Cookie": cookie_pair,
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        })
        self.assertEqual(status, 200)
        self.assertNotIn("Set-Cookie", hdrs_redir)
        status, _, raw_sess2 = self._request("GET", "/api/remote-session", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Cookie": cookie_pair,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw_sess2)["csrf_token"], csrf_1)

    def test_cross_site_navigation_still_enforces_jwt_and_blocks_abuse(self):
        token = self._sign_jwt()
        forged = self._sign_jwt(priv=self.attacker_priv, kid="kid-primary-1")
        expired = self._sign_jwt(iat=int(time()) - 7200, nbf=int(time()) - 7200, exp=int(time()) - 120)
        wrong_iss = self._sign_jwt(iss="https://other.cloudflareaccess.com")
        wrong_aud = self._sign_jwt(aud=["deadbeef"])

        nav_hdrs = {
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        }
        # Mandatory JWT validation preserved on cross-site top-level navigation
        self.assertEqual(self._request("GET", "/", headers=nav_hdrs)[0], 401)
        self.assertEqual(self._request("GET", "/", headers={**nav_hdrs, "Cf-Access-Jwt-Assertion": forged})[0], 401)
        self.assertEqual(self._request("GET", "/", headers={**nav_hdrs, "Cf-Access-Jwt-Assertion": expired})[0], 401)
        self.assertEqual(self._request("GET", "/", headers={**nav_hdrs, "Cf-Access-Jwt-Assertion": wrong_iss})[0], 403)
        self.assertEqual(self._request("GET", "/", headers={**nav_hdrs, "Cf-Access-Jwt-Assertion": wrong_aud})[0], 403)

        # Iframe / object / embed framing unconditionally blocked (cross-site AND same-origin)
        for site in ("cross-site", "same-origin"):
            for dest in ("iframe", "frame", "embed", "object"):
                status, _, _ = self._request("GET", "/", headers={
                    "Cf-Access-Jwt-Assertion": token,
                    "Sec-Fetch-Site": site,
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-Dest": dest,
                })
                self.assertEqual(status, 403, f"Framing {site}/{dest} must be blocked")

        # Cross-site non-navigation fetch to `/` blocked
        self.assertEqual(self._request("GET", "/", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        })[0], 403)

        # Cross-site static script/style inclusion blocked
        self.assertEqual(self._request("GET", "/app.js", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Dest": "script",
        })[0], 403)

        # Cross-site and same-site API requests blocked (both fetch and navigate)
        for api_path in ("/api/overview", "/api/endurance", "/api/remote-session", "/agents", "/status"):
            for site in ("cross-site", "same-site", "none"):
                self.assertEqual(self._request("GET", api_path, headers={
                    "Cf-Access-Jwt-Assertion": token,
                    "Sec-Fetch-Site": site,
                    "Sec-Fetch-Mode": "cors",
                    "Sec-Fetch-Dest": "empty",
                })[0], 403, f"{site} fetch to {api_path} must be blocked")
            self.assertEqual(self._request("GET", api_path, headers={
                "Cf-Access-Jwt-Assertion": token,
                **nav_hdrs,
            })[0], 403, f"Cross-site navigate to {api_path} must be blocked")

        # Origin: null and external Origin/Referer strictly blocked on APIs
        self.assertEqual(self._request("GET", "/api/overview", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty",
            "Origin": "null",
        })[0], 403)
        self.assertEqual(self._request("GET", "/api/overview", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty",
            "Referer": "https://evil.example/page",
        })[0], 403)

        # Cross-site POST form navigation to `/` blocked (403) and same-origin POST mutation blocked (405)
        self.assertEqual(self._request("POST", "/", headers={
            "Cf-Access-Jwt-Assertion": token,
            **nav_hdrs,
            "Origin": "https://evil.example",
        }, body=b"x=1")[0], 403)
        self.assertEqual(self._request("POST", "/api/control", headers={
            "Cf-Access-Jwt-Assertion": token,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty",
            "Origin": EXAMPLE_ORIGIN,
            "Content-Type": "application/json",
        }, body=b'{"project":"x","action":"cancel"}')[0], 405)

    def test_request_limits_and_rate_limit(self):
        token = self._sign_jwt()
        # Oversized URI
        status, _, _ = self._request("GET", "/api/overview?x=" + ("a" * 2200), headers={"Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 414)
        # Chunked transfer encoding rejected
        status, _, _ = self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": token, "Transfer-Encoding": "chunked"})
        self.assertEqual(status, 400)
        # Tight rate limit triggers 429
        self.server.auth_limiter.max_requests = 2
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": token})[0], 200)
        self.assertEqual(self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": token})[0], 200)
        status, rhdrs, _ = self._request("GET", "/health", headers={"Cf-Access-Jwt-Assertion": token})
        self.assertEqual(status, 429)
        self.assertIn("Retry-After", rhdrs)


if __name__ == "__main__":
    unittest.main()
