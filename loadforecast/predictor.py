"""Inference API: the part the agent / Broker integration calls.

    from loadforecast import forecast
    result = forecast(history, last_timestamp="2021-07-29 23:00")   # history: >= 720 hourly values

`result` is a JSON-serialisable dict:
    {
      "model": "TimeBase", "unit": "MW", "horizon_hours": 24,
      "history_end": "2021-07-29T23:00:00",
      "forecast": [{"timestamp": "2021-07-30T00:00:00", "load": 25123.4}, ...]   # 24 items
    }
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd
import torch

from .data import Scaler, load_series
from .model import TimeBase, TimeBaseConfig

DEFAULT_MODEL_PATH = Path(__file__).resolve().parent.parent / "artifacts" / "timebase_vn_load.pt"


@torch.no_grad()
def predict_windows(model: TimeBase, x: np.ndarray, batch_size: int = 1024) -> np.ndarray:
    """Forecast for each row of `x` (n, seq_len), in the same unit as `x`.

    Each input window is standardised with its own mean / std before the model
    and restored afterwards, so series of any level or unit (MW, kW, another
    region) are handled the same way. (The model itself was trained on
    train-set-standardised data, as in the paper; on the VN test set both
    choices give the same accuracy, see README.)
    """
    x = np.asarray(x, dtype=float)
    mean = x.mean(axis=1, keepdims=True)
    std = x.std(axis=1, keepdims=True)
    std[std == 0] = 1.0
    xs = ((x - mean) / std).astype(np.float32)
    model.eval()
    out = []
    for i in range(0, len(xs), batch_size):
        y, _ = model(torch.from_numpy(xs[i:i + batch_size]).unsqueeze(-1))
        out.append(y.squeeze(-1).numpy())
    return np.concatenate(out).astype(float) * std + mean


class LoadForecaster:
    def __init__(self, model: TimeBase, scaler: Scaler, meta: dict):
        self.model = model.eval()
        self.cfg: TimeBaseConfig = model.cfg
        self.scaler = scaler
        self.meta = meta

    @classmethod
    def load(cls, path: str | Path | None = None) -> "LoadForecaster":
        path = Path(path) if path else DEFAULT_MODEL_PATH
        if not path.exists():
            raise FileNotFoundError(f"model artifact not found: {path} (run `python -m loadforecast.train`)")
        ckpt = torch.load(path, map_location="cpu", weights_only=True)
        model = TimeBase(TimeBaseConfig(**ckpt["model_config"]))
        model.load_state_dict(ckpt["state_dict"])
        return cls(model, Scaler(**ckpt["scaler"]), ckpt.get("meta", {}))

    @property
    def required_history(self) -> int:
        return self.cfg.seq_len

    def predict(self, history: Sequence[float]) -> np.ndarray:
        """Next `pred_len` hourly values from the last `seq_len` values of `history`."""
        arr = np.asarray(history, dtype=float).ravel()
        if arr.size < self.cfg.seq_len:
            raise ValueError(f"need at least {self.cfg.seq_len} hourly values, got {arr.size}")
        arr = arr[-self.cfg.seq_len:]
        if not np.all(np.isfinite(arr)):
            raise ValueError("history contains NaN or infinite values")
        return predict_windows(self.model, arr[None, :])[0]

    def forecast(self, history: Sequence[float], last_timestamp: str | datetime | None = None,
                 unit: str | None = None) -> dict:
        """Forecast as a JSON-ready dict. `last_timestamp` is the time of the last history value.

        The forecast is in the same unit as `history`; `unit` only labels it (default: the
        training data's unit).
        """
        values = self.predict(history)
        out = {
            "model": self.meta.get("model", "TimeBase"),
            "unit": unit or self.meta.get("unit", "MW"),
            "horizon_hours": self.cfg.pred_len,
            "history_end": None,
            "forecast": [],
        }
        if last_timestamp is not None:
            t0 = pd.Timestamp(last_timestamp).to_pydatetime()
            out["history_end"] = t0.isoformat()
            stamps = [(t0 + timedelta(hours=h + 1)).isoformat() for h in range(len(values))]
        else:
            stamps = [None] * len(values)
        out["forecast"] = [
            {"step": h + 1, "timestamp": ts, "load": round(float(v), 3)}
            for h, (ts, v) in enumerate(zip(stamps, values))
        ]
        return out

    def forecast_from_csv(self, path: str | Path, time_col: str | None = None, value_col: str | None = None) -> dict:
        """Forecast the 24 hours right after the last row of an hourly CSV."""
        s = load_series(path, time_col or self.meta.get("time_col", "Datetime"),
                        value_col or self.meta.get("value_col", "load"))
        return self.forecast(s.to_numpy(dtype=float), s.index[-1])


_default: LoadForecaster | None = None


def get_forecaster() -> LoadForecaster:
    global _default
    if _default is None:
        _default = LoadForecaster.load()
    return _default


def forecast(history: Sequence[float], last_timestamp: str | datetime | None = None) -> dict:
    """Module-level shortcut using the bundled model."""
    return get_forecaster().forecast(history, last_timestamp)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Forecast the next 24 hours after the end of a CSV.")
    ap.add_argument("--csv", default="data/vn_load_nc.csv")
    ap.add_argument("--model", default=None, help="artifact path (default: bundled model)")
    ap.add_argument("--out", default=None, help="also write the JSON to this file")
    args = ap.parse_args(argv)
    result = LoadForecaster.load(args.model).forecast_from_csv(args.csv)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
