"""FastAPI server for the AlgoLab dashboard: the live page, the discovery page, and a small JSON API.

Run:  python -m algolab.dashboard.api   (then open http://127.0.0.1:8050 and sign up as owner)
Every route needs a signed-in session (the owner signs in at /login) or, for scripts, HTTP Basic with the owner's
username and password while 2FA is off. Until the owner account exists, pages go to /signup (see security.py).
Writes are limited to three actions: start (needs DASH_ALLOW_WRITES=true), stop (always allowed), promote, which
adds a DISABLED entry to framework.json, and prop, which edits the active prop-firm rules (validated and audited;
applies from the next cycle). Start, promote and prop need DASH_ALLOW_WRITES=true. Nothing here enables a
strategy or the prop switch."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from algolab import discovery_promote as dp
from algolab.dashboard import control, neural, owner, panels, personal_edit, prop_edit, security, sessions, settings
from algolab.framework.personal import PersonalError
from algolab.dashboard import trade_setup as ts
from algolab.dashboard.panels import JobBusy
from algolab.framework.prop import PropError
from algolab.profile import ROOT

TEMPLATES = Path(__file__).parent / "templates"
REPORTS = ROOT / "reports"

app = FastAPI(title="AlgoLab dashboard")


PAGES = ("/", "/live.html", "/discovery", "/discovery.html")
SIGN_IN_PAGES = ("/login", "/signup", "/forgot")


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Every route needs a signed-in session, except the sign-in pages and their /api/auth/ calls. Before the
    owner exists, pages go to /signup and the API answers 503."""
    path = request.url.path
    if path in SIGN_IN_PAGES or path.startswith("/api/auth/"):
        return await call_next(request)
    is_page = path in PAGES
    if not owner.exists():
        if is_page:
            return RedirectResponse("/signup", status_code=303)
        return JSONResponse({"detail": "no owner account yet: open /signup"}, status_code=503)
    ok, wait = security.authenticate(request.headers.get("authorization"), request.cookies.get(sessions.COOKIE))
    if wait > 0:
        return JSONResponse({"detail": "too many failed attempts: try again later"}, status_code=429,
                            headers={"Retry-After": str(int(wait) + 1)})
    if not ok:
        if is_page:
            return RedirectResponse("/login", status_code=303)
        return JSONResponse({"detail": "login required"}, status_code=401)
    return await call_next(request)


class Credentials(BaseModel):
    username: str = ""
    password: str = ""
    code: str = ""


class Recovery(BaseModel):
    code: str = ""
    new_password: str = ""


class PasswordChange(BaseModel):
    old_password: str = ""
    new_password: str = ""
    code: str = ""


class PasswordOnly(BaseModel):
    password: str = ""


class PasswordAndCode(BaseModel):
    password: str = ""
    code: str = ""


class CodeOnly(BaseModel):
    code: str = ""


def _set_session(request: Request, response: Response, token: str) -> None:
    response.set_cookie(sessions.COOKIE, token, max_age=int(security.session_seconds()), httponly=True,
                        samesite="strict", secure=request.url.scheme == "https", path="/")


