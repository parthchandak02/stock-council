"""Track record: how every call has done since, by verdict and by AI. Uses only stored prices."""
from __future__ import annotations

import json

import pandas as pd

from .actions import adjust, aliases
from .config import PRIMARY_EXCH as PX
from .council import VOTE_GROUP


def latest_closes(conn, isins: list[str]) -> dict[str, tuple[str, float]]:
    out = {}
    for i in set(isins):
        ids = aliases(conn, i)
        df = pd.read_sql_query(
            f"SELECT date, isin, COALESCE(MAX(CASE WHEN exch='{PX}' THEN close END), MAX(close)) close FROM daily "
            f"WHERE isin IN ({','.join('?' * len(ids))}) AND date >= date((SELECT max(date) FROM daily), '-10 days') "
            "GROUP BY date ORDER BY date", conn, params=ids)
        if not df.empty:
            out[i] = (df["date"].iloc[-1], float(df["close"].iloc[-1]))
    return out


def split_factor_since(conn, isin: str, day: str) -> float:
    """Price at the call is in old shares if a split/bonus happened since; scale it to today's terms."""
    df = pd.DataFrame({"date": [day], "isin": [isin], "close": [1.0]})
    return float(adjust(df, conn, price_cols=("close",), volume_cols=()).iloc[0]["close"])


def calls(conn) -> pd.DataFrame:
    rows = conn.execute(
        "SELECT r.id run_id, r.day, r.kind, p.isin, p.symbol, p.name, p.price, p.verdict, p.opinions "
        "FROM picks p JOIN runs r ON r.id=p.run_id WHERE p.verdict IS NOT NULL AND p.price IS NOT NULL "
        "AND p.carried_from IS NULL AND coalesce(json_extract(p.sheet, '$.kind'), '') != 'fund' "   # companies only
        "ORDER BY r.day, r.id").fetchall()
    if not rows:
        return pd.DataFrame()
    # One call per stock per week: before carry-over (Dec 2026) the same stock was re-judged every evening it
    # stayed on the list; count only its first evening call in any 7 days, so a streak doesn't count many times.
    keep, last = [], {}
    for r in rows:
        r = dict(r)
        if r["kind"] == "daily":
            prev = last.get(r["isin"])
            if prev and (pd.Timestamp(r["day"]) - pd.Timestamp(prev)).days < 7:
                continue
            last[r["isin"]] = r["day"]
        keep.append(r)
    df = pd.DataFrame(keep)
    last = latest_closes(conn, df["isin"].tolist())
    df["now_day"] = df["isin"].map(lambda i: last.get(i, (None, None))[0])
    df["now"] = df["isin"].map(lambda i: last.get(i, (None, None))[1])
    df["call_price"] = [p * split_factor_since(conn, i, d) for p, i, d in zip(df["price"], df["isin"], df["day"])]
    df["ret"] = (df["now"] / df["call_price"] - 1) * 100
    df["call"] = df["verdict"].map(lambda v: json.loads(v).get("call"))
    df["flavour"] = df["verdict"].map(lambda v: json.loads(v).get("flavour"))
    df["score"] = df["verdict"].map(lambda v: json.loads(v).get("avg_score"))
    df["days"] = (pd.to_datetime(df["now_day"]) - pd.to_datetime(df["day"])).dt.days
    # the market over the same days (Nifty 50 / S&P 500): a buy that rose 2% while the market rose 3% lagged it
    idx = index_closes(conn)
    df["mkt"] = [_idx_ret(idx, d, n) for d, n in zip(df["day"], df["now_day"])]
    df["vs"] = df["ret"] - df["mkt"]
    return df.sort_values(["day", "run_id"], ascending=False)


def index_closes(conn) -> pd.Series:
    """The market index's daily closes by date (cached daily by charts.index)."""
    from .charts import index
    pts = (index(conn, "1y") or {}).get("points") or []
    return pd.Series({p["t"]: p["v"] for p in pts if p.get("v")}, dtype=float).sort_index()


def trend_state(closes: pd.Series, day: str | None = None, name: str = "") -> dict | None:
    """The index close on `day` (or the latest) against its average of the last 200 closes up to then."""
    c = closes.dropna().sort_index()
    if day:
        c = c[c.index <= day]
    if len(c) < 200:
        return None
    close, avg = float(c.iloc[-1]), float(c.iloc[-200:].mean())
    return {"index": name, "day": c.index[-1], "close": round(close, 2), "avg200": round(avg, 2),
            "vs": round((close / avg - 1) * 100, 1), "below": close < avg}


