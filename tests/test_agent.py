"""Agent integration tests with fake Identity / Broker / Registry (no network)."""

import base64
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from loadforecast.agent.auth import AuthError, TokenClient
from loadforecast.agent.broker import BrokerClient, BrokerError
from loadforecast.agent.config import AgentConfig, ConfigError
from loadforecast.agent.health import start_health_server
from loadforecast.agent.registry import discover
from loadforecast.agent.runner import AgentState, LoadForecastAgent
from loadforecast.agent.transport import Response, TransportError, http_request

AGENT = "team_14_load_forecast"


class FakeNet:
    """Records requests; `routes[(method, path)]` returns a Response or raises."""

    def __init__(self):
        self.calls = []
        self.routes = {}

    def __call__(self, method, url, *, headers=None, data=None, timeout=30):
        parts = urlsplit(url)
        call = {"method": method, "path": parts.path, "query": parse_qs(parts.query),
                "headers": dict(headers or {}), "data": data}
        self.calls.append(call)
        route = self.routes.get((method, parts.path))
        if route is None:
            return Response(404, b'{"code":404,"message":"no route"}')
        return route(call) if callable(route) else route

    def find(self, method, path):
        return [c for c in self.calls if c["method"] == method and c["path"] == path]


def jresp(status, body):
    return Response(status, json.dumps(body).encode())


def body_of(call):
    return json.loads(call["data"])


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# -- config ------------------------------------------------------------------------------------

def test_config_defaults_and_env(tmp_path):
    cfg = AgentConfig.from_env({})
    assert cfg.agent_id == AGENT
    assert cfg.secret_file.name == f"agent-{AGENT}.identity-secret"
    assert not cfg.broker_is_https and not cfg.use_jwt()

    secret = tmp_path / "s.identity-secret"
    secret.write_text("  shh\n")
    cfg = AgentConfig.from_env({"BROKER_URL": "https://broker.example/", "AGENT_SECRET_FILE": str(secret),
                                "HEALTH_PORT": "8099"})
    assert cfg.broker_url == "https://broker.example"
    assert cfg.use_jwt() and cfg.read_client_secret() == "shh" and cfg.health_port == 8099
    assert "shh" not in json.dumps(cfg.describe())

    assert not AgentConfig.from_env({"BROKER_URL": "https://b", "AGENT_SECRET_FILE": str(secret),
                                     "BROKER_AUTH": "off"}).use_jwt()
    assert AgentConfig.from_env({"BROKER_AUTH": "jwt"}).use_jwt()


@pytest.mark.parametrize("env", [{"AGENT_ID": "team 14"}, {"AGENT_ID": "_x"}, {"AGENT_ID": "a" * 65},
                                 {"BROKER_AUTH": "maybe"}, {"POLL_WAIT": "31"}, {"HEALTH_PORT": "x"}])
def test_config_rejects_bad_values(env):
    with pytest.raises(ConfigError):
        AgentConfig.from_env(env)


def test_missing_secret_file_is_reported(tmp_path):
    cfg = AgentConfig(secret_file=tmp_path / "missing")
    with pytest.raises(ConfigError, match="not found"):
        cfg.read_client_secret()


# -- Identity token ----------------------------------------------------------------------------

def make_identity(net, expires_in=300):
    n = {"count": 0}

    def token(call):
        n["count"] += 1
        return jresp(200, {"access_token": f"jwt-{n['count']}", "token_type": "Bearer",
                           "expires_in": expires_in, "scope": "broker:ack broker:receive broker:send"})
    net.routes[("POST", "/oauth/token")] = token
    return n


def token_client(net, clock=None):
    return TokenClient("https://identity.example", AGENT, "s3cret", resource="urn:mi4304:staging:broker",
                       scopes=("broker:send", "broker:receive", "broker:ack"), transport=net,
                       clock=clock or Clock())


