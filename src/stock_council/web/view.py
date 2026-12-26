"""Turns a fact sheet into the few numbers worth a glance, each marked good / watch / bad."""
from __future__ import annotations

from ..config import IS_US, MARKET
from ..council import VOTE_GROUP

CUR, UNIT = MARKET["cur"], MARKET["unit_label"]

FILTER_LABELS = {
    "volume_spike_multiple": ("Volume spike", "1-week average volume above {v:g}× the 1-year average"),
    "min_volume": ("Traded today", "more than $ {v:,.0f} traded today" if IS_US else "more than {v:,.0f} shares traded today"),
    "min_market_cap_cr": ("Size", f"market cap above {CUR}{{v:,.0f}} {UNIT}"),
    "max_pe": ("Price", "P/E below {v:g}"),
    "min_roe_pct": ("Returns", "ROE above {v:g}%"),
    "max_debt_to_equity": ("Debt", "debt / equity below {v:g}"),
}

SHORT = {"Gemini": "Ge", "Claude": "Cl", "ChatGPT": "GPT", "DeepSeek": "DS", "Llama": "Ll", "Qwen": "Qw", "Grok": "Gk"}


def short_name(name: str) -> str:
    return SHORT.get(name, (name or "?")[:2])


def _tone(value, good, bad, higher_is_better=True):
    if value is None:
        return "na"
    if higher_is_better:
        return "good" if value >= good else ("bad" if value < bad else "warn")
    return "good" if value <= good else ("bad" if value > bad else "warn")


def _pct(x, d=1):
    return "-" if x is None else f"{x:.{d}f}%"


def _x(x, d=2):
    return "-" if x is None else f"{x:.{d}f}"


