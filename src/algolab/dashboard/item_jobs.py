"""Background jobs for per-item validation (plan Phase 8, before the real CSV pass).

A replay can take minutes, so the HTTP request only starts it and returns. The replay runs in a child process
(`python -m algolab.backtest.item_validate --root ...`), so a long or crashing replay cannot hold a request or
take the dashboard down. One job at a time, guarded by a lock and by the state file, the same way as the
`algolab validate` job in panels.py. A job left "running" longer than JOB_STALE_MIN is treated as dead.

States: idle, running, passed, failed (replay gates not met), refused (rejected before any replay), error (crash).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from datetime import datetime, timezone

import algolab
from algolab.ops import state as st

JOB_FILE = "item_validate_job.json"
JOB_STALE_MIN = 240            # a replay running longer than this is treated as left behind
JOB_TIMEOUT_S = 3 * 3600       # hard stop for one child process
_lock = threading.Lock()


class JobBusy(RuntimeError):
    """Another item validation is running. The caller returns 409."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def current() -> dict:
    return st.read_json(JOB_FILE, None) or {"state": "idle"}


def _running(job: dict) -> bool:
    if job.get("state") != "running":
        return False
    try:
        return st.minutes_since(job["started"]) < JOB_STALE_MIN
    except (KeyError, ValueError, TypeError):
        return False


def _outcome(code: int | None) -> str:
    return {0: "passed", 1: "failed", 2: "refused"}.get(code, "error")


def _parse(stdout: str):
    try:
        return json.loads(stdout)
    except (ValueError, TypeError):
        return None


def start(kind: str, item, pending: bool, root, command: list[str] | None = None) -> dict:
    """Start one item validation in the background and return the job at once. Raises JobBusy when another is
    running. Callers must run the prechecks first (item_validate.precheck_*) so refusals come back as 409."""
    cmd = command or ([sys.executable, "-m", "algolab.backtest.item_validate", "--root", str(root), kind, str(item)]
                      + (["--pending"] if pending else []))
    with _lock:
        if _running(current()):
            raise JobBusy("an item validation is already running")
        job = {"state": "running", "kind": kind, "item": str(item), "pending": bool(pending),
               "started": _now(), "finished": None, "returncode": None, "result": None, "tail": ""}
        st.write_json(JOB_FILE, job)

    # The child must import this same package whatever the caller's working directory or PYTHONPATH is.
    src = str(Path(algolab.__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": src + (os.pathsep + os.environ["PYTHONPATH"]
                                              if os.environ.get("PYTHONPATH") else "")}

    def run() -> None:
        try:
            p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=JOB_TIMEOUT_S, env=env)
            done = {"state": _outcome(p.returncode), "returncode": p.returncode,
                    "result": _parse(p.stdout), "tail": (p.stdout + p.stderr)[-2000:]}
        except (OSError, subprocess.SubprocessError) as e:
            done = {"state": "error", "returncode": None, "result": None,
                    "tail": f"{type(e).__name__}: {e}"}
        st.write_json(JOB_FILE, {**job, **done, "finished": _now()})

    threading.Thread(target=run, daemon=True).start()
    return job
