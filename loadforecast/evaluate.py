"""Evaluate a trained model on the held-out test range and compare with naive baselines.

Metrics on every stride-1 test window (24-hour horizon):
  * MAE, RMSE (load unit), MAPE (%)  - for people reading the forecast
  * MSE, MAE on standardised values  - same scale as the TimeBase paper tables
Baselines: "same hour yesterday" (repeat last 24 h) and "same hour last week".

    python -m loadforecast.evaluate --model artifacts/timebase_vn_load.pt --csv data/vn_load_nc.csv
"""

from __future__ import annotations

import argparse
import json

import numpy as np
import torch

from .data import PreparedData, Scaler, load_series, make_windows, prepare
from .model import TimeBase
from .predictor import LoadForecaster, predict_windows


def _metrics(pred: np.ndarray, true: np.ndarray, scaler: Scaler) -> dict:
    err = pred - true
    p_mw, t_mw = scaler.inverse(pred), scaler.inverse(true)
    e_mw = p_mw - t_mw
    return {
        "MAE": float(np.mean(np.abs(e_mw))),
        "RMSE": float(np.sqrt(np.mean(e_mw ** 2))),
        "MAPE_pct": float(np.mean(np.abs(e_mw) / np.abs(t_mw)) * 100),
        "MSE_scaled": float(np.mean(err ** 2)),
        "MAE_scaled": float(np.mean(np.abs(err))),
    }


@torch.no_grad()
def predict_scaled(model: TimeBase, x: np.ndarray, batch_size: int = 1024) -> np.ndarray:
    model.eval()
    out = []
    for i in range(0, len(x), batch_size):
        pred, _ = model(torch.from_numpy(x[i:i + batch_size]).unsqueeze(-1))
        out.append(pred.squeeze(-1).numpy())
    return np.concatenate(out)


def evaluate_prepared(model: TimeBase, data: PreparedData) -> dict:
    cfg = model.cfg
    x, y = data.windows["test"]
    # "TimeBase": the inference path used by the agent (each input window standardised on its own).
    # "TimeBase_train_scaler": the paper's protocol (one scaler fitted on the training range).
    pred_infer = data.scaler.transform(predict_windows(model, data.scaler.inverse(x.astype(float))))
    results = {
        "n_test_windows": int(len(x)),
        "TimeBase": _metrics(pred_infer, y, data.scaler),
        "TimeBase_train_scaler": _metrics(predict_scaled(model, x), y, data.scaler),
    }

    # Naive baselines built from the same windows (scaled values).
    results["naive_yesterday"] = _metrics(np.tile(x[:, -24:], (1, -(-cfg.pred_len // 24)))[:, :cfg.pred_len], y, data.scaler)
    if cfg.seq_len >= 168:
        week = np.stack([x[:, cfg.seq_len - 168 + h] if h < 168 else y[:, h - 168] for h in range(cfg.pred_len)], axis=1)
        results["naive_last_week"] = _metrics(week, y, data.scaler)

    # Error per forecast hour (1..L) in load unit, to show how error grows with lead time.
    p_mw = data.scaler.inverse(pred_infer)
    results["TimeBase_MAE_by_lead_hour"] = [float(v) for v in np.mean(np.abs(p_mw - data.scaler.inverse(y)), axis=0)]
    return results


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default=None, help="artifact path (default: bundled model)")
    ap.add_argument("--csv", default="data/vn_load_nc.csv")
    args = ap.parse_args(argv)

    fc = LoadForecaster.load(args.model)
    series = load_series(args.csv, fc.meta["time_col"], fc.meta["value_col"])
    data = prepare(series, fc.cfg.seq_len, fc.cfg.pred_len)
    data.scaler = fc.scaler  # evaluate with the scaler the model was trained with
    vals = fc.scaler.transform(series.to_numpy(dtype=float))
    data.windows = {k: make_windows(vals[a:b], fc.cfg.seq_len, fc.cfg.pred_len) for k, (a, b) in data.borders.items()}
    print(json.dumps(evaluate_prepared(fc.model, data), indent=2))


if __name__ == "__main__":
    main()
