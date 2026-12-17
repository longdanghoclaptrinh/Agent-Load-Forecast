"""Local health endpoint for the Registry Lifecycle Companion.

    GET http://127.0.0.1:8010/health  -> 200 {"status": "ok", ...}           ready
                                      -> 503 {"status": "unavailable", ...}  not ready

Ready = model loaded and a successful Broker poll within the last `max_poll_age` seconds.
It listens on 127.0.0.1 only: the Companion runs on the same machine, nothing is exposed.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .runner import AgentState

log = logging.getLogger(__name__)


def make_health_server(state: AgentState, agent_id: str, host: str = "127.0.0.1", port: int = 8010,
                       max_poll_age: float = 60.0) -> ThreadingHTTPServer:
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server naming)
            if self.path.split("?")[0].rstrip("/") not in ("/health", "/healthz"):
                self._reply(404, {"status": "not_found"})
                return
            body = {"agent_id": agent_id, **state.snapshot(max_poll_age)}
            self._reply(200 if body["status"] == "ok" else 503, body)

        def _reply(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):  # Companion polls often; keep the console quiet
            log.debug("health %s", fmt % args)

    return ThreadingHTTPServer((host, port), HealthHandler)


def start_health_server(state: AgentState, agent_id: str, host: str = "127.0.0.1", port: int = 8010,
                        max_poll_age: float = 60.0) -> ThreadingHTTPServer:
    server = make_health_server(state, agent_id, host, port, max_poll_age)
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    return server
