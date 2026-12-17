"""Registry discovery (Team 1): find ONLINE agents by capability. No credential needed.

    GET {registry}/v1/agents?capability=load_forecast

Registration, heartbeat and unregister are NOT done here: the agent card is created once on
the Registry Dashboard, and the Lifecycle Companion keeps it ONLINE using our /health endpoint.
"""

from __future__ import annotations

from urllib.parse import urlencode

from .transport import Transport, error_message, http_request


class RegistryError(Exception):
    pass


def discover(registry_url: str, *, capability: str | None = None, domain: str | None = None,
             transport: Transport = http_request) -> list[dict]:
    query = {k: v for k, v in (("capability", capability), ("domain", domain)) if v}
    url = registry_url.rstrip("/") + "/v1/agents" + (f"?{urlencode(query)}" if query else "")
    r = transport("GET", url, headers={"Accept": "application/json"}, timeout=15)
    if not r.ok:
        raise RegistryError(f"registry lookup failed: HTTP {r.status} {error_message(r)}")
    try:
        data = r.json()
    except ValueError:
        raise RegistryError("registry returned non-JSON") from None
    if isinstance(data, dict):  # tolerate a wrapped list
        data = data.get("agents") or data.get("items") or data.get("data") or []
    if not isinstance(data, list):
        raise RegistryError("registry returned an unexpected shape")
    return [a for a in data if isinstance(a, dict)]