def _owner_error(e: owner.OwnerError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


@app.get("/login", response_class=HTMLResponse)
@app.get("/signup", response_class=HTMLResponse)
@app.get("/forgot", response_class=HTMLResponse)
def sign_in_page():
    return _page("auth.html")


@app.get("/api/auth/state")
def auth_state(request: Request):
    return {**owner.status(), "signed_in": sessions.store.valid(request.cookies.get(sessions.COOKIE))}


@app.post("/api/auth/signup")
def auth_signup(body: Credentials, request: Request, response: Response):
    try:
        owner.create(body.username, body.password)
    except owner.OwnerError as e:
        raise _owner_error(e)
    _set_session(request, response, sessions.store.create(security.session_seconds()))
    return {"ok": True}


@app.post("/api/auth/login")
def auth_login(body: Credentials, request: Request, response: Response):
    token, wait = security.login(body.username, body.password, body.code)
    if wait > 0:
        raise HTTPException(status_code=429, detail="too many failed attempts: try again later",
                            headers={"Retry-After": str(int(wait) + 1)})
    if token is None:
        raise HTTPException(status_code=401, detail=security.WRONG)
    _set_session(request, response, token)
    return {"ok": True}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    sessions.store.drop(request.cookies.get(sessions.COOKIE))
    response.delete_cookie(sessions.COOKIE, path="/")
    return {"ok": True}


@app.post("/api/auth/recover")
def auth_recover(body: Recovery):
    """Forgot password: a 2FA code and a new password. Needs 2FA on. Every session is signed out afterwards."""
    try:
        ok, wait = security.recover(body.new_password, body.code)
    except owner.TwoFactorRequired as e:
        raise HTTPException(status_code=409, detail=str(e))
    except owner.OwnerError as e:
        raise _owner_error(e)
    if wait > 0:
        raise HTTPException(status_code=429, detail="too many failed attempts: try again later",
                            headers={"Retry-After": str(int(wait) + 1)})
    if not ok:
        raise HTTPException(status_code=401, detail="the 2FA code is not right")
    return {"ok": True}


@app.get("/api/connect")
def connect_last():
    from algolab.live import connect
    return {"result": connect.last_result(), "running": False}


@app.post("/api/connect")
def connect_run():
    """The Sign in button: checks the MT5 account and the Forex Factory login. Nothing here trades."""
    from algolab.live import connect
    try:
        return {"result": connect.run_checks(), "running": False}
    except connect.ConnectError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.post("/api/account/password")
def account_password(body: PasswordChange, request: Request, response: Response):
    """Changes the password. The current password is always needed; with 2FA on, the 2FA code is too (401 if wrong)."""
    try:
        owner.change_password(body.old_password, body.new_password, body.code)
    except owner.TwoFactorError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except owner.OwnerError as e:
        raise _owner_error(e)
    sessions.store.drop_all()
    _set_session(request, response, sessions.store.create(security.session_seconds()))
    return {"ok": True}


@app.post("/api/account/totp/setup")
def account_totp_setup(body: PasswordOnly):
    try:
        return owner.totp_setup(body.password)
    except owner.OwnerError as e:
        raise _owner_error(e)


@app.post("/api/account/totp/confirm")
def account_totp_confirm(body: CodeOnly):
    try:
        owner.totp_confirm(body.code)
    except owner.OwnerError as e:
        raise _owner_error(e)
    return {"ok": True}


@app.post("/api/account/totp/disable")
def account_totp_disable(body: PasswordAndCode):
    try:
        owner.totp_disable(body.password, body.code)
    except owner.OwnerError as e:
        raise _owner_error(e)
    return {"ok": True}


def _require_writes() -> None:
    if not security.writes_enabled():
        raise HTTPException(status_code=403, detail="writes are disabled: set DASH_ALLOW_WRITES=true")


def _page(name: str) -> HTMLResponse:
    return HTMLResponse((TEMPLATES / name).read_text(encoding="utf-8"))


@app.get("/", response_class=HTMLResponse)
@app.get("/live.html", response_class=HTMLResponse)
def live_page():
    return _page("live.html")


@app.get("/discovery", response_class=HTMLResponse)
@app.get("/discovery.html", response_class=HTMLResponse)
def discovery_page():
    return _page("discovery.html")


@app.get("/api/snapshot")
def snapshot():
    return control.snapshot()


@app.post("/api/algo/stop")
def stop_algo():
    return control.stop_algo()


@app.post("/api/algo/start")
def start_algo():
    _require_writes()                       # starting trading again is a write; stopping is not
    return control.start_algo()


@app.get("/api/discovery")
def discovery_report():
    try:
        return json.loads((REPORTS / "discovery.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


@app.get("/api/bank")
def bank():
    """Candidate bank: every candidate from the last discovery run, in rank order, with its live status."""
    return {"rows": dp.bank_rows(ROOT)}


@app.post("/api/discovery/promote/{rank}")
def promote(rank: int):
    """Add one candidate to framework.json as a DISABLED entry. Refused with 409 when it cannot run live."""
    _require_writes()
    try:
        entry = dp.promote(ROOT, rank)
    except dp.PromoteError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"ok": True, "rank": rank, "enabled": entry["enabled"],
            "symbol": entry["params"]["only_symbol"], "timeframe": entry["params"]["timeframe"]}


@app.get("/api/prop")
def prop_get():
    """Active prop-firm profile and its editable rules."""
    return prop_edit.get_active(ROOT)


@app.put("/api/prop")
def prop_put(body: dict = Body(...)):
    """Save changes to the active profile's rules. A refused value returns 409 and saves nothing."""
    _require_writes()
    try:
        return prop_edit.save_rules(ROOT, body.get("rules") or {})
    except PropError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.get("/api/personal")
def personal_get():
    """Personal-account risk settings and any live blockers."""
    return personal_edit.get_active(ROOT)


@app.put("/api/personal")
def personal_put(body: dict = Body(...)):
    """Save personal-account settings. A refused value returns 409 and saves nothing."""
    _require_writes()
    try:
        return personal_edit.save_settings(ROOT, body.get("rules") or {})
    except PersonalError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.get("/api/settings")
def settings_get():
    """MT5 and Forex Factory settings. Secrets come back masked (last four characters at most)."""
    return settings.status(ROOT)


@app.put("/api/settings/secret")
def settings_secret(body: dict = Body(...)):
    _require_writes()
    try:
        return settings.save_secret(body.get("key"), body.get("value"), root=ROOT, allow_writes=True)
    except settings.SettingsError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/settings/session-window")
def settings_session_window(body: dict = Body(...)):
    _require_writes()
    try:
        return settings.save_session_window(start=body.get("start"), end=body.get("end"), root=ROOT,
                                            allow_writes=True)
    except settings.SettingsError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/settings/peg-topup")
def settings_peg_topup(body: dict = Body(...)):
    _require_writes()
    try:
        return {"peg_topup_attempts": settings.save_peg_topup(attempts=body.get("attempts"), root=ROOT,
                                                              allow_writes=True)}
    except settings.SettingsError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/settings/forex-factory")
def settings_forex_factory(body: dict = Body(...)):
    _require_writes()
    try:
        return settings.save_forex_factory(scraper_enabled=body.get("scraper_enabled"),
                                           fetch_time_ist=body.get("fetch_time_ist"),
                                           root=ROOT, allow_writes=True)
    except settings.SettingsError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/setup")
def setup_get():
    """Trade setup: HTF, LTF, risk per trade and symbols, read from config/."""
    try:
        return ts.read_setup(ROOT)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise HTTPException(status_code=500, detail=f"could not read config: {e}")


@app.put("/api/setup")
def setup_put(body: dict = Body(...)):
    """Validate and save HTF, LTF, risk and symbols. An invalid value returns 409 and writes nothing."""
    _require_writes()
    try:
        return ts.save_setup(body, ROOT, allow_writes=True)
    except ts.SetupError as e:
        raise HTTPException(status_code=409, detail=str(e))


# ---------- monitor panels (read-only, except the validate job) ----------

@app.get("/api/accounts")
def accounts_get():
    """Trading accounts shown in the Neural shell (config/accounts.json)."""
    try:
        return {"accounts": neural.read_accounts(ROOT), "kinds": neural.KINDS}
    except neural.NeuralError as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/accounts")
def accounts_put(body: dict = Body(...)):
    _require_writes()
    try:
        items = neural.save_accounts(body.get("accounts"), ROOT, allow_writes=True)
    except neural.NeuralError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"accounts": items, "kinds": neural.KINDS}


@app.get("/api/feedback-gate")
def feedback_gate_get():
    return {"on": neural.read_feedback_gate(ROOT)}


@app.put("/api/feedback-gate")
def feedback_gate_put(body: dict = Body(...)):
    """On: optimizer candidates wait for your approval. Off: the feedback loop is paused. Nothing applies by itself."""
    _require_writes()
    try:
        on = neural.save_feedback_gate(body.get("on"), ROOT, allow_writes=True)
    except neural.NeuralError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"on": on}


