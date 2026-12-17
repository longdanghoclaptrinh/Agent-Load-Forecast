"""Broker client (Team 2): send, receive (long-poll pull) and ack.

    POST /send                        envelope -> 202 Accepted
    GET  /receive?agent_id=&wait=&limit=   -> [envelope + "trace_id", ...]
    POST /messages/{message_id}/ack   {"agent_id": ..., "status": "success" | "failed"} -> 200

Envelope: message_id, timestamp, from, to, type (request | response | final), payload (object),
optional reply_to and conversation_id. With a TokenClient every call carries
`Authorization: Bearer <JWT>`; a 401 drops the cached token and retries once.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from .auth import TokenClient
from .transport import Response, Transport, error_message, http_request

log = logging.getLogger(__name__)

MESSAGE_TYPES = ("request", "response", "final")


class BrokerError(Exception):
    def __init__(self, op: str, status: int, message: str):
        super().__init__(f"broker {op} failed: HTTP {status} {message}")
        self.op = op
        self.status = status
        self.message = message

    @property
    def permanent(self) -> bool:
        """A client error that will fail the same way if retried (e.g. 404 unknown recipient)."""
        return 400 <= self.status < 500 and self.status not in (401, 408, 429)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class BrokerClient:
    def __init__(self, base_url: str, agent_id: str, auth: TokenClient | None = None, *,
                 transport: Transport = http_request, allow_insecure: bool = False):
        self.base_url = base_url.rstrip("/")
        self.agent_id = agent_id
        self.auth = auth
        self._transport = transport
        if auth is not None and urlsplit(self.base_url).scheme != "https" and not allow_insecure:
            raise ValueError("refusing to send a JWT over plain HTTP; use the Broker's HTTPS URL "
                             "(or ALLOW_INSECURE_BROKER=1 for testing)")

    # -- low level -------------------------------------------------------------------------

    def _call(self, op: str, method: str, path: str, *, query: dict | None = None,
              body: Any = None, trace_id: str | None = None, timeout: float = 15,
              ok: tuple[int, ...] = (200,)) -> Response:
        url = self.base_url + path + (f"?{urlencode(query)}" if query else "")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        for attempt in range(2):
            headers = {"Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            if trace_id:
                headers["X-Trace-Id"] = trace_id
            if self.auth is not None:
                headers.update(self.auth.authorization())
            r = self._transport(method, url, headers=headers, data=data, timeout=timeout)
            if r.status == 401 and self.auth is not None and attempt == 0:
                log.warning("broker %s: HTTP 401, renewing the JWT and retrying once", op)
                self.auth.invalidate()
                continue
            break
        if r.status not in ok:
            raise BrokerError(op, r.status, error_message(r))
        return r

    # -- API -------------------------------------------------------------------------------

    def healthz(self) -> bool:
        try:
            r = self._transport("GET", self.base_url + "/healthz", timeout=10)
        except Exception:
            return False
        return r.ok

    def send(self, to: str, payload: dict, *, msg_type: str = "request", reply_to: str | None = None,
             conversation_id: str | None = None, trace_id: str | None = None,
             message_id: str | None = None) -> dict:
        """Send one message; returns the envelope that was sent (with its message_id)."""
        if msg_type not in MESSAGE_TYPES:
            raise ValueError(f"msg_type must be one of {MESSAGE_TYPES}")
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object (dict)")
        envelope = {
            "message_id": message_id or str(uuid.uuid4()),
            "timestamp": now_iso(),
            "from": self.agent_id,
            "to": to,
            "type": msg_type,
            "payload": payload,
        }
        if reply_to:
            envelope["reply_to"] = reply_to
        if conversation_id:
            envelope["conversation_id"] = conversation_id
        trace_id = trace_id or f"trace-{envelope['message_id']}"
        self._call("send", "POST", "/send", body=envelope, trace_id=trace_id, ok=(200, 202))
        envelope["trace_id"] = trace_id
        return envelope

    def receive(self, wait: int = 20, limit: int = 10) -> list[dict]:
        """Long-poll for messages addressed to this agent (empty list if none within `wait` s)."""
        r = self._call("receive", "GET", "/receive", timeout=wait + 15,
                       query={"agent_id": self.agent_id, "wait": wait, "limit": limit})
        try:
            data = r.json()
        except ValueError:
            raise BrokerError("receive", r.status, "response is not JSON") from None
        if data is None:
            return []
        if isinstance(data, dict):  # tolerate a wrapped list
            data = data.get("messages") or data.get("items") or []
        if not isinstance(data, list):
            raise BrokerError("receive", r.status, "expected a JSON list of messages")
        return [m for m in data if isinstance(m, dict)]

    def ack(self, message_id: str, status: str = "success", trace_id: str | None = None) -> None:
        if status not in ("success", "failed"):
            raise ValueError("ack status must be 'success' or 'failed'")
        self._call("ack", "POST", f"/messages/{quote(message_id, safe='')}/ack", trace_id=trace_id,
                   body={"agent_id": self.agent_id, "status": status})
