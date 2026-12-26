"""Data for the interactive charts: daily OHLC + volume (+ delivery in India), moving averages,
volume-spike days, the market index for comparison, and longer history from Yahoo.

Every range uses one daily series: our own exchange files (split-adjusted, NSE+BSE volume combined,
delivery %) for the last year or so, and Yahoo's daily history before that, cached for the day.
Averages are computed on the full series, so they cover the whole range shown.
"""
from __future__ import annotations

import math

import pandas as pd

from .config import IS_US, MARKET, PRIMARY_EXCH as PX
from .store import cache_get, cache_put

INDEX = ("^GSPC", "S&P 500") if IS_US else ("^NSEI", "Nifty 50")
LONG = {"1y": "2y", "3y": "5y", "5y": "10y", "max": "max"}   # index period fetched per range (covers the range)


def _r(x, n=2):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), n)


def _pack(df: pd.DataFrame, call_day: str | None = None, since: str | None = None, weekly: bool = False) -> dict:
    """bars + moving averages + spike days from a DAILY frame (date, open, high, low, close, vol [, dq]).

    Averages and "× usual" are worked out on the whole daily history first, then cut to `since`, so the
    50/200-day lines run across the whole range shown (not only from day 50 / day 200 of the window).
    weekly=True sends one bar per week (Max range) with each week's last daily averages and its
    busiest day's "× usual", so the averages stay 50 and 200 trading days, as labelled."""
    df = df.dropna(subset=["close"]).reset_index(drop=True)
    if df.empty:
        return {"bars": []}
    df = df.copy()
    for c in ("open", "high", "low"):          # some rows only have a close
        df[c] = df[c].fillna(df["close"])
    df["ma50"] = df["close"].rolling(50).mean()
    df["ma200"] = df["close"].rolling(200).mean()
    df["x"] = df["vol"] / df["vol"].rolling(50, min_periods=10).mean().shift(1)
    if "dq" not in df:
        df["dq"] = float("nan")
    if since:
        df = df[df["date"] >= since].reset_index(drop=True)
    if weekly and len(df):
        wk = pd.to_datetime(df["date"]).dt.to_period("W-FRI")
        g = df.groupby(wk, sort=True)
        df = pd.DataFrame({"date": g["date"].last(), "open": g["open"].first(), "high": g["high"].max(),
                           "low": g["low"].min(), "close": g["close"].last(), "vol": g["vol"].sum(min_count=1),
                           "dq": g["dq"].sum(min_count=1), "ma50": g["ma50"].last(), "ma200": g["ma200"].last(),
                           "x": g["x"].max()}).reset_index(drop=True)
    bars = []
    for r in df.itertuples(index=False):
        b = {"t": r.date, "o": _r(r.open), "h": _r(r.high), "l": _r(r.low), "c": _r(r.close),
             "v": int(r.vol) if r.vol == r.vol else 0}
        if r.dq == r.dq and r.dq and r.vol:
            b["d"] = round(r.dq / r.vol * 100, 1)        # delivery %
        if r.x == r.x and r.x not in (float("inf"),):
            b["x"] = round(r.x, 1)                       # volume vs its 50-day average
        bars.append(b)
    line = lambda s: [{"t": d, "v": _r(v)} for d, v in zip(df["date"], s) if v == v]
    return {"bars": bars, "ma50": line(df["ma50"]), "ma200": line(df["ma200"]),
            "spikes": [b["t"] for b in bars if b.get("x", 0) >= 4], "call": call_day}


def _own(conn, isin: str) -> pd.DataFrame:
    """Our own exchange files (about a year): split-adjusted, volume from every exchange, delivery qty."""
    from .actions import adjust, aliases
    ids = aliases(conn, isin)
    q = ",".join("?" * len(ids))
    df = pd.read_sql_query(
        f"SELECT date, '{isin}' isin, "
        f"COALESCE(MAX(CASE WHEN exch='{PX}' THEN open END), MAX(open)) open, "
        f"COALESCE(MAX(CASE WHEN exch='{PX}' THEN high END), MAX(high)) high, "
        f"COALESCE(MAX(CASE WHEN exch='{PX}' THEN low END), MAX(low)) low, "
        f"COALESCE(MAX(CASE WHEN exch='{PX}' THEN close END), MAX(close)) close, "
        f"SUM(volume) vol, SUM(deliv_qty) dq FROM daily WHERE isin IN ({q}) GROUP BY date ORDER BY date",
        conn, params=ids)
    for c in ("open", "high", "low", "close", "vol", "dq"):
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    if len(df) >= 2:
        df = adjust(df, conn, price_cols=("open", "high", "low", "close"), volume_cols=("vol", "dq"))
    return df.drop(columns=["isin"], errors="ignore")


