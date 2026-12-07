import pandas as pd

from stock_council.charts import _pack


def _days(n):
    d = pd.bdate_range("2020-01-01", periods=n)
    c = pd.Series(range(1, n + 1), dtype=float)
    return pd.DataFrame({"date": [x.date().isoformat() for x in d], "open": c, "high": c + 1, "low": c - 0.5,
                         "close": c, "vol": 1000.0})


def test_averages_cover_the_whole_window():
    df = _days(600)
    since = df["date"].iloc[-250]
    out = _pack(df, since=since)
    assert len(out["bars"]) == 250
    assert out["ma50"][0]["t"] == since and out["ma200"][0]["t"] == since   # warm-up comes from before the window
    assert out["ma200"][0]["v"] == round(sum(range(351 - 199, 352)) / 200, 2)


def test_weekly_keeps_daily_averages():
    df = _days(600)
    out = _pack(df, weekly=True)
    assert len(out["bars"]) == 121   # starts on a Wednesday
    w = out["bars"][-1]
    assert w["c"] == 600 and w["h"] == 601 and w["o"] == 599 and w["v"] == 2000   # Mon+Tue of the last week
    assert out["ma50"][-1]["v"] == round(sum(range(551, 601)) / 50, 2)
