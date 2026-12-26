"""Official yearly financials for US companies, straight from their 10-K filings (SEC XBRL "companyfacts").

Free, no key, ~10 years deep. Used for the US fact sheet instead of Yahoo's 4 years; Yahoo still gives the
price, quarters and short interest. Values are $ millions, newest year first, in the same shape as
fundamentals.annual so every page and the council read them unchanged.
"""
from __future__ import annotations

import time
from datetime import date

import httpx

from .config import MARKET
from .store import cache_get, cache_put, connect
from .us_data import SEC_UA

UNIT = MARKET["unit"]
TAGS = {   # the tag with the newest year wins; on a tie, the first in the list
    "sales": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
              "RevenueFromContractWithCustomerIncludingAssessedTax", "RevenuesNetOfInterestExpense"],
    "net_profit": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "depreciation": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet", "Depreciation"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"],
    "ebit": ["OperatingIncomeLoss"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "assets": ["Assets"],
    "inventory": ["InventoryNet"],
    "receivables": ["AccountsReceivableNetCurrent", "ReceivablesNetCurrent"],
    "payables": ["AccountsPayableCurrent", "AccountsPayableAndAccruedLiabilitiesCurrent"],
    "cur_assets": ["AssetsCurrent"],
    "cur_liab": ["LiabilitiesCurrent"],
    "lt_debt": ["LongTermDebt", "LongTermDebtNoncurrent"],
    "lt_debt_current": ["LongTermDebtCurrent", "DebtCurrent"],
    "short_debt": ["ShortTermBorrowings", "CommercialPaper"],
}
FLOWS = {"sales", "net_profit", "depreciation", "cfo", "capex", "cogs", "ebit"}   # over a year, not at a date

# Here the tags don't all mean the same: profit and equity with or without outside owners' share, long-term debt
# with or without the part due this year. A newer tag may only take over if it agrees with the one it replaces.
STRICT = {"net_profit", "equity", "lt_debt", "lt_debt_current"}


def _agree(a: dict, b: dict) -> bool:
    """Same figures (within 2%) in every year both report, and at least one such year."""
    both = a.keys() & b.keys()
    return bool(both) and all(abs(a[e] - b[e]) <= 0.02 * abs(b[e]) for e in both)


def _series(facts: dict, tags: list[str], flow: bool, strict: bool = False) -> dict[str, float]:
    """{fiscal-year end date: value} from annual 10-K figures. Companies change tags over the years (Dec 2026:
    NVIDIA's sales stopped at FY2022 under its old tag, so its ROE was four years old), so use the tag with the
    newest year. Other tags only add older years, and only where they agree with it on a year both report."""
    found = [s for s in (_one(facts, t, flow) for t in tags) if s]
    if not found:
        return {}
    ok = [s for s in found if s is found[0] or _agree(s, found[0])] if strict else found
    best = max(ok, key=max)             # max() keeps the first on a tie: the order of TAGS still counts
    out = dict(best)
    for s in found:
        if s is not best and _agree(s, best):
            out = {**s, **out}
    return out


def _one(facts: dict, t: str, flow: bool) -> dict[str, float]:
    """One tag's yearly figures, latest filing winning."""
    units = (facts.get(t) or {}).get("units") or {}
    rows = units.get("USD") or []
    out: dict[str, tuple[str, float]] = {}
    for x in rows:
        if x.get("form") not in ("10-K", "10-K/A") or x.get("fp") != "FY":
            continue
        if flow:
            if not x.get("start"):
                continue
            days = (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days
            if not 350 <= days <= 380:      # a full year, not a quarter shown in the 10-K
                continue
        prev = out.get(x["end"])
        if prev is None or x.get("filed", "") >= prev[0]:
            out[x["end"]] = (x.get("filed", ""), float(x["val"]))
    return {k: v for k, (_, v) in out.items()}


def _get(cik: str) -> dict | None:
    """The filing data; {} when the SEC has none for this company; None when the SEC couldn't be reached."""
    from .us_data import sec_wait
    for attempt in range(3):
        try:
            sec_wait()
            r = httpx.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                          headers={"User-Agent": SEC_UA}, timeout=60)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return {}
        except httpx.HTTPError:
            pass
        time.sleep(2 * (attempt + 1))
    return None