def _yahoo_daily(conn, symbol: str) -> pd.DataFrame:
    """Every daily bar Yahoo has for a symbol (split-adjusted, not dividend-adjusted), cached for the day.
    Market holidays Yahoo fills with a flat, zero-volume bar (e.g. NSE on 15 Jan 2026) are dropped."""
    key = f"ydaily:{symbol}"
    hit = cache_get(conn, key, max_age_days=0)
    if hit is None:
        import yfinance as yf
        try:
            h = yf.Ticker(symbol).history(period="max", interval="1d", auto_adjust=False)
        except Exception:
            h = None
        if h is None or h.empty:
            return pd.DataFrame(columns=["date", "open", "high", "low", "close", "vol"])
        hit = {"date": [d.date().isoformat() for d in h.index],
               **{k: [_r(v, 4) for v in h[c].values] for k, c in
                  (("open", "Open"), ("high", "High"), ("low", "Low"), ("close", "Close"))},
               "vol": [float(v) if v == v else None for v in h["Volume"].values]}
        try:
            cache_put(conn, key, hit)
        except Exception:   # read-only database: still draw the chart
            pass
    df = pd.DataFrame(hit)
    for c in ("open", "high", "low", "close", "vol"):
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    flat = (df["vol"].fillna(0) == 0) & (df["open"] == df["close"]) & (df["high"] == df["low"])
    return df[~flat].reset_index(drop=True)


def _symbols(conn, isin: str) -> list[str]:
    """Yahoo symbols to try. India: NSE and BSE both, because a company that moved to NSE recently has only
    a short NSE history on Yahoo (Black Rose: NSE from Aug 2026, BSE for decades)."""
    row = conn.execute("SELECT max(date) d FROM daily WHERE isin=?", (isin,)).fetchone()
    if not row or not row["d"]:
        if IS_US:                       # US ETFs aren't in our daily files (companies only): Yahoo has them
            from .funds import get
            f = get(conn, isin)
            return [f["symbol"].replace(".", "-")] if f else []
        return []
    from .screen import identity
    ident = identity(conn, isin, row["d"])
    out = [ident["yahoo_symbol"]]
    if not IS_US and ident.get("bse_symbol"):
        out.append(f"{ident['bse_symbol']}.BO")
    return list(dict.fromkeys(out))


def history(conn, isin: str) -> tuple[pd.DataFrame, str]:
    """One daily series, newest source first: our own exchange files (official closes, NSE+BSE volume,
    delivery) where we have them; before that Yahoo for the main listing (NSE in India); before that
    Yahoo for the BSE listing, for companies that listed on NSE late."""
    own = _own(conn, isin)
    parts, names = [own] if not own.empty else [], []
    start = own["date"].iloc[0] if not own.empty else "9999"
    for sym in _symbols(conn, isin):
        y = _yahoo_daily(conn, sym)
        older = y[y["date"] < start]
        if len(older):
            parts.insert(0, older)
            names.append(sym)
            start = older["date"].iloc[0]
    if not parts:
        return pd.DataFrame(), ""
    src = f"{MARKET['exchanges']} closing prices, split-adjusted" if not own.empty else ""
    if names:
        src += ("; earlier: " if src else "") + "Yahoo Finance"
    return pd.concat(parts, ignore_index=True), src


SPAN_DAYS = {"1y": 372, "3y": 3 * 366, "5y": 5 * 366}


def chart(conn, isin: str, span: str = "1y", call_day: str | None = None) -> dict:
    """Chart data for a range: 1y (also serves 1M..YTD), 3y, 5y daily; max weekly."""
    from datetime import date, timedelta
    df, src = history(conn, isin)
    if df.empty:
        return {"bars": [], "source": "no data"}
    last = date.fromisoformat(df["date"].iloc[-1])
    since = None if span == "max" else (last - timedelta(days=SPAN_DAYS.get(span, 372))).isoformat()
    out = _pack(df, call_day, since=since, weekly=span == "max")
    out["source"] = src + (" (weekly bars)" if span == "max" else "")
    return out


def index(conn, span: str = "1y") -> dict:
    """The market index closes for the comparison line."""
    period = LONG.get(span, "1y")
    key = f"chart:index:{INDEX[0]}:{period}"
    hit = cache_get(conn, key, max_age_days=0)
    if hit is not None:
        return hit
    import yfinance as yf
    try:
        h = yf.Ticker(INDEX[0]).history(period=period, interval="1d")
        c = pd.Series(h["Close"].values, index=[d.date().isoformat() for d in h.index]).dropna()
        if span == "max":   # last close of each week, dated like the stock's weekly bars
            wk = pd.to_datetime(pd.Series(c.index)).dt.to_period("W-FRI").values
            c = c.groupby(wk).tail(1)
        pts = [{"t": d, "v": _r(v)} for d, v in c.items()]
    except Exception:
        pts = []
    out = {"name": INDEX[1], "points": pts}
    if pts:
        try:
            cache_put(conn, key, out)
        except Exception:
            pass
    return out