@app.get("/api/mt5/screen")
def mt5_screen():
    """Direct link to the MT5 screen (Codespaces only). The link carries the VNC password, so this is served
    only to a signed-in session."""
    return {"url": control.mt5_screen_link()}


@app.get("/api/status")
def status_panel():
    return panels.status(ROOT)


@app.get("/api/trades")
def trades_panel(limit: int = 100):
    return {"rows": panels.trades(max(1, min(limit, 500)))}


@app.get("/api/positions")
def positions_panel():
    return {"rows": panels.open_positions()}


@app.get("/api/risk")
def risk_panel():
    return panels.risk(ROOT)


@app.get("/api/signals")
def signals_panel(limit: int = 50):
    return {"rows": panels.signals(max(1, min(limit, 200)), ROOT)}


@app.get("/api/equity")
def equity_panel(limit: int = 500):
    return {"rows": panels.equity(max(1, min(limit, 5000)))}


@app.get("/api/alerts")
def alerts_panel():
    return {"rows": panels.alerts()}


@app.get("/api/autotune")
def autotune_panel():
    return panels.autotune(ROOT)


@app.get("/api/tokens")
def tokens_panel():
    return panels.tokens(ROOT)


@app.get("/api/validate/job")
def validate_job_panel():
    return panels.validate_job()


