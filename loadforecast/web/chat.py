"""Q&A for the web UI ("Hỏi đáp").

With GEMINI_API_KEY set, questions go to Gemini, which calls local tools (run the forecast,
read the last forecast, explain a code, model facts). The forecast itself always runs on
this machine; Gemini only sees the question and the summarised numbers, never the file.
Without a key, or when Gemini fails (quota, network, bad key), a keyword-based answer is
given instead, so the chat always replies.

    python -m loadforecast.web.chat --check    # test the key and list usable models
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..handler import REQUEST_TYPE
from ..tabular import _plain
from .messages_vi import ERRORS, WARNINGS, hint
from .service import model_facts, run_forecast

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_MODEL = "gemini-flash-latest"   # alias for the current Flash model (needs API v1beta)
DEFAULT_FALLBACK_MODEL = "gemini-flash-lite-latest"   # tried when the main model is overloaded
CALL_TIMEOUT_MS = 20_000
MAX_MESSAGE_CHARS = 2000
MAX_TURNS = 8            # earlier question/answer pairs sent back to Gemini
MAX_TOOL_ROUNDS = 5
SESSION_TTL = 2 * 3600   # seconds
MAX_SESSIONS = 50
SESSION_ID_RE = re.compile(r"[A-Za-z0-9-]{8,64}")


# -- settings ----------------------------------------------------------------------------------

def load_env_file(path: Path = PROJECT_ROOT / ".env") -> None:
    """Read KEY=VALUE lines from .env (git-ignored) without overriding real environment variables."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def api_key() -> str | None:
    return (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip() or None


def model_name() -> str:
    return (os.environ.get("GEMINI_MODEL") or "").strip() or DEFAULT_MODEL


def fallback_model_name() -> str | None:
    """GEMINI_FALLBACK_MODEL; set it to 'none' to disable the fallback."""
    value = os.environ.get("GEMINI_FALLBACK_MODEL")
    value = DEFAULT_FALLBACK_MODEL if value is None else value.strip()
    return None if value.lower() in ("", "none", "off") or value == model_name() else value


def engine_info() -> dict:
    if api_key():
        return {"engine": "gemini", "model": model_name()}
    return {"engine": "rules", "model": None}


# -- sessions ----------------------------------------------------------------------------------

@dataclass
class Session:
    file_request: dict | None = None    # {"file": ..., "time_col": ...} of the last uploaded file
    last: dict | None = None             # last forecast response (ok or error)
    turns: list[tuple[str, str]] = field(default_factory=list)   # ("user" | "model", text)
    touched: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class SessionStore:
    """In-memory sessions (one per browser tab), dropped after SESSION_TTL or beyond MAX_SESSIONS."""

    def __init__(self):
        self._items: OrderedDict[str, Session] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, session_id: str | None) -> Session:
        if not session_id or not SESSION_ID_RE.fullmatch(session_id):
            return Session()  # no id: a throw-away session
        now = time.monotonic()
        with self._lock:
            for sid in [k for k, s in self._items.items() if now - s.touched > SESSION_TTL]:
                del self._items[sid]
            s = self._items.get(session_id)
            if s is None:
                s = self._items[session_id] = Session()
                while len(self._items) > MAX_SESSIONS:
                    self._items.popitem(last=False)
            s.touched = now
            self._items.move_to_end(session_id)
            return s


sessions = SessionStore()


# -- formatting --------------------------------------------------------------------------------

def vn(x: float | None, digits: int = 1) -> str:
    """35980.04 -> '35.980,0'"""
    if x is None:
        return "–"
    return f"{x:,.{digits}f}".replace(",", "\0").replace(".", ",").replace("\0", ".")


def _label(ts: str | None, year: bool = False) -> str | None:
    if not ts:
        return None
    d, t = ts.split("T")
    y, m, day = d.split("-")
    return f"{day}/{m}{'/' + y if year else ''} {t[:5]}"


def _unit(resp: dict) -> str:
    u = resp.get("unit")
    return "" if not u or u == "same as input" else u


