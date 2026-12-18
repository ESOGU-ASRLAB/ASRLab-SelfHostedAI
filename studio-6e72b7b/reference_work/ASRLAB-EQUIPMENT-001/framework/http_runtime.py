"""Loopback HTTP transport. Routes are supplied as a trusted callback."""
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import re

from .errors import RequestError
from .logging_utils import request_failure

MUTATIONS = {"POST", "PATCH", "PUT", "DELETE"}


def json_bytes(body):
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode()


@dataclass(frozen=True)
class Response:
    status: int
    content_type: str
    body: bytes

    @classmethod
    def json(cls, status, value):
        return cls(status, "application/json; charset=utf-8", json_bytes(value))


def pairs_to_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate property")
    return result


def reject_constant(value):
    raise ValueError("Non-finite JSON number")


def read_json(headers, stream, *, maximum=16384):
    if headers.get("Transfer-Encoding") or headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
        raise RequestError("Expected a fixed-length JSON body", status=415)
    length = headers.get("Content-Length", "")
    if not re.fullmatch(r"[0-9]{1,10}", length):
        raise RequestError("Expected a valid content length")
    size = int(length)
    if not 1 <= size <= maximum:
        raise RequestError("JSON body size outside accepted range", status=413)
    try:
        raw = stream.read(size)
        if len(raw) != size:
            raise ValueError("Incomplete body")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs_to_object, parse_constant=reject_constant)
    except (ValueError, RecursionError) as error:
        raise RequestError("Invalid JSON body") from error
    if not isinstance(data, dict):
        raise RequestError("Expected a JSON object")
    return data


def serve(dispatch, *, host="127.0.0.1", port=0, maximum=16384, logger=None, container_public_host=None):
    """Create a server with a local-only socket and injected dispatch(method, target, body)."""
    if container_public_host is None and not ipaddress.IPv4Address(host).is_loopback:
        raise ValueError("The local runtime requires an IPv4 loopback address")
    if container_public_host is not None:
        valid = re.fullmatch(r"127\.0\.0\.1:([1-9][0-9]{0,4})", container_public_host)
        if host != "0.0.0.0" or valid is None or int(valid[1]) > 65535:
            raise ValueError("The isolated container requires an explicit loopback publication address")
    logger = logger if logger is not None else logging.getLogger(__name__)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *args):
            return

        def send_error(self, code, message=None, explain=None):
            status = HTTPStatus(code)
            self.reply(Response.json(code, RequestError(status.phrase, status=code).response()))

        def reply(self, response):
            self.send_response(response.status)
            if response.content_type:
                self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(response.body)))
            if response.content_type.startswith("text/csv"):
                self.send_header("Content-Disposition", 'attachment; filename="equipment.csv"')
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(response.body)

        def handle_request(self):
            try:
                for header in ("Host", "Origin", "Content-Length", "Content-Type", "Transfer-Encoding"):
                    if len(self.headers.get_all(header, [])) > 1:
                        raise RequestError("Duplicate request header")
                expected = container_public_host or f"{host}:{self.server.server_port}"
                if self.headers.get("Host") != expected:
                    raise RequestError("Host outside local endpoint", status=403)
                if self.headers.get("Origin", f"http://{expected}") != f"http://{expected}":
                    raise RequestError("Origin outside local endpoint", status=403)
                body = None
                if self.command in MUTATIONS:
                    if self.headers.get("Sec-Fetch-Site") == "cross-site":
                        raise RequestError("Cross-site mutation denied", status=403)
                    body = read_json(self.headers, self.rfile, maximum=maximum)
                response = dispatch(self.command, self.path, body)
                if (not isinstance(response, Response) or not isinstance(response.body, bytes)
                        or not re.fullmatch(r"[ -~]*", response.content_type)
                        or (response.status == 204 and response.body)):
                    raise TypeError("Invalid response")
            except RequestError as error:
                response = Response.json(error.status, error.response())
            except Exception as error:
                request_failure(logger, error)
                response = Response.json(500, RequestError("Internal server error", code="internal_error", status=500).response())
            self.reply(response)

        do_GET = do_HEAD = do_POST = do_PATCH = do_PUT = do_DELETE = handle_request

    return ThreadingHTTPServer((host, port), Handler)
