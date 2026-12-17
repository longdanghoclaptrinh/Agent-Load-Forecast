import uuid
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("multipart")
from fastapi.testclient import TestClient  # noqa: E402

from loadforecast.web import chat  # noqa: E402
from loadforecast.web.app import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_XLSX = ROOT / "examples" / "sample_load.xlsx"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def no_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)


def sid():
    return str(uuid.uuid4())


def ask(client, session, message, **files):
    r = client.post("/api/chat", data={"message": message, "session_id": session}, files=files or None)
    assert r.status_code == 200
    return r.json()


# -- rules (no key) ----------------------------------------------------------------------------

def test_info_reports_rules_engine_without_key(client, no_key):
    assert client.get("/api/info").json()["chat"] == {"engine": "rules", "model": None}


def test_rules_run_sample_then_answer_from_it(client, no_key):
    s = sid()
    r = ask(client, s, "Dự báo từ dữ liệu mẫu")
    assert r["engine"] == "rules" and r["forecast"]["source"] == "sample_data"
    assert "Cao điểm" in r["reply"] and "35.980,0 MW" in r["reply"]

    r = ask(client, s, "Giờ nào cao điểm?")   # 'đ' must be normalised to match 'cao diem'
    assert r["forecast"] is None and "13:00" in r["reply"]

    r = ask(client, s, "lúc 18 giờ là bao nhiêu")
    assert "30/07 18:00" in r["reply"]

    r = ask(client, s, "cảnh báo nghĩa là gì")
    assert "SAMPLE_DATA" in r["reply"] and "dữ liệu mẫu" in r["reply"]


def test_rules_question_without_forecast_runs_one_first(client, no_key):
    r = ask(client, sid(), "trung bình bao nhiêu?")
    assert r["forecast"] is not None and "Trung bình" in r["reply"]


def test_file_sent_with_chat_is_used_and_compared(client, no_key):
    s = sid()
    with SAMPLE_XLSX.open("rb") as f:
        r = ask(client, s, "dự báo file của tôi", file=("sample_load.xlsx", f))
    assert r["forecast"]["source"] == "file"
    assert "MAPE" in r["reply"]
    r = ask(client, s, "sai số so với thực tế?")
    assert "MAPE" in r["reply"] and "lệch nhiều nhất" in r["reply"]


def test_form_upload_is_remembered_by_the_chat(client, no_key):
    s = sid()
    with SAMPLE_XLSX.open("rb") as f:
        client.post("/api/forecast", files={"file": ("sample_load.xlsx", f)}, data={"session_id": s})
    r = ask(client, s, "thấp điểm lúc mấy giờ")
    assert r["forecast"] is None and "21/07 04:00" in r["reply"]


def test_file_question_without_file_and_help(client, no_key):
    s = sid()
    assert "chưa tải file" in ask(client, s, "dự báo file của tôi")["reply"]
    assert "Mình trả lời được" in ask(client, s, "xin chào")["reply"]


def test_hints_on_forecast_errors_and_warnings(client):
    r = client.post("/api/forecast", files={"file": ("x.csv", b"Datetime,load\n2021-01-01 00:00,1\n")}).json()
    assert r["error"]["code"] == "INSUFFICIENT_HISTORY" and "30 ngày" in r["error"]["hint"]
    r = client.post("/api/forecast").json()
    assert r["warnings"][0]["code"] == "SAMPLE_DATA" and r["warnings"][0]["hint"]


# -- Gemini (fake client) ----------------------------------------------------------------------

class FakeModels:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeClient:
    def __init__(self, replies):
        self.models = FakeModels(replies)


def _response(part):
    from google.genai import types
    return types.GenerateContentResponse(candidates=[types.Candidate(
        content=types.Content(role="model", parts=[part]))])


@pytest.fixture
def gemini(monkeypatch):
    pytest.importorskip("google.genai")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_FALLBACK_MODEL", raising=False)
    monkeypatch.setattr(chat, "_cooldown_until", {})

    def install(replies):
        fake = FakeClient(replies)
        monkeypatch.setattr(chat, "_client", lambda key: fake)
        return fake
    return install


