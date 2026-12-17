"""The agent loop: pull messages from the Broker, forecast, reply, ACK.

For every message addressed to this agent:
    request            -> handle_message(payload) -> send "response" to the sender
                          (reply_to = request message_id, same conversation_id and trace id)
                          -> ACK success
    response / final   -> logged -> ACK success
Delivery is at-least-once, so messages are de-duplicated by message_id: a repeat of a
finished message is only re-ACKed, a repeat of one still running is skipped.

ACK policy:
    - Bad requests and model errors still get an error *response* and ACK success:
      redelivering the same payload would fail the same way (the Broker retries forever).
    - If the reply cannot be delivered for a transient reason (network, 5xx, 401),
      ACK failed so the Broker redelivers in ~5 s and we try again.
    - If the reply is refused for good (e.g. 404: the sender is not registered), log it and
      ACK success to stop the redelivery loop.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

from ..handler import handle_message
from .auth import AuthError
from .broker import BrokerClient, BrokerError
from .transport import TransportError

log = logging.getLogger(__name__)

RETRY_DELAY = 3.0          # after a failed poll (as the Broker's sample agent)
BAD_CREDENTIALS_DELAY = 30.0


@dataclass
class AgentState:
    """Live status shared with the /health endpoint."""
    clock: Callable[[], float] = time.monotonic
    started_at: float = field(default=0.0)
    model_loaded: bool = False
    last_poll_ok: float | None = None
    last_error: str | None = None
    handled: int = 0
    failed: int = 0
    stopping: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self):
        self.started_at = self.started_at or self.clock()

    def poll_ok(self) -> None:
        with self.lock:
            self.last_poll_ok = self.clock()
            self.last_error = None

    def error(self, message: str) -> None:
        with self.lock:
            self.last_error = message

    def count(self, ok: bool) -> None:
        with self.lock:
            if ok:
                self.handled += 1
            else:
                self.failed += 1

    def ready(self, max_poll_age: float) -> bool:
        with self.lock:
            return (self.model_loaded and not self.stopping and self.last_poll_ok is not None
                    and self.clock() - self.last_poll_ok <= max_poll_age)

    def snapshot(self, max_poll_age: float) -> dict:
        ready = self.ready(max_poll_age)
        with self.lock:
            now = self.clock()
            return {
                "status": "ok" if ready else "unavailable",
                "model_loaded": self.model_loaded,
                "broker_connected": self.last_poll_ok is not None and now - self.last_poll_ok <= max_poll_age,
                "seconds_since_last_poll": None if self.last_poll_ok is None else round(now - self.last_poll_ok, 1),
                "last_error": self.last_error,
                "messages_handled": self.handled,
                "messages_failed": self.failed,
                "uptime_seconds": round(now - self.started_at, 1),
            }


class Deduper:
    """Remembers which message_ids are being processed or are done (bounded)."""

    def __init__(self, max_size: int = 10_000):
        self.max_size = max_size
        self._states: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    def begin(self, message_id: str) -> str:
        """'new' (go ahead), 'busy' (being processed now) or 'done' (finished before)."""
        with self._lock:
            state = self._states.get(message_id)
            if state is not None:
                return state
            self._states[message_id] = "busy"
            return "new"

    def finish(self, message_id: str, ok: bool) -> None:
        with self._lock:
            if ok:
                self._states[message_id] = "done"
                self._states.move_to_end(message_id)
                while len(self._states) > self.max_size:
                    self._states.popitem(last=False)
            else:
                self._states.pop(message_id, None)  # allow the redelivery to be processed


def _brief(payload: Any, limit: int = 200) -> str:
    if isinstance(payload, dict) and isinstance(payload.get("forecast"), list):  # a load_forecast reply
        return (f"status={payload.get('status')} request_id={payload.get('request_id')} "
                f"{len(payload['forecast'])} forecast points")
    text = str(payload)
    return text if len(text) <= limit else text[:limit] + "..."


class LoadForecastAgent:
    def __init__(self, broker: BrokerClient, forecaster=None, *, wait: int = 20, limit: int = 10,
                 state: AgentState | None = None,
                 handler: Callable[..., dict] = handle_message):
        self.broker = broker
        self.forecaster = forecaster
        self.wait = wait
        self.limit = limit
        self.state = state or AgentState()
        self.handler = handler
        self.dedup = Deduper()

    @property
    def agent_id(self) -> str:
        return self.broker.agent_id

    def load_model(self) -> None:
        """Load the model once at start-up, so the first request is not slow."""
        if self.forecaster is None:
            from ..predictor import get_forecaster
            self.forecaster = get_forecaster()
        self.state.model_loaded = True

    # -- one message -----------------------------------------------------------------------

    def process(self, msg: dict) -> str:
        """Handle one envelope and ACK it. Returns 'success', 'failed' or 'skipped'."""
        mid = msg.get("message_id")
        if not isinstance(mid, str) or not mid.strip():
            log.warning("[%s] message without message_id ignored: %s", self.agent_id, _brief(msg))
            return "skipped"
        trace_id = msg.get("trace_id") or f"trace-{mid}"

        seen = self.dedup.begin(mid)
        if seen == "busy":
            log.info("[%s] message %s is already being processed; skipped", self.agent_id, mid)
            return "skipped"
        if seen == "done":
            log.info("[%s] duplicate of finished message %s; ACK again", self.agent_id, mid)
            self._ack(mid, "success", trace_id)
            return "success"

        try:
            self._handle(msg, mid, trace_id)
            ok = True
        except Exception as e:
            ok = False
            log.warning("[%s] message %s failed (%s: %s); ACK failed so the Broker resends it",
                        self.agent_id, mid, type(e).__name__, e)
        self.dedup.finish(mid, ok)
        self.state.count(ok)
        outcome = "success" if ok else "failed"
        self._ack(mid, outcome, trace_id)
        return outcome

    def _handle(self, msg: dict, mid: str, trace_id: str) -> None:
        msg_type, sender, payload = msg.get("type"), msg.get("from"), msg.get("payload")

        if msg_type != "request":
            log.info("[%s] received %s %s from %s: %s", self.agent_id, msg_type, mid, sender, _brief(payload))
            return

        started = time.perf_counter()
        response = self.handler(payload, self.forecaster)  # never raises; errors are in the dict
        elapsed = time.perf_counter() - started
        if response.get("status") == "ok":
            log.info("[%s] request %s from %s: forecast ok (source=%s, %d warnings, %.2fs)",
                     self.agent_id, mid, sender, response.get("source"),
                     len(response.get("warnings") or []), elapsed)
        else:
            err = response.get("error") or {}
            log.info("[%s] request %s from %s: error %s - %s", self.agent_id, mid, sender,
                     err.get("code"), err.get("message"))

        if not isinstance(sender, str) or not sender:
            log.warning("[%s] request %s has no 'from'; cannot reply", self.agent_id, mid)
            return
        try:
            self.broker.send(sender, response, msg_type="response", reply_to=mid,
                             conversation_id=msg.get("conversation_id"), trace_id=trace_id)
        except BrokerError as e:
            if e.permanent:
                log.error("[%s] reply to %s for %s refused for good (%s); giving up",
                          self.agent_id, sender, mid, e)
                return
            raise
        log.info("[%s] sent response to %s (reply_to %s)", self.agent_id, sender, mid)

    def _ack(self, mid: str, status: str, trace_id: str) -> None:
        try:
            self.broker.ack(mid, status, trace_id=trace_id)
            log.info("[%s] ACK %s for %s", self.agent_id, status, mid)
        except (BrokerError, TransportError, AuthError) as e:
            # Not fatal: the Broker redelivers, and the de-duplication re-ACKs without redoing work.
            log.warning("[%s] ACK %s for %s failed: %s", self.agent_id, status, mid, e)

    # -- loop ------------------------------------------------------------------------------

    def poll_once(self) -> int:
        messages = self.broker.receive(wait=self.wait, limit=self.limit)
        self.state.poll_ok()
        for msg in messages:
            self.process(msg)
        return len(messages)

    def run(self, stop: threading.Event) -> None:
        log.info("Agent %s pulling messages from %s", self.agent_id, self.broker.base_url)
        while not stop.is_set():
            try:
                self.poll_once()
            except AuthError as e:
                self.state.error(str(e))
                delay = BAD_CREDENTIALS_DELAY if e.bad_credentials else RETRY_DELAY
                log.error("[%s] %s; retrying in %ds", self.agent_id, e, delay)
                stop.wait(delay)
            except (BrokerError, TransportError) as e:
                self.state.error(str(e))
                log.warning("[%s] poll failed: %s; retrying in %ds", self.agent_id, e, RETRY_DELAY)
                stop.wait(RETRY_DELAY)
            except Exception as e:  # keep the agent alive whatever happens
                self.state.error(f"{type(e).__name__}: {e}")
                log.exception("[%s] unexpected error in poll loop", self.agent_id)
                stop.wait(RETRY_DELAY)
