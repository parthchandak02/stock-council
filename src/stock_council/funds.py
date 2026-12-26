"""ETFs (Dec 2026): which are listed, and the facts a fund is judged on.

A fund has no P/E, ROE or debt of its own, so company screens never apply to it. What counts: what it holds,
what it charges, how big and how easily traded it is, how it has done, and (India) whether its price has run
ahead of what it owns (its NAV).

Lists: US = Nasdaq Trader's symbol files (ETF = Y); India = NSE's ETF page (index tracked, NAV).
Prices: the same daily series as the charts (India: our NSE/BSE files; US: Yahoo).
Fee, size, holdings: Yahoo, which has them for US funds only. What a source doesn't have stays None ("–" on
the page, "not in data" for the AIs); nothing is filled in.
"""
from __future__ import annotations

import concurrent.futures as cf
import io
import logging
import re
from datetime import date, datetime

import pandas as pd

from .config import IS_US, MARKET, market_now
from .store import cache_get, cache_put, connect

log = logging.getLogger(__name__)
C = MARKET["cur"]
UNIT = MARKET["unit"]
DIR_KEY = "funds:directory"
# Built for a day's bet or for income, not for owning the idea: shown last and labelled
SPECIAL = re.compile(r"\b(\d(\.\d+)?x|ultra(pro|short)?(?!.{0,2}short)|bull|bear|inverse|short(?!.{0,2}(?:term|duration|maturity))|leveraged|daily target|covered call|"
                     r"option income|yieldmax|buffer|premium income)\b", re.I)


# ---------- which funds exist ----------

def _directory_us() -> list[dict]:
    from .us_data import EXCH, NASDAQ_LISTED, OTHER_LISTED, _get
    out = []
    for url, sym, ex in ((NASDAQ_LISTED, "Symbol", None), (OTHER_LISTED, "ACT Symbol", "Exchange")):
        df = pd.read_csv(io.StringIO(_get(url)), sep="|", dtype=str, keep_default_na=False)
        df = df[(df["ETF"] == "Y") & (df["Test Issue"] == "N")]
        for s, n, e in zip(df[sym], df["Security Name"], df[ex] if ex else ["Nasdaq"] * len(df)):
            out.append({"symbol": s, "isin": s, "name": n.strip(), "index": "", "exchange": EXCH.get(e, e), "nav": None,
                        "traded": None})
    return out


def _num(x):
    try:
        v = float(str(x).replace(",", ""))
        return v if v == v and abs(v) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _directory_in(conn) -> list[dict]:
    from .nse_api import NSE
    ids = {r["symbol"]: (r["isin"], r["name"]) for r in conn.execute(
        "SELECT symbol, isin, name FROM daily WHERE exch='NSE' AND series='EQ' AND isin LIKE 'INF%' "
        "AND date=(SELECT max(date) FROM daily WHERE exch='NSE')")}
    d = NSE()._get_json("etf")
    try:
        nav_day = datetime.strptime(d.get("navDate") or "", "%d-%b-%Y").date().isoformat()
    except ValueError:
        nav_day = None
    return [{"symbol": x["symbol"], "isin": ids[x["symbol"]][0], "name": ids[x["symbol"]][1] or x["symbol"],
             "index": (x.get("assets") or "").strip(), "exchange": "NSE", "nav": _num(x.get("nav")), "nav_day": nav_day,
             "traded": _num(x.get("trdVal"))} for x in d.get("data") or [] if x.get("symbol") in ids]


def directory(conn) -> dict:
    """{"day", "funds": [...]}: every listed ETF of this market. Refreshed once a day; the last good copy is
    used when the source doesn't answer."""
    hit = cache_get(conn, DIR_KEY)
    if hit:
        return hit
    try:
        funds = _directory_us() if IS_US else _directory_in(conn)
        if not funds:
            raise RuntimeError("empty list")
        out = {"day": date.today().isoformat(), "funds": funds}
        cache_put(conn, DIR_KEY, out)
        return out
    except Exception as e:
        log.warning("ETF list not refreshed: %s", e)
        return cache_get(conn, DIR_KEY, max_age_days=10_000) or {"day": None, "funds": []}


def get(conn, symbol: str) -> dict | None:
    s = (symbol or "").strip().upper()
    return next((f for f in directory(conn)["funds"] if s in (f["symbol"].upper(), f["isin"])), None)


def is_fund(conn, isin: str) -> bool:
    if not IS_US:
        return (isin or "").startswith("INF")
    # a company first: the common-stock list never holds ETFs, so this answers without the ETF list
    if conn.execute("SELECT 1 FROM daily WHERE isin=? LIMIT 1", (isin,)).fetchone():
        return False
    return get(conn, isin) is not None