def test_token_request_format_and_caching():
    net, clock = FakeNet(), Clock()
    make_identity(net)
    tc = token_client(net, clock)

    assert tc.authorization() == {"Authorization": "Bearer jwt-1"}
    call = net.calls[0]
    assert call["headers"]["Authorization"] == "Basic " + base64.b64encode(f"{AGENT}:s3cret".encode()).decode()
    assert call["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    form = parse_qs(call["data"].decode())
    assert form == {"grant_type": ["client_credentials"], "resource": ["urn:mi4304:staging:broker"],
                    "scope": ["broker:send broker:receive broker:ack"]}

    clock.t += 269
    assert tc.token() == "jwt-1"            # cached until 30 s before expiry
    clock.t += 1
    assert tc.token() == "jwt-2"            # renewed at 270 s
    tc.invalidate()
    assert tc.token() == "jwt-3"
    assert "s3cret" not in repr(tc)


def test_token_errors_do_not_leak_secret():
    net = FakeNet()
    net.routes[("POST", "/oauth/token")] = jresp(401, {"error": "invalid_client"})
    with pytest.raises(AuthError) as ei:
        token_client(net).token()
    assert ei.value.status == 401 and ei.value.error == "invalid_client" and ei.value.bad_credentials
    assert "s3cret" not in str(ei.value)


# -- Broker client -----------------------------------------------------------------------------

def test_broker_refuses_jwt_over_http():
    net = FakeNet()
    with pytest.raises(ValueError, match="plain HTTP"):
        BrokerClient("http://broker", AGENT, token_client(net), transport=net)
    BrokerClient("http://broker", AGENT, token_client(net), transport=net, allow_insecure=True)


def test_broker_send_receive_ack_without_auth():
    net = FakeNet()
    net.routes[("POST", "/send")] = jresp(202, {"status": "Accepted"})
    net.routes[("GET", "/receive")] = jresp(200, [{"message_id": "m1", "type": "request"}])
    net.routes[("POST", "/messages/m%2F1/ack")] = jresp(200, {"status": "Delivered"})
    b = BrokerClient("http://broker", AGENT, transport=net)

    env = b.send("team_99_x", {"a": 1}, reply_to="r1", conversation_id="c1")
    sent = body_of(net.find("POST", "/send")[0])
    assert sent["from"] == AGENT and sent["to"] == "team_99_x" and sent["type"] == "request"
    assert sent["reply_to"] == "r1" and sent["conversation_id"] == "c1" and sent["payload"] == {"a": 1}
    assert net.find("POST", "/send")[0]["headers"]["X-Trace-Id"] == env["trace_id"]
    assert "Authorization" not in net.calls[0]["headers"]

    assert b.receive(wait=20, limit=5) == [{"message_id": "m1", "type": "request"}]
    q = net.find("GET", "/receive")[0]["query"]
    assert q == {"agent_id": [AGENT], "wait": ["20"], "limit": ["5"]}

    b.ack("m/1", "success")
    assert body_of(net.find("POST", "/messages/m%2F1/ack")[0]) == {"agent_id": AGENT, "status": "success"}


def test_broker_renews_token_once_on_401():
    net = FakeNet()
    make_identity(net)
    replies = iter([Response(401, b'{"message":"expired"}'), jresp(200, [])])
    net.routes[("GET", "/receive")] = lambda call: next(replies)
    b = BrokerClient("https://broker", AGENT, token_client(net), transport=net)
    assert b.receive() == []
    auths = [c["headers"]["Authorization"] for c in net.find("GET", "/receive")]
    assert auths == ["Bearer jwt-1", "Bearer jwt-2"]


def test_broker_error_classification():
    net = FakeNet()
    net.routes[("POST", "/send")] = jresp(404, {"code": 404, "message": "recipient not found"})
    with pytest.raises(BrokerError) as ei:
        BrokerClient("http://broker", AGENT, transport=net).send("nobody", {})
    assert ei.value.status == 404 and ei.value.permanent and "recipient not found" in str(ei.value)
    assert not BrokerError("send", 503, "").permanent
    assert not BrokerError("send", 401, "").permanent


# -- agent loop --------------------------------------------------------------------------------

def fake_handler(payload, forecaster=None):
    if payload.get("boom"):
        return {"status": "error", "error": {"code": "INVALID_REQUEST", "message": "bad"}}
    return {"type": "load_forecast.response", "status": "ok", "source": "request",
            "request_id": payload.get("request_id"), "forecast": [], "warnings": []}


def make_agent(net, **kw):
    net.routes.setdefault(("POST", "/send"), jresp(202, {"status": "Accepted"}))
    ack = lambda call: jresp(200, {"status": "Delivered"})  # noqa: E731
    net.routes.setdefault(("POST", "/messages/m1/ack"), ack)
    net.routes.setdefault(("POST", "/messages/m2/ack"), ack)
    broker = BrokerClient("http://broker", AGENT, transport=net)
    agent = LoadForecastAgent(broker, forecaster=object(), handler=fake_handler, **kw)
    agent.state.model_loaded = True
    return agent


def request(mid="m1", payload=None, **extra):
    return {"message_id": mid, "timestamp": "2026-12-17T00:00:00Z", "from": "team_02_client", "to": AGENT,
            "type": "request", "payload": payload or {"request_id": "r1"}, "trace_id": "trace-42", **extra}


def acks(net, mid="m1"):
    return [body_of(c)["status"] for c in net.find("POST", f"/messages/{mid}/ack")]


def test_request_gets_response_then_ack():
    net = FakeNet()
    agent = make_agent(net)
    assert agent.process(request(conversation_id="conv-1")) == "success"

    send = net.find("POST", "/send")[0]
    reply = body_of(send)
    assert reply["to"] == "team_02_client" and reply["from"] == AGENT and reply["type"] == "response"
    assert reply["reply_to"] == "m1" and reply["conversation_id"] == "conv-1"
    assert reply["payload"]["status"] == "ok" and reply["payload"]["request_id"] == "r1"
    assert send["headers"]["X-Trace-Id"] == "trace-42"
    assert acks(net) == ["success"]
    # the reply is sent before the ACK
    assert net.calls.index(send) < net.calls.index(net.find("POST", "/messages/m1/ack")[0])


def test_bad_request_still_replies_and_acks_success():
    net = FakeNet()
    agent = make_agent(net)
    assert agent.process(request(payload={"boom": True})) == "success"
    assert body_of(net.find("POST", "/send")[0])["payload"]["status"] == "error"
    assert acks(net) == ["success"]


def test_duplicates_are_not_reprocessed():
    net = FakeNet()
    agent = make_agent(net)
    agent.process(request())
    agent.process(request())
    assert len(net.find("POST", "/send")) == 1
    assert acks(net) == ["success", "success"]


def test_transient_reply_failure_acks_failed_and_retries():
    net = FakeNet()
    replies = iter([Response(503, b"down"), jresp(202, {})])
    net.routes[("POST", "/send")] = lambda call: next(replies)
    agent = make_agent(net)
    assert agent.process(request()) == "failed"
    assert agent.process(request()) == "success"    # redelivery is processed again
    assert acks(net) == ["failed", "success"]
    assert agent.state.failed == 1 and agent.state.handled == 1


def test_network_error_on_reply_acks_failed():
    net = FakeNet()

    def down(call):
        raise TransportError("connection refused")
    net.routes[("POST", "/send")] = down
    agent = make_agent(net)
    assert agent.process(request()) == "failed"
    assert acks(net) == ["failed"]


def test_permanent_reply_failure_stops_redelivery():
    net = FakeNet()
    net.routes[("POST", "/send")] = jresp(404, {"message": "recipient not found"})
    agent = make_agent(net)
    assert agent.process(request()) == "success"
    assert acks(net) == ["success"]


def test_responses_are_logged_and_acked_without_reply():
    net = FakeNet()
    agent = make_agent(net)
    assert agent.process(request(type="response", reply_to="x")) == "success"
    assert net.find("POST", "/send") == []
    assert acks(net) == ["success"]


def test_message_without_id_is_skipped():
    net = FakeNet()
    agent = make_agent(net)
    assert agent.process({"type": "request", "payload": {}}) == "skipped"
    assert net.calls == []


def test_failed_ack_is_not_fatal():
    net = FakeNet()
    net.routes[("POST", "/messages/m1/ack")] = Response(500, b"oops")
    agent = make_agent(net)
    assert agent.process(request()) == "success"


def test_poll_once_processes_batch_and_marks_poll_ok():
    net = FakeNet()
    net.routes[("GET", "/receive")] = jresp(200, [request("m1"), request("m2")])
    agent = make_agent(net)
    assert agent.state.last_poll_ok is None
    assert agent.poll_once() == 2
    assert agent.state.last_poll_ok is not None
    assert len(net.find("POST", "/send")) == 2


def test_run_survives_errors_and_stops():
    net = FakeNet()
    stop = threading.Event()
    n = {"polls": 0}

    def receive(call):
        n["polls"] += 1
        if n["polls"] == 1:
            raise TransportError("network down")
        stop.set()
        return jresp(200, [])
    net.routes[("GET", "/receive")] = receive
    agent = make_agent(net)
    import loadforecast.agent.runner as runner
    old, runner.RETRY_DELAY = runner.RETRY_DELAY, 0.01
    try:
        agent.run(stop)
    finally:
        runner.RETRY_DELAY = old
    assert n["polls"] == 2


def test_real_handler_and_model_end_to_end():
    """The default handler + the bundled model answer a sample-data request."""
    net = FakeNet()
    net.routes[("POST", "/send")] = jresp(202, {})
    net.routes[("POST", "/messages/m1/ack")] = jresp(200, {})
    agent = LoadForecastAgent(BrokerClient("http://broker", AGENT, transport=net))
    agent.load_model()
    assert agent.process(request(payload={"type": "load_forecast.request", "request_id": "r9"})) == "success"
    payload = body_of(net.find("POST", "/send")[0])["payload"]
    assert payload["status"] == "ok" and payload["request_id"] == "r9" and len(payload["forecast"]) == 24


# -- health endpoint ---------------------------------------------------------------------------

def test_health_endpoint_reflects_readiness():
    clock = Clock()
    state = AgentState(clock=clock)
    server = start_health_server(state, AGENT, port=0, max_poll_age=60)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        r = http_request("GET", url + "/health")
        assert r.status == 503 and r.json()["status"] == "unavailable"

        state.model_loaded = True
        state.poll_ok()
        r = http_request("GET", url + "/health")
        assert r.status == 200 and r.json()["agent_id"] == AGENT and r.json()["broker_connected"]

        clock.t += 61                        # no successful poll for too long
        assert http_request("GET", url + "/health").status == 503
        assert http_request("GET", url + "/other").status == 404
    finally:
        server.shutdown()


# -- registry ----------------------------------------------------------------------------------

def test_discover_accepts_list_or_wrapped():
    net = FakeNet()
    row = {"agent_id": AGENT, "status": "ONLINE", "endpoint": "https://pull.invalid"}
    net.routes[("GET", "/v1/agents")] = jresp(200, [row])
    assert discover("https://reg", capability="load_forecast", transport=net) == [row]
    assert net.calls[0]["query"] == {"capability": ["load_forecast"]}
    net.routes[("GET", "/v1/agents")] = jresp(200, {"agents": [row]})
    assert discover("https://reg", transport=net) == [row]
