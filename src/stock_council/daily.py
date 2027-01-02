"""Runs: the evening screen, a screen started from the site, and one-stock checks.

Every run records its progress as it goes (stage + funnel on the run, status + opinions on each
stock) so the site can show the whole process live. Stocks are analysed in parallel and the AIs
on the council answer at the same time. Every result is kept: the track record starts on day one.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import re
import logging
import threading
from datetime import datetime, timezone

from . import council
from .config import IS_US, market_now
from .exchanges import update as _update_in
from .factsheet import build, render_markdown
from .nse_api import NSE
from .screen import ScreenResult, run_screen, trading_dates
from .settings import get_settings
from .store import connect, ensure_schema

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL,      -- daily | manual | on_demand
    started TEXT NOT NULL, finished TEXT, status TEXT NOT NULL,         -- running | done | failed
    filters TEXT, prompt TEXT, models TEXT, spikes INTEGER, cost_usd REAL, error TEXT,
    emailed TEXT
);
CREATE TABLE IF NOT EXISTS picks (
    run_id INTEGER NOT NULL, isin TEXT NOT NULL, symbol TEXT, name TEXT, price REAL,
    sheet TEXT, sheet_md TEXT, news TEXT, opinions TEXT, verdict TEXT, error TEXT,
    PRIMARY KEY (run_id, isin)
);
"""
# Columns added after the first release; ALTER TABLE is a no-op error when they exist.
MIGRATIONS = [
    "ALTER TABLE runs ADD COLUMN stage TEXT",      # download | scan | filter | council | done
    "ALTER TABLE runs ADD COLUMN funnel TEXT",     # {companies, spikes, checked, passed[], rejected[]}
    "ALTER TABLE picks ADD COLUMN status TEXT",    # queued | facts | news | council | done | error
    "ALTER TABLE picks ADD COLUMN seq INTEGER",
    "ALTER TABLE picks ADD COLUMN carried_from INTEGER",   # run whose verdict this pick repeats (no new AI calls)
]
STAGES = ["download", "scan", "filter", "council", "done"]
PARALLEL_STOCKS = 4
_lock = threading.Lock()


def db():
    conn = connect()
    ensure_schema(conn, "daily", SCHEMA)
    if not getattr(db, "_migrated", False):
        for sql in MIGRATIONS:
            try:
                conn.execute(sql)
            except Exception:
                pass
        conn.commit()
        db._migrated = True
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ist_today() -> str:
    """Today in this market's own time zone (India or New York), as YYYY-MM-DD."""
    from .config import market_today
    return market_today().isoformat()


class NothingToDo(Exception):
    pass


def _start(conn, day: str, kind: str, st: dict, stage: str) -> int:
    cur = conn.execute(
        "INSERT INTO runs(day, kind, started, status, stage, filters, prompt, models) VALUES (?,?,?,?,?,?,?,?)",
        (day, kind, _now(), "running", stage, json.dumps(st["filters"]), st["prompt"], json.dumps(st["models"])))
    conn.commit()
    return cur.lastrowid


def _run_set(conn, run_id: int, **kw) -> None:
    cols = ", ".join(f"{k}=?" for k in kw)
    vals = [json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in kw.values()]
    with _lock:
        conn.execute(f"UPDATE runs SET {cols} WHERE id=?", (*vals, run_id))
        conn.commit()


def _pick_set(conn, run_id: int, isin: str, **kw) -> None:
    cols = ", ".join(f"{k}=?" for k in kw)
    vals = [json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in kw.values()]
    with _lock:
        conn.execute(f"UPDATE picks SET {cols} WHERE run_id=? AND isin=?", (*vals, run_id, isin))
        conn.commit()


# ---------- carry-over (Dec 2026) ----------
# The volume test averages 5 days, so one big day keeps a stock on the list all week and the council used to
# be asked again every evening (APL Apollo 9 times in 10 evenings; ~60% of the AI spend on repeats). A stock
# judged in the last CARRY_DAYS trading days keeps that verdict unless something important changed.
CARRY_DAYS = 5
CARRY_MOVE_PCT = 5.0
MATERIAL = re.compile(r"result|outcome of board|acquisi|amalgamat|merger|order|contract|award|credit rating|resign|"
                      r"fund rais|preferential|qualified institutions|buy ?back|bonus|split|dividend|pledge|default|"
                      r"insolven|scheme of arrangement|fraud|search|raid|penalty", re.I)


