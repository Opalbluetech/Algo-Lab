"""Start/stop control and read-only status for the FastAPI dashboard. No web framework here, so the logic
is testable on its own.

Stop engages the kill switch (state/KILL), which the bot already checks every cycle. Start removes it.
Neither changes DRY_RUN, config, or places orders."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from algolab.dashboard import security
from algolab.ops import state as st
from algolab.profile import ROOT

LAST_CYCLE_FILES = ("framework_last_cycle.json", "live_last_cycle.json")


class CycleError(RuntimeError):
    pass


def _lock_path():
    return st.STATE_DIR / "framework.lock"


def cycle_running() -> bool:
    """True while a framework cycle owns its lock. The same rule as state.cycle_lock: an unreadable lock counts
    as held (fail closed); a dead owner, or a PID now used by another process, does not."""
    path = _lock_path()
    if not path.exists():
        return False
    try:
        pid, start = st._read_lock(path)
    except (OSError, ValueError):
        return True
    if not st._pid_alive(pid):
        return False
    now = st._proc_start(pid) if start is not None else None
    return start is None or now is None or now == start


def trading_enabled() -> bool:
    return not st.kill_switch_on()


def algo_status() -> dict:
    kill = st.kill_switch_on()
    return {"trading_enabled": not kill, "kill": kill}


def stop_algo(reason: str = "stopped from dashboard") -> dict:
    st.engage_kill(reason)
    return algo_status()


def start_algo() -> dict:
    f = st.STATE_DIR / "KILL"
    if f.exists():
        f.unlink()
    return algo_status()


def snapshot() -> dict:
    """Everything the live page needs in one read. Missing files give empty values, never errors."""
    return {**algo_status(),
            "live": st.read_json("live_last_cycle.json", {}) or {},
            "framework": st.read_json("framework_last_cycle.json", {}) or {}}


def cycle_status() -> dict:
    return {**algo_status(),
            "cycle_running": cycle_running(),
            "last_cycle": st.read_json("framework_last_cycle.json", {}) or {},
            "writes_enabled": security.writes_enabled()}


def cycle_command() -> list[str]:
    """The live cycle on this machine. Linux needs the Windows Python in Wine (the MetaTrader5 package imports
    only on Windows); Windows runs the venv Python directly."""
    module = ["-m", "algolab.live.pipeline"]
    if sys.platform != "win32":
        wrapper = ROOT / "scripts" / "wine" / "wine_python.sh"
        if wrapper.is_file() and os.access(wrapper, os.X_OK):
            return [str(wrapper), *module]
    return [sys.executable, *module]


def start_cycle() -> dict:
    """Clears the kill switch and starts one live cycle now. The cycle passes every gate of a scheduled one
    (DRY_RUN, enabled strategies, validation, prop rules), so it places orders only when they all allow it.
    A cycle that is already running is not started twice."""
    start_algo()
    if cycle_running():
        return {**algo_status(), "started": False, "why": "a cycle is already running"}
    log_dir = ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    cmd = cycle_command()
    with (log_dir / "cycle_run.log").open("ab") as log:
        proc = subprocess.Popen(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
    return {**algo_status(), "started": True, "pid": proc.pid, "command": " ".join(cmd)}


def reset_cycle() -> dict:
    """Archives the last-cycle reports (moved to state/archive, not deleted) and removes a stale cycle lock.
    It never touches the kill switch, the journal, open positions or settings. Refused while a cycle runs."""
    if cycle_running():
        raise CycleError("a cycle is running: stop it and wait for it to finish, then reset")
    archive = st.STATE_DIR / "archive" / f"cycle-reset-{st.now_utc().strftime('%Y%m%dT%H%M%SZ')}"
    archived = []
    for name in LAST_CYCLE_FILES:
        src = st.STATE_DIR / name
        if src.is_file():
            archive.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(archive / name))
            archived.append(name)
    stale_lock = _lock_path().exists()
    _lock_path().unlink(missing_ok=True)
    return {**algo_status(), "archived": archived,
            "archive": str(archive) if archived else None, "stale_lock_removed": stale_lock}
