from pathlib import Path

from framework.http_runtime import Response, serve
from http_routes import dispatch
from validation import Invalid
from urllib.parse import urlsplit


def request_allowed(headers, expected_host, method):
    from framework.http_runtime import MUTATIONS

    return (headers.get("Host") == expected_host
            and headers.get("Origin", f"http://{expected_host}") == f"http://{expected_host}"
            and (method not in MUTATIONS or headers.get("Sec-Fetch-Site") != "cross-site"))


def read_json(headers, stream):
    from framework.errors import RequestError
    from framework.http_runtime import read_json as verified_read_json

    try:
        return verified_read_json(headers, stream)
    except RequestError as error:
        raise Invalid(str(error)) from error


def make_server(path, host="127.0.0.1", port=8080, public_host=None):
    static = Path(__file__).with_name("static")
    assets = {
        "/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
        "/style.css": ("style.css", "text/css"), "/app.js": ("app.js", "text/javascript"),
    }

    def route(method, target, body):
        target_path = urlsplit(target).path
        if method in {"GET", "HEAD"} and target_path in assets and target.startswith("/") and not target.startswith("//"):
            file, media = assets[target_path]
            return Response(200, f"{media}; charset=utf-8", (static / file).read_bytes())
        return Response(*dispatch(path, "GET" if method == "HEAD" else method, target, body))

    return serve(route, host=host, port=port, container_public_host=public_host)