def summarize(resp: dict | None) -> dict:
    """The last forecast in a compact, model-friendly form."""
    if resp is None:
        return {"available": False, "note": "Chưa có kết quả dự báo nào trong phiên này."}
    if resp.get("status") != "ok":
        err = resp.get("error") or {}
        return {"available": False, "status": "error", "code": err.get("code"),
                "message": err.get("message"), "hint": hint(err.get("code"))}
    fc = resp["forecast"]
    actuals = resp.get("actuals") or {}
    rows = []
    for p in fc:
        row = {"time": _label(p.get("timestamp")) or f"+{p['step']}h", "load": round(p["load"], 1)}
        actual = actuals.get(p.get("timestamp"))
        if actual:
            row["actual"] = round(actual, 1)
            row["error_pct"] = round((p["load"] - actual) / actual * 100, 2)
        rows.append(row)
    loads = [p["load"] for p in fc]
    peak, low = loads.index(max(loads)), loads.index(min(loads))
    inp = resp.get("input") or {}
    if resp.get("source") == "file":
        data = f"file {inp.get('file')} (cột thời gian '{inp.get('time_col')}', cột phụ tải '{inp.get('value_col')}')"
    elif resp.get("source") == "sample_data":
        data = "dữ liệu mẫu phụ tải VN năm 2021"
    else:
        data = "mảng history gửi lên"
    return {
        "available": True,
        "data": data,
        "unit": _unit(resp) or "giống đơn vị của dữ liệu gửi lên",
        "history_end": _label(resp.get("history_end"), year=True),
        "forecast": rows,
        "peak": rows[peak],
        "low": rows[low],
        "mean": round(sum(loads) / len(loads), 1),
        "mape_vs_actual_pct": resp.get("mape"),
        "warnings": [{"code": w.get("code"), "meaning": hint(w.get("code")) or w.get("message")}
                     for w in resp.get("warnings") or []],
    }


# -- tools (used by Gemini and by the rules) ----------------------------------------------------

