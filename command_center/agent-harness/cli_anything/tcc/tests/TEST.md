# TEST.md: cli-anything-tcc

## What is tested
All tests boot a **real** Trading Command Center API (uvicorn + `tcc.api.server.create_app`) on a free
localhost port with a temporary station (real SQLite store, real downloaded-data reader), then drive it
through the **installed** `cli-anything-tcc` executable as a subprocess (`_resolve_cli()`), exactly as
an agent would.

| Test | Workflow |
|---|---|
| test_status | `--json status` returns PAPER mode and the configured pairs |
| test_chart_reads_real_data | a real Freqtrade feather file is written; `chart ETH/USDT -t 1h --full` returns 120 candles from "downloaded data" with EMA20 |
| test_operator_chat_and_kill | Operator in rules mode: `operator chat help`, then `operator chat kill everything` trips the kill switch; `status` shows it at once; the reply is in `operator status` history |
| test_connectors_listing | `operator connectors` reports installed / allowed / runnable CLI-Anything CLIs |
| test_unreachable_station_fails_loudly | with no station, exit code 1 and a JSON error with start instructions |

Not covered here (covered by `command_center/tests/test_operator.py`): paper-only deploys under a live-configured
station, tighten-only risk limits, the connector allow-list, chart validation.

## Run
```
pip install -e command_center -e command_center/agent-harness
pytest command_center/agent-harness/cli_anything/tcc/tests -v -s
```

## Results (Windows 11, Python 3.12.10, 2026-12-19)
```
command_center/agent-harness/cli_anything/tcc/tests  5 passed
command_center/tests                                 26 passed
31 passed in 12.73s
```
