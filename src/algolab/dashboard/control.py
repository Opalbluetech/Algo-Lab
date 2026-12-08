"""Start/stop control and read-only status for the FastAPI dashboard. No web framework here, so the logic
is testable on its own.

Stop engages the kill switch (state/KILL), which the bot already checks every cycle. Start removes it.
Neither changes DRY_RUN, config, or places orders."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

from pathlib import Path

from algolab.dashboard import security
from algolab.ops import automation
from algolab.ops import state as st
from algolab.profile import ROOT

LAST_CYCLE_FILES = ("framework_last_cycle.json", "live_last_cycle.json")


class CycleError(RuntimeError):
    pass


def _lock_path():
    return st.STATE_DIR / "framework.lock"


def _lock_held(path: Path) -> bool:
    """True while the lock at `path` is owned by a live process. The same rule as state.cycle_lock: an unreadable
    lock counts as held (fail closed); a dead owner, or a PID now used by another process, does not."""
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


def cycle_running() -> bool:
    """True while a framework cycle owns its lock."""
    return _lock_held(_lock_path())


def loop_running() -> bool:
    """True while a live cycle loop (the --loop process) owns state/loop.lock."""
    return _lock_held(st.STATE_DIR / "loop.lock")


def trading_enabled() -> bool:
    return not st.kill_switch_on()


def algo_status() -> dict:
    kill = st.kill_switch_on()
    return {"trading_enabled": not kill, "kill": kill, "automation": automation.is_enabled()}


def stop_algo(reason: str = "stopped from dashboard") -> dict:
    """Turns automation off (no more scheduled cycles) and engages the kill switch (no orders)."""
    automation.set_enabled(False, "dashboard stop")
    st.engage_kill(reason)
    return algo_status()


def start_algo() -> dict:
    """Turns automation on and clears the kill switch. The scheduled cycle then runs every 5 minutes."""
    automation.set_enabled(True, "dashboard start")
    f = st.STATE_DIR / "KILL"
    if f.exists():
        f.unlink()
    return algo_status()


def mt5_screen_link() -> str | None:
    """The direct MT5 screen link that .devcontainer/startup.sh writes (noVNC, logged in, opens the terminal).
    None when there is no such link on this machine, e.g. on the VPS."""
    path = Path.home() / ".cache" / "algolab-vnc" / "mt5_link.txt"
    try:
        link = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return link or None


def reset_kill() -> dict:
    """Clears the kill switch and nothing else. Automation stays as it is and no cycle is started."""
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


def mt5_running() -> bool:
    """True when the MT5 terminal process is up. If the check itself fails, it reports False and the start
    attempt is made (starting a second terminal is refused by MT5 itself)."""
    try:
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq terminal64.exe"], capture_output=True,
                                 text=True, timeout=15).stdout
            return "terminal64.exe" in out.lower()
        return subprocess.run(["pgrep", "-f", "terminal64.exe"], capture_output=True,
                              timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_mt5() -> str:
    """Starts the MT5 terminal when it is not running. Windows: the terminal at ALGOLAB_MT5_EXE (default: the
    standard install path). Linux: scripts/wine/start_mt5.sh, under a virtual screen when there is none."""
    if mt5_running():
        return "running"
    if sys.platform == "win32":
        exe = os.getenv("ALGOLAB_MT5_EXE", r"C:\Program Files\MetaTrader 5\terminal64.exe")
        if not Path(exe).is_file():
            return f"not installed at {exe}: install MetaTrader 5 or set ALGOLAB_MT5_EXE"
        subprocess.Popen([exe, "/portable"], close_fds=True)
        return "started"
    script = ROOT / "scripts" / "wine" / "start_mt5.sh"
    if not script.is_file():
        return "not installed: run scripts/wine/setup_wine_mt5.sh"
    cmd = [str(script)] if os.getenv("DISPLAY") else ["xvfb-run", "-a", str(script)]
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return "started"


def cycle_pause_seconds() -> int:
    """Seconds between cycles while Start runs them (config/dashboard.json cycle_pause_seconds, at least 60)."""
    try:
        cfg = json.loads((ROOT / "config" / "dashboard.json").read_text(encoding="utf-8"))
        value = int(cfg.get("cycle_pause_seconds", 300))
    except (OSError, ValueError, TypeError):
        value = 300
    return max(60, value)


def start_cycle() -> dict:
    """Start: automation on, kill switch cleared, MT5 running, one cycle now. The cycle passes every gate of a
    scheduled one (DRY_RUN, enabled strategies, validation, prop rules), so it places orders only when they all
    allow it. A cycle that is already running is not started twice."""
    out = start_algo()
    mt5 = ensure_mt5()
    if loop_running():
        return {**out, "started": False, "why": "a cycle loop is already running", "mt5": mt5}
    if cycle_running():
        return {**out, "started": False, "why": "a cycle is already running", "mt5": mt5}
    log_dir = ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    cmd = [*cycle_command(), "--loop", "--pause", str(cycle_pause_seconds())]
    with (log_dir / "cycle_run.log").open("ab") as log:
        proc = subprocess.Popen(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
    return {**algo_status(), "started": True, "pid": proc.pid, "command": " ".join(cmd), "mt5": mt5}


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
