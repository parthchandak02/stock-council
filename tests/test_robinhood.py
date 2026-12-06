"""Robinhood order checks, with a fake Robinhood (nothing leaves the machine)."""
import os
import sqlite3
import tempfile

os.environ.setdefault("SC_DATA_DIR", tempfile.mkdtemp())
os.environ["SC_MARKET"] = "us"

import pytest  # noqa: E402

from stock_council import robinhood as rh  # noqa: E402

INST = "https://api.robinhood.com/instruments/abc/"


class FakeRaw:
    def __init__(self):
        self.posts = []

    def post(self, url, json=None, timeout=None, headers=None):
        self.posts.append((url, json))

        class R:
            status_code = 201

            def json(self_):
                return {"id": "rh-1", "state": "queued", "cumulative_quantity": "0"}
        return R()


class FakeSession:
    def __init__(self, held="10", bp="5000", bid="99.5", ask="100.5", last="100"):
        self.held, self.bp, self.q = held, bp, {"bid_price": bid, "ask_price": ask, "last_trade_price": last}
        self._session = FakeRaw()

    def get(self, url, params=None):
        if "instruments" in url:
            return {"results": [{"url": INST, "symbol": "AAPL", "tradeable": True, "state": "active", "simple_name": "Apple"}]}
        if "quotes" in url:
            return self.q
        if "accounts" in url:
            return {"results": [{"url": "https://api.robinhood.com/accounts/X/", "buying_power": self.bp}]}
        if "/orders/" in url:
            return {"state": "filled", "cumulative_quantity": "2", "average_price": "100.1"}
        raise AssertionError(url)

    def get_paginated(self, url, params=None):
        return [{"instrument": INST, "quantity": self.held, "shares_held_for_sells": "0"}]


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    from stock_council import store
    store._ready.discard("settings")
    store._ready.discard("rh_orders")
    return c


def order(**k):
    return {"symbol": "aapl", "side": "buy", "kind": "limit", "qty": "2", "price": "100", **k}


def test_normalize_rules():
    with pytest.raises(rh.RHError):
        rh.normalize(order(qty="1.5"))          # limit takes whole shares
    with pytest.raises(rh.RHError):
        rh.normalize(order(price=""))
    o = rh.normalize(order(kind="market", qty="0.25", tif="gtc"))
    assert o["tif"] == "gfd" and o["qty"] == 0.25
    assert rh.normalize(order(price="0.123456"))["price"] == 0.1235
    assert rh.phrase(rh.normalize(order())) == "BUY 2 AAPL"


def test_preview_blocks_oversell_and_overspend(conn):
    p = rh.preview(conn, order(side="sell", qty="11"), FakeSession())
    assert any("at most 10" in x for x in p["problems"])
    p = rh.preview(conn, order(qty="60", price="100"), FakeSession(bp="5000"))
    assert any("buying power" in x for x in p["problems"])
    assert not rh.preview(conn, order(), FakeSession())["problems"]


def test_dry_run_never_posts(conn):
    s = FakeSession()
    with pytest.raises(rh.RHError):
        rh.place(conn, order(), "BUY 3 AAPL", s=s)      # wrong phrase
    r = rh.place(conn, order(), "buy  2 aapl", s=s)
    assert r["dry"] and s._session.posts == []
    assert rh.list_orders(conn)[0]["state"] == "dry run"


def test_live_needs_pin_and_respects_cap(conn):
    s = FakeSession()
    rh.set_pin(conn, "4321")
    with pytest.raises(rh.RHError):
        rh.set_live(conn, True, "0000")
    rh.set_live(conn, True, "4321")
    rh.set_cap(conn, 300)
    with pytest.raises(rh.RHError):
        rh.place(conn, order(), "BUY 2 AAPL", pin="1111", s=s)
    assert s._session.posts == []
    r = rh.place(conn, order(), "BUY 2 AAPL", pin="4321", s=s)
    assert not r["dry"] and len(s._session.posts) == 1
    body = s._session.posts[0][1]
    assert body["type"] == "limit" and body["price"] == "100.0" and body["quantity"] == "2"
    p = rh.preview(conn, order(), s)          # 200 used + 200 > 300
    assert any("today's limit" in x for x in p["problems"])
    assert rh.refresh_order(conn, r["id"], s)["state"] == "filled"


def test_pin_lockout(conn):
    rh.set_pin(conn, "4321")
    rh.set_live(conn, True, "4321")
    for _ in range(rh.MAX_PIN_FAILS):
        with pytest.raises(rh.RHError):
            rh.check_pin(conn, "9999")
    c = rh.get_conf(conn)
    assert c["locked"] and not c["live"]
    with pytest.raises(rh.RHError):
        rh.check_pin(conn, "4321")