@app.get("/api/cycle")
def cycle_get():
    """Kill switch, whether a cycle is running, the last cycle report, and whether writes are enabled."""
    return control.cycle_status()


@app.post("/api/cycle/start")
def cycle_start():
    """Clears the kill switch and starts one cycle now, through every gate. Needs DASH_ALLOW_WRITES=true."""
    _require_writes()
    return control.start_cycle()


@app.post("/api/cycle/stop")
def cycle_stop():
    """Engages the kill switch: no new orders from the next cycle. Always allowed."""
    return control.stop_algo("cycle stopped from dashboard")


@app.post("/api/kill/reset")
def kill_reset():
    """Clears the kill switch only. Automation and cycles are not started. Needs DASH_ALLOW_WRITES=true."""
    _require_writes()
    return control.reset_kill()


@app.post("/api/cycle/reset")
def cycle_reset():
    """Archives the last-cycle reports and clears a stale lock. Refused while a cycle runs. Needs writes."""
    _require_writes()
    try:
        return control.reset_cycle()
    except control.CycleError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.put("/api/settings/plain")
def settings_plain(body: dict = Body(...)):
    _require_writes()
    try:
        return settings.save_plain(body.get("key"), body.get("value"), root=ROOT, allow_writes=True)
    except settings.SettingsError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/validate")
def validate_start():
    """Runs `algolab validate` in the background. Needs DASH_ALLOW_WRITES=true. One run at a time."""
    _require_writes()
    try:
        return panels.start_validate(ROOT, background=True)
    except JobBusy as e:
        raise HTTPException(status_code=409, detail=str(e))


def main() -> None:
    """Starts the dashboard (used by `algolab dashboard` and the service units). Host and port come from DASH_HOST
    (default 127.0.0.1) and DASH_PORT (default 8050). Starts even before the owner exists: the first visit
    goes to /signup."""
    import os
    import uvicorn
    notice = security.owner_missing_notice()
    if notice:
        print(notice, flush=True)
    uvicorn.run(app, host=os.getenv("DASH_HOST", "127.0.0.1"), port=int(os.getenv("DASH_PORT", "8050")))


if __name__ == "__main__":
    main()