def annual(cik: str | None, years: int = 6) -> list[dict]:
    """Newest first. Cached for a week (10-Ks arrive once a year)."""
    if not cik:
        return []
    conn = connect()
    key = f"secfin2:{cik}"   # 2: newest tag (Dec 2026); the old cached years are not reused
    hit = cache_get(conn, key, max_age_days=7)
    if hit is not None:
        return hit
    d = _get(cik)
    if d is None:
        return []          # SEC unreachable: try again next time, don't remember "nothing"
    facts = ((d or {}).get("facts") or {}).get("us-gaap") or {}
    s = {k: _series(facts, tags, k in FLOWS, k in STRICT) for k, tags in TAGS.items()}
    ends = sorted(s["sales"] or s["net_profit"], reverse=True)[:years]
    m = lambda k, e: None if s[k].get(e) is None else s[k][e] / UNIT
    out = []
    for e in ends:
        sales, pat, dep, cfo = m("sales", e), m("net_profit", e), m("depreciation", e), m("cfo", e)
        capex = -m("capex", e) if m("capex", e) is not None else None
        cost = m("cogs", e) or sales
        debt = None
        if any(m(k, e) is not None for k in ("lt_debt", "lt_debt_current", "short_debt")):
            debt = sum(m(k, e) or 0 for k in ("lt_debt", "lt_debt_current", "short_debt"))
        base = (pat or 0) + (dep or 0) if pat is not None else None
        div = lambda a, b, k=1.0: None if a is None or not b else round(a / b * k, 2)
        row = {"fy_end": e, "sales": _r(sales), "net_profit": _r(pat), "depreciation": _r(dep),
               "operating_cash_flow": _r(cfo), "capex": _r(capex),
               "free_cash_flow": _r(cfo + capex) if cfo is not None and capex is not None else None,
               "cfo_to_profit_plus_dep_pct": div(cfo, base, 100) if base and base > 0 else None,   # meaningless on a loss
               "debt_to_equity": div(debt, m("equity", e)),
               "inventory_days": div(m("inventory", e), cost, 365),
               "receivable_days": div(m("receivables", e), sales, 365),
               "payable_days": div(m("payables", e), cost, 365),
               "working_capital_days": div((m("cur_assets", e) or 0) - (m("cur_liab", e) or 0), sales, 365)
               if m("cur_assets", e) is not None and m("cur_liab", e) is not None else None,
               "_equity": m("equity", e), "_debt": debt, "_ebit": m("ebit", e), "_assets": m("assets", e)}
        if None not in (row["inventory_days"], row["receivable_days"], row["payable_days"]):
            row["cash_conversion_cycle_days"] = round(row["inventory_days"] + row["receivable_days"] - row["payable_days"], 1)
        out.append(row)
    cache_put(conn, key, out)
    return out


def upgrade(f: dict, cik: str | None) -> dict:
    """Swap Yahoo's yearly numbers for the SEC's where the SEC has at least 3 years."""
    try:
        a = annual(cik)
    except Exception:
        return f
    if len(a) < 3 or a[0].get("sales") is None:
        return f
    newest = max((x.get("fy_end") or "" for x in f.get("annual") or []), default="")
    # Yahoo already has a later year (banks and utilities whose sales tag isn't in TAGS, a 10-K not filed yet):
    # newer beats official. 45 days: the two date the same 52-week year a few days apart.
    if newest and (date.fromisoformat(newest) - date.fromisoformat(a[0]["fy_end"])).days > 45:
        return f
    avg = lambda x, y: x if y is None else (x + y) / 2 if x is not None else None
    roe = lambda i: None if i + 1 >= len(a) or a[i]["net_profit"] is None or not avg(a[i]["_equity"], a[i + 1]["_equity"]) \
        else round(a[i]["net_profit"] / avg(a[i]["_equity"], a[i + 1]["_equity"]) * 100, 2)
    cagr = lambda k: None if len(a) < 4 or not a[0][k] or not a[3][k] or a[0][k] <= 0 or a[3][k] <= 0 \
        else round(((a[0][k] / a[3][k]) ** (1 / 3) - 1) * 100, 1)
    roes = [x for x in (roe(0), roe(1), roe(2)) if x is not None]
    cap = lambda i: (a[i]["_equity"] or 0) + (a[i]["_debt"] or 0)
    roce = None
    # without debt or equity for both years, capital is too small and ROCE too high: keep Yahoo's (below)
    whole = all(x[k] is not None for x in a[:2] for k in ("_equity", "_debt"))
    if a[0]["_ebit"] is not None and len(a) > 1 and (cap(0) + cap(1)) and (whole or f.get("roce_pct") is None):
        roce = round(a[0]["_ebit"] / ((cap(0) + cap(1)) / 2) * 100, 2)
    out = dict(f)
    yahoo = {x.get("fy_end", "")[:7]: x for x in f.get("annual") or []}   # same year-end month
    rows = []
    for x in a:
        row = {k: v for k, v in x.items() if not k.startswith("_")}
        y = yahoo.get(row["fy_end"][:7]) or {}
        for k, v in y.items():                 # a gap in the SEC data: keep Yahoo's figure
            if row.get(k) is None and v is not None and k != "cfo_to_profit_plus_dep_pct":
                row[k] = v
        if y.get("debt_to_equity") is not None:  # debt tags vary by company in XBRL; Yahoo's "Total Debt" is consistent
            row["debt_to_equity"] = y["debt_to_equity"]
        rows.append(row)
    out["annual"] = rows
    out["annual_source"] = "SEC 10-K filings"
    out["roe_pct"] = roe(0) if roe(0) is not None else f.get("roe_pct")
    out["roe_3y_avg_pct"] = round(sum(roes) / len(roes), 2) if roes else f.get("roe_3y_avg_pct")
    out["roce_pct"] = roce if roce is not None else f.get("roce_pct")
    out["sales_cagr_3y_pct"] = cagr("sales") if cagr("sales") is not None else f.get("sales_cagr_3y_pct")
    out["profit_cagr_3y_pct"] = cagr("net_profit") if cagr("net_profit") is not None else f.get("profit_cagr_3y_pct")
    if out.get("pe") and out.get("profit_cagr_3y_pct") and out["profit_cagr_3y_pct"] > 0:
        out["peg"] = round(out["pe"] / out["profit_cagr_3y_pct"], 2)
    return out


def _r(x, n=1):
    return None if x is None else round(x, n)
