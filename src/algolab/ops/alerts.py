"""Alerts to Telegram and/or a generic webhook, with per-key cooldown so one problem does not spam you.

A cooldown is recorded only when the alert was delivered. A failed delivery is retried on the next attempt
instead of silently suppressing the alert for the whole cooldown window."""
import logging
import os

from algolab.ops.state import minutes_since, now_utc, read_json, write_json

log = logging.getLogger("algolab.alerts")


def send(text: str, level: str = "WARNING", key: str | None = None,
         cooldown_min: float = 60) -> bool:
    if key:
        sent = read_json("alerts.json", {})
        if key in sent and minutes_since(sent[key]) < cooldown_min:
            return False

    try:
        import httpx  # imported here so modules that only check state do not need it
    except ImportError:
        log.error("httpx is not installed: alert not delivered (%s)", level)
        return False

    msg = f"[AlgoLab {level}] {text}"
    channels = []                                   # (name, send) for each configured channel
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if token and chat:
        channels.append(("telegram", lambda: httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": msg}, timeout=10).raise_for_status()))
    hook = os.getenv("ALERT_WEBHOOK_URL")
    if hook:
        channels.append(("webhook", lambda: httpx.post(
            hook, json={"text": msg}, timeout=10).raise_for_status()))
    if not channels:
        log.warning("no alert channel configured: %s", msg)
        return False
    failed = []
    for name, send_one in channels:
        try:
            send_one()
        except httpx.HTTPError as e:
            # Log only the channel and the exception type: the URL contains the bot token.
            failed.append(name)
            log.error("alert delivery to %s failed (%s)", name, type(e).__name__)
    if failed:
        # Counts as not sent. No cooldown is recorded, so the next attempt sends to every channel again (the
        # channel that worked may get a repeat). A partial delivery is never treated as delivered (audit L2).
        log.warning("alert not delivered to %s: will retry", ", ".join(failed))
        return False
    if key:
        sent = read_json("alerts.json", {})
        sent[key] = now_utc().isoformat()
        write_json("alerts.json", sent)
    return True
