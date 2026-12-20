"""The Operator: an autonomous, tool-using agent that runs the station and takes chat orders.

It wakes every `operator.interval_minutes`, reads the station (risk, bots, research, chart),
and acts through a fixed set of tools. It also answers chat messages from the dashboard or
`cli-anything-tcc operator chat`, using the same tools.

Brains, tried in order: Claude (tool use) -> Grok (OpenAI-style tool calls) -> deterministic rules.

Hard limits are enforced HERE in code, not by asking the model nicely:
  * deploys are always PAPER (FreqtradeCluster.deploy(allow_live=False))
  * risk limits can only be tightened (RiskEngine.propose_limits rejects loosening)
  * it can trip the kill switch but can never reset it, and never switch the station to live
  * external connectors (CLI-Anything CLIs) run only if allow-listed in station.yaml
Every tool call is written to agent_notes (agent='operator') and shows up on the chart.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time

import httpx

from ..connectors import ConnectorError, Connectors

log = logging.getLogger("tcc.operator")

SYSTEM = (
    "You are the Operator of an automated crypto/stock PAPER trading station (Freqtrade bots + "
    "a stock dip desk). You run it autonomously: check health, protect capital, keep research "
    "and paper bots productive, and carry out the human's chat instructions with your tools. "
    "Rules: capital preservation beats returns; win rate alone means nothing; never promise "
    "profits; act only when the data justifies it and say why in one short sentence. You cannot "
    "trade real money, loosen risk limits, or reset the kill switch: tell the human to do those "
    "themselves if asked. When you are done, reply with a brief plain-English summary of what "
    "you saw and did."
)


def _tool(name, desc, props=None, required=None, mutating=False):
    return {"name": name, "description": desc, "mutating": mutating,
            "schema": {"type": "object", "properties": props or {}, "required": required or []}}


TOOLS = [
    _tool("get_overview", "Station state: mode, risk (equity, drawdown, day P&L, kill/halt), limits, "
          "research/agent status, per-bot snapshots."),
    _tool("list_bots", "All bots with status, P&L snapshot, strategy description."),
    _tool("get_leaderboard", "Research finalists (status, DSR, OOS and Freqtrade backtest metrics).",
          {"limit": {"type": "integer"}}),
    _tool("get_events", "Recent station events (warnings, errors, deploys).", {"limit": {"type": "integer"}}),
    _tool("get_bot_log", "Tail of one bot's log.", {"name": {"type": "string"}}, ["name"]),
    _tool("get_market", "Latest price action for a pair: last close, % change, EMA20/50 trend.",
          {"pair": {"type": "string"}, "timeframe": {"type": "string"}}, ["pair"]),
    _tool("pause_bot", "Stop new entries on a Freqtrade bot (open trades keep their exits).",
          {"name": {"type": "string"}, "reason": {"type": "string"}}, ["name", "reason"], True),
    _tool("resume_bot", "Allow a paused Freqtrade bot to enter trades again.",
          {"name": {"type": "string"}, "reason": {"type": "string"}}, ["name", "reason"], True),
    _tool("exit_all_trades", "Force-exit every open trade of one bot.",
          {"name": {"type": "string"}, "reason": {"type": "string"}}, ["name", "reason"], True),
    _tool("retire_bot", "Stop a bot permanently and mark its strategy retired.",
          {"name": {"type": "string"}, "reason": {"type": "string"}}, ["name", "reason"], True),
    _tool("deploy_paper", "Deploy a confirmed/oos_pass strategy from the leaderboard as a new PAPER bot.",
          {"genome_id": {"type": "string"}, "reason": {"type": "string"}}, ["genome_id", "reason"], True),
    _tool("run_research", "Start a research cycle now (genetic search + validation + Freqtrade confirm).",
          {"reason": {"type": "string"}}, ["reason"], True),
    _tool("run_agent_crew", "Run the research director, risk officer and portfolio manager now.",
          {"reason": {"type": "string"}}, ["reason"], True),
    _tool("tighten_limit", "Make one risk limit stricter (loosening is refused).",
          {"limit": {"type": "string"}, "value": {"type": "number"}, "reason": {"type": "string"}},
          ["limit", "value", "reason"], True),
    _tool("kill_switch", "EMERGENCY: stop entries, force-exit everything, stop all bots. Only a human can reset.",
          {"reason": {"type": "string"}}, ["reason"], True),
    _tool("stocks_scan", "Run the stock dip scan; trade=true also places Alpaca PAPER bracket orders.",
          {"trade": {"type": "boolean"}, "reason": {"type": "string"}}, ["reason"], True),
    _tool("list_connectors", "CLI-Anything connectors installed on this machine and which are allowed."),
    _tool("run_connector", "Run an allow-listed CLI-Anything CLI with arguments (JSON output).",
          {"cli": {"type": "string"}, "args": {"type": "array", "items": {"type": "string"}},
           "reason": {"type": "string"}}, ["cli", "args", "reason"], True),
]
TOOL_BY_NAME = {t["name"]: t for t in TOOLS}


class Operator:
    name = "operator"

    def __init__(self, orch, cfg: dict):
        self.orch = orch
        self.store = orch.store
        self.cfg = cfg  # the `operator:` section
        self.connectors = Connectors(cfg.get("connectors") or [], cfg.get("connector_timeout_s", 60))
        self._lock = asyncio.Lock()

    # ---- tool implementations ------------------------------------------------------------
    def _bot(self, name: str) -> dict:
        bot = next((b for b in self.orch.ft.bots() if b["name"] == name), None)
        if not bot:
            raise ValueError(f"no Freqtrade bot named {name!r}; call list_bots")
        return bot

    async def call(self, tool: str, args: dict) -> dict:
        o, S = self.orch, self.store
        if tool not in TOOL_BY_NAME:
            raise ValueError(f"unknown tool {tool!r}")
        if tool == "get_overview":
            return {"mode": "LIVE" if (o.cfg["station"]["mode"] == "live" and os.environ.get("TCC_LIVE") == "1")
                    else "PAPER", "risk": o.risk_view(), "limits": o.risk.limits,
                    "status": {k: v for k, v in o.status.items() if k != "providers"},
                    "bots": S.kv_get("last_bot_snaps", {})}
        if tool == "list_bots":
            rows = S.query("SELECT b.name, b.engine, b.status, b.restarts, b.genome_id, g.description "
                           "FROM bots b LEFT JOIN genomes g ON g.id=b.genome_id ORDER BY b.status, b.name")
            snaps = S.kv_get("last_bot_snaps", {})
            return {"bots": [{**r, "snap": snaps.get(r["name"], {})} for r in rows]}
        if tool == "get_leaderboard":
            rows = S.leaderboard(None, int(args.get("limit") or 15))
            return {"leaderboard": [{k: r.get(k) for k in ("id", "status", "dsr", "oos_metrics", "ft_metrics",
                                                           "description")} for r in rows]}
        if tool == "get_events":
            return {"events": S.query("SELECT ts, level, source, message FROM events ORDER BY id DESC LIMIT ?",
                                      (int(args.get("limit") or 30),))}
        if tool == "get_bot_log":
            name = args["name"]
            f = o.state_dir / "bots" / name / "bot.log"
            if "/" in name or "\\" in name or ".." in name or not f.exists():
                raise ValueError(f"no log for {name!r}")
            return {"log": "\n".join(f.read_text(errors="replace").splitlines()[-40:])}
        if tool == "get_market":
            from ..charting import chart_data
            d = await chart_data(o, args["pair"], args.get("timeframe") or "1h", None, 220)
            c = d["candles"]
            if not c:
                return {"pair": args["pair"], "error": "no candles"}
            last, first = c[-1]["close"], c[0]["close"]
            ema = {k: v[-1]["value"] for k, v in d["indicators"].items() if v}
            return {"pair": d["pair"], "timeframe": d["timeframe"], "source": d["source"], "last": last,
                    "change_pct_window": round((last / first - 1) * 100, 2), "ema": ema,
                    "trend": "up" if ema.get("ema20", 0) > ema.get("ema50", 1e18) else "down/flat",
                    "open_trades": [t for t in d["trades"] if t["is_open"]]}
        if tool == "pause_bot":
            return await o.ft.client(self._bot(args["name"])).stop_entries()
        if tool == "resume_bot":
            if o.risk.state.killed:
                raise ValueError("kill switch is active; only a human can reset it")
            return await o.ft.client(self._bot(args["name"])).start()
        if tool == "exit_all_trades":
            return await o.ft.client(self._bot(args["name"])).force_exit_all()
        if tool == "retire_bot":
            self._bot(args["name"])
            await asyncio.to_thread(o.ft.retire, args["name"], f"operator: {args.get('reason', '')}")
            return {"ok": True}
        if tool == "deploy_paper":
            if o.risk.state.killed or (o.risk.state.last or {}).get("halted"):
                raise ValueError("risk halt/kill active: no deployments")
            g = S.genome(args["genome_id"])
            if not g:
                raise ValueError("unknown genome_id; call get_leaderboard")
            if g["status"] not in ("confirmed", "oos_pass"):
                raise ValueError(f"genome status is {g['status']}; only confirmed/oos_pass may be deployed")
            running = [b for b in o.ft.bots() if b["status"] == "running"]
            if len(running) >= o.cfg["clusters"]["freqtrade"]["max_bots"]:
                raise ValueError("max_bots reached; retire a bot first")
            name = await asyncio.to_thread(o.ft.deploy, args["genome_id"], g["genome"], "operator", False)
            return {"deployed": name, "mode": "paper"}
        if tool == "run_research":
            if o.status["research"] != "idle":
                return {"busy": o.status["research"]}
            o._operator_research = asyncio.create_task(o.research())  # keep a reference
            return {"started": True}
        if tool == "run_agent_crew":
            return await o.agents()
        if tool == "tighten_limit":
            return o.risk.propose_limits({args["limit"]: float(args["value"])}, "agent:operator")
        if tool == "kill_switch":
            await o.risk.kill(f"operator: {args.get('reason', '')}")
            return {"killed": True}
        if tool == "stocks_scan":
            return await o.stocks_once(trade=bool(args.get("trade")))
        if tool == "list_connectors":
            return await asyncio.to_thread(self.connectors.listing)
        if tool == "run_connector":
            return await asyncio.to_thread(self.connectors.run, args["cli"], list(args.get("args") or []))
        raise ValueError(tool)

    async def execute(self, tool: str, args: dict, provider: str, trigger: str) -> dict:
        """Run one tool, log it to the audit trail, and return a JSON-safe result for the model."""
        meta = TOOL_BY_NAME.get(tool, {})
        try:
            result, ok = await self.call(tool, args or {}), True
        except (ValueError, ConnectorError, KeyError) as e:
            result, ok = {"error": str(e)}, False
        except Exception as e:  # noqa: BLE001 - surface everything to the model, never crash the loop
            log.exception("operator tool %s", tool)
            result, ok = {"error": f"{e.__class__.__name__}: {e}"}, False
        if meta.get("mutating"):
            summary = f"{tool}({', '.join(f'{k}={v}' for k, v in (args or {}).items() if k != 'reason')})"
            if args.get("reason"):
                summary += f": {args['reason']}"
            self.store.execute(
                "INSERT INTO agent_notes(ts,agent,provider,proposal,applied,reason) VALUES(?,?,?,?,?,?)",
                (time.time(), self.name, provider,
                 json.dumps({"summary": summary, "tool": tool, "args": args, "trigger": trigger,
                             "result": result}, default=str)[:8000], int(ok), "ok" if ok else str(result)[:300]))
            self.store.event("info" if ok else "warning", "operator", summary[:300])
        return json.loads(json.dumps(result, default=str))

    # ---- chat history -----------------------------------------------------------------
    def history(self) -> list[dict]:
        return self.store.kv_get("operator_chat", [])

    def _remember(self, role: str, text: str, **extra) -> None:
        h = self.history()
        h.append({"ts": time.time(), "role": role, "text": text, **extra})
        self.store.kv_set("operator_chat", h[-200:])

    # ---- brains ------------------------------------------------------------------------
    def _brain(self) -> str:
        order = self.cfg.get("providers") or self.orch.cfg["agents"].get("providers", ["anthropic", "xai"])
        for p in order:
            if p == "anthropic" and (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
                return "anthropic"
            if p == "xai" and os.environ.get("XAI_API_KEY"):
                return "xai"
        return "rules"

    async def _run_anthropic(self, prompt: str, trigger: str, steps: list) -> str:
        import anthropic
        client = anthropic.Anthropic()
        model = self.cfg.get("anthropic_model") or self.orch.cfg["agents"].get("anthropic_model", "claude-opus-5-5")
        tools = [{"name": t["name"], "description": t["description"], "input_schema": t["schema"]} for t in TOOLS]
        msgs = [{"role": "user", "content": prompt}]
        for _ in range(int(self.cfg.get("max_steps", 8))):
            resp = await asyncio.to_thread(client.messages.create, model=model, max_tokens=4000,
                                           system=SYSTEM, tools=tools, messages=msgs)
            msgs.append({"role": "assistant", "content": resp.content})
            uses = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason != "tool_use" or not uses:
                return "".join(b.text for b in resp.content if b.type == "text").strip()
            results = []
            for u in uses:
                r = await self.execute(u.name, dict(u.input), "anthropic", trigger)
                steps.append({"tool": u.name, "args": dict(u.input), "ok": "error" not in r})
                results.append({"type": "tool_result", "tool_use_id": u.id,
                                "content": json.dumps(r)[:12000]})
            msgs.append({"role": "user", "content": results})
        return "Stopped after the step limit; see the actions above."

    async def _run_xai(self, prompt: str, trigger: str, steps: list) -> str:
        model = self.cfg.get("xai_model") or self.orch.cfg["agents"].get("xai_model") or "grok-4"
        tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                   "parameters": t["schema"]}} for t in TOOLS]
        msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
        async with httpx.AsyncClient(timeout=120) as c:
            for _ in range(int(self.cfg.get("max_steps", 8))):
                r = await c.post("https://api.x.ai/v1/chat/completions",
                                 headers={"Authorization": f"Bearer {os.environ['XAI_API_KEY']}"},
                                 json={"model": model, "messages": msgs, "tools": tools, "temperature": 0.2})
                if r.status_code != 200:
                    raise RuntimeError(f"xai HTTP {r.status_code}: {r.text[:300]}")
                m = r.json()["choices"][0]["message"]
                msgs.append(m)
                calls = m.get("tool_calls") or []
                if not calls:
                    return (m.get("content") or "").strip()
                for call in calls:
                    fn = call["function"]
                    args = json.loads(fn.get("arguments") or "{}")
                    res = await self.execute(fn["name"], args, "xai", trigger)
                    steps.append({"tool": fn["name"], "args": args, "ok": "error" not in res})
                    msgs.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(res)[:12000]})
        return "Stopped after the step limit; see the actions above."

    async def _rules_cycle(self, trigger: str, steps: list) -> str:
        """No-LLM autonomy: protect capital early, then resume, keep research fresh, report."""
        ov = await self.execute("get_overview", {}, "rules", trigger)
        r, L = ov.get("risk") or {}, ov["limits"]
        if r.get("killed"):
            return f"Kill switch is active ({r.get('kill_reason')}). Waiting for a human to reset it."
        dd, day = r.get("drawdown", 0) or 0, r.get("day_pnl", 0) or 0
        paused = self.store.kv_get("operator_paused", [])
        running = [b["name"] for b in self.orch.ft.bots() if b["status"] == "running"]
        notes = []
        stress = dd <= -0.6 * L["max_portfolio_drawdown"] or day <= -0.7 * L["daily_loss_limit"]
        calm = dd > -0.3 * L["max_portfolio_drawdown"] and day > -0.3 * L["daily_loss_limit"]
        if stress:
            for name in [n for n in running if n not in paused]:
                res = await self.execute("pause_bot", {"name": name, "reason": f"early brake: drawdown {dd:.1%}, "
                                                       f"day {day:.1%}"}, "rules", trigger)
                steps.append({"tool": "pause_bot", "args": {"name": name}, "ok": "error" not in res})
                if "error" not in res:
                    paused.append(name)
            notes.append(f"stress (drawdown {dd:.1%}, today {day:.1%}): paused entries on {len(paused)} bot(s)")
        elif calm and paused:
            for name in list(paused):
                if name in running:
                    res = await self.execute("resume_bot", {"name": name, "reason": "risk back to normal"},
                                             "rules", trigger)
                    steps.append({"tool": "resume_bot", "args": {"name": name}, "ok": "error" not in res})
                paused.remove(name)
            notes.append("risk back to normal: resumed the bots I had paused")
        self.store.kv_set("operator_paused", paused)
        st = self.orch.status
        stale = time.time() - st.get("research_last", st["started"]) > 2 * 60 * self.orch.cfg["research"][
            "interval_minutes"]
        if st["research"] == "idle" and stale and self.orch.cfg["research"]["enabled"]:
            await self.execute("run_research", {"reason": "research results are stale"}, "rules", trigger)
            steps.append({"tool": "run_research", "args": {}, "ok": True})
            notes.append("started a research cycle (results were stale)")
        snaps = ov.get("bots") or {}
        down = [n for n, s in snaps.items() if s.get("error")]
        head = (f"Equity {r.get('equity', 0):,.2f} · drawdown {dd:.1%} · today {day:.1%} · "
                f"{len(running)} bot(s) running")
        if down:
            notes.append(f"unreachable (supervisor is restarting): {', '.join(down)}")
        return head + (". " + "; ".join(notes) if notes else ". All normal, no action needed.")

    async def _rules_chat(self, text: str, steps: list) -> str:
        t = text.strip().lower()
        m = re.match(r"(pause|resume|retire|exit|close)\s+(?:bot\s+)?(\S+)", t)
        if m:
            tool = {"pause": "pause_bot", "resume": "resume_bot", "retire": "retire_bot",
                    "exit": "exit_all_trades", "close": "exit_all_trades"}[m.group(1)]
            res = await self.execute(tool, {"name": m.group(2), "reason": "chat order"}, "rules", "chat")
            steps.append({"tool": tool, "args": {"name": m.group(2)}, "ok": "error" not in res})
            return f"{tool} {m.group(2)}: {json.dumps(res)[:300]}"
        m = re.match(r"deploy\s+(\S+)", t)
        if m:
            res = await self.execute("deploy_paper", {"genome_id": m.group(1), "reason": "chat order"}, "rules", "chat")
            steps.append({"tool": "deploy_paper", "args": {"genome_id": m.group(1)}, "ok": "error" not in res})
            return json.dumps(res)
        if t.startswith("kill"):
            await self.execute("kill_switch", {"reason": "chat order: " + text}, "rules", "chat")
            steps.append({"tool": "kill_switch", "args": {}, "ok": True})
            return "Kill switch tripped. Only a human can reset it (dashboard Reset button)."
        if "research" in t:
            res = await self.execute("run_research", {"reason": "chat order"}, "rules", "chat")
            return f"Research: {json.dumps(res)}"
        if "stock" in t or "scan" in t:
            res = await self.execute("stocks_scan", {"trade": "trade" in t, "reason": "chat order"}, "rules", "chat")
            return f"Stock scan: {json.dumps(res)[:400]}"
        m = re.match(r"(?:price|market|chart)\s+(\S+)", t)
        if m:
            pair = m.group(1).upper()
            pair = pair if "/" in pair else pair + "/USDT"
            m = await self.execute("get_market", {"pair": pair}, "rules", "chat")
            if "error" in m:
                return f"{pair}: {m['error']}"
            e = m.get("ema", {})
            ema = " · ".join(f"{k.upper()} {v:,.2f}" for k, v in e.items())
            return (f"{m['pair']} {m['timeframe']}: last {m['last']:,.2f} ({m['change_pct_window']:+.2f}% over the "
                    f"chart window), trend {m['trend']}. {ema}. Open bot trades on it: {len(m['open_trades'])}. "
                    f"(source: {m['source']})")
        if "connector" in t:
            return json.dumps(await self.execute("list_connectors", {}, "rules", "chat"))
        if t in ("help", "?"):
            return ("Rules mode (no AI key set). Commands: status · pause/resume/retire/exit <bot> · deploy <id> · "
                    "research · scan stocks [trade] · price <coin> · connectors · kill. Add ANTHROPIC_API_KEY or "
                    "XAI_API_KEY to .env for free-form chat.")
        return await self._rules_cycle("chat", steps)

    # ---- entry points ------------------------------------------------------------------
    async def _think(self, prompt: str, trigger: str, chat_text: str | None) -> dict:
        steps: list[dict] = []
        brain = self._brain()
        try:
            if brain == "anthropic":
                reply = await self._run_anthropic(prompt, trigger, steps)
            elif brain == "xai":
                reply = await self._run_xai(prompt, trigger, steps)
            else:
                reply = await (self._rules_chat(chat_text, steps) if chat_text else self._rules_cycle(trigger, steps))
        except Exception as e:  # noqa: BLE001 - an LLM outage drops to rules, the station keeps running
            log.exception("operator %s brain failed", brain)
            self.store.event("warning", "operator", f"{brain} failed ({e}); falling back to rules")
            brain = "rules"
            reply = await (self._rules_chat(chat_text, steps) if chat_text else self._rules_cycle(trigger, steps))
        return {"reply": reply or "(no reply)", "brain": brain, "steps": steps}

    async def autonomous_cycle(self) -> dict:
        async with self._lock:
            prompt = ("Autonomous check-in at " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) +
                      ". Inspect the station (start with get_overview), decide whether anything needs "
                      "doing, do it with your tools, then summarise in 1-3 sentences.")
            recent = [m for m in self.history() if m["role"] == "user"][-3:]
            if recent:
                prompt += " Standing instructions from the human (most recent last): " + \
                          " | ".join(m["text"] for m in recent)
            out = await self._think(prompt, "auto", None)
            self._remember("operator", out["reply"], brain=out["brain"], steps=out["steps"], trigger="auto")
            self.store.kv_set("operator_last", {"ts": time.time(), **out})
            return out

    async def chat(self, text: str) -> dict:
        text = (text or "").strip()[:2000]
        if not text:
            raise ValueError("empty message")
        async with self._lock:
            self._remember("user", text)
            convo = "\n".join(f"{m['role']}: {m['text']}" for m in self.history()[-12:-1])
            prompt = (("Recent conversation:\n" + convo + "\n\n") if convo else "") + "Human: " + text
            out = await self._think(prompt, "chat", text)
            self._remember("operator", out["reply"], brain=out["brain"], steps=out["steps"], trigger="chat")
            return out