def key_numbers(sheet: dict) -> list[dict]:
    """The nine checks in plain words, grouped like the council's questions."""
    if sheet.get("kind") == "fund":
        return _fund_numbers(sheet.get("fund") or {})
    f = sheet.get("fundamentals") or {}
    t = sheet.get("technicals") or {}
    annual = f.get("annual") or [{}]
    a0 = annual[0] if annual else {}
    sh = sheet.get("shareholding") or []
    pl = sheet.get("pledge") or {}
    out = []

    lender = f.get("lender")
    NA = "Lender: deposits and loans are its raw material"
    conv = a0.get("cfo_to_profit_plus_dep_pct")
    if lender:
        out.append({"group": "Cash", "label": "Profit turning into cash", "value": "Not used", "tone": "na", "hint": NA})
    else:
        out.append({"group": "Cash", "label": "Profit turning into cash", "value": _pct(conv, 0),
                    "tone": _tone(conv, 80, 50), "hint": f"Operating cash ÷ (profit + depreciation) · FY{(a0.get('fy_end') or '')[2:4]}"})
    fcf = a0.get("free_cash_flow")
    neg_years = sum(1 for a in annual[:3] if (a.get("free_cash_flow") or 0) < 0)
    out.append({"group": "Cash", "label": "Free cash flow", "value": "-" if fcf is None else f"{CUR}{fcf:,.0f} {UNIT}",
                "tone": "na" if fcf is None else ("good" if neg_years == 0 else "bad" if neg_years >= 2 else "warn"),
                "hint": f"Negative {neg_years} of last 3 years" if neg_years else "Positive all of last 3 years"})

    de = f.get("debt_to_equity")
    old_de = annual[2].get("debt_to_equity") if len(annual) > 2 else None
    trend = "" if de is None or old_de is None else (" · falling" if de < old_de - 0.05 else " · rising" if de > old_de + 0.05 else " · steady")
    if lender:
        out.append({"group": "Debt", "label": "Debt / equity", "value": "Not used", "tone": "na", "hint": NA})
    else:
        out.append({"group": "Debt", "label": "Debt / equity", "value": _x(de) + trend, "tone": _tone(de, 0.5, 1.0, False),
                    "hint": f"vs {_x(old_de)} two years earlier"})
    wc = a0.get("cash_conversion_cycle_days")
    if not lender:
        out.append({"group": "Debt", "label": "Cash cycle", "value": "-" if wc is None else f"{wc:.0f} days",
                    "tone": _tone(wc, 60, 120, False), "hint": "Days cash is tied up in stock and dues"})

    if IS_US:
        out += _us_owner_tiles(sheet)
        sh, pl = [], {}
    pledge = pl.get("pledged_pct_of_promoter_shares")
    if not IS_US:
      out.append({"group": "Owners", "label": "Promoter shares pledged", "value": _pct(pledge) if pl and pledge else "None",
                "tone": "good" if not pl or not pledge else _tone(pledge, 0, 10, False),
                "hint": f"= {_pct(pl.get('pledged_pct_of_total_shares'))} of all shares" if pl and pledge else "No pledge disclosed"})
    if len(sh) >= 2:
        new, old = sh[0], sh[-1]
        dp = (new.get("promoter") or 0) - (old.get("promoter") or 0)
        inst_new = (new.get("fii") or 0) + (new.get("dii") or 0)
        inst_old = (old.get("fii") or 0) + (old.get("dii") or 0)
        di = inst_new - inst_old
        out.append({"group": "Owners", "label": "Promoter stake", "value": f"{new.get('promoter') or 0:.1f}% ({dp:+.1f})",
                    "tone": "good" if dp >= 0 else ("warn" if dp > -1 else "bad"), "hint": f"Change since {old.get('quarter', '')[:6]}"})
        out.append({"group": "Owners", "label": "Funds (FII + DII)", "value": f"{inst_new:.1f}% ({di:+.1f})",
                    "tone": "good" if di > 0.5 else ("bad" if di < -1 else "warn"), "hint": f"Change since {old.get('quarter', '')[:6]}"})

    dl, dla = t.get("delivery_pct_today"), t.get("delivery_pct_30d_avg")
    if not IS_US:   # the US has no delivery data
      out.append({"group": "Trading", "label": "Delivery today", "value": _pct(dl, 0) + ("" if dla is None else f" vs {dla:.0f}%"),
                "tone": "na" if dl is None or not dla else ("good" if dl >= dla * 0.9 else "bad" if dl < dla * 0.6 else "warn"),
                "hint": "vs 30-day average · low = day trading"})
    # Which way the price went on the busiest of the last 10 sessions: heavy volume on a falling price is
    # usually selling, not buying (Nov 2026: a warning, not a screen rule; as a rule it left <2 picks a day)
    ses = [x for x in (t.get("last_10_sessions") or []) if x.get("close") and x.get("volume")]
    if len(ses) >= 2:
        i = max(range(1, len(ses)), key=lambda k: ses[k]["volume"])
        mv = (ses[i]["close"] / ses[i - 1]["close"] - 1) * 100
        out.append({"group": "Trading", "label": "Price on the busiest day", "value": f"{mv:+.1f}%",
                    "tone": "good" if mv >= 0 else ("warn" if mv > -3 else "bad"),
                    "hint": f"{ses[i]['date'][5:]} · heavy volume on a falling price is usually selling"})
    rsi = t.get("rsi_14")
    out.append({"group": "Trading", "label": "RSI (14 days)", "value": _x(rsi, 0),
                "tone": "na" if rsi is None else ("warn" if rsi > 70 or rsi < 30 else "good"),
                "hint": "Over 70 overbought · under 30 oversold"})
    obv = t.get("obv_change_3m_vs_avg_daily_volume")
    out.append({"group": "Trading", "label": "3-month money flow", "value": "-" if obv is None else ("Accumulation" if obv > 0 else "Distribution"),
                "tone": "na" if obv is None else ("good" if obv > 0 else "bad"), "hint": "On-balance volume trend"})

    g = f.get("sales_cagr_3y_pct")
    out.append({"group": "Growth", "label": "Sales growth (3 yr)", "value": _pct(g), "tone": _tone(g, 15, 8), "hint": "Yearly average"})
    pe, roe, roce = f.get("pe"), f.get("roe_pct"), f.get("roce_pct")
    out.append({"group": "Value", "label": "P/E", "value": _x(pe, 1), "tone": _tone(pe, 25, 40, False), "hint": f"P/B {_x(f.get('pb'))} · PEG {_x(f.get('peg'))}"})
    out.append({"group": "Value", "label": "ROE", "value": _pct(roe), "tone": _tone(roe, 15, 12), "hint": f"3-yr avg {_pct(f.get('roe_3y_avg_pct'))}"})
    out.append({"group": "Value", "label": "ROCE", "value": _pct(roce), "tone": _tone(roce, 15, 10), "hint": f"ROA {_pct(f.get('roa_pct'))}"})

    # Each tile gets a bar (where the value sits) and a tick (the limit it is judged against).
    pl_v = pl.get("pledged_pct_of_promoter_shares") if pl else None
    raw = {
        "Profit turning into cash": (None if lender else conv, 0, 160, 80, "0", "80% healthy"),
        "Debt / equity": (None if lender else de, 0, 1.5, 1.0, "0", "limit 1.0"),
        "Cash cycle": (None if wc is None else max(wc, 0), 0, 180, 60, "0", "60 d good"),
        "Promoter shares pledged": (pl_v or 0, 0, 25, 10, "0", "10% risk"),
        "Delivery today": (dl, 0, 100, dla, "0", "30-day avg"),
        "RSI (14 days)": (rsi, 0, 100, None, "0", "30 to 70 normal"),
        "Sales growth (3 yr)": (g, 0, 40, 15, "0", "15% good"),
        "P/E": (pe, 0, 60, 40, "0", "limit 40"),
        "ROE": (roe, 0, 40, 12, "0", "limit 12%"),
        "ROCE": (roce, 0, 40, 15, "0", "15% good"),
    }
    for n in out:
        r = raw.get(n["label"])
        if r and r[0] is not None:
            v, lo, hi, lim, left, right = r
            pos = lambda x: max(0.0, min(100.0, (x - lo) / (hi - lo) * 100))
            n["gauge"] = {"pct": round(pos(v), 1), "lim": None if lim is None else round(pos(lim), 1), "l": left, "r": right}
            if n["label"] == "RSI (14 days)":
                n["gauge"]["band"] = [30, 70]
        num, _, unit = n["value"].partition(" ")
        if not any(c.isdigit() for c in num):
            num, unit = n["value"], ""
        elif num.endswith("%"):
            num, unit = num[:-1], ("% " + unit).strip()
        n["num"], n["unit"] = num, unit.strip("()") if unit.startswith("(") else unit
    return out