TOOLS = [
    {"name": "run_forecast",
     "description": "Chạy dự báo phụ tải 24 giờ tới trên máy của người dùng. source='file': dùng file "
                    "người dùng đã tải lên trang; source='sample': dùng dữ liệu mẫu phụ tải VN năm 2021. "
                    "Kết quả cũng hiện lên biểu đồ và bảng của trang. Trả về tóm tắt kết quả.",
     "parameters": {"type": "object",
                    "properties": {"source": {"type": "string", "enum": ["file", "sample"]}},
                    "required": ["source"]}},
    {"name": "get_forecast",
     "description": "Lấy kết quả dự báo gần nhất trong phiên: 24 giờ (thời điểm, giá trị, giá trị thực "
                    "tế và sai số % nếu có), cao điểm, thấp điểm, trung bình, MAPE so với thực tế, "
                    "cảnh báo. Nếu lần chạy gần nhất bị lỗi, trả về mã lỗi."},
    {"name": "explain_code",
     "description": "Giải thích một mã lỗi hoặc mã cảnh báo của agent, ví dụ INSUFFICIENT_HISTORY, "
                    "WEAK_DAILY_PATTERN.",
     "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}},
    {"name": "model_info",
     "description": "Thông tin mô hình TimeBase: số tham số, dữ liệu train, cách dự báo, độ chính xác "
                    "trên tập test so với cách dự báo đơn giản, hạn chế."},
]

MODEL_NOTES = (
    "TimeBase (Huang và cộng sự, ICML 2025): nhận 720 giờ gần nhất (30 ngày), cắt thành 30 đoạn 24 giờ, "
    "trích 6 thành phần cơ sở rồi ghép thành 24 giờ tiếp theo. Mỗi đoạn đầu vào được chuẩn hoá theo "
    "chính nó nên dự báo có cùng đơn vị và mức với dữ liệu gửi lên. Train trên phụ tải VN 01/01–29/07/2021, "
    "chia 7:1:2 theo thời gian. Hạn chế: chưa thấy mùa thu, mùa đông, Tết và dữ liệu sau 2021; với nơi "
    "khác nên train lại nếu có vài tháng dữ liệu. Không dùng thời tiết."
)


def _run(session: Session, source: str) -> tuple[dict, dict | None]:
    if source == "file":
        if not session.file_request:
            return {"error": "Người dùng chưa tải file nào lên trang. Hãy nhờ họ chọn file, "
                             "hoặc dùng source='sample'."}, None
        payload = {"type": REQUEST_TYPE, "request_id": "chat", **session.file_request}
    else:
        payload = {"type": REQUEST_TYPE, "request_id": "chat"}
    resp = run_forecast(payload)
    session.last = resp
    return summarize(resp), resp


def call_tool(session: Session, name: str, args: dict) -> tuple[dict, dict | None]:
    """Run one tool. Returns (result for the model, new forecast response for the page or None)."""
    if name == "run_forecast":
        return _run(session, "file" if args.get("source") == "file" else "sample")
    if name == "get_forecast":
        return summarize(session.last), None
    if name == "explain_code":
        code = str(args.get("code", "")).strip().upper()
        kind = "lỗi" if code in ERRORS else "cảnh báo" if code in WARNINGS else None
        return ({"code": code, "kind": kind, "meaning": hint(code)} if kind
                else {"error": f"không có mã {code!r}", "known_codes": sorted(ERRORS) + sorted(WARNINGS)}), None
    if name == "model_info":
        return {**model_facts(), "notes": MODEL_NOTES}, None
    return {"error": f"không có tool {name!r}"}, None


# -- Gemini ------------------------------------------------------------------------------------

SYSTEM_PROMPT = """Bạn là trợ lý của trang web "Load Forecast Agent": dự báo phụ tải điện 24 giờ tới bằng mô hình TimeBase.

Quy tắc:
- Trả lời bằng tiếng Việt, ngắn gọn: vài câu hoặc một danh sách ngắn. Có thể dùng **in đậm** và gạch đầu dòng; không dùng bảng hay tiêu đề.
- Mọi con số (phụ tải, sai số, thông số mô hình) phải lấy từ tool. Không tự đoán hay bịa số.
- Viết số theo kiểu Việt Nam (35.980,0) và ghi đơn vị nếu biết; nếu đơn vị là "giống đơn vị của dữ liệu gửi lên" thì không tự thêm MW.
- Cần kết quả dự báo mà phiên chưa có: gọi run_forecast, dùng source='file' nếu người dùng đã tải file, nếu không dùng 'sample' và nói rõ đó là dữ liệu mẫu năm 2021.
- Người dùng muốn dự báo lại hoặc dự báo từ dữ liệu khác: gọi run_forecast.
- Hỏi về cảnh báo hay lỗi: dùng explain_code. Hỏi về mô hình hay độ chính xác chung: dùng model_info.
- Câu hỏi ngoài phạm vi (dự báo phụ tải, mô hình, cách dùng trang): từ chối lịch sự trong một câu.

Cách dùng trang: kéo thả file CSV/Excel (ít nhất 30 ngày liên tục theo giờ, có cột thời gian và cột phụ tải, tối đa 5 MB) rồi bấm "Dự báo từ file", hoặc bấm "Dùng dữ liệu mẫu". Khi agent đoán sai cột, ghi tên cột trong "Tuỳ chọn". Dữ liệu 5–30 phút được gộp thành theo giờ; khoảng trống tối đa 3 giờ được nội suy."""


def _session_state(session: Session) -> str:
    file = (session.file_request or {}).get("file", {}).get("name")
    last = session.last
    if last is None:
        result = "chưa có"
    elif last.get("status") == "ok":
        result = f"có (nguồn: {summarize(last)['data']})"
    else:
        result = f"lần chạy gần nhất bị lỗi {(last.get('error') or {}).get('code')}"
    return f"\n\nTrạng thái phiên: file đã tải lên: {file or 'chưa có'}; kết quả dự báo: {result}."


@lru_cache(maxsize=4)
def _client(key: str):
    from google import genai
    from google.genai import types
    # the *-latest model aliases exist only on v1beta; no SDK retries: an overloaded model
    # is answered by switching to the fallback model instead (see _generate)
    return genai.Client(api_key=key, http_options=types.HttpOptions(
        api_version="v1beta", timeout=CALL_TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1)))


def _overloaded(e: Exception) -> bool:
    """Server-side or timeout errors, worth retrying on another model."""
    return getattr(e, "code", None) in (500, 502, 503, 504) or "timeout" in type(e).__name__.lower()


OVERLOAD_COOLDOWN = 120.0   # seconds an overloaded model is skipped (while another is left)
_cooldown_until: dict[str, float] = {}


