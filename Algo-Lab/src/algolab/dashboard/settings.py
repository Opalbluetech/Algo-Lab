"""Plan 6.13 settings tab: MT5 and Forex Factory secrets (encrypted in .env, shown masked) and the Forex Factory
scraper toggle and fetch time (the news block of config/prop.json).

Secrets are never returned in full: the API shows the last four characters at most. Every save writes an audit
row to state/settings_changes.jsonl with the field, the old and new values (masked for secrets) and the time.
Writes are refused unless DASH_ALLOW_WRITES=true (checked by the API before these functions run)."""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from algolab.framework.personal import PersonalError, PersonalRules
from algolab.framework.prop import PropError, PropRules
from algolab.ops import secrets as S
from algolab.ops import state as st
from algolab.profile import ROOT

GROUPS = {
    "mt5": (("MT5_PASSWORD", "MT5 password"), ("DEPTH_FEED_KEY", "Depth feed key")),
    "forex_factory": (("FF_LOGIN", "Forex Factory login"), ("FF_PASSWORD", "Forex Factory password")),
    "telegram": (("TELEGRAM_BOT_TOKEN", "Telegram bot token"),),
    "anthropic": (("ANTHROPIC_API_KEY", "Anthropic API key"),),
    "ollama": (("OLLAMA_API_KEY", "Ollama API key"),),
}
SETTABLE = {k for group in GROUPS.values() for k, _ in group}
# Not secret, saved as plain text in .env and shown in full.
PLAIN_GROUPS = {
    "mt5": (("MT5_LOGIN", "MT5 login"), ("MT5_SERVER", "MT5 server")),
    "telegram": (("TELEGRAM_CHAT_ID", "Telegram chat ID"),),
    "ollama": (("OLLAMA_URL", "Ollama URL"), ("OLLAMA_MODEL", "Ollama model")),
}
PLAIN_SETTABLE = {k for group in PLAIN_GROUPS.values() for k, _ in group}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SettingsError(ValueError):
    pass


def _env(root) -> Path:
    return Path(root) / ".env"


def _prop(root) -> Path:
    return Path(root) / "config" / "prop.json"


def masked(env: Path, key: str) -> dict:
    """{'key', 'set', 'masked'}. The value is decrypted only to take its last four characters."""
    raw = S._parse(env).get(key) if env.exists() else None
    if not raw:
        return {"key": key, "set": False, "masked": None}
    if not S.is_encrypted(raw):
        return {"key": key, "set": True, "masked": "plain text: save it again to encrypt"}
    try:
        return {"key": key, "set": True, "masked": S.mask(S.decrypt(raw))}
    except S.SecretsError:
        return {"key": key, "set": True, "masked": "set (cannot decrypt)"}