def _fund_numbers(x: dict) -> list[dict]:
    """An ETF's own numbers. No good/bad marks on past returns: they say what happened, not what is healthy."""
    top = round(sum(h["pct"] for h in x.get("holdings") or []), 0) or None
    rows = [("Yearly fee", _pct(x.get("fee"), 2), _tone(x.get("fee"), 0.6, 1.0, False)),
            ("Fund size", "-" if x.get("size") is None else f"{CUR}{x['size']:,.0f} {UNIT}", "na"),
            ("Traded a day", "-" if x.get("traded_20d") is None else f"{CUR}{x['traded_20d']:,.1f} {UNIT}", "na"),
            ("Top holdings", "-" if top is None else f"{top:.0f}% in {len(x['holdings'])}", "na"),
            ("1-year return", _pct(x.get("ret_1y")), "na"), ("3-year return", "-" if x.get("ret_3y") is None else f"{x['ret_3y']}% a year", "na"),
            ("From 52-week high", _pct(x.get("from_high")), "na")]
    if not IS_US:
        rows.insert(3, ("Price vs NAV", "-" if x.get("premium") is None else f"{x['premium']:+.1f}%", _tone(x.get("premium"), 1, 3, False)))
    return [{"group": "Fund", "label": a, "value": b, "tone": t, "hint": "", "num": b, "unit": ""} for a, b, t in rows]


