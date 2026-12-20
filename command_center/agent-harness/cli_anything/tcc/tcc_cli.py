"""cli-anything-tcc: agent-native CLI for the Trading Command Center (Freqtrade clusters).

Every command supports --json. With no subcommand it opens the REPL.
Paper-safe by design: there is no command to reset the kill switch or to switch to live trading;
those stay human-only in the dashboard and station.yaml.
"""

from __future__ import annotations

import json
import shlex
import sys

import click

from cli_anything.tcc import __version__
from cli_anything.tcc.utils import tcc_backend as be


def emit(ctx: click.Context, data, human=None) -> None:
    if ctx.obj.get("json"):
        click.echo(json.dumps(data, indent=2, default=str))
    elif human is not None:
        human(data)
    else:
        click.echo(json.dumps(data, indent=2, default=str))


def call(ctx, fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except be.StationError as e:
        if ctx.obj.get("json"):
            click.echo(json.dumps({"error": str(e)}))
        else:
            click.secho(f"✗ {e}", fg="red", err=True)
        sys.exit(1)


def pct(x):
    return "–" if x is None else f"{x * 100:.2f}%"


@click.group(invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable JSON output.")
@click.version_option(__version__, prog_name="cli-anything-tcc")
@click.pass_context
def cli(ctx, as_json):
    """Control the Trading Command Center: bots, chart, research, risk and the Operator agent."""
    ctx.ensure_object(dict)
    ctx.obj["json"] = ctx.obj.get("json") or as_json
    if ctx.invoked_subcommand is None:
        ctx.invoke(repl)


@cli.command()
@click.pass_context
def status(ctx):
    """Station overview: mode, equity, drawdown, kill/halt state, limits."""
    d = call(ctx, be.get, "/api/overview")

    def human(d):
        r = d.get("risk") or {}
        click.echo(f"{d['station']} · {d['mode']} · {d['exchange']}")
        click.echo(f"equity {r.get('equity')}  drawdown {pct(r.get('drawdown'))}  today {pct(r.get('day_pnl'))}  "
                   f"open trades {r.get('open_trades', 0)}")
        click.echo("KILLED: " + r["kill_reason"] if r.get("killed") else "risk ok" if not r.get("halted")
                   else "entries halted (daily loss)")
        click.echo(f"research: {d['status'].get('research')} · operator: {d['status'].get('operator', 'idle')}")
    emit(ctx, d, human)


@cli.group()
def bots():
    """List and control Freqtrade bots."""


@bots.command("list")
@click.pass_context
def bots_list(ctx):
    d = call(ctx, be.get, "/api/bots")

    def human(rows):
        for b in rows:
            s = b.get("snap") or {}
            click.echo(f"{b['name']:<14} {b['status']:<9} equity {s.get('equity', '–')!s:<10} "
                       f"P&L {pct(s.get('dd'))}  open {s.get('open_trades', '–')}  {b.get('description') or ''}")
    emit(ctx, d, human)


@bots.command("action")
@click.argument("name")
@click.argument("action", type=click.Choice(["pause", "resume", "exit-all", "retire", "stop"]))
@click.pass_context
def bots_action(ctx, name, action):
    """pause | resume | exit-all | retire | stop one bot."""
    emit(ctx, call(ctx, be.post, f"/api/bots/{name}/{action}"))


@bots.command("log")
@click.argument("name")
@click.option("-n", default=60, show_default=True)
@click.pass_context
def bots_log(ctx, name, n):
    d = call(ctx, be.get, f"/api/bots/{name}/log", n=n)
    emit(ctx, d, lambda d: click.echo(d.get("log", "")))


@cli.command()
@click.argument("pair", required=False)
@click.option("--timeframe", "-t", default="1h", show_default=True)
@click.option("--bot", default=None, help="Use this bot's own candles (what its strategy sees).")
@click.option("--limit", default=300, show_default=True)
@click.option("--full", is_flag=True, help="Include every candle, not just the summary.")
@click.pass_context
def chart(ctx, pair, timeframe, bot, limit, full):
    """Chart data for a pair: candles, EMAs, bot trades and operator actions."""
    d = call(ctx, be.get, "/api/chart", pair=pair, timeframe=timeframe, bot=bot, limit=limit)
    c = d["candles"]
    summary = {"pair": d["pair"], "timeframe": d["timeframe"], "source": d["source"], "candles": len(c),
               "last": c[-1] if c else None,
               "change_pct": round((c[-1]["close"] / c[0]["close"] - 1) * 100, 2) if c else None,
               "ema": {k: (v[-1]["value"] if v else None) for k, v in d["indicators"].items()},
               "trades": d["trades"], "operator_actions": d["actions"]}
    if full:
        summary.update(candles_data=c, volume=d["volume"], signals=d["signals"])

    def human(s):
        last = s["last"] or {}
        click.echo(f"{s['pair']} {s['timeframe']} · {s['source']} · {s['candles']} candles")
        click.echo(f"last {last.get('close')}  window {s['change_pct']}%  EMA {s['ema']}")
        for t in s["trades"][-10:]:
            click.echo(f"  {t['bot']} #{t['id']} open {t['open_rate']} -> "
                       f"{t['close_rate'] if not t['is_open'] else 'OPEN'} {pct(t['profit'])}")
    emit(ctx, summary, human)


@cli.command()
@click.option("--limit", default=15, show_default=True)
@click.pass_context
def leaderboard(ctx, limit):
    """Research finalists (validated strategies)."""
    emit(ctx, call(ctx, be.get, "/api/leaderboard", limit=limit))


@cli.command()
@click.option("--limit", default=30, show_default=True)
@click.pass_context
def events(ctx, limit):
    """Recent station events."""
    d = call(ctx, be.get, "/api/events", limit=limit)
    emit(ctx, d, lambda rows: [click.echo(f"[{e['level']}] {e['source']}: {e['message']}") for e in rows])


@cli.command()
@click.argument("genome_id")
@click.pass_context
def deploy(ctx, genome_id):
    """Deploy a leaderboard strategy (paper unless the station is fully configured for live)."""
    emit(ctx, call(ctx, be.post, f"/api/deploy/{genome_id}"))


@cli.group()
def research():
    """Strategy research pipeline."""


@research.command("run")
@click.pass_context
def research_run(ctx):
    emit(ctx, call(ctx, be.post, "/api/research/run"))


@cli.group()
def agents():
    """The agent crew (research director, risk officer, portfolio manager)."""


@agents.command("run")
@click.pass_context
def agents_run(ctx):
    emit(ctx, call(ctx, be.post, "/api/agents/run"))


@cli.group()
def stocks():
    """Stock dip desk (Alpaca PAPER)."""


@stocks.command("scan")
@click.option("--trade", is_flag=True, help="Also place PAPER bracket orders for BUY signals.")
@click.pass_context
def stocks_scan(ctx, trade):
    emit(ctx, call(ctx, be.post, "/api/stocks/scan", trade=str(trade).lower()))


@cli.command()
@click.option("--reason", default="kill via cli-anything-tcc", show_default=True)
@click.pass_context
def kill(ctx, reason):
    """EMERGENCY stop: exit everything, stop all bots. Reset only from the dashboard."""
    emit(ctx, call(ctx, be.post, "/api/kill", reason=reason))


@cli.group()
def operator():
    """The autonomous Operator agent."""


@operator.command("status")
@click.option("--limit", default=10, show_default=True)
@click.pass_context
def operator_status(ctx, limit):
    d = call(ctx, be.get, "/api/operator", limit=limit)

    def human(d):
        click.echo(f"brain {d['brain']} · {'autonomous every ' + str(d['interval_minutes']) + ' min' if d['enabled'] else 'loop off'}"
                   f" · {d['status']}")
        for m in d["history"]:
            click.echo(f"{m['role'].upper():<8} {m['text']}")
    emit(ctx, d, human)


@operator.command("chat")
@click.argument("text", nargs=-1, required=True)
@click.pass_context
def operator_chat(ctx, text):
    """Give the Operator an instruction or ask it a question."""
    d = call(ctx, be.post, "/api/operator/chat", {"text": " ".join(text)})

    def human(d):
        click.echo(d["reply"])
        for s in d.get("steps", []):
            click.echo(f"  {'✓' if s['ok'] else '✗'} {s['tool']} {s.get('args', {})}")
    emit(ctx, d, human)


@operator.command("run")
@click.pass_context
def operator_run(ctx):
    """Run one autonomous check-in now."""
    d = call(ctx, be.post, "/api/operator/run")
    emit(ctx, d, lambda d: click.echo(d["reply"]))


@operator.command("connectors")
@click.pass_context
def operator_connectors(ctx):
    """CLI-Anything connectors installed / allow-listed for the Operator."""
    emit(ctx, call(ctx, be.get, "/api/operator/connectors"))


COMMANDS = {
    "status": "station overview", "bots list": "all bots", "bots action <bot> <pause|resume|exit-all|retire|stop>":
    "control a bot", "bots log <bot>": "bot log tail", "chart [PAIR] [-t 1h] [--bot ft-x]": "chart summary",
    "leaderboard": "validated strategies", "events": "recent events", "deploy <id>": "deploy a strategy",
    "research run": "start research", "agents run": "run agent crew", "stocks scan [--trade]": "dip scan",
    "operator status|chat <text>|run|connectors": "Operator agent", "kill": "emergency stop",
    "help": "this list", "quit": "exit",
}


@cli.command()
@click.pass_context
def repl(ctx):
    """Interactive REPL (default when no command is given)."""
    from cli_anything.tcc.utils.repl_skin import ReplSkin
    skin = ReplSkin("tcc", version=__version__)
    skin.print_banner()
    skin.info(f"station: {be.base_url()}  (set TCC_URL / TCC_API_TOKEN to change)")
    session = skin.create_prompt_session()
    while True:
        try:
            line = skin.get_input(session, project_name="tcc")
        except (EOFError, KeyboardInterrupt):
            break
        line = (line or "").strip()
        if not line:
            continue
        if line in ("quit", "exit", "q"):
            break
        if line in ("help", "?"):
            skin.help(COMMANDS)
            continue
        try:
            cli.main(args=shlex.split(line, posix=True), prog_name="cli-anything-tcc",
                     standalone_mode=False, obj={"json": ctx.obj.get("json")})
        except SystemExit:
            pass
        except click.ClickException as e:
            skin.error(e.format_message())
        except Exception as e:  # noqa: BLE001 - keep the REPL alive
            skin.error(str(e))
    skin.print_goodbye()


def main():
    cli(obj={})


if __name__ == "__main__":
    main()
