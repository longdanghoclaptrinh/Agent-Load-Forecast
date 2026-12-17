"""FastAPI app: the page, plus a small JSON API around `handle_message`.

    GET  /                            the page (static/index.html)
    GET  /api/info                    model facts for the page header
    POST /api/forecast                multipart: file? time_col? value_col? unit? sheet?
                                      no file -> forecast from the bundled sample data
    GET  /api/examples/sample_load.xlsx   example file to try the upload

/api/forecast returns the `load_forecast.response` payload plus:
    history  last HISTORY_HOURS input hours, for the chart
    actuals  {timestamp: load} for forecast hours found in data/vn_load_nc.csv (demo comparison)
    mape     mean absolute % error over those hours, or null
HTTP status: 200 ok, 422 request / data error, 500 INTERNAL_ERROR. The body is always JSON.
"""

from __future__ import annotations

import base64
import logging
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..data import load_series
from ..handler import MAX_FILE_BYTES, REQUEST_TYPE, SAMPLE_CSV, handle_message
from ..predictor import DEFAULT_MODEL_PATH, get_forecaster

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
EXAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "examples"
HISTORY_HOURS = 72
ALLOWED_SUFFIXES = (".csv", ".txt", ".xlsx", ".xlsm")


@lru_cache(maxsize=1)
def _actual_series() -> dict[str, float]:
    """timestamp (ISO) -> actual load from the bundled VN data, to compare forecasts with."""
    try:
        s = load_series(SAMPLE_CSV)
    except (OSError, ValueError) as e:
        log.warning("cannot read %s for comparison: %s", SAMPLE_CSV, e)
        return {}
    return {ts.isoformat(): float(v) for ts, v in s.items()}


def _compare(response: dict) -> dict:
    """Add `actuals` and `mape` for forecast hours that exist in the VN data."""
    actuals = _actual_series()
    found, errors = {}, []
    for p in response.get("forecast", []):
        actual = actuals.get(p.get("timestamp"))
        if actual is None:
            continue
        found[p["timestamp"]] = actual
        if actual:
            errors.append(abs(p["load"] - actual) / actual * 100)
    return {"actuals": found, "mape": round(sum(errors) / len(errors), 3) if errors else None}


def _sheet(value: str | None) -> str | int | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    return int(value) if value.isdigit() else value


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = {"type": "load_forecast.response", "status": "error", "error": {"code": code, "message": message}}
    return JSONResponse(body, status_code=status)


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_forecaster()  # load the model once, so the first request is not slow
    log.info("model loaded from %s", DEFAULT_MODEL_PATH)
    yield


app = FastAPI(title="Load Forecast Agent", lifespan=lifespan, docs_url="/api/docs", redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/info")
def info() -> dict:
    fc = get_forecaster()
    meta = fc.meta
    metrics = (meta.get("test_metrics") or {}).get("TimeBase") or {}
    return {
        "model": meta.get("model", "TimeBase"),
        "unit": meta.get("unit", "MW"),
        "required_history_hours": fc.required_history,
        "horizon_hours": fc.cfg.pred_len,
        "n_parameters": meta.get("n_parameters"),
        "data_start": meta.get("data_start"),
        "data_end": meta.get("data_end"),
        "test_mape_pct": round(metrics["MAPE_pct"], 2) if "MAPE_pct" in metrics else None,
        "test_mae": round(metrics["MAE"], 1) if "MAE" in metrics else None,
        "max_file_bytes": MAX_FILE_BYTES,
    }


# A plain `def`: FastAPI runs it in a worker thread, so CPU-bound forecasting does not block the server.
@app.post("/api/forecast")
def forecast(file: UploadFile | None = File(None),
             time_col: str | None = Form(None),
             value_col: str | None = Form(None),
             unit: str | None = Form(None),
             sheet: str | None = Form(None)) -> JSONResponse:
    payload: dict = {"type": REQUEST_TYPE, "request_id": "web"}
    if file is not None and file.filename:
        name = Path(file.filename).name
        if not name.lower().endswith(ALLOWED_SUFFIXES):
            return _error(422, "UNSUPPORTED_FILE", f"unsupported file type {name!r}; use .csv or .xlsx")
        raw = file.file.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            return _error(413, "FILE_TOO_LARGE", f"file is larger than {MAX_FILE_BYTES} bytes")
        payload["file"] = {"name": name, "content_base64": base64.b64encode(raw).decode("ascii")}
        if (s := _sheet(sheet)) is not None:
            payload["file"]["sheet"] = s
    for key, value in (("time_col", time_col), ("value_col", value_col), ("unit", unit)):
        if value and value.strip():
            payload[key] = value.strip()

    response = handle_message(payload, get_forecaster(), history_hours=HISTORY_HOURS)
    if response.get("status") == "ok":
        response.update(_compare(response))
        return JSONResponse(response)
    code = (response.get("error") or {}).get("code")
    return JSONResponse(response, status_code=500 if code == "INTERNAL_ERROR" else 422)


@app.get("/api/examples/sample_load.xlsx", include_in_schema=False)
def example_file() -> FileResponse:
    return FileResponse(EXAMPLES_DIR / "sample_load.xlsx", filename="sample_load.xlsx")