def _carry_split(conn, run_id: int, rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split today's list into (to judge, to carry). Carried ones are saved now, with the earlier verdict."""
    dates = trading_dates(conn, CARRY_DAYS + 1)
    if not dates:
        return rows, []
    since = dates[-1]
    fresh, carried = [], []
    for r in rows:
        prev = conn.execute(
            "SELECT p.run_id, p.carried_from FROM picks p JOIN runs r ON r.id=p.run_id WHERE p.isin=? AND r.kind='daily' "
            "AND r.id!=? AND p.status='done' AND p.verdict IS NOT NULL AND r.day>=? ORDER BY r.id DESC LIMIT 1",
            (r["isin"], run_id, since)).fetchone()
        origin = (prev["carried_from"] or prev["run_id"]) if prev else None
        o = conn.execute("SELECT p.*, r.day AS oday FROM picks p JOIN runs r ON r.id=p.run_id WHERE p.run_id=? AND p.isin=?",
                         (origin, r["isin"])).fetchone() if origin else None
        why = None
        if not o:
            why = "new"
        elif o["oday"] < since:
            why = "judged over a week ago"
        elif r.get("price") and o["price"] and abs(r["price"] / o["price"] - 1) * 100 > CARRY_MOVE_PCT:
            why = f"price moved {(r['price'] / o['price'] - 1) * 100:+.0f}% since"
        elif not IS_US:
            news = [a["subject"] for a in conn.execute(
                "SELECT subject FROM announcements WHERE symbol=? AND at > ?", (r.get("symbol") or "", o["oday"]))]
            hit = next((x for x in news if MATERIAL.search(x or "")), None)
            if hit:
                why = f"new filing: {hit[:60]}"
        if why:
            fresh.append({**r, "why_new": why})
            continue
        carried.append({**r, "origin": origin, "oday": o["oday"]})
        sheet = json.loads(o["sheet"]) if o["sheet"] else {}
        if r.get("price"):   # today's price and move; the facts and verdict stay those of the day it was judged
            sheet.update(close=r["price"], change_pct=None if r.get("change") is None else round(r["change"], 2))
        with _lock:
            conn.execute(
                "INSERT OR REPLACE INTO picks(run_id, isin, symbol, name, price, sheet, sheet_md, news, opinions, verdict, "
                "status, seq, carried_from) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, r["isin"], o["symbol"], o["name"], r.get("price") or o["price"], json.dumps(sheet), o["sheet_md"],
                 o["news"], o["opinions"], o["verdict"], "done", 100 + len(carried), origin))
            conn.commit()
    return fresh, carried


def _funnel(res: ScreenResult) -> dict:
    slim = lambda r: {k: r.get(k) for k in ("isin", "nse_symbol", "bse_symbol", "name", "close", "change_pct",
                                             "spike_x", "delivery_pct", "market_cap_cr", "pe", "roe_pct",
                                             "debt_to_equity", "fails")}
    return {"companies": res.companies, "spikes": res.spikes,
            "checked": len(res.passed) + len(res.rejected),
            "passed": [slim(r) for r in res.passed], "rejected": [slim(r) for r in res.rejected]}


def analyse(run_id: int, isin: str, symbol: str, st: dict) -> float:
    """Fact sheet, shared news, then the whole council at once. Saves each step as it lands."""
    conn = db()
    try:
        _pick_set(conn, run_id, isin, status="facts")
        from . import funds
        if funds.is_fund(conn, isin):      # an ETF is judged on its own facts, never on company numbers
            sheet = funds.build_sheet(conn, isin)
            md = funds.render_markdown(sheet)
        else:
            sheet = build(symbol, nse=NSE())
            md = render_markdown(sheet)
        _pick_set(conn, run_id, isin, status="news", name=sheet["name"], price=sheet["technicals"]["close"],
                  sheet=sheet, sheet_md=md)
        if not IS_US and sheet.get("kind") != "fund":   # warm the "Who owns it" history so the stock page opens instantly
            try:
                from .holdings import history
                history(sheet.get("nse_symbol") or "", sheet.get("bse_code"))
            except Exception:
                pass
        res = council.run(
            sheet, md, prompt=st["prompt"], members=st["models"], ctx={"run_id": run_id, "isin": isin},
            on_news=lambda n: _pick_set(conn, run_id, isin, status="council", news=n),
            on_opinion=lambda ops: _pick_set(conn, run_id, isin, opinions=ops, verdict=council.tally(
                [o for o in ops if not o.get("pending")])))
        _pick_set(conn, run_id, isin, status="done", opinions=res["opinions"], verdict=res["verdict"], error=None)
        return res["cost_usd"]
    except Exception as e:
        log.exception("%s failed", symbol)
        _pick_set(conn, run_id, isin, status="error", error=str(e)[:500])
        return 0.0


