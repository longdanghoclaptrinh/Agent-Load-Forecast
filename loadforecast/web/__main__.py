"""python -m loadforecast.web [--host 127.0.0.1] [--port 8020]"""

from __future__ import annotations

import argparse
import os


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m loadforecast.web",
                                 description="Web UI for the Load Forecast agent.")
    ap.add_argument("--host", default=os.environ.get("WEB_HOST", "127.0.0.1"),
                    help="default: $WEB_HOST or 127.0.0.1 (this machine only)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("WEB_PORT", "8020")),
                    help="default: $WEB_PORT or 8020 (8010 is the agent's /health)")
    ap.add_argument("--reload", action="store_true", help="restart on code changes (development)")
    args = ap.parse_args(argv)

    import uvicorn
    print(f"Load Forecast web UI: http://{args.host}:{args.port}")
    uvicorn.run("loadforecast.web.app:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
