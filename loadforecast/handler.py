"""Message handler for the Broker integration (capability: `load_forecast`).

The Broker only moves messages; the payload format is agreed between teams.
`handle_message` takes a request payload (dict, JSON string or bytes) and
always returns a response dict - it never raises - so the Broker loop can
reply and ACK every message. See docs/PAYLOAD.md for the full schema.

Input, in order of precedence (all optional):
    "file":    {"name": "load.xlsx", "content_base64": "..."}   CSV or Excel file
               {"name": "load.csv",  "content": "Datetime,load\\n..."}   CSV as text
    "history": [30123.5, ...] + "last_timestamp", or [{"timestamp": ..., "load": ...}, ...]
    (none):    bundled sample data (data/vn_load_nc.csv)

Test from a terminal:
    python -m loadforecast.handler examples/request_sample_data.json
    python -m loadforecast.handler --file my_load.xlsx
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import logging
import math
import sys
from numbers import Real
from pathlib import Path
from typing import Any

import pandas as pd

from .data import check_hourly, load_series
from .predictor import LoadForecaster, get_forecaster
from .tabular import TableError, data_warnings, read_table, to_hourly

CAPABILITY = "load_forecast"
PAYLOAD_VERSION = "1.1"
REQUEST_TYPE = "load_forecast.request"
RESPONSE_TYPE = "load_forecast.response"
MAX_HISTORY = 10_000             # values; only the last 720 are used anyway
MAX_FILE_BYTES = 5 * 1024 * 1024  # decoded file size
SAMPLE_CSV = Path(__file__).resolve().parent.parent / "data" / "vn_load_nc.csv"

log = logging.getLogger(__name__)


class RequestError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _is_number(v: Any) -> bool:
    return isinstance(v, Real) and not isinstance(v, bool)


def _opt_str(payload: dict, key: str) -> str | None:
    v = payload.get(key)
    if v is not None and not isinstance(v, str):
        raise RequestError("INVALID_REQUEST", f"'{key}' must be a string")
    return v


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
        try:
            s = pd.Series([float(v) for v in values], index=pd.DatetimeIndex(stamps)).sort_index()
            check_hourly(s)
        except (ValueError, TypeError) as e:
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


def _decode_file(f: Any) -> tuple[bytes, str]:
    if not isinstance(f, dict) or not isinstance(f.get("name"), str):
        raise RequestError("INVALID_REQUEST", "'file' must be an object with 'name' and 'content' or 'content_base64'")
    name = f["name"]
    if isinstance(f.get("content_base64"), str):
        try:
            raw = base64.b64decode(f["content_base64"], validate=True)
        except (binascii.Error, ValueError):
            raise RequestError("INVALID_REQUEST", "'file.content_base64' is not valid base64") from None
    elif isinstance(f.get("content"), str):
        if not name.lower().endswith((".csv", ".txt")):
            raise RequestError("INVALID_REQUEST", "send Excel files as 'content_base64'; 'content' is for CSV text")
        raw = f["content"].encode("utf-8")
    else:
        raise RequestError("INVALID_REQUEST", "'file' needs 'content' (CSV text) or 'content_base64'")
    if len(raw) > MAX_FILE_BYTES:
        raise RequestError("FILE_TOO_LARGE", f"file is {len(raw)} bytes; max is {MAX_FILE_BYTES}")
    return raw, name


def _envelope(request_id: Any, status: str) -> dict:
    return {"type": RESPONSE_TYPE, "version": PAYLOAD_VERSION, "request_id": request_id, "status": status}


def _history_points(values, last: pd.Timestamp | None, hours: int) -> list[dict]:
    """The last `hours` input values as [{timestamp, load}] (timestamps null when unknown)."""
    tail = [float(v) for v in list(values)[-hours:]]
    n = len(tail)
    stamps = ([(last - pd.Timedelta(hours=n - 1 - i)).isoformat() for i in range(n)]
              if last is not None else [None] * n)
    return [{"timestamp": t, "load": round(v, 3)} for t, v in zip(stamps, tail)]


def handle_message(payload: dict | str | bytes, forecaster: LoadForecaster | None = None, *,
                   history_hours: int = 0) -> dict:
    """Process one `load_forecast` request payload and return the response payload.

    `history_hours` > 0 adds the last that many input hours as `history` (for charts in the web
    UI). It is a Python-side option, not part of the Broker payload.
    """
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
        unit = _opt_str(payload, "unit")

        fc = forecaster or get_forecaster()
        warnings: list[dict] = []
        extra: dict = {}
        if payload.get("file") is not None:
            raw, name = _decode_file(payload["file"])
            sheet = payload["file"].get("sheet")
            try:
                table = read_table(raw, name, sheet)
                hourly = to_hourly(table, fc.required_history,
                                   _opt_str(payload, "time_col"), _opt_str(payload, "value_col"))
            except TableError as e:
                raise RequestError(e.code, e.message) from None
            values, last, source = hourly.series.to_numpy(dtype=float), hourly.series.index[-1], "file"
            warnings += hourly.warnings
            extra["input"] = {"file": name, "time_col": hourly.time_col, "value_col": hourly.value_col,
                              "history_start": hourly.series.index[0].isoformat(),
                              "history_hours": len(hourly.series)}
            unit = unit or "same as input"
        elif payload.get("history") is not None:
            values, last = _parse_history(payload["history"], payload.get("last_timestamp"))
            if len(values) < fc.required_history:
                raise RequestError("INSUFFICIENT_HISTORY",
                                   f"need at least {fc.required_history} hourly values, got {len(values)}")
            source = "request"
            unit = unit or "same as input"
        else:
            s = load_series(SAMPLE_CSV)
            values, last, source = s.to_numpy(dtype=float), s.index[-1], "sample_data"
            warnings.append({"code": "SAMPLE_DATA",
                             "message": "no 'file' or 'history' given; forecast made from the bundled 2021 sample data"})

        warnings += data_warnings(list(values)[-fc.required_history:])
        result = fc.forecast(values, last, unit=unit)
        if history_hours > 0:
            extra["history"] = _history_points(values, last, min(history_hours, fc.required_history))
        return {**_envelope(request_id, "ok"), "source": source, **extra, **result, "warnings": warnings}

    except RequestError as e:
        return {**_envelope(request_id, "error"), "error": {"code": e.code, "message": e.message}}
    except Exception as e:  # never let one bad message crash the Broker loop
        log.exception("load_forecast handler failed")
        return {**_envelope(request_id, "error"),
                "error": {"code": "INTERNAL_ERROR", "message": f"{type(e).__name__}: {e}"}}


def handle_message_json(payload: str | bytes) -> str:
    """Same as `handle_message`, JSON string in -> JSON string out."""
    return json.dumps(handle_message(payload), ensure_ascii=False)


def make_file_request(path: str | Path, request_id: Any = None, **fields) -> dict:
    """Build a request payload that embeds a local CSV / Excel file (for the sending side).

    Extra keyword fields (time_col, value_col, unit, ...) are copied into the payload.
    """
    path = Path(path)
    raw = path.read_bytes()
    f = {"name": path.name}
    if path.suffix.lower() in (".csv", ".txt"):
        f["content"] = raw.decode("utf-8-sig")
    else:
        f["content_base64"] = base64.b64encode(raw).decode("ascii")
    req = {"type": REQUEST_TYPE, "request_id": request_id, "file": f}
    req.update({k: v for k, v in fields.items() if v is not None})
    return req


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Run one load_forecast request (JSON file, data file or stdin) "
                                             "and print the response.")
    ap.add_argument("request", nargs="?", help="request JSON file (default: read stdin)")
    ap.add_argument("--file", help="CSV / Excel data file to send as 'file' instead of a request JSON")
    ap.add_argument("--time-col")
    ap.add_argument("--value-col")
    ap.add_argument("--unit")
    args = ap.parse_args(argv)
    if args.file:
        raw = make_file_request(args.file, request_id="cli", time_col=args.time_col,
                                value_col=args.value_col, unit=args.unit)
    elif args.request:
        raw = Path(args.request).read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    print(json.dumps(handle_message(raw), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