def _council_stage(conn, run_id: int, rows: list[dict], st: dict) -> float:
    with _lock:
        for i, r in enumerate(rows):
            conn.execute(
                "INSERT OR REPLACE INTO picks(run_id, isin, symbol, name, price, status, seq) VALUES (?,?,?,?,?,?,?)",
                (run_id, r["isin"], r["symbol"], r.get("name"), r.get("close"), "queued", i))
        conn.commit()
    with cf.ThreadPoolExecutor(max_workers=PARALLEL_STOCKS) as ex:
        costs = list(ex.map(lambda r: analyse(run_id, r["isin"], r["symbol"], st), rows))
    return round(sum(costs), 4)


def run_screen_job(kind: str = "daily", max_stocks: int = 20, require_today: bool = False,
                   run_id: int | None = None) -> int:
    """The whole screen: download → volume scan → fundamentals → council.

    kind 'daily' (timer) skips if today's files are not out or today already ran; 'manual' (the
    site's button) always runs. Pass run_id to continue a run row created by the site."""
    conn = db()
    st = get_settings(conn)
    if run_id is None:
        run_id = _start(conn, ist_today(), kind, st, "download")
    try:
        if IS_US:
            from .us_data import update as _update_us
            _update_us(history_days=10)
        else:
            _update_in(history_days=10)
        latest = trading_dates(conn, 1)[0]
        if require_today and latest != ist_today():
            raise NothingToDo(f"no exchange data for {ist_today()} yet (latest {latest})")
        if not IS_US:   # NSE splits, announcements, results-day refresh (US: per stock, in its fact sheet)
            from .upkeep import before_screen
            before_screen()
        if kind == "daily" and conn.execute(
                "SELECT 1 FROM runs WHERE kind='daily' AND day=? AND status='done' AND id!=?", (latest, run_id)).fetchone():
            raise NothingToDo(f"daily run for {latest} already done")
        _run_set(conn, run_id, day=latest, stage="scan")
        # the screen chosen in Settings, run by the same engine as the Screener page
        from .settings import evening_screen
        scr = evening_screen(st)
        # A screen that reads delivery waits for NSE's delivery file (posted after the price file, some nights
        # after 8:15 PM). The timer retries every 15 minutes; after 22:30 it runs with BSE's delivery alone.
        if (not IS_US and kind == "daily" and any(str(r[0]).startswith("delivery") for r in scr["rules"])
                and not conn.execute("SELECT 1 FROM fetched WHERE date=? AND kind='nse_deliv' AND status='ok'", (latest,)).fetchone()
                and market_now().strftime("%H:%M") < "22:30"):
            raise NothingToDo(f"waiting for NSE's delivery file for {latest}")
        _run_set(conn, run_id, stage="filter")
        scr, res, stack_log = stacked_funnel(scr, conn)
        matches = len(res["hits"])
        if IS_US:   # at most one gold miner / metals stock a night (Parth, 26 Dec 2026)
            res["hits"], capped = cap_metals(res["hits"])
            if capped:
                stack_log = {**stack_log, "capped": capped}
        order = {}
        if not IS_US:   # strongest 6-month trend first, not the council's score (Parth, 2 Jan 2027)
            res["hits"] = trend_order(res["hits"])
            order = {"order": "trend", "rank": {h["isin"]: _num(h.get("rs_6m")) for h in res["hits"]}}
        keep = ("isin", "symbol", "name", "price", "change_1d", "spike_x", "volume", "mcap", "pe", "roe", "de", "delivery",
                "rs_6m")
        fn = {"screen": scr["name"], "screen_key": scr["key"], "rules": scr["rules"], "companies": res["universe"],
              "matches": matches, "steps": res["steps"], **stack_log, **order, "market": _market_state(latest),
              "passed": [{k: (None if h.get(k) != h.get(k) else h.get(k)) for k in keep} for h in res["hits"][:50]]}
        _run_set(conn, run_id, stage="council", spikes=len(res["hits"]), funnel=fn)
        rows = [{"isin": h["isin"], "symbol": h["symbol"], "name": h.get("name"),
                 "price": None if h.get("price") != h.get("price") else h.get("price"),
                 "change": None if h.get("change_1d") != h.get("change_1d") else h.get("change_1d")} for h in res["hits"][:max_stocks]]
        if kind == "daily":
            rows, kept = _carry_split(conn, run_id, rows)
            fn.update(new=len(rows), carried=len(kept))
            _run_set(conn, run_id, funnel=fn)
        cost = _council_stage(conn, run_id, rows, st)
        _run_set(conn, run_id, status="done", stage="done", finished=_now(), cost_usd=cost)
    except NothingToDo:
        with _lock:
            conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
            conn.commit()
        raise
    except Exception as e:
        _run_set(conn, run_id, status="failed", finished=_now(), error=str(e)[:500])
        raise
    return run_id