def test_gemini_calls_tool_and_returns_its_answer(client, gemini):
    from google.genai import types
    fake = gemini([
        _response(types.Part.from_function_call(name="run_forecast", args={"source": "sample"})),
        _response(types.Part.from_text(text="Cao điểm là **35.980,0 MW** lúc 13:00.")),
    ])
    r = ask(client, sid(), "Ngày mai cao điểm lúc nào?")
    assert r["engine"] == "gemini" and r["notice"] is None and r["model"] == chat.DEFAULT_MODEL
    assert r["reply"] == "Cao điểm là **35.980,0 MW** lúc 13:00."
    assert r["forecast"]["source"] == "sample_data"        # the page updates its chart

    first, second = fake.models.calls
    assert first["model"] == chat.DEFAULT_MODEL
    names = [d.name for d in first["config"].tools[0].function_declarations]
    assert names == ["run_forecast", "get_forecast", "explain_code", "model_info"]
    tool_turn = second["contents"][-1]
    assert tool_turn.role == "user"   # API v1beta rejects role 'tool'
    result = tool_turn.parts[0].function_response.response["result"]
    assert result["available"] and result["peak"]["load"] == 35980.0
    assert "content_base64" not in str(second["contents"])  # the file never goes to Gemini


def test_gemini_keeps_history_between_turns(client, gemini):
    from google.genai import types
    fake = gemini([_response(types.Part.from_text(text="Chào bạn")),
                   _response(types.Part.from_text(text="Vẫn là mình"))])
    s = sid()
    ask(client, s, "xin chào")
    ask(client, s, "bạn là ai")
    texts = [c.parts[0].text for c in fake.models.calls[1]["contents"]]
    assert texts == ["xin chào", "Chào bạn", "bạn là ai"]


def test_gemini_quota_error_falls_back_to_rules(client, gemini):
    from google.genai import errors
    gemini([errors.APIError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})])
    r = ask(client, sid(), "Dự báo từ dữ liệu mẫu")
    assert r["engine"] == "rules" and "hết lượt" in r["notice"]
    assert r["forecast"] is not None and "Cao điểm" in r["reply"]


def _overloaded():
    from google.genai import errors
    return errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})


def test_overloaded_model_switches_to_fallback_for_the_rest_of_the_turn(client, gemini):
    from google.genai import types
    fake = gemini([
        _overloaded(),
        _response(types.Part.from_function_call(name="get_forecast", args={})),
        _response(types.Part.from_text(text="ok")),
    ])
    r = ask(client, sid(), "kết quả thế nào?")
    assert r["engine"] == "gemini" and r["model"] == chat.DEFAULT_FALLBACK_MODEL
    assert [c["model"] for c in fake.models.calls] == [
        chat.DEFAULT_MODEL, chat.DEFAULT_FALLBACK_MODEL, chat.DEFAULT_FALLBACK_MODEL]

    # the next question skips the overloaded model for a while instead of waiting on it again
    fake.models.replies.append(_response(types.Part.from_text(text="ok 2")))
    ask(client, sid(), "câu tiếp")
    assert fake.models.calls[-1]["model"] == chat.DEFAULT_FALLBACK_MODEL


def test_forecast_run_before_a_gemini_failure_still_reaches_the_page(client, gemini):
    from google.genai import types
    gemini([
        _response(types.Part.from_function_call(name="run_forecast", args={"source": "sample"})),
        _overloaded(), _overloaded(),           # main and fallback model both overloaded
    ])
    r = ask(client, sid(), "Dự báo ngày mai, giờ nào cao điểm?")
    assert r["engine"] == "rules" and "quá tải" in r["notice"]
    assert r["forecast"] is not None and "13:00" in r["reply"]


def test_info_reports_gemini_engine_with_key(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "my-model")
    assert client.get("/api/info").json()["chat"] == {"engine": "gemini", "model": "my-model"}


def test_env_file_does_not_override_real_variables(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comment\nGEMINI_MODEL="from-file"\nLF_TEST_ONLY=1\n', encoding="utf-8")
    monkeypatch.setenv("GEMINI_MODEL", "from-env")
    monkeypatch.delenv("LF_TEST_ONLY", raising=False)
    chat.load_env_file(env)
    import os
    assert os.environ["GEMINI_MODEL"] == "from-env" and os.environ["LF_TEST_ONLY"] == "1"
    monkeypatch.delenv("LF_TEST_ONLY")
