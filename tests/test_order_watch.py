"""2 Jan 2027: India's list sorted by trend rank; US list labelled Watchlist while the S&P is below its 200-day."""
import json
import sqlite3

import pandas as pd

from stock_council import daily, whatsapp
from stock_council.track import trend_state


def test_trend_order_strongest_first_missing_last():
    hits = [{"isin": "A", "rs_6m": 81.0}, {"isin": "B", "rs_6m": None}, {"isin": "C", "rs_6m": 99.2},
            {"isin": "D", "rs_6m": float("nan")}, {"isin": "E", "rs_6m": 90}]
    assert [h["isin"] for h in daily.trend_order(hits)] == ["C", "E", "A", "B", "D"]


def _closes(last: float) -> pd.Series:
    days = pd.bdate_range("2026-01-01", periods=220).strftime("%Y-%m-%d")
    vals = [100.0] * 219 + [last]
    return pd.Series(vals, index=days)


def test_trend_state_below_and_above():
    below = trend_state(_closes(90), name="S&P 500")
    assert below["below"] and below["vs"] < 0 and below["index"] == "S&P 500"
    assert not trend_state(_closes(110))["below"]


def test_trend_state_uses_the_run_day_and_needs_200_closes():
    c = _closes(90)
    st = trend_state(c, day=c.index[-2])          # the day before the drop: not below
    assert st["day"] == c.index[-2] and not st["below"]
    assert trend_state(c.iloc[:150]) is None


def _run(fn):
    return {"id": 7, "day": "2027-01-01", "funnel": fn}


def _pick(name, call="BUY"):
    return {"name": name, "symbol": name, "price": 100, "verdict": {"call": call, "agree": 8, "voters": 9, "avg_score": 70}}


def test_whatsapp_trend_line_and_skip_kept(monkeypatch):
    monkeypatch.setitem(whatsapp.MARKET, "code", "in")
    txt = whatsapp.build_message(_run({"screen": "Trend leaders", "order": "trend", "matches": 2, "companies": 10}),
                                 [_pick("Alpha"), _pick("Beta", "NO CONSENSUS")])
    assert "Strongest 6-month trend first" in txt and "SKIP (models split)" in txt and "Watchlist" not in txt


def test_whatsapp_watchlist_line_only_in_us_when_below(monkeypatch):
    fn = {"screen": "Quality", "matches": 1, "companies": 10,
          "market": {"index": "S&P 500", "vs": -1.9, "below": True}}
    monkeypatch.setitem(whatsapp.MARKET, "code", "us")
    assert "Watchlist, not buys: S&P 500 is 1.9% below" in whatsapp.build_message(_run(fn), [_pick("Alpha")])
    fn["market"]["below"] = False
    assert "Watchlist" not in whatsapp.build_message(_run(fn), [_pick("Alpha")])


def test_picks_sorted_by_trend_rank_within_call(tmp_path, monkeypatch):
    from stock_council.web import app as web
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, funnel TEXT)")
    conn.execute("CREATE TABLE picks (run_id, isin, status, verdict, seq)")
    fn = {"order": "trend", "rank": {"A": 85.0, "B": 97.0, "C": 99.0, "D": None}}
    conn.execute("INSERT INTO runs VALUES (1, ?)", (json.dumps(fn),))
    v = lambda c, s: json.dumps({"call": c, "avg_score": s})
    for i, (isin, call, score) in enumerate([("A", "BUY", 90), ("B", "BUY", 60), ("C", "NO CONSENSUS", 50), ("D", "BUY", 99)]):
        conn.execute("INSERT INTO picks VALUES (1, ?, 'done', ?, ?)", (isin, v(call, score), i))
    monkeypatch.setattr(web, "_load", lambda r: {**dict(r), "verdict": json.loads(r["verdict"])})
    assert [p["isin"] for p in web._picks(conn, 1)] == ["B", "A", "D", "C"]   # buys by trend, split still after buys
    conn.execute("UPDATE runs SET funnel='{}'")
    assert [p["isin"] for p in web._picks(conn, 1)] == ["D", "A", "B", "C"]   # older runs: by council score
