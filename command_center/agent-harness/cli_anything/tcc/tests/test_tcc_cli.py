"""E2E tests: boot a REAL Trading Command Center API, drive it through the installed CLI."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

import numpy as np
import pandas as pd
import pytest

yaml = pytest.importorskip("yaml")
pytest.importorskip("tcc", reason="station package (pip install -e command_center) needed for E2E")


def _resolve_cli() -> list[str]:
    exe = shutil.which("cli-anything-tcc")
    return [exe] if exe else [sys.executable, "-m", "cli_anything.tcc"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def station(tmp_path_factory):
    import uvicorn

    from tcc.api.server import create_app
    root = tmp_path_factory.mktemp("station")
    d = root / "user_data" / "data" / "okx"
    d.mkdir(parents=True)
    n = 300
    t = pd.date_range("2026-01-01", periods=n, freq="1h", tz="UTC")
    c = 100 + np.cumsum(np.random.default_rng(1).normal(0, 1, n))
    pd.DataFrame({"date": t, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0}).to_feather(
        d / "ETH_USDT-1h.feather")
    conf = {"station": {"exchange": "okx", "pairs": ["ETH/USDT"], "state_dir": str(root / "st"),
                        "freqtrade_root": str(root), "freqtrade_bin": sys.executable},
            "clusters": {"hummingbot": {"enabled": False}}, "operator": {"providers": ["none"]}}
    f = root / "station.yaml"
    f.write_text(yaml.safe_dump(conf))
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(str(f), start_loops=False), host="127.0.0.1",
                                           port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    env = {k: v for k, v in os.environ.items() if k not in ("TCC_API_TOKEN",)}
    env["TCC_URL"] = f"http://127.0.0.1:{port}"
    yield env
    server.should_exit = True
    th.join(10)


def run(env, *args):
    p = subprocess.run([*_resolve_cli(), "--json", *args], capture_output=True, text=True, env=env, timeout=120,
                       encoding="utf-8")
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None), p.stderr


def test_status(station):
    code, d, err = run(station, "status")
    assert code == 0, err
    assert d["mode"] == "PAPER" and d["pairs"] == ["ETH/USDT"]
    print("status:", d["station"], d["mode"])


def test_chart_reads_real_data(station):
    code, d, err = run(station, "chart", "ETH/USDT", "-t", "1h", "--limit", "120", "--full")
    assert code == 0, err
    assert d["source"] == "downloaded data" and d["candles"] == 120 and len(d["candles_data"]) == 120
    assert d["ema"]["ema20"] is not None
    print("chart last close:", d["last"]["close"])


def test_operator_chat_and_kill(station):
    code, d, err = run(station, "operator", "chat", "help")
    assert code == 0, err
    assert d["brain"] == "rules" and "Commands" in d["reply"]
    code, d, _ = run(station, "operator", "chat", "kill", "everything")
    assert code == 0 and any(s["tool"] == "kill_switch" for s in d["steps"])
    code, d, _ = run(station, "status")
    assert d["risk"]["killed"] is True
    code, d, _ = run(station, "operator", "status")
    assert any(m["role"] == "operator" for m in d["history"])


def test_connectors_listing(station):
    code, d, err = run(station, "operator", "connectors")
    assert code == 0, err
    assert {"installed", "allowed", "runnable"} <= set(d)


def test_unreachable_station_fails_loudly(station):
    env = {**station, "TCC_URL": f"http://127.0.0.1:{_free_port()}"}
    code, d, _ = run(env, "status")
    assert code == 1 and "not reachable" in d["error"]
