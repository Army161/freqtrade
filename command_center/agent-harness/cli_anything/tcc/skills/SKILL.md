---
name: cli-anything-tcc
description: Read and control the Trading Command Center (Freqtrade paper-bot clusters, live chart data, research, risk, and its autonomous Operator agent) from any agent via `cli-anything-tcc --json`. Use when asked about the trading station, its bots, a pair's chart, or to instruct the Operator.
---

# cli-anything-tcc

Agent-native CLI for the Trading Command Center (TCC). The real station must be running
(`tcc up`, dashboard at http://127.0.0.1:8800). Override with `TCC_URL`; send `TCC_API_TOKEN`
if the station has one. Always pass `--json` and parse stdout.

## Inspect first
- `cli-anything-tcc --json status`: mode (PAPER/LIVE), equity, drawdown, kill/halt, limits
- `cli-anything-tcc --json bots list`: every bot with P&L snapshot
- `cli-anything-tcc --json chart BTC/USDT -t 1h`: last price, % change, EMA20/50/200, bot trades, operator actions (`--full` for every candle, `--bot ft-xxxx` for that bot's own candles)
- `cli-anything-tcc --json leaderboard` / `events` / `operator status`

## Act
- `bots action <bot> pause|resume|exit-all|retire|stop`
- `deploy <genome_id>` (strategy from the leaderboard)
- `research run`, `agents run`, `stocks scan [--trade]` (Alpaca paper)
- `operator chat "<instruction>"`: hand a task to the autonomous Operator agent; returns its reply and the tools it used
- `operator run`: one autonomous check-in now
- `kill --reason "..."`: emergency stop

## Hard limits (by design)
- No command resets the kill switch or turns on live trading: those are human-only (dashboard / station.yaml + TCC_LIVE).
- The Operator deploys paper only and can only tighten risk limits.
- Errors come back as `{"error": "..."}` with exit code 1; a "not reachable" error means start the station.
