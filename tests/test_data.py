import numpy as np
import pandas as pd
import pytest

from loadforecast.data import Scaler, load_series, make_windows, prepare, split_borders


def _write_csv(tmp_path, stamps, values):
    p = tmp_path / "load.csv"
    pd.DataFrame({"Datetime": [t.strftime("%m/%d/%Y %H:%M") for t in stamps], "load": values}).to_csv(p, index=False)
    return p


def test_load_series_parses_and_sorts(tmp_path):
    stamps = pd.date_range("2021-01-01", periods=48, freq="h")
    p = _write_csv(tmp_path, stamps[::-1], np.arange(48)[::-1])
    s = load_series(p)
    assert s.index.is_monotonic_increasing and s.iloc[0] == 0 and len(s) == 48


def test_load_series_rejects_gaps(tmp_path):
    stamps = pd.date_range("2021-01-01", periods=48, freq="h").delete(10)
    with pytest.raises(ValueError, match="not continuous hourly"):
        load_series(_write_csv(tmp_path, stamps, np.arange(47)))


def test_load_series_rejects_missing_values(tmp_path):
    stamps = pd.date_range("2021-01-01", periods=5, freq="h")
    with pytest.raises(ValueError, match="missing"):
        load_series(_write_csv(tmp_path, stamps, [1, 2, None, 4, 5]))


def test_windows_and_borders():
    x, y = make_windows(np.arange(10), seq_len=4, pred_len=2)
    assert x.shape == (5, 4) and y.shape == (5, 2)
    assert list(x[0]) == [0, 1, 2, 3] and list(y[0]) == [4, 5]

    b = split_borders(5040, seq_len=720)
    assert b["train"] == (0, 3528) and b["test"] == (5040 - 1008 - 720, 5040)
    # Targets of val and test never overlap with train targets.
    assert b["val"][0] + 720 == b["train"][1]


def test_scaler_roundtrip_and_fit_on_train_only():
    s = Scaler.fit(np.array([1.0, 2.0, 3.0]))
    v = np.array([5.0, -1.0])
    assert np.allclose(s.inverse(s.transform(v)), v)

    series = pd.Series(np.r_[np.zeros(3528), np.full(1512, 100.0)],
                       index=pd.date_range("2021-01-01", periods=5040, freq="h"))
    assert prepare(series, 720, 24).scaler.mean == 0.0
