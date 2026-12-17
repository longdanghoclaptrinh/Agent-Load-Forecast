"""Small HTTP client (standard library only) shared by the Identity, Broker and Registry clients.

`http_request` returns a `Response` for every HTTP status (it does not raise on 4xx/5xx) and
raises `TransportError` only when no HTTP answer came back (DNS, refused, timeout...).
Redirects are not followed, so a Bearer token is never forwarded to another URL.
Tests swap in a fake with the same signature.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping


class TransportError(Exception):
    """The request got no HTTP response (network down, DNS, connection refused, timeout)."""


@dataclass
class Response:
    status: int
    body: bytes = b""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        text = self.body.decode("utf-8-sig", errors="replace")
        return json.loads(text) if text.strip() else None

    def text(self, limit: int = 300) -> str:
        return self.body.decode("utf-8", errors="replace")[:limit]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # surface the 3xx as a Response instead of following it


_opener = urllib.request.build_opener(_NoRedirect)

Transport = Callable[..., Response]


def http_request(method: str, url: str, *, headers: Mapping[str, str] | None = None,
                 data: bytes | None = None, timeout: float = 30) -> Response:
    req = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
    try:
        with _opener.open(req, timeout=timeout) as r:
            return Response(r.status, r.read())
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except OSError:
            body = b""
        return Response(e.code, body)
    except (urllib.error.URLError, OSError) as e:  # also covers socket timeouts
        reason = getattr(e, "reason", e)
        raise TransportError(f"{method} {url.split('?')[0]}: {reason}") from None


def error_message(r: Response) -> str:
    """Best-effort one-line error text from a JSON or plain-text error body."""
    try:
        body = r.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ("message", "error_description", "error", "detail"):
            if body.get(key):
                return str(body[key])[:300]
    return r.text() or f"HTTP {r.status}"
