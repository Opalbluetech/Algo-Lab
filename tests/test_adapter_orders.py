"""Plan 6.9: limit orders, cancel, order status, market depth, and the demo-only rule. Fake MT5 module."""
import types

import pytest

from algolab.live import adapter as A

RETCODE_DONE, RETCODE_PLACED = 10009, 10008


def fake_mt5(**over):
    base = dict(
        TRADE_ACTION_DEAL=1, TRADE_ACTION_PENDING=5, TRADE_ACTION_REMOVE=8,
        ORDER_TYPE_BUY=0, ORDER_TYPE_SELL=1, ORDER_TYPE_BUY_LIMIT=2, ORDER_TYPE_SELL_LIMIT=3,
        ORDER_TIME_GTC=0, TRADE_RETCODE_DONE=RETCODE_DONE, TRADE_RETCODE_PLACED=RETCODE_PLACED,
        TRADE_RETCODE_DONE_PARTIAL=10010, ACCOUNT_TRADE_MODE_DEMO=0, ACCOUNT_TRADE_MODE_REAL=2,
        ORDER_STATE_PLACED=1, ORDER_STATE_FILLED=2, ORDER_STATE_CANCELED=3, ORDER_STATE_EXPIRED=5,
        account_info=lambda: types.SimpleNamespace(trade_mode=0),
        last_error=lambda: (0, "ok"),
        order_send=lambda req: types.SimpleNamespace(retcode=RETCODE_PLACED, order=555, price=1.1,
                                                     volume=req.get("volume"), comment=""),
        orders_get=lambda **k: [],
        history_orders_get=lambda **k: [],
        market_book_add=lambda s: True,
        market_book_get=lambda s: [],
        market_book_release=lambda s: True,
    )
    base.update(over)
    return types.SimpleNamespace(**base)


def adapter(mt5):
    ad = A.Mt5Adapter()
    ad.mt5 = mt5
    ad.filling_type = lambda symbol: 0
    return ad


def test_a_limit_order_is_a_pending_request_at_the_given_price():
    sent = []
    mt5 = fake_mt5(order_send=lambda req: (sent.append(req),
                                           types.SimpleNamespace(retcode=RETCODE_PLACED, order=555, price=1.09))[1])
    out = adapter(mt5).limit_order("EURUSD", "BUY", 0.10, 1.0900, 1.0850, 0.0, magic=1, deviation=20)
    req = sent[0]
    assert req["action"] == 5 and req["type"] == 2 and req["price"] == 1.09 and req["volume"] == 0.10
    assert out == {"order": 555, "price": 1.09}


def test_a_limit_order_with_no_result_is_state_unknown():
    with pytest.raises(A.AdapterError, match="state unknown"):
        adapter(fake_mt5(order_send=lambda req: None)).limit_order("EURUSD", "SELL", 0.1, 1.1, 0.0, 0.0,
                                                                  magic=1, deviation=20)


def test_a_rejected_limit_order_raises():
    mt5 = fake_mt5(order_send=lambda req: types.SimpleNamespace(retcode=10016, order=0, price=0, comment="invalid"))
    with pytest.raises(A.AdapterError, match="retcode 10016"):
        adapter(mt5).limit_order("EURUSD", "BUY", 0.1, 1.09, 1.08, 0.0, magic=1, deviation=20)


def test_cancel_sends_a_remove_request_and_reports_success():
    sent = []
    mt5 = fake_mt5(order_send=lambda req: (sent.append(req), types.SimpleNamespace(retcode=RETCODE_DONE, comment=""))[1])
    assert adapter(mt5).cancel_order(555) is True
    assert sent[0]["action"] == 8 and sent[0]["order"] == 555


def test_a_failed_cancel_raises():
    mt5 = fake_mt5(order_send=lambda req: types.SimpleNamespace(retcode=10013, comment="invalid"))
    with pytest.raises(A.AdapterError, match="cancel"):
        adapter(mt5).cancel_order(555)


def test_order_status_is_pending_while_listed_and_the_history_state_after():
    pending = adapter(fake_mt5(orders_get=lambda **k: [object()]))
    assert pending.order_status(555) == "PENDING"
    filled = adapter(fake_mt5(history_orders_get=lambda **k: [types.SimpleNamespace(state=2)]))
    assert filled.order_status(555) == "FILLED"
    unknown = adapter(fake_mt5())
    assert unknown.order_status(555) == "UNKNOWN"


def test_depth_is_the_best_level_volume_and_none_when_missing():
    book = [types.SimpleNamespace(type=1, price=1.1001, volume=12.0),     # ask
            types.SimpleNamespace(type=2, price=1.1000, volume=7.0),      # bid
            types.SimpleNamespace(type=2, price=1.0999, volume=30.0)]
    assert adapter(fake_mt5(market_book_get=lambda s: book)).best_level_volume("EURUSD", "BUY") == 12.0
    assert adapter(fake_mt5(market_book_get=lambda s: book)).best_level_volume("EURUSD", "SELL") == 7.0
    assert adapter(fake_mt5(market_book_get=lambda s: None)).best_level_volume("EURUSD", "BUY") is None
    assert adapter(fake_mt5(market_book_get=lambda s: [])).best_level_volume("EURUSD", "BUY") is None


def test_orders_are_refused_on_a_real_account():
    mt5 = fake_mt5(account_info=lambda: types.SimpleNamespace(trade_mode=2))
    with pytest.raises(A.AdapterError, match="demo"):
        adapter(mt5).limit_order("EURUSD", "BUY", 0.1, 1.09, 1.08, 0.0, magic=1, deviation=20)
