import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from loadforecast.data import load_series
from loadforecast.handler import handle_message, handle_message_json, main

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


@pytest.fixture(scope="module")
def series():
    return load_series(ROOT / "data" / "vn_load_nc.csv")


def _ok(resp):
    assert resp["status"] == "ok", resp
    assert resp["type"] == "load_forecast.response" and resp["version"] == "1.0"
    assert len(resp["forecast"]) == 24
    json.dumps(resp)
    return resp


def test_empty_request_uses_sample_data(series):
    for payload in ({}, "", b"{}", json.dumps({"request_id": 7})):
        resp = _ok(handle_message(payload))
        assert resp["source"] == "sample_data"
        assert resp["history_end"] == series.index[-1].isoformat()
    assert handle_message({"request_id": "r1"})["request_id"] == "r1"


def test_numbers_and_objects_forms_give_same_forecast():
    a = _ok(handle_message((EXAMPLES / "request_with_history.json").read_text()))
    b = _ok(handle_message((EXAMPLES / "request_with_timestamps.json").read_text()))
    assert a["source"] == b["source"] == "request"
    assert a["forecast"] == b["forecast"]
    assert a["forecast"][0]["timestamp"] == "2021-07-21T00:00:00"


def test_example_forecast_is_close_to_actual(series):
    resp = handle_message((EXAMPLES / "request_with_history.json").read_text())
    pred = np.array([f["load"] for f in resp["forecast"]])
    actual = series.loc["2021-07-21"].to_numpy()
    assert np.mean(np.abs(pred - actual) / actual) < 0.10


def test_objects_form_is_sorted_by_timestamp():
    req = json.loads((EXAMPLES / "request_with_timestamps.json").read_text())
    expected = handle_message(req)
    req["history"] = req["history"][::-1]
    assert handle_message(req)["forecast"] == expected["forecast"]


@pytest.mark.parametrize("payload, code", [
    ("{not json", "INVALID_JSON"),
    ("[1, 2]", "INVALID_REQUEST"),
    ({"type": "something_else"}, "INVALID_REQUEST"),
    ({"history": "abc"}, "INVALID_REQUEST"),
    ({"history": [1.0] * 100}, "INSUFFICIENT_HISTORY"),
    ({"history": [1.0] * 719 + ["x"]}, "INVALID_VALUES"),
    ({"history": [1.0] * 719 + [True]}, "INVALID_VALUES"),
    ({"history": [1.0] * 719 + [float("nan")]}, "INVALID_VALUES"),
    ({"history": [1.0] * 720, "last_timestamp": "not a date"}, "INVALID_REQUEST"),
    ({"history": [1.0] * 20_000}, "INVALID_REQUEST"),
    ({"history": [{"timestamp": "2021-01-01T00:00:00"}]}, "INVALID_REQUEST"),
])
def test_bad_requests_return_error_not_exception(payload, code):
    resp = handle_message(payload)
    assert resp["status"] == "error" and resp["error"]["code"] == code, resp
    assert "forecast" not in resp


def test_objects_with_missing_hour_rejected():
    stamps = pd.date_range("2021-01-01", periods=721, freq="h").delete(100)
    resp = handle_message({"request_id": "gap",
                           "history": [{"timestamp": t.isoformat(), "load": 1.0} for t in stamps]})
    assert resp["status"] == "error" and resp["error"]["code"] == "INVALID_VALUES"
    assert resp["request_id"] == "gap"


def test_json_wrapper_and_cli(capsys):
    assert json.loads(handle_message_json("{}"))["status"] == "ok"
    main([str(EXAMPLES / "request_sample_data.json")])
    assert json.loads(capsys.readouterr().out)["request_id"] == "demo-sample"
