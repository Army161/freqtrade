"""Backend for cli-anything-tcc: the REAL Trading Command Center REST API.

The station (`tcc up`) is a hard dependency; this module never reimplements it. It finds the
station at $TCC_URL (default http://127.0.0.1:8800) and sends $TCC_API_TOKEN as a bearer token
when set. If the station is not running, every call fails with clear start instructions.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

START_HINT = ("Trading Command Center is not reachable at {url}. Start it with:\n"
              "  cd <freqtrade>/command_center && ..\\.venv\\Scripts\\tcc up      (Windows)\n"
              "  cd <freqtrade>/command_center && ../.venv/bin/tcc up          (Linux/macOS)\n"
              "or set TCC_URL to where it runs.")


class StationError(RuntimeError):
    pass


def base_url() -> str:
    return os.environ.get("TCC_URL", "http://127.0.0.1:8800").rstrip("/")


def request(method: str, path: str, params: dict | None = None, body: dict | None = None,
            timeout: float = 120) -> dict | list:
    url = base_url() + path
    if params:
        q = {k: v for k, v in params.items() if v is not None}
        if q:
            url += "?" + urllib.parse.urlencode(q)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    token = os.environ.get("TCC_API_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    # localhost must never go through a corporate/agent proxy
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except ValueError:
            pass
        raise StationError(f"HTTP {e.code} on {method} {path}: {detail}") from e
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise StationError(START_HINT.format(url=base_url()) + f"\n({e})") from e
    return json.loads(raw) if raw else {}


def get(path: str, **params):
    return request("GET", path, params)


def post(path: str, body: dict | None = None, **params):
    return request("POST", path, params, body)
