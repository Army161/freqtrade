# cli-anything-tcc

A [CLI-Anything](https://github.com/Army161/CLI-Anything) harness for the **Trading Command Center**
(the Freqtrade cluster station in this repo). Any agent (Claude Code, Freefall, Hermes, a cron
job) can read the station and control it through one JSON CLI.

## Requirements
- The real station running: `tcc up` in `command_center/` (dashboard on http://127.0.0.1:8800).
  This harness never reimplements it; if it isn't running, every command says how to start it.
- Python 3.10+

## Install
```bash
pip install -e command_center/agent-harness        # from the freqtrade repo root
cli-anything-tcc --help
```

## Use
```bash
cli-anything-tcc                         # REPL
cli-anything-tcc --json status
cli-anything-tcc --json chart ETH/USDT -t 15m
cli-anything-tcc --json operator chat "pause any bot that lost 3 trades in a row"
cli-anything-tcc --json bots action ft-1a2b3c4d pause
```
Settings: `TCC_URL` (default `http://127.0.0.1:8800`), `TCC_API_TOKEN` (if the station sets one).

## Safety
Paper-safe by design: no command resets the kill switch or switches to live money.

## Tests
```bash
pip install -e command_center   # the station package, used to boot a real test station
pytest command_center/agent-harness/cli_anything/tcc/tests -v
```
See `tests/TEST.md`.
