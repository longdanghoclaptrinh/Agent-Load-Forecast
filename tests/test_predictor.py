import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from loadforecast import LoadForecaster, forecast
from loadforecast.data import load_series

ROOT = Path(__file__).resolve().parent.parent
CSV = ROOT / "data" / "vn_load_nc.csv"


@pytest.fixture(scope="module")
def fc():
    return LoadForecaster.load()


@pytest.fixture(scope="module")
def series():
    return load_series(CSV)


def test_forecast_returns_24_hourly_values_as_json(fc, series):
    out = forecast(series.to_numpy()[-720:], series.index[-1])
    json.dumps(out)  # must be JSON-serialisable
    assert out["model"] == "TimeBase" and out["unit"] == "MW" and out["horizon_hours"] == 24
    assert len(out["forecast"]) == 24
    stamps = pd.to_datetime([f["timestamp"] for f in out["forecast"]])
    assert stamps[0] == series.index[-1] + pd.Timedelta(hours=1)
    assert (np.diff(stamps.values) == np.timedelta64(1, "h")).all()
    loads = np.array([f["load"] for f in out["forecast"]])
    assert np.isfinite(loads).all()
    lo, hi = series.min(), series.max()
    assert ((loads > 0.5 * lo) & (loads < 1.5 * hi)).all()


def test_longer_history_uses_last_720_values(fc, series):
    full = fc.predict(series.to_numpy())
    last = fc.predict(series.to_numpy()[-720:])
    assert np.allclose(full, last)


def test_without_timestamp(fc, series):
    out = fc.forecast(series.to_numpy()[-720:])
    assert out["history_end"] is None and out["forecast"][0]["timestamp"] is None


def test_rejects_bad_input(fc, series):
    with pytest.raises(ValueError, match="at least 720"):
        fc.predict(series.to_numpy()[-100:])
    bad = series.to_numpy()[-720:].copy()
    bad[5] = np.nan
    with pytest.raises(ValueError, match="NaN"):
        fc.predict(bad)


def test_forecast_from_csv_matches_manual_call(fc, series):
    assert fc.forecast_from_csv(CSV) == fc.forecast(series.to_numpy(), series.index[-1])


def test_model_beats_naive_baseline_on_test_set(fc):
    m = fc.meta["test_metrics"]
    assert m["TimeBase"]["MAE"] < m["naive_yesterday"]["MAE"]
    assert m["TimeBase"]["MAPE_pct"] < 5.0
