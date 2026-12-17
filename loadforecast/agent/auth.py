"""JWT from Identity (OAuth2 client credentials), cached in memory and renewed before it expires.

    POST {identity}/oauth/token   HTTP Basic agent_id:client_secret
    grant_type=client_credentials & resource=urn:mi4304:staging:broker
    & scope=broker:send broker:receive broker:ack
    -> {"access_token": "...", "token_type": "Bearer", "expires_in": 300}

The token is fetched once, reused, and renewed 30 s before it expires (Identity guide, step 2).
Neither the secret nor the token is ever logged or included in an exception message.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from typing import Callable, Sequence
from urllib.parse import urlencode

from .transport import Transport, error_message, http_request

log = logging.getLogger(__name__)


class AuthError(Exception):
    def __init__(self, message: str, status: int | None = None, error: str | None = None):
        super().__init__(message)
        self.status = status
        self.error = error

    @property
    def bad_credentials(self) -> bool:
        """Retrying will not help until the agent_id / secret / scope settings are fixed."""
        return self.status in (400, 401, 403)


class TokenClient:
    def __init__(self, identity_url: str, client_id: str, client_secret: str, *,
                 resource: str, scopes: Sequence[str], transport: Transport = http_request,
                 clock: Callable[[], float] = time.monotonic, refresh_margin: float = 30.0,
                 timeout: float = 15.0):
        self.token_url = identity_url.rstrip("/") + "/oauth/token"
        self.client_id = client_id
        self._secret = client_secret
        self.resource = resource
        self.scopes = tuple(scopes)
        self._transport = transport
        self._clock = clock
        self.refresh_margin = refresh_margin
        self.timeout = timeout
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at = 0.0
        self.granted_scope: str | None = None

    def __repr__(self) -> str:  # never show the secret or the token
        return f"TokenClient(client_id={self.client_id!r}, token_url={self.token_url!r})"

    def token(self) -> str:
        with self._lock:
            if self._token is None or self._clock() >= self._expires_at:
                self._fetch()
            return self._token

    def authorization(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token()}"}

    def invalidate(self) -> None:
        """Drop the cached token, e.g. after an unexpected 401 from the Broker."""
        with self._lock:
            self._token = None

    @property
    def seconds_left(self) -> float:
        """Seconds until the cached token is due for renewal (0 if none)."""
        return max(0.0, self._expires_at - self._clock()) if self._token else 0.0

    def _fetch(self) -> None:
        basic = base64.b64encode(f"{self.client_id}:{self._secret}".encode("utf-8")).decode("ascii")
        body = urlencode({"grant_type": "client_credentials", "resource": self.resource,
                          "scope": " ".join(self.scopes)}).encode("ascii")
        started = self._clock()
        r = self._transport("POST", self.token_url, data=body, timeout=self.timeout, headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        })
        if not r.ok:
            err = None
            try:
                parsed = r.json()
                err = parsed.get("error") if isinstance(parsed, dict) else None
            except ValueError:
                pass
            raise AuthError(f"Identity token request failed: HTTP {r.status} {error_message(r)}",
                            status=r.status, error=err)
        try:
            data = r.json()
            token = data["access_token"]
            expires_in = float(data.get("expires_in", 300))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise AuthError("Identity returned an unexpected token response", status=r.status) from None
        if not isinstance(token, str) or not token:
            raise AuthError("Identity returned an empty access_token", status=r.status)
        margin = min(self.refresh_margin, expires_in / 2)
        self._token = token
        self._expires_at = started + expires_in - margin
        self.granted_scope = data.get("scope")
        log.info("got JWT from Identity for %s (valid %ds, renew after %ds)",
                 self.client_id, int(expires_in), int(expires_in - margin))
