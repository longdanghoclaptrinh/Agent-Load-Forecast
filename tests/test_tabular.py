import io

import numpy as np
import pandas as pd
import pytest

from loadforecast.tabular import TableError, data_warnings, read_table, to_hourly

N = 720


def _daily(n, start="2024-03-01", freq="h", level=1500.0):
    t = pd.date_range(start, periods=n, freq=freq)
    hours = t.hour + t.minute / 60
    return t, np.asarray(level + 300 * np.sin(2 * np.pi * hours / 24), dtype=float)


def _codes(h):
    return [w["code"] for w in h.warnings]


def test_vietnamese_excel_day_first():
    t, v = _daily(N + 48)
    df = pd.DataFrame({"Thời gian": t.strftime("%d/%m/%Y %H:%M"), "Phụ tải (MW)": v})
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    h = to_hourly(read_table(buf.getvalue(), "data.xlsx"), N)
    assert h.time_col == "Thời gian" and h.value_col == "Phụ tải (MW)"
    assert h.series.index[-1] == t[-1] and len(h.series) == N
    assert _codes(h) == []


def test_month_first_csv_like_training_data():
    t, v = _daily(N)
    csv = pd.DataFrame({"Datetime": [f"{x.month}/{x.day}/{x.year} {x.hour}:00" for x in t], "load": v}).to_csv(index=False)
    h = to_hourly(read_table(csv.encode(), "x.csv"), N)
    assert h.series.index[0] == t[0] and np.allclose(h.series.to_numpy(), v)


def test_semicolon_csv_and_load_column_found_among_others():
    t, v = _daily(N)
    df = pd.DataFrame({"date": t, "temperature": 30.0 + 0 * v, "demand_mw": v})
    h = to_hourly(read_table(df.to_csv(index=False, sep=";").encode(), "x.csv"), N)
    assert h.value_col == "demand_mw"


def test_15_minute_data_is_averaged_to_hourly():
    t, v = _daily(N * 4, freq="15min")
    h = to_hourly(pd.DataFrame({"time": t, "load": v}), N)
    assert "RESAMPLED_TO_HOURLY" in _codes(h)
    assert h.series.index[-1] == t[-1].floor("h")
    assert h.series.iloc[-1] == pytest.approx(v[-4:].mean())


def test_duplicates_averaged_and_short_gaps_filled():
    t, v = _daily(N)
    df = pd.DataFrame({"time": t, "load": v})
    df = pd.concat([df, df.iloc[[10]].assign(load=v[10] + 2)]).drop(index=[100, 101]).reset_index(drop=True)
    h = to_hourly(df, N)
    assert {"DUPLICATE_TIMESTAMPS_AVERAGED", "FILLED_GAPS"} <= set(_codes(h))
    assert h.series.iloc[10] == pytest.approx(v[10] + 1)
    assert h.series.notna().all() and len(h.series) == N


@pytest.mark.parametrize("make, code", [
    (lambda t, v: pd.DataFrame({"time": t, "load": v}).drop(index=range(200, 210)), "INVALID_VALUES"),  # 10 h gap
    (lambda t, v: pd.DataFrame({"time": t, "load": v}).iloc[:500], "INSUFFICIENT_HISTORY"),
    (lambda t, v: pd.DataFrame({"time": t, "a": v, "b": v}), "AMBIGUOUS_COLUMN"),
    (lambda t, v: pd.DataFrame({"x": v, "y": v}), "COLUMN_NOT_FOUND"),
    (lambda t, v: pd.DataFrame({"time": t[::2], "load": v[::2]}), "UNSUPPORTED_FREQUENCY"),
])
def test_errors(make, code):
    t, v = _daily(N)
    with pytest.raises(TableError) as e:
        to_hourly(make(t, v), N)
    assert e.value.code == code


def test_explicit_columns_and_non_load_warning():
    t, v = _daily(N)
    df = pd.DataFrame({"when": t.astype(str), "a": v, "b": v + 1})
    h = to_hourly(df, N, time_col="when", value_col="b")
    assert h.series.iloc[0] == pytest.approx(v[0] + 1)
    assert "COLUMN_NAME_NOT_LOAD" in _codes(h)
    with pytest.raises(TableError) as e:
        to_hourly(df, N, value_col="nope")
    assert e.value.code == "COLUMN_NOT_FOUND"


def test_unsupported_and_broken_files():
    for name, code in [("a.xls", "UNSUPPORTED_FILE"), ("a.pdf", "UNSUPPORTED_FILE"), ("a.xlsx", "INVALID_FILE")]:
        with pytest.raises(TableError) as e:
            read_table(b"not really a file", name)
        assert e.value.code == code


def test_data_warnings():
    _, v = _daily(N)
    assert data_warnings(v) == []
    assert "NEGATIVE_VALUES" in [w["code"] for w in data_warnings(v - 5000)]
    assert [w["code"] for w in data_warnings(np.ones(N))] == ["CONSTANT_SERIES"]
    noise = np.random.default_rng(0).normal(size=N)
    assert [w["code"] for w in data_warnings(noise + 10)] == ["WEAK_DAILY_PATTERN"]
