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
    assert resp["type"] == "load_forecast.response" and resp["version"] == "1.1"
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


# ---- file input (payload 1.1) -------------------------------------------------

import base64

from loadforecast.handler import MAX_FILE_BYTES, make_file_request


def test_file_csv_text_base64_and_history_agree(series):
    csv_text = (ROOT / "data" / "vn_load_nc.csv").read_text()
    as_text = _ok(handle_message({"file": {"name": "vn.csv", "content": csv_text}}))
    as_b64 = _ok(handle_message({"file": {"name": "vn.csv",
                                          "content_base64": base64.b64encode(csv_text.encode()).decode()}}))
    via_history = _ok(handle_message({"history": series.to_numpy().tolist(),
                                      "last_timestamp": series.index[-1].isoformat()}))
    assert as_text["source"] == "file" and as_text["input"]["value_col"] == "load"
    assert as_text["forecast"] == as_b64["forecast"] == via_history["forecast"]
    assert as_text["unit"] == "same as input"


def test_excel_file_via_make_file_request(tmp_path, series):
    df = pd.DataFrame({"Ngày giờ": series.index.strftime("%d/%m/%Y %H:%M"), "Công suất (MW)": series.to_numpy()})
    path = tmp_path / "phu_tai.xlsx"
    df.to_excel(path, index=False)
    req = make_file_request(path, request_id="xl", unit="MW")
    assert "content_base64" in req["file"]
    resp = _ok(handle_message(json.dumps(req)))
    assert resp["request_id"] == "xl" and resp["unit"] == "MW"
    assert resp["history_end"] == series.index[-1].isoformat()
    assert resp["forecast"] == handle_message({})["forecast"]


def test_other_region_scale_is_handled(series):
    # Same shape at 1/20 of the level (e.g. a province in MW, or kW data): forecast scales with it.
    big = _ok(handle_message({"history": series.to_numpy().tolist()}))
    small = _ok(handle_message({"history": (series.to_numpy() / 20).tolist()}))
    for b, s in zip(big["forecast"], small["forecast"]):
        assert s["load"] == pytest.approx(b["load"] / 20, rel=1e-4)


def test_non_load_file_still_forecasts_with_warning(series):
    csv = pd.DataFrame({"time": series.index, "temperature": 25 + 5 * np.sin(np.arange(len(series)) * 2 * np.pi / 24)})
    resp = _ok(handle_message({"file": {"name": "t.csv", "content": csv.to_csv(index=False)}}))
    assert "COLUMN_NAME_NOT_LOAD" in [w["code"] for w in resp["warnings"]]


def test_sample_data_has_warning():
    assert [w["code"] for w in handle_message({})["warnings"]] == ["SAMPLE_DATA"]


@pytest.mark.parametrize("file, code", [
    ("abc", "INVALID_REQUEST"),
    ({"content": "a,b"}, "INVALID_REQUEST"),
    ({"name": "x.csv"}, "INVALID_REQUEST"),
    ({"name": "x.xlsx", "content": "a,b"}, "INVALID_REQUEST"),
    ({"name": "x.xlsx", "content_base64": "%%%not base64"}, "INVALID_REQUEST"),
    ({"name": "x.xls", "content_base64": base64.b64encode(b"x").decode()}, "UNSUPPORTED_FILE"),
    ({"name": "x.csv", "content": "time,load\n2021-01-01 00:00,1\n"}, "INSUFFICIENT_HISTORY"),
    ({"name": "x.csv", "content": "a" * (MAX_FILE_BYTES + 1)}, "FILE_TOO_LARGE"),
])
def test_bad_files(file, code):
    resp = handle_message({"request_id": 1, "file": file})
    assert resp["status"] == "error" and resp["error"]["code"] == code, resp


def test_value_col_must_be_string():
    resp = handle_message({"file": {"name": "x.csv", "content": "a"}, "value_col": 3})
    assert resp["error"]["code"] == "INVALID_REQUEST"
