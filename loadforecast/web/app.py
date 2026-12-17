"""FastAPI app: the page, plus a small JSON API around `handle_message`.

    GET  /                            the page (static/index.html)
    GET  /api/info                    model facts and the chat engine, for the page header
    POST /api/forecast                multipart: file? time_col? value_col? unit? sheet? session_id?
                                      no file -> forecast from the bundled sample data
    POST /api/chat                    multipart: message, session_id, and optionally a newly chosen
                                      file + options (stored for the chat, not forecast yet)
    GET  /api/examples/sample_load.xlsx   example file to try the upload

/api/forecast returns the `load_forecast.response` payload plus:
    history  last HISTORY_HOURS input hours, for the chart
    actuals  {timestamp: load} for forecast hours found in data/vn_load_nc.csv (demo comparison)
    mape     mean absolute % error over those hours, or null
    hint     Vietnamese explanation on the error and on each warning
HTTP status: 200 ok, 413/422 request or data error, 500 INTERNAL_ERROR. The body is always JSON.

/api/chat returns {"reply", "engine": "gemini" | "rules", "notice", "forecast"}; `forecast` is a
full /api/forecast-style response when the chat ran a new forecast, else null.
"""

from __future__ import annotations

import base64
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..handler import MAX_FILE_BYTES, REQUEST_TYPE
from ..predictor import DEFAULT_MODEL_PATH, get_forecaster
from . import chat
from .messages_vi import add_hints
from .service import model_facts, run_forecast

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
EXAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "examples"
ALLOWED_SUFFIXES = (".csv", ".txt", ".xlsx", ".xlsm")

chat.load_env_file()  # GEMINI_API_KEY / GEMINI_MODEL may live in .env (git-ignored)


class UploadError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = {"type": "load_forecast.response", "status": "error", "error": {"code": code, "message": message}}
    return JSONResponse(add_hints(body), status_code=status)


def _sheet(value: str | None) -> str | int | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    return int(value) if value.isdigit() else value


def _file_request(file: UploadFile | None, time_col, value_col, unit, sheet) -> dict:
    """Payload fields (file + options) for an uploaded file; {} without a file."""
    fields: dict = {}
    if file is not None and file.filename:
        name = Path(file.filename).name
        if not name.lower().endswith(ALLOWED_SUFFIXES):
            raise UploadError(422, "UNSUPPORTED_FILE", f"unsupported file type {name!r}; use .csv or .xlsx")
        raw = file.file.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise UploadError(413, "FILE_TOO_LARGE", f"file is larger than {MAX_FILE_BYTES} bytes")
        fields["file"] = {"name": name, "content_base64": base64.b64encode(raw).decode("ascii")}
        if (s := _sheet(sheet)) is not None:
            fields["file"]["sheet"] = s
    for key, value in (("time_col", time_col), ("value_col", value_col), ("unit", unit)):
        if value and value.strip():
            fields[key] = value.strip()
    return fields


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_forecaster()  # load the model once, so the first request is not slow
    info = chat.engine_info()
    log.info("model loaded from %s; chat engine: %s %s", DEFAULT_MODEL_PATH, info["engine"], info["model"] or "")
    yield


app = FastAPI(title="Load Forecast Agent", lifespan=lifespan, docs_url="/api/docs", redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/info")
def info() -> dict:
    return {**model_facts(), "chat": chat.engine_info()}


# Plain `def` endpoints: FastAPI runs them in a worker thread, so forecasting and Gemini calls
# do not block the server.
@app.post("/api/forecast")
def forecast(file: UploadFile | None = File(None),
             time_col: str | None = Form(None),
             value_col: str | None = Form(None),
             unit: str | None = Form(None),
             sheet: str | None = Form(None),
             session_id: str | None = Form(None)) -> JSONResponse:
    try:
        fields = _file_request(file, time_col, value_col, unit, sheet)
    except UploadError as e:
        return _error(e.status, e.code, e.message)

    response = run_forecast({"type": REQUEST_TYPE, "request_id": "web", **fields})
    chat.remember(session_id, file_request=fields if "file" in fields else None, response=response)
    if response.get("status") == "ok":
        return JSONResponse(response)
    code = (response.get("error") or {}).get("code")
    return JSONResponse(response, status_code=500 if code == "INTERNAL_ERROR" else 422)


@app.post("/api/chat")
def chat_endpoint(message: str = Form(""),
                  session_id: str | None = Form(None),
                  file: UploadFile | None = File(None),
                  time_col: str | None = Form(None),
                  value_col: str | None = Form(None),
                  unit: str | None = Form(None),
                  sheet: str | None = Form(None)) -> JSONResponse:
    try:
        fields = _file_request(file, time_col, value_col, unit, sheet)
    except UploadError as e:
        return JSONResponse({"reply": f"File chưa dùng được: {e.message}", "engine": "rules",
                             "notice": None, "forecast": None})
    if "file" in fields:
        chat.remember(session_id, file_request=fields)
    return JSONResponse(chat.answer(session_id, message))


@app.get("/api/examples/sample_load.xlsx", include_in_schema=False)
def example_file() -> FileResponse:
    return FileResponse(EXAMPLES_DIR / "sample_load.xlsx", filename="sample_load.xlsx")
