"""Cross-platform process helpers (Linux, macOS, Windows).

Bots run as child processes. On POSIX each gets its own session so the whole group can be
signalled; on Windows each gets its own process group and is stopped with its whole tree.
psutil (a Freqtrade dependency) is used for PID checks so we never send a signal just to
probe a PID: on Windows os.kill(pid, 0) would send CTRL_C, not a harmless probe.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import psutil

IS_WIN = os.name == "nt"


def spawn_kwargs() -> dict:
    """Popen kwargs that detach a child into its own group/session."""
    if IS_WIN:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def pid_matches(pid: int, marker: str) -> bool:
    """True if `pid` is alive AND its command line contains `marker` (guards PID reuse)."""
    try:
        p = psutil.Process(pid)
        return p.is_running() and marker in " ".join(p.cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
        return False


def terminate_tree(pid: int, timeout: float = 20.0) -> None:
    """Stop a process and all its children: polite first, forced after `timeout` seconds."""
    try:
        root = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs = root.children(recursive=True) + [root]
    if not IS_WIN:
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    for p in procs:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(procs, timeout=timeout)
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


def resolve_bin(path: str, name: str) -> str:
    """Resolve a venv executable written POSIX-style (.venv/bin/x) on Windows (.venv/Scripts/x.exe)."""
    p = Path(path)
    if p.exists():
        return str(p)
    if IS_WIN:
        cand = [p.with_suffix(".exe"), p.parent.parent / "Scripts" / (p.name + ".exe"),
                p.parent.parent / "Scripts" / p.name]
        for c in cand:
            if c.exists():
                return str(c)
    found = shutil.which(name)
    if found:
        return found
    # last resort: the freqtrade installed next to this interpreter
    here = Path(sys.executable).parent / (name + (".exe" if IS_WIN else ""))
    return str(here) if here.exists() else str(p)
