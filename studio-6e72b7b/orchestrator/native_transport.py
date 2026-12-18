"""Count and track local Ollama requests inside one agent turn without retaining prompt bodies."""
from contextlib import contextmanager, suppress
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from hmac import compare_digest
import json
import secrets
from threading import Lock, Thread
from time import time

MAX_CALLS = 16
MAX_BODY = 2 * 1024**2
LOOPBACK = "127.0.0.1"
READ = {"/api/tags", "/api/version", "/api/ps"}
WRITE = {"/api/show", "/api/chat"}


@contextmanager
def measured_provider(model, report=lambda _: None, max_calls=MAX_CALLS,
                      upstream_timeout=135, total_timeout=None):
    key = secrets.token_urlsafe(32)
    evidence = {
        "agent_turns": 0,
        "model_requests": 0,
        "completed_model_requests": 0,
        "prompt_tokens": 0,
        "output_tokens": 0,
        "rejected_requests": 0,
        "cloud_fallbacks": 0,
        "tool_activity": None,
        "request_active": False,
        "request_started_at": None,
        "last_activity_at": None,
        "request_ended_at": None,
        "request_terminal_state": "idle",
        "stream_chunks": 0,
        "timeout_total_seconds": total_timeout,
        "timeout_inactivity_seconds": upstream_timeout,
    }
    gate = Lock()
    active_upstreams = set()
    upstreams_lock = Lock()

    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def forward(self):
            expected = f"{LOOPBACK}:{self.server.server_port}"
            supplied = self.headers.get("X-ASRLab-Turn", "")
            if (self.client_address[0] != LOOPBACK or self.headers.get("Host") != expected or
                    not supplied.isascii() or not compare_digest(supplied, key)):
                self.send_error(403)
                return
            allowed = READ if self.command == "GET" else WRITE
            if self.path not in allowed:
                self.send_error(404)
                return
            model_request = self.path == "/api/chat"
            body = b""
            if self.command == "POST":
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= MAX_BODY:
                        raise ValueError
                    body = self.rfile.read(size)
                    request = json.loads(body)
                    if request.get("model", request.get("name")) != model:
                        raise ValueError
                except (ValueError, AttributeError):
                    self.send_error(400)
                    return
            if model_request and not gate.acquire(blocking=False):
                self.send_error(409)
                return
            try:
                if model_request:
                    if evidence["model_requests"] >= max_calls:
                        evidence["rejected_requests"] += 1
                        self.send_error(429, "Agent turn request budget exhausted")
                        return
                    now = round(time(), 3)
                    evidence["model_requests"] += 1
                    evidence["request_active"] = True
                    evidence["request_started_at"] = now
                    evidence["last_activity_at"] = now
                    evidence["request_ended_at"] = None
                    evidence["request_terminal_state"] = "in_flight"
                    last = request.get("messages", [])[-1:]
                    if last and last[0].get("role") == "tool":
                        name = last[0].get("tool_name")
                        evidence["tool_activity"] = name if name in {"read", "write", "edit"} else None
                    else:
                        evidence["tool_activity"] = None
                    report(dict(evidence))
                self.pipe(body, model_request)
            finally:
                if model_request:
                    evidence["request_active"] = False
                    evidence["request_ended_at"] = round(time(), 3)
                    if evidence["request_terminal_state"] == "in_flight":
                        evidence["request_terminal_state"] = "aborted"
                    report(dict(evidence))
                    gate.release()

        do_GET = do_POST = forward

        def pipe(self, body, model_request):
            started = time()
            last_report = started
            upstream = HTTPConnection(LOOPBACK, 11434, timeout=upstream_timeout)
            with upstreams_lock:
                active_upstreams.add(upstream)
            try:
                headers = {"Content-Type": "application/json"} if body else {}
                upstream.request(self.command, self.path, body or None, headers=headers)
                response = upstream.getresponse()
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
                self.end_headers()
                while line := response.readline(MAX_BODY + 1):
                    if len(line) > MAX_BODY:
                        if model_request:
                            evidence["request_terminal_state"] = "error"
                        return
                    now = time()
                    if model_request and total_timeout and (now - started) > total_timeout:
                        evidence["request_terminal_state"] = "timed_out"
                        return
                    if model_request and response.status == 200:
                        evidence["stream_chunks"] += 1
                        evidence["last_activity_at"] = round(now, 3)
                        with suppress(ValueError, TypeError, AttributeError):
                            item = json.loads(line)
                            if item.get("done") is True:
                                evidence["completed_model_requests"] += 1
                                evidence["prompt_tokens"] += int(item.get("prompt_eval_count", 0))
                                evidence["output_tokens"] += int(item.get("eval_count", 0))
                                evidence["request_terminal_state"] = "completed"
                        if now - last_report >= 2.0:
                            last_report = now
                            report(dict(evidence))
                    self.wfile.write(line)
                    self.wfile.flush()
            except TimeoutError:
                if model_request:
                    evidence["request_terminal_state"] = "timed_out"
                return
            except OSError:
                # Preserve the count and terminal lifecycle of a dispatched request even on client disconnect.
                if model_request and evidence["request_terminal_state"] == "in_flight":
                    evidence["request_terminal_state"] = "aborted"
                return
            finally:
                with upstreams_lock:
                    active_upstreams.discard(upstream)
                upstream.close()

    with ThreadingHTTPServer((LOOPBACK, 0), Bridge) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://{LOOPBACK}:{server.server_port}", key, evidence
        finally:
            with upstreams_lock:
                for conn in list(active_upstreams):
                    with suppress(OSError):
                        conn.close()
            server.shutdown()
            thread.join(timeout=5)