def _generate(client, models: list[str], contents, config):
    """generate_content on the first model that is not overloaded. An overloaded model is dropped
    from `models` for the rest of the turn and skipped for OVERLOAD_COOLDOWN seconds in later
    turns, so questions do not each wait for its timeout. Returns (response, model used)."""
    now = time.monotonic()
    while len(models) > 1 and _cooldown_until.get(models[0], 0) > now:
        models.pop(0)
    while True:
        model = models[0]
        try:
            resp = client.models.generate_content(model=model, contents=contents, config=config)
            _cooldown_until.pop(model, None)
            return resp, model
        except Exception as e:
            if not _overloaded(e) or len(models) == 1:
                raise
            log.warning("Gemini model %s overloaded (%s); trying %s", model, e, models[1])
            _cooldown_until[model] = time.monotonic() + OVERLOAD_COOLDOWN
            models.pop(0)


def _gemini_answer(session: Session, text: str) -> tuple[str, dict | None, str]:
    """Returns (reply, new forecast or None, model used)."""
    from google.genai import types

    client = _client(api_key())
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT + _session_state(session),
        tools=[types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t["name"], description=t["description"],
                                      parameters_json_schema=t.get("parameters"))
            for t in TOOLS])],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        temperature=0.3,
    )
    contents = [types.Content(role=role, parts=[types.Part.from_text(text=t)])
                for role, t in session.turns[-2 * MAX_TURNS:]]
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=text)]))

    models = [model_name()] + ([fallback_model_name()] if fallback_model_name() else [])
    updated = None
    for _ in range(MAX_TOOL_ROUNDS):
        resp, used = _generate(client, models, contents, config)
        calls = resp.function_calls or []
        if not calls:
            reply = (resp.text or "").strip() or "Mình chưa có câu trả lời, bạn hỏi lại theo cách khác nhé."
            return reply, updated, used
        contents.append(resp.candidates[0].content)   # keeps the model's call (and thought signature)
        parts = []
        for fc in calls:
            result, new = call_tool(session, fc.name, dict(fc.args or {}))
            updated = new or updated
            log.info("chat tool %s(%s)", fc.name, dict(fc.args or {}))
            parts.append(types.Part.from_function_response(name=fc.name, response={"result": result},
                                                           id=getattr(fc, "id", None)))
        contents.append(types.Content(role="user", parts=parts))   # v1beta accepts only user / model
    return "Câu hỏi cần quá nhiều bước, bạn hỏi ngắn gọn hơn nhé.", updated, models[0]


def _gemini_notice(e: Exception) -> str:
    code = getattr(e, "code", None)
    if code == 429:
        return "Gemini đã hết lượt gọi (giới hạn của API key). Tạm thời trả lời theo luật."
    if code in (400, 401, 403) and "key" in str(e).lower():
        return "API key Gemini không hợp lệ hoặc chưa được bật. Tạm thời trả lời theo luật."
    if code == 404:
        return f"Không tìm thấy model {model_name()!r}. Đặt GEMINI_MODEL sang model khác. Tạm thời trả lời theo luật."
    if _overloaded(e):
        return "Máy chủ Gemini đang quá tải hoặc phản hồi chậm. Tạm thời trả lời theo luật."
    return f"Không gọi được Gemini ({type(e).__name__}). Tạm thời trả lời theo luật."


# -- rules (no key, or Gemini failed) ----------------------------------------------------------

HELP = ("Mình trả lời được các câu như:\n"
        "- **Dự báo từ dữ liệu mẫu** / **Dự báo từ file của tôi**\n"
        "- Giờ nào **cao điểm**, **thấp điểm**? **Trung bình** bao nhiêu?\n"
        "- Phụ tải **lúc 18 giờ** là bao nhiêu?\n"
        "- **Sai số so với thực tế** thế nào?\n"
        "- Các **cảnh báo** nghĩa là gì?\n"
        "- **Mô hình** TimeBase là gì, chính xác cỡ nào?")


def _norm(text: str) -> str:
    """Lower-case, no accents: 'Giờ nào cao điểm?' -> 'gio nao cao diem' (đ has no decomposition)."""
    return _plain(text.replace("đ", "d").replace("Đ", "D"))


def _has(q: str, *words: str) -> bool:
    return any(re.search(rf"\b{w}\b", q) for w in words)


