"""Background seq_select runs for the Discovery page's Seq select tab.

Same pattern as item_jobs: the HTTP request validates the choice, starts the run and returns at once. The search
runs in a child process (`python -m algolab.framework.seq_select --save ...`), so a long run cannot hold a request.
One run at a time, guarded by a lock and by the state file. A run saves results only (state/seq_select_results.json)
and never writes framework.json.

States: idle, running, done, refused (bad choice or no data), error (crash).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

import algolab
from algolab.framework import seq_select as S
from algolab.ops import state as st

JOB_FILE = "seq_select_job.json"
JOB_STALE_MIN = 240
JOB_TIMEOUT_S = 3 * 3600
MAX_SYMBOLS = 20
SYM_RE = re.compile(r"^[A-Z0-9]{3,6}$")
_lock = threading.Lock()


class JobBusy(RuntimeError):
    """Another seq_select run is running. The caller returns 409."""


class SelectionError(ValueError):
    """The chosen symbols, strategies or triples cannot be run. The message is safe to show."""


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


def validate_selection(body: dict) -> dict:
    """Check and normalise a run request. Raises SelectionError with the first problem found."""
    if not isinstance(body, dict):
        raise SelectionError("send a JSON object with symbols, strategies and combos")
    syms_in, kinds_in, combos_in = body.get("symbols"), body.get("strategies"), body.get("combos")
    if not isinstance(syms_in, list) or not syms_in:
        raise SelectionError("choose at least one symbol")
    syms: list[str] = []
    for s in syms_in:
        t = re.sub(r"[^A-Z0-9]", "", str(s or "").strip().upper())
        if not SYM_RE.match(t):
            raise SelectionError(f"invalid symbol {s!r}: use 3 to 6 letters or digits")
        if t not in syms:
            syms.append(t)
    if len(syms) > MAX_SYMBOLS:
        raise SelectionError(f"at most {MAX_SYMBOLS} symbols per run")
    if not isinstance(kinds_in, list) or not kinds_in:
        raise SelectionError("choose at least one strategy")
    unknown = [k for k in kinds_in if k not in S.SEQ_TYPES]
    if unknown:
        raise SelectionError(f"unknown strategy: {', '.join(map(str, unknown))}")
    kinds = [k for k in S.SEQ_TYPES if k in set(kinds_in)]
    if not isinstance(combos_in, list) or not combos_in:
        raise SelectionError("choose at least one timeframe triple")
    parsed = []
    for c in combos_in:
        if isinstance(c, str):
            bits = c.split("/")
        elif isinstance(c, (list, tuple)):
            bits = list(c)
        else:
            raise SelectionError(f"bad triple {c!r}")
        if len(bits) != 3:
            raise SelectionError(f"triple {c!r} must be HTF, MTF, LTF")
        parsed.append(tuple(str(x).strip().upper() for x in bits))
    try:
        combos = S.check_combos(parsed)
    except S.SelectError as e:
        raise SelectionError(str(e)) from e
    return {"symbols": syms, "strategies": kinds, "combos": [f"{h}/{m}/{l}" for h, m, l in combos]}


def spec_from_body(body: dict) -> dict:
    """Check one (strategy, symbol, triple) item for Validate and Live. Raises SelectionError."""
    if not isinstance(body, dict):
        raise SelectionError("send a JSON object with strategy, symbol, htf, mtf and ltf")
    strategy = str(body.get("strategy") or "")
    if strategy not in S.SEQ_TYPES:
        raise SelectionError(f"unknown strategy {strategy!r}")
    symbol = re.sub(r"[^A-Z0-9]", "", str(body.get("symbol") or "").strip().upper())
    if not SYM_RE.match(symbol):
        raise SelectionError("invalid symbol")
    htf, mtf, ltf = (str(body.get(k) or "").strip().upper() for k in ("htf", "mtf", "ltf"))
    try:
        S.check_combos([(htf, mtf, ltf)])
    except S.SelectError as e:
        raise SelectionError(str(e)) from e
    return {"strategy": strategy, "symbol": symbol, "htf": htf, "mtf": mtf, "ltf": ltf}


def start(root: Path, selection: dict) -> dict:
    """Start one run in the background and return the job at once. Raises JobBusy when one is already running."""
    cmd = [sys.executable, "-m", "algolab.framework.seq_select", "--root", str(root), "--save",
           "--symbols", ",".join(selection["symbols"]),
           "--strategies", ",".join(selection["strategies"]),
           "--combos", ",".join(selection["combos"])]
    with _lock:
        if _running(current()):
            raise JobBusy("a seq select run is already running")
        job = {"state": "running", "symbols": selection["symbols"], "strategies": selection["strategies"],
               "combos": selection["combos"], "started": _now(), "finished": None, "returncode": None, "tail": ""}
        st.write_json(JOB_FILE, job)

    src = str(Path(algolab.__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": src + (os.pathsep + os.environ["PYTHONPATH"]
                                              if os.environ.get("PYTHONPATH") else "")}

    def run() -> None:
        try:
            p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=JOB_TIMEOUT_S, env=env)
            state = {0: "done", 2: "refused"}.get(p.returncode, "error")
            done = {"state": state, "returncode": p.returncode, "tail": (p.stdout + p.stderr)[-2000:]}
        except (OSError, subprocess.SubprocessError) as e:
            done = {"state": "error", "returncode": None, "tail": f"{type(e).__name__}: {e}"}
        st.write_json(JOB_FILE, {**job, **done, "finished": _now()})

    threading.Thread(target=run, daemon=True).start()
    return job