def market_trend(day: str | None = None) -> dict | None:
    """Nifty 50 / S&P 500 against its 200-day average, from a fresh download (the chart cache can be from before the
    close). Dec 2026 backtest: US picks did worst while the S&P was below it, so the US list is then a watchlist."""
    import yfinance as yf
    from .charts import INDEX
    h = yf.Ticker(INDEX[0]).history(period="2y", interval="1d")
    closes = pd.Series(h["Close"].values, index=[d.date().isoformat() for d in h.index], dtype=float)
    return trend_state(closes, day, INDEX[1])


def _idx_at(idx: pd.Series, day: str | None) -> float | None:
    if idx.empty or not day:
        return None
    s = idx[idx.index <= day]
    return float(s.iloc[-1]) if len(s) else None


def _idx_ret(idx: pd.Series, a: str, b: str | None) -> float:
    x, y = _idx_at(idx, a), _idx_at(idx, b)
    return (y / x - 1) * 100 if x and y else float("nan")


HORIZONS = [("1 week", 5), ("1 month", 21), ("3 months", 63)]


def vs_market(conn, df: pd.DataFrame) -> list[dict]:
    """For buys and sells: after 1 week / 1 month / 3 months of trading days, did the call beat the market?
    A buy beats it by rising more; a sell by falling more (or rising less)."""
    if df.empty:
        return []
    df = df.drop_duplicates(["isin", "day"])
    df = df[df["call"].isin(["BUY", "SELL"])]
    idx = index_closes(conn)
    days = [r[0] for r in conn.execute(f"SELECT DISTINCT date FROM daily WHERE exch='{PX}' ORDER BY date")]
    pos = {d: i for i, d in enumerate(days)}
    out = []
    for label, n in HORIZONS:
        rows = []
        for _, r in df.iterrows():
            i = pos.get(r["day"])
            if i is None or i + n >= len(days):
                continue
            end = days[i + n]
            p0, p1 = _close_on(conn, r["isin"], r["day"]), _close_on(conn, r["isin"], end)
            m = _idx_ret(idx, r["day"], end)
            if not p0 or not p1 or m != m:
                continue
            ret = (p1 * split_factor_since(conn, r["isin"], end) / (p0 * split_factor_since(conn, r["isin"], r["day"])) - 1) * 100
            beat = ret > m if r["call"] == "BUY" else ret < m
            rows.append((ret, m, beat))
        out.append({"label": label, "n": len(rows), "beat": sum(1 for x in rows if x[2]),
                    "avg": round(sum(x[0] for x in rows) / len(rows), 1) if rows else None,
                    "mkt": round(sum(x[1] for x in rows) / len(rows), 1) if rows else None})
    return out


def _close_on(conn, isin: str, day: str) -> float | None:
    ids = aliases(conn, isin)
    r = conn.execute(
        f"SELECT COALESCE(MAX(CASE WHEN exch='{PX}' THEN close END), MAX(close)) FROM daily "
        f"WHERE isin IN ({','.join('?' * len(ids))}) AND date=?", (*ids, day)).fetchone()
    return float(r[0]) if r and r[0] else None


def summary(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"by_call": [], "by_ai": []}
    df = df.drop_duplicates(["isin", "day"])  # a stock judged twice the same day counts once
    by_call = []
    for call, g in df.groupby("call"):
        m = g["mkt"].dropna()
        by_call.append({"call": call, "n": len(g), "avg": round(float(g["ret"].mean()), 1),
                        "up": int((g["ret"] > 0).sum()),
                        "mkt": round(float(m.mean()), 1) if len(m) else None})
    by_ai: dict[str, dict] = {}
    for _, r in df.iterrows():
        for o in json.loads(r["opinions"] or "[]"):
            if o.get("error") or not o.get("verdict"):
                continue
            grp = VOTE_GROUP.get(str(o["verdict"]).lower())
            a = by_ai.setdefault(o["name"], {"name": o["name"], "n": 0, "right": 0, "buy_rets": []})
            a["n"] += 1
            # "right" = said buy and it rose, or said sell and it fell (hold is not scored)
            if grp == "BUY":
                a["buy_rets"].append(r["ret"])
                a["right"] += int(r["ret"] > 0)
            elif grp == "SELL":
                a["right"] += int(r["ret"] < 0)
    out = []
    for a in by_ai.values():
        out.append({"name": a["name"], "calls": a["n"], "right": a["right"],
                    "buy_avg": round(float(sum(a["buy_rets"]) / len(a["buy_rets"])), 1) if a["buy_rets"] else None})
    out.sort(key=lambda a: -(a["right"] / a["calls"] if a["calls"] else 0))
    return {"by_call": sorted(by_call, key=lambda c: c["call"]), "by_ai": out}