def search(funds: list[dict], words: list[str], whole: bool = False) -> list[dict]:
    """Funds whose name or index contains one of the words, at the start of a word ("cyber" finds Cybersecurity).
    whole=True: the full word, plural allowed ("gold" must not find Goldman)."""
    pats = [re.compile(r"\b" + re.escape(w.strip()) + (r"s?\b" if whole else ""), re.I) for w in words if len(w.strip()) >= 2]
    return [f for f in funds if any(p.search(f"{f['name']} {f['index']}") for p in pats)]


def rank(funds: list[dict]) -> list[dict]:
    """Most traded first; leveraged, inverse and options-income funds after the plain ones."""
    if IS_US and len(funds) > 1:
        try:
            import yfinance as yf
            syms = [f["symbol"].replace(".", "-") for f in funds[:200]]
            d = yf.download(syms, period="5d", progress=False, auto_adjust=False, group_by="ticker", threads=4)
            for f, s in zip(funds, syms):
                x = d[s].dropna(subset=["Close"])
                f["traded"] = float((x["Close"] * x["Volume"]).mean()) if len(x) else None
        except Exception as e:
            log.warning("ETF volumes not loaded: %s", e)
    return sorted(funds, key=lambda f: (bool(SPECIAL.search(f["name"])), -(f.get("traded") or 0)))


# ---------- one fund's facts ----------

def _history(conn, isin: str) -> pd.DataFrame:
    from .charts import history
    df, _ = history(conn, isin)
    if df.empty:
        return df
    now = market_now()
    if IS_US and (now.hour, now.minute) < (16, 30):          # never an unfinished trading day
        df = df[df["date"] < now.date().isoformat()]
    return df.dropna(subset=["close"]).reset_index(drop=True)


def price_facts(df: pd.DataFrame) -> dict:
    """Returns, trend and trading from a daily frame (date, close, vol). Price only: dividends aren't counted.
    A return needs a price at least that long ago, else None."""
    c, v = df["close"], df["vol"]
    last, day = float(c.iloc[-1]), date.fromisoformat(df["date"].iloc[-1])

    def back(years=0, months=0):
        t = (pd.Timestamp(day) - pd.DateOffset(years=years, months=months)).date().isoformat()
        old = df[df["date"] <= t]
        if old.empty:
            return None
        r = last / float(old["close"].iloc[-1])
        return round(((r ** (1 / years) if years > 1 else r) - 1) * 100, 1)
    yr = df.tail(250)
    hi, lo = float(yr["close"].max()), float(yr["close"].min())
    ma = lambda n: round(float(c.tail(n).mean()), 2) if len(c) >= n else None
    pr3 = [round(float(x), 4) for x in c.tail(63).values[::2]]
    return {"day": day.isoformat(), "since": df["date"].iloc[0], "close": round(last, 2),
            "change_pct": round((last / float(c.iloc[-2]) - 1) * 100, 2) if len(c) > 1 else None,
            "ret_1m": back(months=1), "ret_3m": back(months=3), "ret_6m": back(months=6), "ret_1y": back(years=1),
            "ret_3y": back(years=3), "ret_5y": back(years=5),
            "from_high": round((last / hi - 1) * 100, 1), "high_1y": round(hi, 2), "low_1y": round(lo, 2),
            "ma50": ma(50), "ma200": ma(200),
            "traded_20d": round(float((c * v).tail(20).mean()) / UNIT, 2) if v.notna().any() else None, "spark": pr3}


def _yahoo(conn, symbol: str) -> dict:
    """Fee, size, holdings from Yahoo, cached a week (they change slowly)."""
    key = f"fund-info:{symbol}"
    hit = cache_get(conn, key, max_age_days=6)
    if hit:
        return hit
    import yfinance as yf
    t = yf.Ticker(symbol)
    i = t.info or {}
    out = {"name": i.get("longName"), "about": i.get("longBusinessSummary"), "category": i.get("category"),
           "family": i.get("fundFamily"), "fee": _num(i.get("netExpenseRatio")), "read": date.today().isoformat(),
           "size": round(i["totalAssets"] / UNIT, 1) if i.get("totalAssets") else None,
           "yield": round(i["yield"] * 100, 2) if i.get("yield") is not None else None,
           "started": (datetime.fromtimestamp(i["fundInceptionDate"]).date().isoformat() if i.get("fundInceptionDate") else None),
           "holdings": []}
    if IS_US:
        try:
            h = t.funds_data.top_holdings
            out["holdings"] = [{"symbol": str(s), "name": str(r["Name"]), "pct": round(float(r["Holding Percent"]) * 100, 1)}
                               for s, r in h.iterrows()]
        except Exception:
            pass
    if out["name"]:
        cache_put(conn, key, out)
    return out


