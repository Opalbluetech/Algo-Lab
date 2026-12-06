"""Audit L2: alerts count as sent only when every configured channel delivered."""
import sys
import types

import pytest

from algolab.ops import alerts
from algolab.ops import state as st


class HTTPError(Exception):
    pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hook.example/x")
    calls = []
    fail = set()

    def post(url, json=None, timeout=None):
        calls.append(url)
        resp = types.SimpleNamespace(raise_for_status=lambda: None)
        if any(f in url for f in fail):
            def bad():
                raise HTTPError("down")
            resp.raise_for_status = bad
        return resp

    fake = types.SimpleNamespace(post=post, HTTPError=HTTPError)
    monkeypatch.setitem(sys.modules, "httpx", fake)
    return calls, fail


def test_both_channels_delivered_counts_as_sent_and_sets_the_cooldown(env):
    calls, _ = env
    assert alerts.send("hi", "WARNING", key="k1", cooldown_min=60) is True
    assert len(calls) == 2
    assert alerts.send("hi", "WARNING", key="k1", cooldown_min=60) is False     # cooled down
    assert len(calls) == 2


def test_a_partial_delivery_is_not_sent_and_is_retried_in_full(env):
    calls, fail = env
    fail.add("hook.example")                                  # the webhook fails, telegram works
    assert alerts.send("hi", "WARNING", key="k2", cooldown_min=60) is False
    assert alerts.send("hi", "WARNING", key="k2", cooldown_min=60) is False   # not cooled down: retried
    assert len(calls) == 4


def test_no_channel_configured_is_not_sent(env, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    monkeypatch.delenv("ALERT_WEBHOOK_URL")
    assert alerts.send("hi", "WARNING") is False