def _us_owner_tiles(sheet: dict) -> list[dict]:
    o, ins = sheet.get("owners_us") or {}, sheet.get("insiders") or {}
    out = []
    if ins:
        net = ins.get("net_usd") or 0
        big = abs(net) >= 1e6
        val = "None" if not (ins.get("buys_usd") or ins.get("sells_usd")) else f"{'+' if net > 0 else '−'}${abs(net) / 1e6:,.1f}M"
        out.append({"group": "Owners", "label": "Insider trades, 90 days", "value": val,
                    "tone": "na" if val == "None" else ("good" if net > 0 else "bad" if big else "warn"),
                    "hint": f"{ins.get('buyers', 0)} buying, {ins.get('sellers', 0)} selling (SEC Form 4)"})
    ip, inst = o.get("insiders_pct"), o.get("institutions_pct")
    out.append({"group": "Owners", "label": "Insiders / institutions", "value": f"{_pct(ip)} / {_pct(inst)}",
                "tone": "na" if inst is None else ("good" if inst >= 40 else "warn"), "hint": "Share of company held"})
    sf = o.get("short_pct_float")
    out.append({"group": "Owners", "label": "Short interest", "value": _pct(sf),
                "tone": "na" if sf is None else ("good" if sf < 5 else "bad" if sf > 15 else "warn"),
                "hint": f"{o.get('short_ratio_days') or '-'} days to cover"})
    return out


def why(p: dict) -> dict:
    """The majority camp's main risk and what would change their mind."""
    v = p.get("verdict") or {}
    ops = [o for o in (p.get("opinions") or []) if not o.get("error") and not o.get("pending")]
    camp = [o for o in ops if VOTE_GROUP.get(str(o.get("verdict", "")).lower()) == v.get("lean")] or ops
    pick = lambda k: next((o.get(k) for o in camp if o.get(k)), None)
    return {"risk": pick("key_risk"), "trigger": pick("trigger_to_change_view"), "entry": pick("entry_zone")}


def short_fail(s: str) -> str:
    """'ROE 7.06% ≤ 12.0%' -> 'ROE 7.1%' and friends, for the rejected list."""
    import re
    if s.startswith("market cap"):
        m = re.search(r"market cap ([\d.]+|None)", s)
        return "Small" + (f" ({CUR}{float(m.group(1)):,.0f} {UNIT})" if m and m.group(1) != "None" else "")
    if "loss" in s:
        return "Loss-making"
    if s.startswith("P/E"):
        return "P/E " + s.split()[1].split(".")[0]
    if s.startswith("ROE"):
        try:
            return "ROE " + f"{float(s.split()[1].rstrip('%')):.1f}%"
        except (ValueError, IndexError):
            return "ROE n/a"
    if s.startswith("D/E"):
        v = s.split()[1]
        return "Debt " + ("?" if v == "None" else f"{float(v):.1f}×")
    if "financials" in s:
        return "No financials"
    return s[:30]


SMALL_WORDS = {"AND": "and", "OF": "of", "THE": "the", "&": "&"}
DROP = {"LIMITED", "LIMITE", "LTD", "LTD.", "LIMIT", "LIMI", "LIM"}


def nice_name(name: str | None) -> str:
    """'APL APOLLO TUBES LTD.' -> 'APL Apollo Tubes'; leaves mixed-case names alone."""
    if not name:
        return ""
    words = name.split()
    while len(words) > 1 and words[-1].upper().rstrip(".") in {d.rstrip(".") for d in DROP}:
        words.pop()
    if name != name.upper():
        return " ".join(words)
    out = []
    for i, w in enumerate(words):
        if w in SMALL_WORDS and i:
            out.append(SMALL_WORDS[w])
        elif len(w) <= 3 and w.isalpha():
            out.append(w)  # acronyms like APL, HMA, NDR
        else:
            out.append("-".join(p.capitalize() for p in w.split("-")))
    return " ".join(out)
