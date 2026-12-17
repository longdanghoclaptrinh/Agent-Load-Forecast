from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("multipart")
from fastapi.testclient import TestClient  # noqa: E402

from loadforecast.handler import MAX_FILE_BYTES, handle_message  # noqa: E402
from loadforecast.web.app import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_XLSX = ROOT / "examples" / "sample_load.xlsx"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:  # runs the lifespan: loads the model
        yield c


def test_page_and_static_files(client):
    r = client.get("/")
    assert r.status_code == 200 and "Load Forecast Agent" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_info(client):
    i = client.get("/api/info").json()
    assert i["required_history_hours"] == 720 and i["horizon_hours"] == 24
    assert i["model"] == "TimeBase"


def test_sample_forecast_has_history_but_no_actuals(client):
    r = client.post("/api/forecast")
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ok"
    assert body["source"] == "sample_data" and len(body["forecast"]) == 24
    assert len(body["history"]) == 72
    assert body["history"][-1]["timestamp"] == body["history_end"]
    # the sample data ends 2021-07-29 23:00, so the next 24 hours have no actual values
    assert body["actuals"] == {} and body["mape"] is None


def test_excel_upload_is_compared_with_actuals(client):
    with SAMPLE_XLSX.open("rb") as f:
        r = client.post("/api/forecast", files={"file": ("sample_load.xlsx", f)}, data={"unit": "MW"})
    body = r.json()
    assert r.status_code == 200, body
    assert body["source"] == "file" and body["unit"] == "MW"
    assert body["forecast"][0]["timestamp"] == "2021-07-21T00:00:00"
    assert len(body["actuals"]) == 24
    assert 0 < body["mape"] < 10


def test_bad_inputs(client):
    r = client.post("/api/forecast", files={"file": ("load.pdf", b"%PDF")})
    assert r.status_code == 422 and r.json()["error"]["code"] == "UNSUPPORTED_FILE"

    r = client.post("/api/forecast", files={"file": ("load.csv", b"Datetime,load\n2021-01-01 00:00,1\n")})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INSUFFICIENT_HISTORY"

    r = client.post("/api/forecast", files={"file": ("big.csv", b"x" * (MAX_FILE_BYTES + 1))})
    assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE"

    with SAMPLE_XLSX.open("rb") as f:
        r = client.post("/api/forecast", files={"file": ("sample_load.xlsx", f)}, data={"value_col": "nope"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "COLUMN_NOT_FOUND"


def test_handler_history_option_is_off_by_default():
    assert "history" not in handle_message({})
    resp = handle_message({"history": [1.0 + (i % 24) for i in range(800)]}, history_hours=5)
    assert [p["load"] for p in resp["history"]] == [1.0 + (i % 24) for i in range(795, 800)]
    assert all(p["timestamp"] is None for p in resp["history"])  # no last_timestamp given