def _rules_answer(session: Session, text: str) -> tuple[str, dict | None]:
    q = _norm(text)
    codes = [c for c in re.findall(r"[A-Z][A-Z_]{4,}", text) if c in ERRORS or c in WARNINGS]
    hour = re.search(r"\b(\d{1,2})\s*(?:h|gio)\b|\b(\d{1,2}):00\b", q)
    hour = int(hour.group(1) or hour.group(2)) if hour else None
    hour = hour if hour is not None and 0 <= hour <= 23 else None
    ask_peak = _has(q, "cao diem", "cao nhat", "dinh", "max", "lon nhat")
    ask_low = _has(q, "thap diem", "thap nhat", "min", "nho nhat")
    ask_mean = _has(q, "trung binh", "binh quan")
    ask_actual = _has(q, "thuc te", "sai so", "mape", "so sanh")
    ask_warn = _has(q, "canh bao", "warning") or bool(codes)
    ask_model = _has(q, "mo hinh", "timebase", "tham so", "train", "huan luyen")
    ask_help = _has(q, "giup", "huong dan", "lam duoc gi", "hoi gi", "help")
    stats = ask_peak or ask_low or ask_mean or ask_actual or hour is not None

    lines: list[str] = []
    updated = None
    source = None
    if _has(q, "mau") and _has(q, "du bao", "chay", "dung", "thu"):
        source = "sample"
    elif _has(q, "file", "tep") and _has(q, "du bao", "chay", "dung"):
        source = "file"
    elif _has(q, "du bao", "chay lai") and not (stats or ask_warn or ask_model or ask_help):
        source = "file" if session.file_request else "sample"
    elif stats and (session.last is None or session.last.get("status") != "ok"):
        source = "file" if session.file_request else "sample"
        lines.append("Chưa có kết quả dự báo nên mình chạy dự báo trước.")

    if source:
        result, updated = _run(session, source)
        if "error" in result:
            return result["error"].replace(" hoặc dùng source='sample'", " hoặc bấm Dùng dữ liệu mẫu"), None
        if not result.get("available"):
            return f"Không dự báo được (**{result.get('code')}**): {result.get('hint') or result.get('message')}", updated

    s = summarize(session.last) if session.last is not None else None
    ok = bool(s and s.get("available"))
    unit = f" {s['unit']}" if ok and not s["unit"].startswith("giống") else ""

    if source and not stats and not ask_warn:
        rows = s["forecast"]
        lines.append(f"**Dự báo {rows[0]['time']} → {rows[-1]['time']}** từ {s['data']}:")
        lines.append(f"- Cao điểm: **{vn(s['peak']['load'])}{unit}** lúc {s['peak']['time']}")
        lines.append(f"- Thấp điểm: **{vn(s['low']['load'])}{unit}** lúc {s['low']['time']}")
        lines.append(f"- Trung bình: **{vn(s['mean'])}{unit}**")
        if s["mape_vs_actual_pct"] is not None:
            lines.append(f"- Sai số so với thực tế: MAPE **{vn(s['mape_vs_actual_pct'], 2)}%**")
        if s["warnings"]:
            lines.append(f"- Cảnh báo: {', '.join(w['code'] for w in s['warnings'])} (hỏi \"cảnh báo\" để xem giải thích)")
    if ok and ask_peak:
        lines.append(f"Cao điểm là **{vn(s['peak']['load'])}{unit}** lúc **{s['peak']['time']}**.")
    if ok and ask_low:
        lines.append(f"Thấp điểm là **{vn(s['low']['load'])}{unit}** lúc **{s['low']['time']}**.")
    if ok and ask_mean:
        lines.append(f"Trung bình 24 giờ tới là **{vn(s['mean'])}{unit}**.")
    if ok and hour is not None:
        row = next((r for r in s["forecast"] if r["time"].endswith(f" {hour:02d}:00")), None)
        if row:
            extra = f" (thực tế {vn(row['actual'])}, sai số {vn(row['error_pct'], 2)}%)" if "actual" in row else ""
            lines.append(f"Lúc **{row['time']}** dự báo **{vn(row['load'])}{unit}**{extra}.")
        else:
            lines.append(f"Kết quả không có giờ {hour:02d}:00.")
    if ok and ask_actual:
        if s["mape_vs_actual_pct"] is not None:
            worst = max((r for r in s["forecast"] if "error_pct" in r), key=lambda r: abs(r["error_pct"]))
            lines.append(f"So với số liệu thật, MAPE là **{vn(s['mape_vs_actual_pct'], 2)}%**; lệch nhiều nhất "
                         f"lúc {worst['time']} ({vn(worst['error_pct'], 2)}%).")
        else:
            lines.append("Không có số liệu thật cho các giờ này nên chưa so được. Trên tập test năm 2021, "
                         f"MAPE của mô hình là {vn(model_facts()['test_mape_pct'], 2)}%.")
    if ask_warn:
        explain = codes or ([w["code"] for w in s["warnings"]] if ok else [])
        if not explain and session.last and session.last.get("status") != "ok":
            explain = [(session.last.get("error") or {}).get("code")]
        if explain:
            lines += [f"- **{c}**: {hint(c)}" for c in explain if hint(c)]
        else:
            lines.append("Kết quả hiện tại không có cảnh báo nào.")
    if ask_model:
        f = model_facts()
        lines.append(f"**{f['model']}** có {f['n_parameters']} tham số, dùng {f['required_history_hours']} giờ gần nhất "
                     f"để dự báo {f['horizon_hours']} giờ tới. Trên tập test ({f['test_windows']} cửa sổ, 06–07/2021): "
                     f"MAPE **{vn(f['test_mape_pct'], 2)}%**, so với {vn(f['baseline_yesterday_mape_pct'], 2)}% của cách "
                     f"\"giờ này hôm qua\". Hạn chế: chỉ train trên 7 tháng đầu năm 2021, chưa thấy mùa đông và Tết.")
    if not lines:
        lines.append(HELP)
    return "\n".join(lines), updated