def facts(conn, f: dict) -> dict:
    """Everything shown about one fund (f = its directory entry)."""
    out = {**{k: f.get(k) for k in ("symbol", "isin", "name", "index", "exchange")},
           "special": bool(SPECIAL.search(f["name"])),
           **dict.fromkeys(("fee", "size", "yield", "started", "about", "category", "family", "day", "close", "change_pct", "premium",
                            "ret_1m", "ret_3m", "ret_6m", "ret_1y", "ret_3y", "ret_5y", "from_high", "traded_20d")), "holdings": []}
    try:
        y = _yahoo(conn, f["symbol"].replace(".", "-") if IS_US else f"{f['symbol']}.NS")
        out.update({k: v for k, v in y.items() if v is not None})
    except Exception as e:
        log.warning("fund info %s: %s", f["symbol"], e)
    try:
        df = _history(conn, f["isin"])
        if len(df):
            out.update(price_facts(df))
            if f.get("nav") and f.get("nav_day"):            # price and NAV of the same day, or no comparison
                same = df[df["date"] == f["nav_day"]]
                if len(same):
                    out.update(nav=f["nav"], nav_day=f["nav_day"],
                               premium=round((float(same["close"].iloc[-1]) / f["nav"] - 1) * 100, 1))
    except Exception as e:
        log.warning("fund prices %s: %s", f["symbol"], e)
    return out


def facts_many(funds: list[dict]) -> list[dict]:
    def one(f):
        conn = connect()      # SQLite connections stay in their own thread
        try:
            return facts(conn, f)
        finally:
            conn.close()
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(one, funds))


# ---------- the council's fact sheet for a fund ----------

def build_sheet(conn, isin: str) -> dict:
    f = get(conn, isin)
    if not f:
        raise LookupError(f"{isin} is not in the {MARKET['name']} ETF list")
    x = facts(conn, f)
    if not x.get("close"):
        raise LookupError(f"no prices for {f['symbol']}")
    return {"kind": "fund", "as_of": x["day"], "isin": f["isin"], "nse_symbol": f["symbol"], "bse_code": None,
            "bse_symbol": None, "name": x["name"], "change_pct": x["change_pct"],
            "technicals": {"close": x["close"]}, "fund": x}


def _v(x, pre="", suf=""):
    return "not in data" if x is None else f"{pre}{x:,}{suf}" if isinstance(x, (int, float)) else f"{pre}{x}{suf}"


def render_markdown(s: dict) -> str:
    x, u = s["fund"], MARKET["unit_label"]
    L = [f"# {x['name']} ({x['symbol']}), an exchange-traded fund: fact sheet as of {s['as_of']}",
         f"Price {C}{x['close']} ({_v(x.get('change_pct'), suf='%')} on the day)", "",
         "## What it is",
         f"- Index tracked: {x.get('index') or 'not in data'}", f"- Category: {_v(x.get('category'))}; fund house: {_v(x.get('family'))}",
         f"- Started: {_v(x.get('started'))}", f"- About: {(x.get('about') or 'not in data')[:700]}"]
    if x.get("special"):
        L.append("- Leveraged, inverse or options-income fund: not a plain holding of the theme")
    L += ["", "## Cost, size and trading",
          f"- Yearly fee: {_v(x.get('fee'), suf='%')}", f"- Fund size: {_v(x.get('size'), C, ' ' + u)}",
          f"- Traded a day, 20-day average: {_v(x.get('traded_20d'), C, ' ' + u)}", f"- Dividend yield: {_v(x.get('yield'), suf='%')}"]
    if not IS_US:
        L.append(f"- Price vs NAV on {x.get('nav_day')}: {x['premium']:+}% (above 0 = buyers pay more than the holdings are worth)"
                 if x.get("premium") is not None else "- Price vs NAV: not in data")
    L += ["", "## Returns (price only, dividends not counted)",
          "| 1 month | 3 months | 6 months | 1 year | 3 years, a year | 5 years, a year |", "|---|---|---|---|---|---|",
          "| " + " | ".join(_v(x.get(k), suf="%") for k in ("ret_1m", "ret_3m", "ret_6m", "ret_1y", "ret_3y", "ret_5y")) + " |", "",
          f"- 1-year range of closes {C}{x['low_1y']} to {C}{x['high_1y']}; {x['from_high']}% from the high",
          f"- 50-day average {_v(x.get('ma50'), C)}, 200-day average {_v(x.get('ma200'), C)}", "", "## Largest holdings"]
    if x.get("holdings"):
        L += ["", "| Company | Ticker | Share of fund |", "|---|---|---|"]
        L += [f"| {h['name']} | {h['symbol']} | {h['pct']}% |" for h in x["holdings"]]
        L += ["", f"Top {len(x['holdings'])} together: {round(sum(h['pct'] for h in x['holdings']), 1)}% of the fund"]
    else:
        L.append("- not in data")
    return "\n".join(L)
