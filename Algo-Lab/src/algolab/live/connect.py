"""The Sign in check: logs in to the MT5 account and to Forex Factory, and records the result in state/connect.json.

Neither check trades. Each runs in its own child process, so a hang or a crash cannot take the dashboard down.
Passwords come from the environment (unlocked from .env). They are never printed, logged or stored; error
text is scrubbed of them before it is recorded.

Run one check:  python -m algolab.live.connect mt5   |   python -m algolab.live.connect ff
Each prints one JSON line. The Forex Factory selectors live in config/connect.json and are unverified until
a real login has been seen on this machine.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from algolab.ops import state as st
from algolab.profile import ROOT

CONFIG = ROOT / "config" / "connect.json"
FILE = "connect.json"
_run_lock = threading.Lock()


class ConnectError(RuntimeError):
    pass


def _config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def scrub(text: str) -> str:
    """Removes any secret value from a message before it is shown or saved."""
    out = str(text)
    for key in ("MT5_PASSWORD", "FF_PASSWORD", "FF_LOGIN"):
        value = os.getenv(key, "")
        if value:
            out = out.replace(value, "***")
    return out


# ---- child process side (runs inside Wine Python or the dashboard's Python)

def _mt5_check() -> dict:
    import importlib
    mt5 = importlib.import_module("MetaTrader5")
    kwargs = {}
    if os.getenv("MT5_PATH"):
        kwargs["path"] = os.getenv("MT5_PATH")
    if os.getenv("MT5_LOGIN"):
        kwargs.update(login=int(os.environ["MT5_LOGIN"]), password=os.getenv("MT5_PASSWORD", ""),
                      server=os.getenv("MT5_SERVER", ""))
    if not mt5.initialize(**kwargs):
        return {"ok": False, "error": f"MT5 did not start or log in (code {mt5.last_error()[0]}). "
                                      "Check the terminal is open and the login details in Settings."}
    try:
        info = mt5.account_info()
        if info is None:
            return {"ok": False, "error": "MT5 is running but no account is logged in."}
        return {"ok": True, "login": info.login, "server": info.server, "currency": info.currency,
                "balance": info.balance, "equity": info.equity}
    finally:
        mt5.shutdown()


def _ff_check() -> dict:
    from playwright.sync_api import sync_playwright
    cfg = _config()["forex_factory"]
    user = os.getenv("FF_LOGIN", "")
    password = os.getenv("FF_PASSWORD", "")
    if not user or not password:
        return {"ok": False, "error": "Forex Factory login is not set: enter it in Settings."}
    launch = {"headless": True}
    browser_path = os.getenv("FF_BROWSER_PATH") or cfg.get("browser_path", "")
    if browser_path:
        launch["executable_path"] = browser_path
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch)
        try:
            page = browser.new_page()
            page.goto(cfg["login_url"], wait_until="domcontentloaded")
            page.locator(cfg["user_selector"]).first.fill(user)
            page.locator(cfg["password_selector"]).first.fill(password)
            page.locator(cfg["submit_selector"]).first.click()
            page.wait_for_load_state("domcontentloaded")
            still_login = page.locator(cfg["password_selector"]).count() > 0
            if still_login:
                return {"ok": False, "error": "the site still shows the login form: the login was refused, or the "
                                              "page layout has changed (see config/connect.json)."}
            return {"ok": True, "page": page.url.split("?")[0]}
        finally:
            browser.close()


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("mt5", "ff"):
        print("usage: python -m algolab.live.connect mt5|ff", file=sys.stderr)
        return 2
    try:
        result = _mt5_check() if argv[0] == "mt5" else _ff_check()
    except Exception as e:  # any failure is reported as a generic line, never with a secret in it
        result = {"ok": False, "error": scrub(f"{type(e).__name__}: {e}")[:300]}
    print(json.dumps(result), flush=True)
    return 0


# ---- dashboard side

def _mt5_command() -> list[str]:
    module = ["-m", "algolab.live.connect", "mt5"]
    if sys.platform != "win32":
        wrapper = ROOT / "scripts" / "wine" / "wine_python.sh"
        if wrapper.is_file() and os.access(wrapper, os.X_OK):
            return [str(wrapper), *module]
    return [sys.executable, *module]


def _child(cmd: list[str], timeout: float) -> dict:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"no answer within {int(timeout)} seconds"}
    except OSError as e:
        return {"ok": False, "error": scrub(f"could not start the check: {e}")}
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    if not lines:
        err_lines = (proc.stderr or "").strip().splitlines()
        tail = scrub(err_lines[-1]) if err_lines else "no output"
        return {"ok": False, "error": f"the check ended without an answer: {tail[:200]}"}
    return json.loads(lines[-1])


def run_checks() -> dict:
    """Runs both checks and records the result. Only one run at a time."""
    if not _run_lock.acquire(blocking=False):
        raise ConnectError("a sign-in check is already running")
    try:
        cfg = _config()
        timeout = float(cfg["timeout_seconds"])
        mt5 = {"ok": False, "error": "not checked"}
        try:
            from algolab.dashboard import control
            control.ensure_mt5()
            mt5 = _child(_mt5_command(), timeout)
        except Exception as e:
            mt5 = {"ok": False, "error": scrub(f"MT5 terminal: {e}")[:300]}
        ff = _child([sys.executable, "-m", "algolab.live.connect", "ff"], timeout)
        result = {"ts": st.now_utc().isoformat(), "mt5": mt5, "forex_factory": ff}
        st.write_json(FILE, result)
        return result
    finally:
        _run_lock.release()


def last_result() -> dict | None:
    return st.read_json(FILE, None)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