def _num(x) -> float | None:
    return None if x is None or x != x else round(float(x), 1)


def trend_order(hits: list[dict]) -> list[dict]:
    """India's evening list, strongest first by 6-month strength against every screened stock (rs_6m, 100 = best),
    the Trend leaders measure. Stocks without one go last, in the screen's own order."""
    return sorted(hits, key=lambda h: -(_num(h.get("rs_6m")) if _num(h.get("rs_6m")) is not None else -1))


def _market_state(day: str) -> dict | None:
    """The index against its 200-day average on the run's day, kept with the run. A failure never stops the run."""
    try:
        from .track import market_trend
        return market_trend(day=day)
    except Exception:
        log.exception("market state failed")
        return None


METAL_WORDS = ("gold", "silver", "copper", "precious metal", "metals & mining", "aluminum", "steel", "uranium")


def is_metals(h: dict) -> bool:
    """Metals and mining companies (Yahoo industry: Gold, Silver, Copper, Other Precious Metals & Mining, ...)."""
    ind = str(h.get("industry") or "").lower()
    return any(w in ind for w in METAL_WORDS)


def cap_metals(hits: list[dict], keep: int = 1) -> tuple[list[dict], list[str]]:
    """US evening list: keep only the first `keep` metals/mining stocks in the screen's own order (its strongest);
    the rest are dropped and named, so the run can show them. Dec 2026 backtest: gold miners (OGC, HMY, WPM) filled
    the US stacks and did badly once gold turned."""
    out, dropped, seen = [], [], 0
    for h in hits:
        if is_metals(h):
            seen += 1
            if seen > keep:
                dropped.append(h.get("symbol"))
                continue
        out.append(h)
    return out, dropped


def stacked_funnel(scr: dict, conn) -> tuple[dict, dict, dict]:
    """Run the evening screen. A stack of screens (settings "combo:a,b,c", highest priority first) is built up
    one screen at a time: a screen that would leave no stock is skipped and the next one is tried (Parth, 12 Dec
    2026: as many of Dad's screens together as possible, as long as at least one stock comes out). The first
    screen always applies. Returns the screen that actually ran, its funnel, and what to log with the run:
    every try, and which screens were applied or skipped."""
    from .universe import funnel as screen_funnel
    stack = scr.get("stack")
    if not stack:
        return scr, screen_funnel(scr["rules"], conn), {}
    used, tries = [stack[0]], []
    res = screen_funnel(stack[0]["rules"], conn)
    tries.append({"screens": [stack[0]["name"]], "matches": len(res["hits"])})
    for x in stack[1:]:
        if not res["hits"]:
            break
        trial = screen_funnel([r for u in used + [x] for r in u["rules"]], conn)
        tries.append({"screens": [u["name"] for u in used + [x]], "matches": len(trial["hits"])})
        if trial["hits"]:
            used, res = used + [x], trial
    rules = [r for u in used for r in u["rules"]]
    ran = {**scr, "name": " + ".join(u["name"] for u in used), "rules": rules}
    return ran, res, {"stack": [{"key": x["key"], "name": x["name"]} for x in stack],
                      "applied": [u["key"] for u in used],
                      "skipped": [x["name"] for x in stack if x not in used], "tries": tries}


def run_daily(max_stocks: int = 20, require_today: bool = False) -> int:
    return run_screen_job("daily", max_stocks, require_today)


def start_run(kind: str, symbol: str | None = None) -> int:
    """Create the run row now (so the site can show it at once); the caller runs it in a thread."""
    conn = db()
    st = get_settings(conn)
    day = trading_dates(conn, 1)[0] if kind in ("on_demand", "custom") else ist_today()
    return _start(conn, day, kind, st, "council" if kind in ("on_demand", "custom") else "download")