# -- entry point -------------------------------------------------------------------------------

def answer(session_id: str | None, text: str) -> dict:
    """{"reply", "engine", "model", "notice", "forecast"}: forecast is set when this turn ran a new one."""
    text = (text or "").strip()[:MAX_MESSAGE_CHARS]
    session = sessions.get(session_id)
    if not text:
        return {"reply": HELP, "engine": "rules", "model": None, "notice": None, "forecast": None}
    with session.lock:
        before = session.last
        engine, model, notice = "rules", None, None
        if api_key():
            try:
                reply, updated, model = _gemini_answer(session, text)
                engine = "gemini"
            except Exception as e:  # quota, bad key, network...: fall back so the chat always answers
                log.warning("Gemini failed: %s: %s", type(e).__name__, e)
                notice = _gemini_notice(e)
                reply, updated = _rules_answer(session, text)
        else:
            reply, updated = _rules_answer(session, text)
        if updated is None and session.last is not before:
            updated = session.last  # Gemini ran a forecast before failing: the page still shows it
        session.turns += [("user", text), ("model", reply)]
        del session.turns[:-2 * MAX_TURNS]
        return {"reply": reply, "engine": engine, "model": model, "notice": notice, "forecast": updated}


def remember(session_id: str | None, file_request: dict | None = None, response: dict | None = None) -> None:
    """Called by /api/forecast and /api/chat so the chat knows the uploaded file and last result."""
    session = sessions.get(session_id)
    with session.lock:
        if file_request is not None:
            session.file_request = file_request
        if response is not None:
            session.last = response


# -- CLI: check the key ------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m loadforecast.web.chat",
                                 description="Check the Gemini API key used by the web chat.")
    ap.add_argument("--check", action="store_true", help="list usable models and send a test question")
    args = ap.parse_args(argv)
    load_env_file()
    key = api_key()
    if not key:
        print("GEMINI_API_KEY is not set (environment or .env): the chat answers with keyword rules.")
        return 1
    print(f"API key: set ({len(key)} chars, ends with ...{key[-4:]}); model: {model_name()}")
    if not args.check:
        return 0
    client = _client(key)
    try:
        names = [m.name.removeprefix("models/") for m in client.models.list()
                 if "generateContent" in (getattr(m, "supported_actions", None) or [])]
        print("Models for generateContent:", ", ".join(n for n in names if "flash" in n) or names[:15])
        resp = client.models.generate_content(model=model_name(), contents="Trả lời đúng một từ: xin chào")
        print(f"Test reply from {model_name()}: {resp.text.strip()!r}")
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {e}")
        print(_gemini_notice(e))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
