"""Atomic state files, kill switch, cycle lock and ops config. Everything the unattended loop remembers lives in state/."""
import json
import logging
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


# Set only inside a replay run (audit A12): path -> the text this run last wrote there. None means every write
# happens, as in live trading.
_LAST_WRITTEN: dict | None = None


@contextmanager
def skip_unchanged_writes():
    """Replay only. Inside this block a write whose text equals the last text this run wrote to the same file
    is skipped. The replay's state folder is private to the run, so nothing else can change the file between
    writes. Live code never enters this block."""
    global _LAST_WRITTEN
    prev, _LAST_WRITTEN = _LAST_WRITTEN, {}
    try:
        yield
    finally:
        _LAST_WRITTEN = prev


def write_json(name: str, obj) -> None:
    """Keeps the previous version as <name>.bak before replacing it (audit H3)."""
    global _LAST_WRITTEN
    path = STATE_DIR / name
    text = json.dumps(obj, indent=2, default=str)
    if _LAST_WRITTEN is not None and _LAST_WRITTEN.get(path) == text and path.exists():
        return
    if path.exists():
        shutil.copy2(path, path.with_name(name + ".bak"))
    atomic_write_text(path, text)
    if _LAST_WRITTEN is not None:
        _LAST_WRITTEN[path] = text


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


def _proc_start(pid: int) -> str | None:
    """A token that is unique to one process run: the OS start time. None when it cannot be read.
    A PID can be reused after a crash; the start time tells the old owner from a new process."""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = k32.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            created, ex, kern, user = (ctypes.c_ulonglong() for _ in range(4))
            if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ex),
                                       ctypes.byref(kern), ctypes.byref(user)):
                return None
            return str(created.value)
        finally:
            k32.CloseHandle(handle)
    try:
        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[19]                  # field 22: starttime, in clock ticks
    except (OSError, IndexError, ValueError):
        return None


def _read_lock(path: Path) -> tuple[int, str | None]:
    """(pid, start token) from a lock file. The token is None for a lock written before the token existed."""
    parts = path.read_text().split()
    if not parts:
        raise ValueError("empty lock")
    return int(parts[0]), (parts[1] if len(parts) > 1 else None)


@contextmanager
def cycle_lock(name: str):
    """Exclusive lock for one trading cycle (audit C2). The lock holds the owner's PID and start time. It is
    taken over only when that process is gone, or when its PID now belongs to a different process (the start
    time differs). Age is never a reason: a slow but live cycle keeps its lock. An unreadable lock fails closed
    and must be removed by hand after checking that no cycle runs. When a start time cannot be read on either
    side, the lock counts as held."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{name}.lock"
    if path.exists():
        try:
            pid, start = _read_lock(path)
        except (OSError, ValueError) as e:
            raise LockBusy(f"{name} lock file is unreadable ({path}); check that no cycle runs, then remove it") from e
        if _pid_alive(pid):
            now = _proc_start(pid) if start is not None else None
            if start is None or now is None or now == start:
                raise LockBusy(f"{name} cycle already running (pid {pid})")
            logging.getLogger("algolab.state").warning(
                "%s lock pid %s now belongs to another process (start time differs); taking over", name, pid)
        path.unlink(missing_ok=True)                               # the owner is gone: left behind by a crash
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as e:
        raise LockBusy(f"{name} cycle already running") from e
    me = os.getpid()
    start = _proc_start(me)
    os.write(fd, (f"{me} {start}" if start else str(me)).encode())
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
