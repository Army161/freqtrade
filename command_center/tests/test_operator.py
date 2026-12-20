"""Operator agent, connectors and chart: the guardrails must hold whatever the model asks."""

import asyncio
import json
import random
import sys

import numpy as np
import pandas as pd
import pytest
import yaml

from tcc.config import load_config
from tcc.research.genome import random_genome


@pytest.fixture()
def orch(tmp_path, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "XAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    # the station is configured LIVE with keys: the operator must still only ever deploy paper
    monkeypatch.setenv("TCC_LIVE", "1")
    monkeypatch.setenv("TCC_EXCHANGE_KEY", "k")
    monkeypatch.setenv("TCC_EXCHANGE_SECRET", "s")
    (tmp_path / "user_data" / "data" / "okx").mkdir(parents=True)
    conf = {"station": {"mode": "live", "exchange": "okx", "pairs": ["BTC/USDT"], "state_dir": str(tmp_path / "st"),
                        "freqtrade_root": str(tmp_path), "freqtrade_bin": sys.executable},
            "clusters": {"freqtrade": {"base_port": 9300, "max_bots": 2}, "hummingbot": {"enabled": False}},
            "operator": {"connectors": ["demo"]}}
    f = tmp_path / "station.yaml"
    f.write_text(yaml.safe_dump(conf))
    from tcc.orchestrator import Orchestrator
    o = Orchestrator(load_config(f))
    yield o
    o.ft.shutdown()


def _genome(o, gid, status):
    g = random_genome(random.Random(1))
    o.store.execute("INSERT INTO genomes(id,genome,status,created) VALUES(?,?,?,0)", (gid, json.dumps(g), status))
    return g


def run(c):
    return asyncio.run(c)


def test_operator_deploys_paper_only_and_checks_status(orch):
    op = orch.operator
    _genome(orch, "aaaa1111bbbb", "screened")
    r = run(op.execute("deploy_paper", {"genome_id": "aaaa1111bbbb", "reason": "t"}, "test", "chat"))
    assert "error" in r and "status" in r["error"]
    _genome(orch, "cccc2222dddd", "confirmed")
    r = run(op.execute("deploy_paper", {"genome_id": "cccc2222dddd", "reason": "t"}, "test", "chat"))
    assert r["mode"] == "paper"
    bot = next(b for b in orch.ft.bots() if b["name"] == r["deployed"])
    conf = json.loads(open(bot["config_path"]).read())
    assert conf["dry_run"] is True and conf["exchange"]["key"] == ""


def test_operator_cannot_loosen_limits_or_reset_kill(orch):
    op = orch.operator
    before = orch.risk.limits["max_portfolio_drawdown"]
    r = run(op.execute("tighten_limit", {"limit": "max_portfolio_drawdown", "value": before * 2, "reason": "t"},
                       "test", "chat"))
    assert orch.risk.limits["max_portfolio_drawdown"] == before and r["refused"]
    run(op.execute("tighten_limit", {"limit": "max_portfolio_drawdown", "value": before / 2, "reason": "t"},
                   "test", "chat"))
    assert orch.risk.limits["max_portfolio_drawdown"] == pytest.approx(before / 2)
    from tcc.agents.operator import TOOL_BY_NAME
    assert not any("reset" in t or "live" in t for t in TOOL_BY_NAME)
    out = run(op.chat("kill everything now"))
    assert orch.risk.state.killed and out["brain"] == "rules"
    notes = orch.store.query("SELECT * FROM agent_notes WHERE agent='operator'")
    assert any(json.loads(n["proposal"])["tool"] == "kill_switch" for n in notes)


def test_connectors_allowlist(orch):
    from tcc.connectors import ConnectorError
    c = orch.operator.connectors
    with pytest.raises(ConnectorError, match="not allow-listed"):
        c.run("cli-anything-gimp", ["info"])
    with pytest.raises(ConnectorError, match="not installed"):
        c.run("demo", ["info"])
    assert "cli-anything-demo" in c.listing()["allowed"]


def test_rules_cycle_reports(orch):
    out = run(orch.operator.autonomous_cycle())
    assert out["brain"] == "rules" and "drawdown" in out["reply"]
    assert orch.operator.history()[-1]["role"] == "operator"


def test_chart_from_downloaded_data(orch, tmp_path):
    n = 300
    # Freqtrade writes millisecond-resolution dates; the chart must not assume nanoseconds
    t = pd.date_range("2026-01-01", periods=n, freq="1h", tz="UTC").as_unit("ms")
    c = 100 + np.cumsum(np.random.default_rng(0).normal(0, 1, n))
    pd.DataFrame({"date": t, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0}).to_feather(
        tmp_path / "user_data" / "data" / "okx" / "BTC_USDT-1h.feather")
    from tcc.charting import chart_data
    d = run(chart_data(orch, "BTC/USDT", "1h", None, 200))
    assert d["source"] == "downloaded data" and len(d["candles"]) == 200
    assert d["candles"][-1]["close"] == pytest.approx(c[-1]) and "ema20" in d["indicators"]
    assert d["candles"][-1]["time"] == int(t[-1].timestamp())
    assert d["candles"][1]["time"] - d["candles"][0]["time"] == 3600
    with pytest.raises(ValueError):
        run(chart_data(orch, "BTC/USDT", "7m", None, 200))
