"""Train TimeBase on an hourly load CSV and save the best model.

Training follows the paper (App. C.1) and the official code: Adam, MSE loss
+ lambda_orth * L_orth, up to 30 epochs, learning rate kept for the first 3
epochs then multiplied by 0.8 each epoch, early stopping (patience 5) on
validation MSE. A grid search over lambda_orth and the learning rate picks the
run with the lowest validation MSE.

    python -m loadforecast.train --csv data/vn_load_nc.csv --out artifacts/timebase_vn_load.pt
"""

from __future__ import annotations

import argparse
import copy
import itertools
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from .data import DEFAULT_TIME_COL, DEFAULT_VALUE_COL, PreparedData, load_series, prepare
from .evaluate import evaluate_prepared
from .model import TimeBase, TimeBaseConfig, count_parameters

ORTH_GRID = [0.0, 0.04, 0.08, 0.12, 0.16, 0.20]   # paper App. C.1
LR_GRID = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5]       # paper: "between 0.01 and 0.5"


@dataclass
class TrainSettings:
    orth_weight: float = 0.04
    learning_rate: float = 0.02
    batch_size: int = 128
    epochs: int = 30
    patience: int = 5
    seed: int = 2021


@dataclass
class RunResult:
    settings: TrainSettings
    best_val_mse: float
    epochs_run: int
    state_dict: dict = field(repr=False)


def _lr_for_epoch(base_lr: float, epoch: int) -> float:
    """Official `lradj=type3`, called with 1-based epoch after each epoch."""
    return base_lr if epoch < 3 else base_lr * (0.8 ** (epoch - 3))


@torch.no_grad()
def _mse(model: TimeBase, x: np.ndarray, y: np.ndarray, batch_size: int = 1024) -> float:
    model.eval()
    total, n = 0.0, 0
    for i in range(0, len(x), batch_size):
        xb = torch.from_numpy(x[i:i + batch_size]).unsqueeze(-1)
        yb = torch.from_numpy(y[i:i + batch_size]).unsqueeze(-1)
        pred, _ = model(xb)
        total += F.mse_loss(pred, yb, reduction="sum").item()
        n += yb.numel()
    return total / n


def train_one(cfg: TimeBaseConfig, data: PreparedData, s: TrainSettings, verbose: bool = False) -> RunResult:
    torch.manual_seed(s.seed)
    rng = np.random.default_rng(s.seed)
    model = TimeBase(cfg)
    opt = torch.optim.Adam(model.parameters(), lr=s.learning_rate)
    xtr, ytr = data.windows["train"]
    xva, yva = data.windows["val"]

    best_val, best_state, bad_epochs, epoch = float("inf"), None, 0, 0
    for epoch in range(1, s.epochs + 1):
        model.train()
        order = rng.permutation(len(xtr))
        for i in range(0, len(order), s.batch_size):
            idx = order[i:i + s.batch_size]
            xb = torch.from_numpy(xtr[idx]).unsqueeze(-1)
            yb = torch.from_numpy(ytr[idx]).unsqueeze(-1)
            opt.zero_grad()
            pred, l_orth = model(xb)
            loss = F.mse_loss(pred, yb) + s.orth_weight * l_orth
            loss.backward()
            opt.step()

        val = _mse(model, xva, yva)
        if verbose:
            print(f"  epoch {epoch:2d}  val_mse={val:.5f}")
        if val < best_val:
            best_val, best_state, bad_epochs = val, copy.deepcopy(model.state_dict()), 0
        else:
            bad_epochs += 1
            if bad_epochs >= s.patience:
                break
        for g in opt.param_groups:
            g["lr"] = _lr_for_epoch(s.learning_rate, epoch)

    return RunResult(settings=s, best_val_mse=best_val, epochs_run=epoch, state_dict=best_state)


