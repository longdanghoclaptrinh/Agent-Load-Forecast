"""Core load-forecasting package for the Load Forecast agent (TimeBase, 24 h hourly).

Public API (imported lazily so `python -m loadforecast.<module>` runs cleanly):
    forecast, LoadForecaster                      - predictor.py
    handle_message, handle_message_json, CAPABILITY - handler.py (Broker payloads)
    TimeBase, TimeBaseConfig                      - model.py
"""

from importlib import import_module

_EXPORTS = {
    "forecast": "predictor",
    "LoadForecaster": "predictor",
    "handle_message": "handler",
    "handle_message_json": "handler",
    "CAPABILITY": "handler",
    "TimeBase": "model",
    "TimeBaseConfig": "model",
}

__all__ = list(_EXPORTS)


def __getattr__(name):
    if name in _EXPORTS:
        return getattr(import_module(f".{_EXPORTS[name]}", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
