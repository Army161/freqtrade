"""Chart data for the dashboard: candles + indicators + trade markers + operator actions.

Candle source, in order:
  1. a running bot's own Freqtrade REST API (/pair_candles: exactly what the strategy sees)
  2. the downloaded Freqtrade data in user_data/data/<exchange>/ (feather/json)
  3. the exchange's public OHLCV endpoint via ccxt (no keys, read-only)
Markers are every Freqtrade bot's entries/exits on that pair plus the Operator agent's actions.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pandas as pd

TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
_EPOCH = pd.Timestamp("1970-01-01", tz="UTC")


def _to_unix_s(dates) -> pd.Series:
    """Datetimes -> unix seconds, whatever the stored resolution (Freqtrade feather files use ms)."""
    return ((pd.to_datetime(dates, utc=True) - _EPOCH) // pd.Timedelta(seconds=1)).astype("int64")


def _frame_from_rows(rows: list[list], cols: list[str]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=cols)
    if "__date_ts" in df:
        df["t"] = (pd.to_numeric(df["__date_ts"]) // 1000).astype("int64")
    else:
        df["t"] = _to_unix_s(df["date"])
    return df


def _local_candles(datadir: Path, pair: str, tf: str) -> pd.DataFrame | None:
    stem = pair.replace("/", "_").replace(":", "_")
    for f in (datadir / f"{stem}-{tf}.feather", datadir / f"{stem}-{tf}.json"):
        if not f.exists():
            continue
        if f.suffix == ".feather":
            df = pd.read_feather(f)
        else:
            df = pd.DataFrame(json.loads(f.read_text()), columns=["date", "open", "high", "low", "close", "volume"])
            df["date"] = pd.to_datetime(df["date"], unit="ms", utc=True)
        df["t"] = _to_unix_s(df["date"])
        return df
    return None


def _exchange_candles(exchange: str, pair: str, tf: str, limit: int) -> pd.DataFrame:
    import ccxt  # installed with freqtrade
    ex = getattr(ccxt, exchange)({"enableRateLimit": True})
    rows = ex.fetch_ohlcv(pair, timeframe=tf, limit=min(limit, 1000))
    df = pd.DataFrame(rows, columns=["ms", "open", "high", "low", "close", "volume"])
    df["t"] = (df["ms"] // 1000).astype("int64")
    return df


def _indicators(df: pd.DataFrame) -> dict:
    c = df["close"].astype(float)
    out = {}
    for n in (20, 50, 200):
        if len(c) >= n:
            e = c.ewm(span=n, adjust=False).mean()
            out[f"ema{n}"] = [{"time": int(t), "value": round(float(v), 8)} for t, v in zip(df["t"], e)][n:]
    return out


async def _bot_trades(orch, bot: dict, pair: str) -> list[dict]:
    try:
        res = await orch.ft.client(bot)._req("GET", "/trades", params={"limit": 500})
    except Exception:  # noqa: BLE001 - a bot that is down just contributes no markers
        return []
    out = []
    for t in res.get("trades", []):
        if t.get("pair") != pair:
            continue
        out.append({"bot": bot["name"], "id": t.get("trade_id"), "side": "short" if t.get("is_short") else "long",
                    "open_t": int((t.get("open_timestamp") or 0) // 1000), "open_rate": t.get("open_rate"),
                    "close_t": int((t.get("close_timestamp") or 0) // 1000) or None,
                    "close_rate": t.get("close_rate"), "profit": t.get("profit_ratio"),
                    "exit_reason": t.get("exit_reason"), "is_open": t.get("is_open")})
    return out


async def chart_data(orch, pair: str, timeframe: str = "1h", bot: str | None = None,
                     limit: int = 500) -> dict:
    st = orch.cfg["station"]
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {TIMEFRAMES}")
    bots = [b for b in orch.ft.bots() if b["status"] == "running"]
    df, source = None, ""
    chosen = next((b for b in bots if b["name"] == bot), None) if bot else None
    if chosen:
        try:
            res = await orch.ft.client(chosen)._req(
                "GET", "/pair_candles", params={"pair": pair, "timeframe": timeframe, "limit": limit})
            if res.get("data"):
                df, source = _frame_from_rows(res["data"], res["columns"]), f"bot {chosen['name']}"
        except Exception as e:  # noqa: BLE001
            source = f"bot {chosen['name']} unreachable ({e.__class__.__name__}); "
    if df is None:
        datadir = Path(st["freqtrade_root"]) / "user_data" / "data" / st["exchange"]
        df = await asyncio.to_thread(_local_candles, datadir, pair, timeframe)
        if df is not None:
            source += "downloaded data"
    if df is None:
        df = await asyncio.to_thread(_exchange_candles, st["exchange"], pair, timeframe, limit)
        source += f"{st['exchange']} public candles"
    df = df.tail(limit).reset_index(drop=True)
    candles = [{"time": int(r.t), "open": float(r.open), "high": float(r.high), "low": float(r.low),
                "close": float(r.close)} for r in df.itertuples()]
    volume = [{"time": int(r.t), "value": float(r.volume),
               "color": "rgba(47,210,138,.35)" if r.close >= r.open else "rgba(255,92,108,.35)"}
              for r in df.itertuples()]
    signals = []
    for col, kind in (("enter_long", "entry signal"), ("exit_long", "exit signal")):
        if col in df:
            signals += [{"time": int(t), "kind": kind} for t, v in zip(df["t"], df[col]) if v == 1]
    trade_lists = await asyncio.gather(*[_bot_trades(orch, b, pair) for b in bots])
    trades = [t for lst in trade_lists for t in lst]
    t0 = candles[0]["time"] if candles else 0
    actions = [{"time": int(a["ts"]), "agent": a["agent"], "text": (json.loads(a["proposal"] or "{}")
                                                                   .get("summary") or "")[:160]}
               for a in orch.store.query("SELECT ts, agent, proposal FROM agent_notes WHERE agent='operator' "
                                         "AND applied=1 AND ts>? ORDER BY ts", (t0,))]
    return {"pair": pair, "timeframe": timeframe, "source": source, "candles": candles, "volume": volume,
            "indicators": _indicators(df), "signals": signals, "trades": trades, "actions": actions,
            "bots": [b["name"] for b in bots], "pairs": st["pairs"], "timeframes": list(TIMEFRAMES),
            "generated": time.time()}