def _audit(field: str, old, new) -> None:
    """One audit row. Callers pass masked values for secrets, never the value itself."""
    st.STATE_DIR.mkdir(parents=True, exist_ok=True)
    line = {"ts": datetime.now(timezone.utc).isoformat(), "field": field, "old": old, "new": new}
    with (st.STATE_DIR / "settings_changes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def _news(root) -> dict:
    return json.loads(_prop(root).read_text(encoding="utf-8")).get("news", {})


def _risk(root) -> Path:
    return Path(root) / "config" / "risk.json"


def status(root=ROOT) -> dict:
    env, news = _env(root), _news(root)
    out = {g: [{**masked(env, k), "label": label} for k, label in fields] for g, fields in GROUPS.items()}
    out["forex_factory_schedule"] = {"scraper_enabled": bool(news.get("scraper_enabled")),
                                     "fetch_time_ist": news.get("fetch_time_ist")}
    window = json.loads(_prop(root).read_text(encoding="utf-8")).get("session_window_ist")
    out["session_window"] = ({"start": window["start"], "end": window["end"]} if window else None)
    out["peg_topup_attempts"] = int(json.loads(_risk(root).read_text(encoding="utf-8"))["peg_topup_attempts"])
    raw = S._parse(env) if env.exists() else {}
    out["plain_values"] = {k: raw.get(k, "") for k in PLAIN_SETTABLE}
    out["plain_groups"] = {g: [{"key": k, "label": label} for k, label in fields] for g, fields in PLAIN_GROUPS.items()}
    return out


def save_secret(key: str, value: str, *, root=ROOT, allow_writes: bool) -> dict:
    if not allow_writes:
        raise SettingsError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    if key not in SETTABLE:
        raise SettingsError(f"{key} is not a settings field")
    if not isinstance(value, str) or not value.strip():
        raise SettingsError(f"{key}: value is empty")
    env = _env(root)
    old = masked(env, key)["masked"]
    S.store_secret(env, key, value.strip())          # encrypts and writes .env atomically
    new = masked(env, key)
    _audit(key, old, new["masked"])
    return new


def save_plain(key: str, value: str, *, root=ROOT, allow_writes: bool) -> dict:
    """Saves one non-secret setting (MT5 login or server, Telegram chat ID, Ollama URL or model) to .env."""
    if not allow_writes:
        raise SettingsError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    if key not in PLAIN_SETTABLE:
        raise SettingsError(f"{key} is not a plain settings field")
    if not isinstance(value, str) or not value.strip():
        raise SettingsError(f"{key}: value is empty")
    env = _env(root)
    old = S._parse(env).get(key, "") if env.exists() else ""
    try:
        S.write_plain(env, {key: value.strip()})
    except S.SecretsError as e:
        raise SettingsError(str(e)) from e
    _audit(key, old, value.strip())
    return {"key": key, "value": value.strip()}


def save_forex_factory(*, scraper_enabled, fetch_time_ist, root=ROOT, allow_writes: bool) -> dict:
    if not allow_writes:
        raise SettingsError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    if not isinstance(scraper_enabled, bool):
        raise SettingsError("scraper_enabled must be true or false")
    if not isinstance(fetch_time_ist, str) or not _HHMM.match(fetch_time_ist):
        raise SettingsError("fetch_time_ist must be HH:MM")
    path = _prop(root)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    news = cfg.setdefault("news", {})
    wanted = {"scraper_enabled": scraper_enabled, "fetch_time_ist": fetch_time_ist}
    changes = {k: (news.get(k), v) for k, v in wanted.items() if news.get(k) != v}   # field: (old, new)
    if not changes:
        return status(root)["forex_factory_schedule"]
    news.update({k: new for k, (_, new) in changes.items()})
    try:
        PropRules.from_dict(cfg)                     # the same checks the live cycle applies
    except PropError as e:
        raise SettingsError(str(e)) from None
    for field, (old, new) in changes.items():
        _audit(f"news.{field}", old, new)
    _atomic_write(path, cfg)
    return status(root)["forex_factory_schedule"]


def _atomic_write(path: Path, cfg: dict) -> None:
    """Back up the current file, then replace it atomically (as prop_edit does)."""
    shutil.copy2(path, path.with_suffix(".json.bak"))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_session_window(*, start, end, root=ROOT, allow_writes: bool) -> dict:
    """Plan 6.7 owner window in IST. Both times null clears it (no window). Refused values save nothing."""
    if not allow_writes:
        raise SettingsError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    if start is None and end is None:
        new = None
    else:
        if not all(isinstance(t, str) and _HHMM.match(t) for t in (start, end)):
            raise SettingsError("start and end must both be HH:MM (or both empty to clear the window)")
        new = {"start": start, "end": end}
    path = _prop(root)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    old = cfg.get("session_window_ist")
    if old == new:
        return status(root)["session_window"]
    cfg["session_window_ist"] = new
    try:
        PropRules.from_dict(cfg)
    except PropError as e:
        raise SettingsError(str(e)) from None
    _audit("session_window_ist", old, new)
    _atomic_write(path, cfg)
    return status(root)["session_window"]


def save_peg_topup(*, attempts, root=ROOT, allow_writes: bool) -> int:
    """Plan 6.10: how many cycles an unfilled entry remainder is re-sent. Whole number, at least 1."""
    if not allow_writes:
        raise SettingsError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
        raise SettingsError("peg_topup_attempts must be a whole number of at least 1")
    path = _risk(root)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    old = cfg.get("peg_topup_attempts")
    if old == attempts:
        return attempts
    cfg["peg_topup_attempts"] = attempts
    try:
        PersonalRules.from_dict(cfg)                # the same checks the live cycle applies
    except PersonalError as e:
        raise SettingsError(str(e)) from None
    _audit("peg_topup_attempts", old, attempts)
    _atomic_write(path, cfg)
    return attempts
