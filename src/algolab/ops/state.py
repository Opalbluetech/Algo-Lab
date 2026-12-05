"""Atomic state files, kill switch, cycle lock and ops config. Everything the unattended loop remembers lives in state/."""
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from algolab.profile import ROOT

STATE_DIR = ROOT / "state"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def minutes_since(iso_ts: str) -> float:
    return (now_utc() - datetime.fromisoformat(iso_ts)).total_seconds() / 60


def atomic_write_text(path: Path, text: str) -> None:
    """Write to a temp file in the same folder, fsync, then rename over the target.
    A crash leaves either the old file or the new one, never a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


class StateCorrupt(RuntimeError):
    """A state file exists but cannot be read (audit H3). Trading stops (fail closed). The file is never
    reset to the default: that would forget positions or the drawdown peak."""


def read_json(name: str, default=None, *, strict: bool = False):
    """A missing file gives the default. An unreadable file gives the default when lenient (display only);
    with strict=True it raises StateCorrupt, so trading decisions never run on a reset state."""
    path = STATE_DIR / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        if strict:
            raise StateCorrupt(f"{name} is unreadable ({e}): trading stopped (fail closed). Check it, or restore "
                               f"{name}.bak, before the next cycle.") from e
        return default


def write_json(name: str, obj) -> None:
    """Keeps the previous version as <name>.bak before replacing it (audit H3)."""
    path = STATE_DIR / name
    if path.exists():
        shutil.copy2(path, path.with_name(name + ".bak"))
    atomic_write_text(path, json.dumps(obj, indent=2, default=str))


class LockBusy(RuntimeError):
    pass


def _pid_alive(pid: int) -> bool:
    """True while the process exists. On Windows os.kill(pid, 0) would TERMINATE the process, so there the
    check asks the OS for the exit code instead. Unknown answers count as alive (fail closed)."""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = k32.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5                    # access denied: the process exists
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259                               # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def cycle_lock(name: str):
    """Exclusive lock for one trading cycle (audit C2). The lock holds the owner's PID. It is taken over only
    when that process is gone. Age is never a reason: a slow but live cycle keeps its lock. An unreadable
    lock fails closed and must be removed by hand after checking that no cycle runs."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{name}.lock"
    if path.exists():
        try:
            pid = int(path.read_text().strip())
        except (OSError, ValueError) as e:
            raise LockBusy(f"{name} lock file is unreadable ({path}); check that no cycle runs, then remove it") from e
        if _pid_alive(pid):
            raise LockBusy(f"{name} cycle already running (pid {pid})")
        path.unlink(missing_ok=True)                               # the owner is gone: left behind by a crash
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as e:
        raise LockBusy(f"{name} cycle already running") from e
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def kill_switch_on() -> bool:
    return (STATE_DIR / "KILL").exists()


def engage_kill(reason: str) -> None:
    atomic_write_text(STATE_DIR / "KILL", f"{now_utc().isoformat()} {reason}\n")


def append_equity(equity: float) -> None:
    """One line per framework cycle, for the dashboard equity curve. Append-only, never read by trading."""
    path = STATE_DIR / "equity_history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": now_utc().isoformat(timespec="seconds"), "equity": float(equity)}) + "\n")


def ops_config() -> dict:
    return json.loads((ROOT / "config" / "ops.json").read_text())