def grid_search(cfg: TimeBaseConfig, data: PreparedData, orth_grid=ORTH_GRID, lr_grid=LR_GRID,
                base: TrainSettings | None = None, verbose: bool = True) -> tuple[RunResult, list[dict]]:
    base = base or TrainSettings()
    best, log = None, []
    for orth, lr in itertools.product(orth_grid, lr_grid):
        s = TrainSettings(**{**base.__dict__, "orth_weight": orth, "learning_rate": lr})
        r = train_one(cfg, data, s)
        log.append({"orth_weight": orth, "learning_rate": lr, "val_mse": r.best_val_mse, "epochs": r.epochs_run})
        if verbose:
            print(f"orth={orth:.2f} lr={lr:<5} val_mse={r.best_val_mse:.5f} epochs={r.epochs_run}")
        if best is None or r.best_val_mse < best.best_val_mse:
            best = r
    return best, log


def save_artifact(path: str | Path, cfg: TimeBaseConfig, data: PreparedData, run: RunResult, meta: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "model_config": cfg.to_dict(),
        "state_dict": run.state_dict,
        "scaler": data.scaler.to_dict(),
        "meta": meta,
    }, path)
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", default="data/vn_load_nc.csv")
    ap.add_argument("--time-col", default=DEFAULT_TIME_COL)
    ap.add_argument("--value-col", default=DEFAULT_VALUE_COL)
    ap.add_argument("--unit", default="MW")
    ap.add_argument("--out", default="artifacts/timebase_vn_load.pt")
    ap.add_argument("--seq-len", type=int, default=720)
    ap.add_argument("--pred-len", type=int, default=24)
    ap.add_argument("--period-len", type=int, default=24)
    ap.add_argument("--basis-num", type=int, default=6)
    ap.add_argument("--no-grid", action="store_true", help="train once with --orth-weight / --lr")
    ap.add_argument("--orth-weight", type=float, default=0.04)
    ap.add_argument("--lr", type=float, default=0.02)
    ap.add_argument("--seed", type=int, default=2021)
    args = ap.parse_args(argv)

    series = load_series(args.csv, args.time_col, args.value_col)
    cfg = TimeBaseConfig(seq_len=args.seq_len, pred_len=args.pred_len,
                         period_len=args.period_len, basis_num=args.basis_num)
    data = prepare(series, cfg.seq_len, cfg.pred_len)
    print(f"data: {len(series)} hourly points {series.index[0]} -> {series.index[-1]}")
    print({k: len(v[0]) for k, v in data.windows.items()}, "windows (train/val/test)")

    t0 = time.time()
    base = TrainSettings(seed=args.seed)
    if args.no_grid:
        run = train_one(cfg, data, TrainSettings(**{**base.__dict__, "orth_weight": args.orth_weight,
                                                    "learning_rate": args.lr}), verbose=True)
        grid_log = []
    else:
        run, grid_log = grid_search(cfg, data, base=base)
    print(f"best: orth={run.settings.orth_weight} lr={run.settings.learning_rate} "
          f"val_mse={run.best_val_mse:.5f} ({time.time() - t0:.1f}s)")

    model = TimeBase(cfg)
    model.load_state_dict(run.state_dict)
    metrics = evaluate_prepared(model, data)

    meta = {
        "model": "TimeBase",
        "unit": args.unit,
        "source_csv": Path(args.csv).name,
        "time_col": args.time_col,
        "value_col": args.value_col,
        "data_start": str(series.index[0]),
        "data_end": str(series.index[-1]),
        # Hours used as forecast targets in each split (val/test inputs reach back seq_len hours further).
        "target_ranges": {k: [str(series.index[a + cfg.seq_len]), str(series.index[b - 1])]
                          for k, (a, b) in data.borders.items()},
        "n_parameters": count_parameters(model),
        "train_settings": run.settings.__dict__,
        "best_val_mse_scaled": run.best_val_mse,
        "test_metrics": metrics,
        "grid_search": grid_log,
    }
    save_artifact(args.out, cfg, data, run, meta)
    print(json.dumps(metrics, indent=2))
    print(f"saved {args.out}")


if __name__ == "__main__":
    main()
