"""Forecasting for the web UI, shared by the form (/api/forecast) and the chat (/api/chat)."""

from __future__ import annotations

import logging
from functools import lru_cache

from ..data import load_series
from ..handler import MAX_FILE_BYTES, SAMPLE_CSV, handle_message
from ..predictor import get_forecaster
from .messages_vi import add_hints

log = logging.getLogger(__name__)

HISTORY_HOURS = 72  # input hours returned with each forecast, for the chart


@lru_cache(maxsize=1)
def _actual_series() -> dict[str, float]:
    """timestamp (ISO) -> actual load from the bundled VN data, to compare forecasts with."""
    try:
        s = load_series(SAMPLE_CSV)
    except (OSError, ValueError) as e:
        log.warning("cannot read %s for comparison: %s", SAMPLE_CSV, e)
        return {}
    return {ts.isoformat(): float(v) for ts, v in s.items()}


def _compare(response: dict) -> dict:
    """`actuals` and `mape` for forecast hours that exist in the VN data."""
    actuals = _actual_series()
    found, errors = {}, []
    for p in response.get("forecast", []):
        actual = actuals.get(p.get("timestamp"))
        if actual is None:
            continue
        found[p["timestamp"]] = actual
        if actual:
            errors.append(abs(p["load"] - actual) / actual * 100)
    return {"actuals": found, "mape": round(sum(errors) / len(errors), 3) if errors else None}


def run_forecast(payload: dict) -> dict:
    """handle_message + chart history + comparison with actual data + Vietnamese hints."""
    response = handle_message(payload, get_forecaster(), history_hours=HISTORY_HOURS)
    if response.get("status") == "ok":
        response.update(_compare(response))
    return add_hints(response)


def model_facts() -> dict:
    """Facts about the bundled model, for the page header and the chat."""
    fc = get_forecaster()
    meta = fc.meta
    metrics = meta.get("test_metrics") or {}
    tb = metrics.get("TimeBase") or {}

    def pct(name):
        m = metrics.get(name) or {}
        return round(m["MAPE_pct"], 2) if "MAPE_pct" in m else None

    return {
        "model": meta.get("model", "TimeBase"),
        "unit": meta.get("unit", "MW"),
        "required_history_hours": fc.required_history,
        "horizon_hours": fc.cfg.pred_len,
        "n_parameters": meta.get("n_parameters"),
        "data_start": meta.get("data_start"),
        "data_end": meta.get("data_end"),
        "test_mape_pct": pct("TimeBase"),
        "test_mae": round(tb["MAE"], 1) if "MAE" in tb else None,
        "test_windows": metrics.get("n_test_windows"),
        "baseline_yesterday_mape_pct": pct("naive_yesterday"),
        "baseline_last_week_mape_pct": pct("naive_last_week"),
        "max_file_bytes": MAX_FILE_BYTES,
    }