def run_one(symbol: str, run_id: int | None = None) -> int:
    conn = db()
    st = get_settings(conn)
    if run_id is None:
        run_id = _start(conn, trading_dates(conn, 1)[0], "on_demand", st, "council")
    symbol = symbol.upper()
    try:
        from .factsheet import _isin_for
        isin = _isin_for(conn, symbol)
        # the company's name from the start, so the check page never reads "Checking Aplapollo"
        row = conn.execute("SELECT COALESCE((SELECT name FROM universe WHERE isin=?), "
                           "(SELECT name FROM daily WHERE isin=? ORDER BY date DESC LIMIT 1))", (isin, isin)).fetchone()
        cost = _council_stage(conn, run_id, [{"isin": isin, "symbol": symbol, "name": (row and row[0]) or symbol}], st)
        failed = conn.execute("SELECT error FROM picks WHERE run_id=? AND status='error'", (run_id,)).fetchone()
        if failed:
            raise RuntimeError(failed["error"])
        _run_set(conn, run_id, status="done", stage="done", finished=_now(), cost_usd=cost)
    except Exception as e:
        _run_set(conn, run_id, status="failed", stage="done", finished=_now(), error=str(e)[:500])
        raise
    return run_id


def retry_failed(run_id: int) -> int:
    """Re-run the stocks of a run that failed (network, lock, model outage)."""
    conn = db()
    st = get_settings(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT isin, symbol FROM picks WHERE run_id=? AND (error IS NOT NULL OR status='error')", (run_id,))]
    if rows:
        cost = _council_stage(conn, run_id, rows, st)
        _run_set(conn, run_id, cost_usd=(conn.execute("SELECT cost_usd FROM runs WHERE id=?", (run_id,)).fetchone()[0] or 0) + cost)
    return len(rows)


def run_custom(run_id: int, items: list[dict]) -> int:
    """The council on stocks picked by hand (e.g. from the Screener)."""
    conn = db()
    st = get_settings(conn)
    try:
        cost = _council_stage(conn, run_id, items, st)
        _run_set(conn, run_id, status="done", stage="done", finished=_now(), cost_usd=cost)
    except Exception as e:
        _run_set(conn, run_id, status="failed", stage="done", finished=_now(), error=str(e)[:500])
        raise
    return run_id


SCREEN_HITS = """
CREATE TABLE IF NOT EXISTS screen_hits (
    screen_id TEXT NOT NULL, day TEXT NOT NULL, isin TEXT NOT NULL, symbol TEXT, name TEXT,
    PRIMARY KEY (screen_id, day, isin)
);
"""


def run_saved_screens() -> dict:
    """Evening: run every saved screen marked 'daily' and keep its matches (no AI, no cost)."""
    from .universe import run_rules
    conn = db()
    ensure_schema(conn, "screen_hits", SCREEN_HITS)
    screens = [s for s in (get_settings(conn).get("screens") or []) if s.get("daily")]
    out = {}
    for s in screens:
        res = run_rules(s["rules"], conn)
        with _lock:
            conn.executemany("INSERT OR REPLACE INTO screen_hits VALUES (?,?,?,?,?)",
                             [(s["id"], res["day"], h["isin"], h.get("symbol"), h.get("name")) for h in res["hits"]])
            conn.commit()
        out[s["name"]] = len(res["hits"])
    return out


def saved_screen_history(conn, screen_id: str) -> dict:
    ensure_schema(conn, "screen_hits", SCREEN_HITS)
    days = [r[0] for r in conn.execute(
        "SELECT DISTINCT day FROM screen_hits WHERE screen_id=? ORDER BY day DESC LIMIT 2", (screen_id,))]
    if not days:
        return {}
    now = {r[0] for r in conn.execute("SELECT isin FROM screen_hits WHERE screen_id=? AND day=?", (screen_id, days[0]))}
    before = {r[0] for r in conn.execute("SELECT isin FROM screen_hits WHERE screen_id=? AND day=?", (screen_id, days[1]))} if len(days) > 1 else set()
    return {"day": days[0], "count": len(now), "new": sorted(now - before) if before else []}


ORDERS = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, run_id INTEGER, isin TEXT, symbol TEXT, name TEXT,
    side TEXT NOT NULL, account TEXT, lines TEXT NOT NULL, subject TEXT
);
"""


def orders_db():
    conn = db()
    ensure_schema(conn, "orders", ORDERS)
    return conn


def log_order(run_id, isin, symbol, name, side, account, lines, subject) -> int:
    """Remember an order Dad prepared (we can't know whether he pressed Send in Gmail)."""
    conn = orders_db()
    with _lock:
        cur = conn.execute("INSERT INTO orders(created, run_id, isin, symbol, name, side, account, lines, subject) "
                           "VALUES (?,?,?,?,?,?,?,?,?)",
                           (_now(), run_id, isin, symbol, name, side, account, json.dumps(lines), subject))
        conn.commit()
    return cur.lastrowid
