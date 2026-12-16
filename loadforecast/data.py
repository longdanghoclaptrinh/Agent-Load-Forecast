"""Data loading, splitting and scaling for hourly load series."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_TIME_COL = "Datetime"
DEFAULT_VALUE_COL = "load"


def load_series(
    path: str | Path,
    time_col: str = DEFAULT_TIME_COL,
    value_col: str = DEFAULT_VALUE_COL,
) -> pd.Series:
    """Read an hourly load CSV into a Series indexed by timestamp.

    Raises ValueError if timestamps are duplicated, the series is not strictly
    hourly (missing hours), or values are missing / non-numeric.
    """
    df = pd.read_csv(path, usecols=[time_col, value_col])
    try:
        ts = pd.to_datetime(df[time_col], format="%m/%d/%Y %H:%M")
    except (ValueError, TypeError):
        ts = pd.to_datetime(df[time_col])
    s = pd.Series(pd.to_numeric(df[value_col], errors="coerce").to_numpy(dtype=float), index=ts, name=value_col)
    s = s.sort_index()
    check_hourly(s)
    return s


def check_hourly(s: pd.Series) -> None:
    if s.index.has_duplicates:
        raise ValueError(f"{int(s.index.duplicated().sum())} duplicated timestamps")
    if s.isna().any():
        raise ValueError(f"{int(s.isna().sum())} missing or non-numeric load values")
    gaps = s.index.to_series().diff().dropna()
    bad = gaps[gaps != pd.Timedelta(hours=1)]
    if len(bad):
        raise ValueError(f"series is not continuous hourly; first irregular step at {bad.index[0]} ({bad.iloc[0]})")


def split_borders(n: int, seq_len: int, ratios=(0.7, 0.1, 0.2)) -> dict[str, tuple[int, int]]:
    """Train / val / test index ranges, as in the official `Dataset_Custom` (7:1:2).

    Val and test ranges start `seq_len` steps early so their first window has a
    full look-back; targets never overlap between sets.
    """
    num_train = int(n * ratios[0])
    num_test = int(n * ratios[2])
    num_val = n - num_train - num_test
    return {
        "train": (0, num_train),
        "val": (num_train - seq_len, num_train + num_val),
        "test": (n - num_test - seq_len, n),
    }


@dataclass
class Scaler:
    """Standard scaler fitted on the training range only (as in the official code)."""

    mean: float = 0.0
    std: float = 1.0

    @classmethod
    def fit(cls, values: np.ndarray) -> "Scaler":
        std = float(np.std(values))
        return cls(mean=float(np.mean(values)), std=std if std > 0 else 1.0)

    def transform(self, x):
        return (x - self.mean) / self.std

    def inverse(self, x):
        return x * self.std + self.mean

    def to_dict(self) -> dict:
        return {"mean": self.mean, "std": self.std}


def make_windows(values: np.ndarray, seq_len: int, pred_len: int) -> tuple[np.ndarray, np.ndarray]:
    """All stride-1 (input, target) windows: X (n, seq_len), Y (n, pred_len)."""
    values = np.asarray(values, dtype=np.float32)
    total = seq_len + pred_len
    if len(values) < total:
        raise ValueError(f"need at least {total} points, got {len(values)}")
    w = np.lib.stride_tricks.sliding_window_view(values, total)
    return w[:, :seq_len].copy(), w[:, seq_len:].copy()


@dataclass
class PreparedData:
    scaler: Scaler
    windows: dict[str, tuple[np.ndarray, np.ndarray]]  # scaled windows per split
    borders: dict[str, tuple[int, int]]
    index: pd.DatetimeIndex


def prepare(series: pd.Series, seq_len: int, pred_len: int) -> PreparedData:
    values = series.to_numpy(dtype=float)
    borders = split_borders(len(values), seq_len)
    scaler = Scaler.fit(values[slice(*borders["train"])])
    scaled = scaler.transform(values)
    windows = {k: make_windows(scaled[a:b], seq_len, pred_len) for k, (a, b) in borders.items()}
    return PreparedData(scaler=scaler, windows=windows, borders=borders, index=series.index)
