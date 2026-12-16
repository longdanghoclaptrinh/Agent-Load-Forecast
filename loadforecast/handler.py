"""Message handler for the Broker integration (capability: `load_forecast`).

The Broker only moves messages; the payload format is agreed between teams.
`handle_message` takes a request payload (dict, JSON string or bytes) and
always returns a response dict - it never raises - so the Broker loop can
reply and ACK every message. See docs/PAYLOAD.md for the full schema.

Request (all fields optional):
    {
      "type": "load_forecast.request",
      "request_id": "abc-123",
      "history": [30123.5, 29876.1, ...]                     # >= 720 hourly values, oldest first
                 or [{"timestamp": "2021-07-29T23:00:00", "load": 30123.5}, ...],
      "last_timestamp": "2021-07-29T23:00:00"                # time of the last value (numbers form)
    }
Without "history", the bundled sample data (data/vn_load_nc.csv) is used.

Test from a terminal:
    python -m loadforecast.handler examples/request_sample_data.json
    echo {} | python -m loadforecast.handler
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from numbers import Real
from pathlib import Path
from typing import Any

import pandas as pd

from .data import check_hourly
from .predictor import LoadForecaster, get_forecaster

CAPABILITY = "load_forecast"
PAYLOAD_VERSION = "1.0"
REQUEST_TYPE = "load_forecast.request"
RESPONSE_TYPE = "load_forecast.response"
MAX_HISTORY = 10_000  # values; only the last 720 are used anyway
SAMPLE_CSV = Path(__file__).resolve().parent.parent / "data" / "vn_load_nc.csv"

log = logging.getLogger(__name__)


class RequestError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _is_number(v: Any) -> bool:
    return isinstance(v, Real) and not isinstance(v, bool)


def _parse_timestamp(value: Any, field: str) -> pd.Timestamp:
    if not isinstance(value, str):
        raise RequestError("INVALID_REQUEST", f"'{field}' must be an ISO-8601 string")
    try:
        return pd.Timestamp(value)
    except (ValueError, TypeError):
        raise RequestError("INVALID_REQUEST", f"'{field}' is not a valid timestamp: {value!r}") from None


def _parse_history(history: Any, last_timestamp: Any) -> tuple[list[float], pd.Timestamp | None]:
    if not isinstance(history, list) or not history:
        raise RequestError("INVALID_REQUEST", "'history' must be a non-empty list")
    if len(history) > MAX_HISTORY:
        raise RequestError("INVALID_REQUEST", f"'history' has {len(history)} items; max is {MAX_HISTORY}")

    if all(isinstance(h, dict) for h in history):
        try:
            stamps = [_parse_timestamp(h["timestamp"], "history[].timestamp") for h in history]
            values = [h["load"] for h in history]
        except KeyError as e:
            raise RequestError("INVALID_REQUEST", f"each history item needs 'timestamp' and 'load' (missing {e})") from None
        if not all(_is_number(v) for v in values):
            raise RequestError("INVALID_VALUES", "every 'load' must be a number")
        s = pd.Series([float(v) for v in values], index=pd.DatetimeIndex(stamps)).sort_index()
        try:
            check_hourly(s)
        except ValueError as e:
            raise RequestError("INVALID_VALUES", str(e)) from None
        values_f, last = s.tolist(), s.index[-1]
    elif all(_is_number(h) for h in history):
        values_f = [float(h) for h in history]
        last = _parse_timestamp(last_timestamp, "last_timestamp") if last_timestamp is not None else None
    else:
        raise RequestError("INVALID_VALUES",
                           "'history' must be all numbers or all {timestamp, load} objects")

    if not all(math.isfinite(v) for v in values_f):
        raise RequestError("INVALID_VALUES", "history contains NaN or infinite values")
    return values_f, last


def _envelope(request_id: Any, status: str) -> dict:
    return {"type": RESPONSE_TYPE, "version": PAYLOAD_VERSION, "request_id": request_id, "status": status}


def handle_message(payload: dict | str | bytes, forecaster: LoadForecaster | None = None) -> dict:
    """Process one `load_forecast` request payload and return the response payload."""
    request_id = None
    try:
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload) if payload.strip() else {}
            except json.JSONDecodeError as e:
                raise RequestError("INVALID_JSON", f"payload is not valid JSON: {e}") from None
        if not isinstance(payload, dict):
            raise RequestError("INVALID_REQUEST", "payload must be a JSON object")

        request_id = payload.get("request_id")
        if payload.get("type", REQUEST_TYPE) != REQUEST_TYPE:
            raise RequestError("INVALID_REQUEST", f"unsupported type {payload.get('type')!r}; expected {REQUEST_TYPE!r}")

        fc = forecaster or get_forecaster()
        if payload.get("history") is None:
            result = fc.forecast_from_csv(SAMPLE_CSV)
            source = "sample_data"
        else:
            values, last = _parse_history(payload["history"], payload.get("last_timestamp"))
            if len(values) < fc.required_history:
                raise RequestError("INSUFFICIENT_HISTORY",
                                   f"need at least {fc.required_history} hourly values, got {len(values)}")
            result = fc.forecast(values, last)
            source = "request"

        return {**_envelope(request_id, "ok"), "source": source, **result}

    except RequestError as e:
        return {**_envelope(request_id, "error"), "error": {"code": e.code, "message": e.message}}
    except Exception as e:  # never let one bad message crash the Broker loop
        log.exception("load_forecast handler failed")
        return {**_envelope(request_id, "error"),
                "error": {"code": "INTERNAL_ERROR", "message": f"{type(e).__name__}: {e}"}}


def handle_message_json(payload: str | bytes) -> str:
    """Same as `handle_message`, JSON string in -> JSON string out."""
    return json.dumps(handle_message(payload), ensure_ascii=False)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Run one load_forecast request (file or stdin) and print the response.")
    ap.add_argument("request", nargs="?", help="request JSON file (default: read stdin)")
    args = ap.parse_args(argv)
    raw = Path(args.request).read_text(encoding="utf-8") if args.request else sys.stdin.read()
    print(json.dumps(handle_message(raw), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
