"""Broker / Identity / Registry integration that turns the forecaster into a running agent.

    python -m loadforecast.agent              # run: pull requests from the Broker and reply
    python -m loadforecast.agent check        # test config, Broker, Identity and Registry
    python -m loadforecast.agent send <to> --file load.xlsx --wait 60
    python -m loadforecast.agent discover     # who offers load_forecast on the Registry

Modules: config (settings), transport (HTTP), auth (JWT from Identity), broker (send/receive/ack),
runner (the loop), health (/health for the Companion), registry (discovery). See docs/AGENT.md.
"""

from .config import AgentConfig

__all__ = ["AgentConfig"]
