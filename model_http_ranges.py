"""Fetch verified byte ranges from the official model endpoints."""

from time import sleep

import httpx


def require_secure_request(request):
    if request.url.scheme != "https":
        raise OSError("Model download redirected outside HTTPS")
    if request.url.host != "huggingface.co":
        request.headers.pop("Authorization", None)


def open_range_client():
    return httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(18, connect=10),
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
        event_hooks={"request": [require_secure_request]},
    )


def fetch_bytes(client, url, start, end, total, headers=None):
    """Read [start, end), retaining validated bytes across connection resets."""
    data = bytearray()
    reason = "incomplete response"
    for attempt in range(8):
        offset = start + len(data)
        outgoing = dict(headers or {})
        outgoing["accept-encoding"] = "identity"
        outgoing["range"] = f"bytes={offset}-{end - 1}"
        expected = f"bytes {offset}-{end - 1}/{total}"
        try:
            with client.stream("GET", url, headers=outgoing) as response:
                if response.status_code in (401, 403) and not response.history:
                    raise PermissionError(f"Model server rejected access (HTTP {response.status_code})")
                actual = response.headers.get("content-range", "")
                encoding = response.headers.get("content-encoding", "identity")
                if response.status_code == 206 and actual == expected and encoding == "identity":
                    for block in response.iter_raw():
                        if len(block) > end - start - len(data):
                            raise OSError("Model server exceeded the requested range")
                        data.extend(block)
                        if len(data) == end - start:
                            return data
                    reason = "truncated range"
                else:
                    reason = f"unexpected HTTP range response ({response.status_code})"
        except httpx.RequestError as error:
            reason = type(error).__name__
        sleep(min(attempt + 1, 5))
    raise TimeoutError(f"Range {start}-{end - 1}: {reason}")

