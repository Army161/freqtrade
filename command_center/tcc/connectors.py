"""CLI-Anything connectors: let the Operator use any agent-native CLI installed on this machine.

CLI-Anything (github.com/Army161/CLI-Anything, fork of HKUDS/CLI-Anything) turns apps into
`cli-anything-<app>` commands that speak JSON with `--json`. Install them with cli-hub
(`cli-hub install obsidian`, `cli-hub install n8n`, ...).

Safety: the Operator may only run CLIs listed in station.yaml -> operator.connectors.
Commands run without a shell (argument list), with a timeout, and `--json` is always passed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

PREFIX = "cli-anything-"


class ConnectorError(RuntimeError):
    pass


def _path_dirs() -> list[Path]:
    dirs = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    import sys
    dirs.append(Path(sys.executable).parent)  # the venv's Scripts/bin
    return dirs


def installed() -> dict[str, str]:
    """Every cli-anything-* executable on PATH -> its full path."""
    found: dict[str, str] = {}
    for d in _path_dirs():
        try:
            for f in d.iterdir():
                stem = f.stem if f.suffix.lower() in (".exe", ".cmd", ".bat") else f.name
                if stem.startswith(PREFIX) and stem not in found and f.is_file():
                    found[stem] = str(f)
        except OSError:
            continue
    return found


def registry() -> list[dict]:
    """CLIs published on CLI-Hub (from cli-hub's local cache, if cli-hub has been run)."""
    f = Path.home() / ".cli-hub" / "registry_cache.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("data") if isinstance(data, dict) else data
    items = items.get("clis", items) if isinstance(items, dict) else items
    return [{"name": i.get("name"), "entry_point": i.get("entry_point"), "category": i.get("category"),
             "description": (i.get("description") or "")[:140]} for i in (items or []) if isinstance(i, dict)]


class Connectors:
    def __init__(self, allow: list[str], timeout_s: int = 60):
        self.allow = {a if a.startswith(PREFIX) else PREFIX + a for a in allow}
        self.timeout = timeout_s

    def listing(self) -> dict:
        inst = installed()
        return {"installed": sorted(inst), "allowed": sorted(self.allow),
                "runnable": sorted(a for a in self.allow if a in inst),
                "available_on_cli_hub": [r for r in registry() if r["entry_point"] not in inst][:80],
                "install_hint": "cli-hub install <name>, then add it to station.yaml operator.connectors"}

    def run(self, cli: str, args: list[str]) -> dict:
        cli = cli if cli.startswith(PREFIX) else PREFIX + cli
        if cli not in self.allow:
            raise ConnectorError(f"{cli} is not allow-listed (station.yaml -> operator.connectors)")
        exe = installed().get(cli) or shutil.which(cli)
        if not exe:
            raise ConnectorError(f"{cli} is not installed; run: cli-hub install {cli[len(PREFIX):]}")
        if not all(isinstance(a, str) for a in args):
            raise ConnectorError("args must be strings")
        cmd = [exe, *([] if "--json" in args else ["--json"]), *args]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout,
                               stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as e:
            raise ConnectorError(f"{cli} timed out after {self.timeout}s") from e
        out = p.stdout.strip()
        try:
            parsed = json.loads(out) if out else None
        except ValueError:
            parsed = None
        return {"cli": cli, "args": args, "exit_code": p.returncode,
                "json": parsed, "stdout": None if parsed is not None else out[-4000:],
                "stderr": p.stderr.strip()[-2000:]}
