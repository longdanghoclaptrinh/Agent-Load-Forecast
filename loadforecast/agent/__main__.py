"""Command line for the Load Forecast agent. See docs/AGENT.md.

    python -m loadforecast.agent [run]                      run the agent (Ctrl+C to stop)
    python -m loadforecast.agent check                      check config and connections
    python -m loadforecast.agent send <agent_id> [--file F | --request R] [--wait S]
    python -m loadforecast.agent discover [--capability C]  list agents on the Registry
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
import uuid
from pathlib import Path

from .auth import AuthError, TokenClient
from .broker import BrokerClient, BrokerError
from .config import BROKER_RESOURCE, BROKER_SCOPES, AgentConfig, ConfigError
from .registry import RegistryError, discover
from .transport import TransportError, http_request

log = logging.getLogger("loadforecast.agent")


def build_token_client(cfg: AgentConfig, transport=http_request) -> TokenClient:
    return TokenClient(cfg.identity_url, cfg.agent_id, cfg.read_client_secret(),
                       resource=BROKER_RESOURCE, scopes=BROKER_SCOPES, transport=transport)


def build_broker(cfg: AgentConfig, transport=http_request) -> BrokerClient:
    auth = build_token_client(cfg, transport) if cfg.use_jwt() else None
    if auth is None and cfg.auth_mode == "auto" and not cfg.broker_is_https:
        log.warning("Broker URL is plain HTTP: connecting without JWT (set BROKER_URL to the "
                    "Broker's HTTPS address once Team 2 enables auth)")
    return BrokerClient(cfg.broker_url, cfg.agent_id, auth, transport=transport,
                        allow_insecure=cfg.allow_insecure)


# -- run ---------------------------------------------------------------------------------------

def cmd_run(cfg: AgentConfig, args) -> int:
    from .health import start_health_server
    from .runner import AgentState, LoadForecastAgent

    state = AgentState()
    broker = build_broker(cfg)
    agent = LoadForecastAgent(broker, wait=cfg.wait, limit=cfg.limit, state=state)
    try:
        server = start_health_server(state, cfg.agent_id, cfg.health_host, cfg.health_port,
                                     max_poll_age=cfg.wait + 45)
    except OSError as e:
        log.error("cannot open health endpoint on %s:%d (%s); is another agent running? "
                  "set HEALTH_PORT to another port", cfg.health_host, cfg.health_port, e)
        return 1

    log.info("loading model ...")
    agent.load_model()
    log.info("Agent %s | broker %s | auth %s | health %s", cfg.agent_id, cfg.broker_url,
             "JWT" if broker.auth else "none", cfg.health_url)

    stop = threading.Event()
    worker = threading.Thread(target=agent.run, args=(stop,), name="broker-poll", daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(0.5)  # short joins keep Ctrl+C responsive on Windows
    except KeyboardInterrupt:
        log.info("stopping (Ctrl+C); unacknowledged messages stay at the Broker")
    finally:
        stop.set()
        state.stopping = True
        server.shutdown()
    return 0


# -- check -------------------------------------------------------------------------------------

def _line(ok: bool | None, text: str) -> None:
    mark = {True: "OK  ", False: "FAIL", None: "--  "}[ok]
    print(f"[{mark}] {text}")


def cmd_check(cfg: AgentConfig, args) -> int:
    print(json.dumps(cfg.describe(), indent=2, ensure_ascii=False))
    failures = 0

    broker_ok = BrokerClient(cfg.broker_url, cfg.agent_id).healthz()
    _line(broker_ok, f"Broker {cfg.broker_url}/healthz")
    failures += not broker_ok

    if cfg.secret_file.is_file():
        try:
            tc = build_token_client(cfg)
            tc.token()
            _line(True, f"Identity token for {cfg.agent_id} (scope: {tc.granted_scope or '?'}, "
                        f"renews in {int(tc.seconds_left)}s)")
        except (AuthError, TransportError, ConfigError) as e:
            _line(False, f"Identity token: {e}")
            failures += 1
    else:
        _line(None if not cfg.use_jwt() else False,
              f"Identity secret file not found ({cfg.secret_file}); JWT not tested")
        failures += cfg.use_jwt()
    if not cfg.use_jwt():
        _line(None, "Broker calls are made WITHOUT a JWT"
              + ("" if cfg.broker_is_https else " (Broker URL is HTTP)"))

    try:
        agents = discover(cfg.registry_url, capability="load_forecast")
        mine = [a for a in agents if a.get("agent_id") == cfg.agent_id]
        if mine:
            _line(mine[0].get("status") == "ONLINE",
                  f"Registry: {cfg.agent_id} is {mine[0].get('status')} "
                  f"(capability load_forecast, endpoint {mine[0].get('endpoint')})")
        else:
            _line(None, f"Registry: {cfg.agent_id} not listed as ONLINE with capability load_forecast "
                        f"({len(agents)} other agent(s) found)")
    except (RegistryError, TransportError) as e:
        _line(False, f"Registry: {e}")

    try:
        r = http_request("GET", cfg.health_url, timeout=3)
        _line(r.ok, f"local health {cfg.health_url}: HTTP {r.status} {r.text(200)}")
    except TransportError:
        _line(None, f"local health {cfg.health_url}: agent not running")

    return 1 if failures else 0


# -- send --------------------------------------------------------------------------------------

def _print_response(env: dict, full: bool) -> None:
    payload = env.get("payload") or {}
    print(f"<- {env.get('type')} {env.get('message_id')} from {env.get('from')}")
    if full or payload.get("status") != "ok" or "forecast" not in payload:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    print(f"   status=ok source={payload.get('source')} unit={payload.get('unit')} "
          f"history_end={payload.get('history_end')}")
    for w in payload.get("warnings") or []:
        print(f"   warning {w.get('code')}: {w.get('message')}")
    for p in payload["forecast"]:
        print(f"   {p['step']:>2}  {p.get('timestamp') or '-':<20} {p['load']:>12,.3f}")


def cmd_send(cfg: AgentConfig, args) -> int:
    from ..handler import REQUEST_TYPE, make_file_request

    request_id = args.request_id or f"cli-{uuid.uuid4().hex[:8]}"
    if args.file:
        payload = make_file_request(args.file, request_id=request_id, time_col=args.time_col,
                                    value_col=args.value_col, unit=args.unit)
    elif args.request:
        payload = json.loads(Path(args.request).read_text(encoding="utf-8"))
        payload.setdefault("request_id", request_id)
    else:
        payload = {"type": REQUEST_TYPE, "request_id": request_id}  # agent forecasts from sample data

    broker = build_broker(cfg)
    sent = broker.send(args.to, payload, conversation_id=str(uuid.uuid4()))
    size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    print(f"-> sent request {sent['message_id']} to {args.to} ({size:,} bytes): Accepted")
    if not args.wait:
        return 0

    deadline = time.monotonic() + args.wait
    while (left := deadline - time.monotonic()) > 0:
        for msg in broker.receive(wait=int(min(20, max(1, left))), limit=10):
            if msg.get("reply_to") == sent["message_id"]:
                broker.ack(msg["message_id"], "success", trace_id=msg.get("trace_id"))
                _print_response(msg, args.json)
                if args.out:
                    Path(args.out).write_text(json.dumps(msg.get("payload"), indent=2, ensure_ascii=False),
                                              encoding="utf-8")
                    print(f"   saved to {args.out}")
                return 0
            # not ours: leave it un-ACKed; the Broker redelivers it to the running agent
    print(f"no reply within {args.wait}s (if `python -m loadforecast.agent` is running with the same "
          "AGENT_ID, it received the reply: check its window)")
    return 2


# -- discover ----------------------------------------------------------------------------------

def cmd_discover(cfg: AgentConfig, args) -> int:
    agents = discover(cfg.registry_url, capability=args.capability, domain=args.domain)
    if not agents:
        print("no agents found")
        return 0
    cols = ("agent_id", "name", "status", "endpoint")
    print("  ".join(f"{c:<28}" for c in cols))
    for a in agents:
        print("  ".join(f"{str(a.get(c, '')):<28}" for c in cols))
    return 0


# -- entry point -------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    # SUPPRESS: a flag given before or after the subcommand is kept, never reset to None
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--agent-id", help="default: $AGENT_ID or team_14_load_forecast")
    common.add_argument("--broker-url", help="default: $BROKER_URL or Team 2's address")
    common.add_argument("--registry-url", help="default: $REGISTRY_URL")
    common.add_argument("--secret-file", help="Identity client secret file ($AGENT_SECRET_FILE)")
    common.add_argument("--auth", choices=("auto", "jwt", "off"), help="JWT on Broker calls ($BROKER_AUTH)")
    common.add_argument("--allow-insecure", action="store_true",
                        help="allow a JWT over plain HTTP (testing only)")
    common.add_argument("-v", "--verbose", action="store_true")

    ap = argparse.ArgumentParser(prog="python -m loadforecast.agent", parents=[common],
                                 description="Load Forecast agent (capability load_forecast) for the "
                                             "Registry / Identity / Broker infrastructure.")
    sub = ap.add_subparsers(dest="command")

    run = sub.add_parser("run", parents=[common], help="run the agent (default)")
    for p in (ap, run):
        p.add_argument("--health-port", type=int, default=argparse.SUPPRESS,
                       help="default: $HEALTH_PORT or 8010")

    sub.add_parser("check", parents=[common], help="check config, Broker, Identity, Registry, health")

    send = sub.add_parser("send", parents=[common], help="send a load_forecast request to an agent")
    send.add_argument("to", help="recipient agent_id")
    src = send.add_mutually_exclusive_group()
    src.add_argument("--file", help="CSV / Excel file to embed (default: no data -> sample forecast)")
    src.add_argument("--request", help="request JSON file (see examples/)")
    send.add_argument("--time-col")
    send.add_argument("--value-col")
    send.add_argument("--unit")
    send.add_argument("--request-id")
    send.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                      help="wait for the reply (only when no agent with the same AGENT_ID is running)")
    send.add_argument("--json", action="store_true", help="print the full reply payload")
    send.add_argument("--out", help="save the reply payload to this JSON file")

    disc = sub.add_parser("discover", parents=[common], help="list agents on the Registry")
    disc.add_argument("--capability", default="load_forecast")
    disc.add_argument("--domain")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    opt = lambda name: getattr(args, name, None)  # noqa: E731
    logging.basicConfig(level=logging.DEBUG if opt("verbose") else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    try:
        cfg = AgentConfig.from_env(
            agent_id=opt("agent_id"), broker_url=opt("broker_url"), registry_url=opt("registry_url"),
            secret_file=opt("secret_file"), auth_mode=opt("auth"), allow_insecure=opt("allow_insecure"),
            health_port=opt("health_port"))
        command = {"check": cmd_check, "send": cmd_send, "discover": cmd_discover}.get(args.command, cmd_run)
        return command(cfg, args)
    except (ConfigError, ValueError) as e:
        log.error("%s", e)
        return 2
    except (BrokerError, AuthError, RegistryError, TransportError) as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
