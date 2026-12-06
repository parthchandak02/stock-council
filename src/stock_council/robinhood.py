"""Robinhood orders for the US site (Parth's account), 6 Dec 2026.

Flow on a US stock page: Preview (read-only: quote, buying power, position, checks) -> Place, which needs the
typed confirm phrase ("BUY 10 AAPL") and, when live, the order PIN. Every order is logged in `rh_orders`.

Safety, in order:
- Dry run is the default (setting `robinhood.live` false): Place does every check and logs the exact order it
  would send, but never posts it. Live needs a PIN, which Settings asks for when switching live on.
- Daily cap on the dollar value of live orders placed from the site (default $1,000, US Eastern day).
- Five wrong PINs switch live off and lock it; `stock-council robinhood unlock` on the VPS clears that.
- The order POST is sent once (no retries) with a fresh ref_id, so a network hiccup can't double an order.

Robinhood has no official stock-trading API. This uses pyhood (unofficial, the website's private API) with its
own login, kept at DATA_DIR/robinhood/session.json (0600, separate from Parth's ~/.pyhood scripts because refresh
tokens rotate). Logging in runs in a child process (pyhood's login timeout needs the main thread) and usually
asks for approval in the Robinhood app. The refresh token is renewed before the day-long access token runs out.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import DATA_DIR

API = "https://api.robinhood.com"
DIR = DATA_DIR / "robinhood"
SESSION = DIR / "session.json"
LOGIN_STATE = DIR / "login.json"
DEFAULTS = {"live": False, "cap": 1000.0, "pin": "", "fails": 0, "locked": False}
MAX_PIN_FAILS = 5
ET = ZoneInfo("America/New_York")


class RHError(Exception):
    """A problem to show the person as is."""


class NotLoggedIn(RHError):
    pass


def _dir():
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DIR, 0o700)
    except OSError:
        pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- settings (stored in the market's settings table) ----------

def get_conf(conn) -> dict:
    from .settings import SCHEMA
    from .store import ensure_schema
    ensure_schema(conn, "settings", SCHEMA)
    r = conn.execute("SELECT value FROM settings WHERE key='robinhood'").fetchone()
    return {**DEFAULTS, **(json.loads(r[0]) if r else {})}


def save_conf(conn, conf: dict) -> None:
    from .settings import save_setting
    save_setting(conn, "robinhood", {k: conf.get(k, v) for k, v in DEFAULTS.items()})


def hash_pin(pin: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return f"scrypt${salt}${h}"


def _pin_ok(stored: str, pin: str) -> bool:
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    got = hashlib.scrypt((pin or "").encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return hmac.compare_digest(got, h)


def check_pin(conn, pin: str) -> None:
    """Raise RHError unless the PIN is right. Counts failures; too many switch live off and lock it."""
    conf = get_conf(conn)
    if conf["locked"]:
        raise RHError("Live orders are locked after too many wrong PINs. Unlock on the server: stock-council robinhood unlock")
    if not conf["pin"]:
        raise RHError("Set an order PIN in Settings first.")
    if _pin_ok(conf["pin"], pin):
        if conf["fails"]:
            conf["fails"] = 0
            save_conf(conn, conf)
        return
    conf["fails"] += 1
    if conf["fails"] >= MAX_PIN_FAILS:
        conf.update(locked=True, live=False)
    save_conf(conn, conf)
    left = MAX_PIN_FAILS - conf["fails"]
    raise RHError("Wrong PIN." + (f" {left} tries left." if left > 0 else " Live orders are now off and locked."))


def set_pin(conn, new: str, old: str = "") -> None:
    new = (new or "").strip()
    if not (new.isdigit() and 4 <= len(new) <= 12):
        raise RHError("The PIN must be 4 to 12 digits.")
    conf = get_conf(conn)
    if conf["pin"]:
        check_pin(conn, old)
        conf = get_conf(conn)
    conf["pin"] = hash_pin(new)
    save_conf(conn, conf)


def set_live(conn, on: bool, pin: str = "") -> None:
    conf = get_conf(conn)
    if on:
        check_pin(conn, pin)
        conf = get_conf(conn)
    conf["live"] = bool(on)
    save_conf(conn, conf)


def set_cap(conn, cap) -> None:
    try:
        cap = float(cap)
    except (TypeError, ValueError):
        raise RHError("The daily limit must be a number.")
    if not math.isfinite(cap) or cap < 0:
        raise RHError("The daily limit must be 0 or more.")
    conf = get_conf(conn)
    conf["cap"] = round(cap, 2)
    save_conf(conn, conf)


# ---------- the order log ----------

ORDERS = """
CREATE TABLE IF NOT EXISTS rh_orders (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, et_day TEXT NOT NULL, isin TEXT, symbol TEXT NOT NULL,
    side TEXT NOT NULL, kind TEXT NOT NULL, qty TEXT NOT NULL, price REAL, tif TEXT, est_value REAL,
    dry INTEGER NOT NULL, rh_id TEXT, state TEXT, filled_qty TEXT, avg_price REAL, detail TEXT, payload TEXT,
    updated TEXT
);
"""


def orders_db(conn):
    from .store import ensure_schema
    ensure_schema(conn, "rh_orders", ORDERS)
    return conn


def list_orders(conn, symbol: str | None = None, limit: int = 30) -> list[dict]:
    orders_db(conn)
    q = "SELECT * FROM rh_orders" + (" WHERE symbol=?" if symbol else "") + " ORDER BY id DESC LIMIT ?"
    return [dict(r) for r in conn.execute(q, (symbol.upper(), limit) if symbol else (limit,)).fetchall()]


def _log(conn, **o) -> int:
    orders_db(conn)
    o.setdefault("created", _now())
    o["et_day"] = datetime.now(ET).date().isoformat()
    cols = ",".join(o)
    cur = conn.execute(f"INSERT INTO rh_orders({cols}) VALUES ({','.join('?' * len(o))})", tuple(o.values()))
    conn.commit()
    return cur.lastrowid


def spent_today(conn) -> float:
    orders_db(conn)
    r = conn.execute("SELECT COALESCE(SUM(est_value),0) FROM rh_orders WHERE dry=0 AND et_day=? "
                     "AND COALESCE(state,'') NOT IN ('rejected','failed','error')",
                     (datetime.now(ET).date().isoformat(),)).fetchone()
    return float(r[0] or 0)


# ---------- Robinhood session ----------

_sess = {"s": None, "at": 0.0}
_sess_lock = threading.Lock()


def _store():
    from pyhood.auth import TokenStore
    _dir()
    return TokenStore(SESSION)


def _secure():
    try:
        os.chmod(SESSION, 0o600)
    except OSError:
        pass


def session():
    """A logged-in pyhood Session, refreshed when the access token is old. Raises NotLoggedIn."""
    from pyhood.auth import refresh
    from pyhood.http import Session
    with _sess_lock:
        if _sess["s"] is not None and time.time() - _sess["at"] < 300:
            return _sess["s"]
        cached = _store().load()
        if not cached:
            raise NotLoggedIn("Not logged in to Robinhood.")
        s = None
        if time.time() - float(cached.get("saved_at") or 0) < 20 * 3600:
            s = Session()
            s.set_auth(cached["token_type"], cached["access_token"])
            try:
                s.get(f"{API}/accounts/")
            except Exception:
                s = None
        if s is None:
            try:
                s = refresh(token_path=SESSION, timeout=30)
                _secure()
            except Exception as e:
                _sess["s"] = None
                raise NotLoggedIn("Robinhood login expired. Log in again.") from e
        _sess.update(s=s, at=time.time())
        return s


def keepalive() -> None:
    """Renew the refresh token before the access token runs out (called every few minutes by the web app)."""
    cached = _store().load() if SESSION.exists() else None
    if cached and time.time() - float(cached.get("saved_at") or 0) > 18 * 3600:
        with _sess_lock:
            _sess["s"] = None
        try:
            session()
        except NotLoggedIn:
            pass


def status() -> dict:
    """What the page shows: logged in or not, and how a login in progress is going."""
    out = {"logged_in": False, "login": None}
    if LOGIN_STATE.exists():
        try:
            out["login"] = json.loads(LOGIN_STATE.read_text())
        except (OSError, ValueError):
            pass
    if out["login"] and out["login"].get("state") == "waiting":
        return out
    try:
        session()
        out["logged_in"] = True
    except NotLoggedIn as e:
        out["why"] = str(e)
    except Exception as e:
        out["why"] = f"Couldn't reach Robinhood ({type(e).__name__})."
    return out


def start_login(username: str, password: str, mfa: str = "") -> None:
    """Log in in a child process; the page polls status(). The password goes over stdin and is never stored."""
    if not username or not password:
        raise RHError("Enter your Robinhood email and password.")
    _dir()
    LOGIN_STATE.write_text(json.dumps({"state": "waiting", "at": _now()}))
    p = subprocess.Popen([sys.executable, "-m", "stock_council.robinhood", "login"], stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=os.environ.copy())
    p.stdin.write(json.dumps({"username": username, "password": password, "mfa": mfa}).encode())
    p.stdin.close()
    with _sess_lock:
        _sess["s"] = None
    threading.Thread(target=p.wait, daemon=True).start()   # reap it


def _login_child() -> None:
    import pyhood
    from pyhood.exceptions import MFARequiredError
    d = json.loads(sys.stdin.read() or "{}")

    def say(state, msg=""):
        LOGIN_STATE.write_text(json.dumps({"state": state, "msg": msg, "at": _now()}))
    try:
        if SESSION.exists():       # a fresh login: don't let an old cached token short-circuit it
            old = json.loads(SESSION.read_text())
            SESSION.write_text(json.dumps({"device_token": old.get("device_token", "")}))
        pyhood.login(username=d.get("username"), password=d.get("password"), mfa_code=d.get("mfa") or None,
                     timeout=170, token_path=SESSION)
        _secure()
        say("ok", "Logged in.")
    except MFARequiredError:
        say("need_code", "Robinhood sent you a code. Enter it and log in again.")
    except Exception as e:
        msg = str(e) or type(e).__name__
        if "timed out" in msg.lower() or "approval" in msg.lower():
            msg = "No approval came from the Robinhood app in time. Try again and tap Approve."
        say("failed", msg[:200])


def logout() -> None:
    with _sess_lock:
        _sess["s"] = None
    for f in (SESSION, LOGIN_STATE):
        try:
            f.unlink()
        except FileNotFoundError:
            pass


# ---------- preview and place ----------

def _num(x) -> float | None:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def tick(price: float) -> float:
    """Robinhood's price steps: cents at $1 and up, 4 decimals below."""
    return round(price, 2) if price >= 1 else round(price, 4)


def normalize(d: dict) -> dict:
    """Clean what the form sent into an order, or raise RHError naming the problem."""
    side = (d.get("side") or "").lower()
    kind = (d.get("kind") or "limit").lower()
    sym = (d.get("symbol") or "").strip().upper()
    if side not in ("buy", "sell"):
        raise RHError("Choose buy or sell.")
    if kind not in ("limit", "market"):
        raise RHError("Choose a limit or market order.")
    if not sym or not sym.replace(".", "").replace("-", "").isalnum() or len(sym) > 10:
        raise RHError("Unknown symbol.")
    qty = _num(d.get("qty"))
    if not qty or qty <= 0:
        raise RHError("Enter how many shares.")
    if kind == "limit" and qty != int(qty):
        raise RHError("Limit orders take whole shares. Use a market order for part of a share.")
    qty = int(qty) if qty == int(qty) else round(qty, 6)
    price = None
    if kind == "limit":
        price = _num(d.get("price"))
        if not price or price <= 0:
            raise RHError("Enter a limit price.")
        price = tick(price)
    tif = (d.get("tif") or ("gtc" if kind == "limit" else "gfd")).lower()
    if tif not in ("gtc", "gfd") or (kind == "market" and tif != "gfd"):
        tif = "gfd" if kind == "market" else "gtc"
    return {"symbol": sym, "side": side, "kind": kind, "qty": qty, "price": price, "tif": tif,
            "isin": (d.get("isin") or "")[:20]}


def phrase(o: dict) -> str:
    return f"{o['side'].upper()} {o['qty']:g} {o['symbol']}" if isinstance(o["qty"], float) else f"{o['side'].upper()} {o['qty']} {o['symbol']}"


def preview(conn, d: dict, s=None) -> dict:
    """Everything Robinhood says about this order before it is placed. Read-only."""
    o = normalize(d)
    s = s or session()
    insts = s.get(f"{API}/instruments/", params={"symbol": o["symbol"]}).get("results") or []
    inst = next((i for i in insts if i.get("symbol") == o["symbol"]), insts[0] if insts else None)
    if not inst:
        raise RHError(f"Robinhood doesn't list {o['symbol']}.")
    q = s.get(f"{API}/quotes/{o['symbol']}/")
    bid, ask, last = _num(q.get("bid_price")), _num(q.get("ask_price")), _num(q.get("last_trade_price"))
    accts = s.get(f"{API}/accounts/").get("results") or []
    if not accts:
        raise RHError("No Robinhood account found.")
    acct = accts[0]
    bp = _num(acct.get("buying_power")) or 0.0
    pos = [p for p in s.get_paginated(f"{API}/positions/", params={"nonzero": "true"}) if p.get("instrument") == inst["url"]]
    held = _num(pos[0]["quantity"]) if pos else 0.0
    held_for_sells = _num(pos[0].get("shares_held_for_sells")) if pos else 0.0
    avail = max(0.0, (held or 0) - (held_for_sells or 0))
    ref = (ask if o["side"] == "buy" else bid) or last or 0.0
    est_price = o["price"] if o["kind"] == "limit" else ref
    est = round(o["qty"] * (est_price or 0), 2)
    conf = get_conf(conn)
    used = spent_today(conn)
    problems, warnings = [], []
    if not inst.get("tradeable", True) or inst.get("state") not in (None, "active"):
        problems.append(f"{o['symbol']} can't be traded on Robinhood right now.")
    if o["kind"] == "market" and not ref:
        problems.append("No live quote, so a market order isn't safe. Use a limit order.")
    if o["side"] == "sell" and o["qty"] > avail + 1e-9:
        problems.append(f"You can sell at most {avail:g} shares (you hold {held or 0:g}"
                        + (f", {held_for_sells:g} already in open sell orders" if held_for_sells else "") + ").")
    if o["side"] == "buy" and est > bp:
        problems.append(f"Costs about ${est:,.2f} but buying power is ${bp:,.2f}.")
    if conf["live"] and est + used > conf["cap"]:
        problems.append(f"Over today's limit: ${used:,.2f} already placed + ${est:,.2f} is more than ${conf['cap']:,.2f}. "
                        "Raise it in Settings if you mean it.")
    if o["kind"] == "limit" and last:
        off = (o["price"] - last) / last
        if (o["side"] == "buy" and off > 0.03) or (o["side"] == "sell" and off < -0.03):
            warnings.append(f"Your limit is {abs(off):.0%} {'above' if off > 0 else 'below'} the last price ${last:,.2f}, "
                            "so it will likely fill at once.")
        elif abs(off) > 0.25:
            warnings.append(f"Your limit is {abs(off):.0%} away from the last price ${last:,.2f}.")
    if o["kind"] == "market":
        warnings.append("A market order fills at whatever the price is when it runs. Outside market hours it waits for the open.")
    return {"order": o, "phrase": phrase(o), "name": inst.get("simple_name") or inst.get("name") or o["symbol"],
            "bid": bid, "ask": ask, "last": last, "buying_power": bp, "held": held or 0.0, "available": avail,
            "est_value": est, "live": bool(conf["live"]), "cap": conf["cap"], "used_today": used,
            "problems": problems, "warnings": warnings, "_inst": inst["url"], "_acct": acct["url"]}


def payload(p: dict) -> dict:
    """The exact JSON sent to Robinhood (same shape as the website's order form)."""
    o = p["order"]
    body = {"account": p["_acct"], "instrument": p["_inst"], "symbol": o["symbol"], "side": o["side"],
            "quantity": str(o["qty"]), "time_in_force": o["tif"], "trigger": "immediate",
            "market_hours": "regular_hours", "extended_hours": False, "order_form_version": 7,
            "position_effect": "open" if o["side"] == "buy" else "close", "ref_id": str(uuid.uuid4())}
    if o["kind"] == "limit":
        body.update(type="limit", price=f"{o['price']}")
    else:
        body.update(type="market", bid_price=f"{p['bid'] or 0}", ask_price=f"{p['ask'] or 0}",
                    bid_ask_timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        if o["side"] == "buy":   # Robinhood collars market buys; send the collar the website sends
            body.update(price=f"{tick((p['ask'] or p['last']) * 1.05)}", preset_percent_limit="0.05")
    return body


def _post_once(s, url: str, body: dict) -> tuple[int, dict]:
    """One POST, no retries (pyhood's own post retries, which could double an order)."""
    raw = s._session
    r = raw.post(url, json=body, timeout=20, headers={
        "Content-Type": "application/json", "Origin": "https://robinhood.com", "Referer": "https://robinhood.com/"})
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"detail": (r.text or "")[:300]}


def place(conn, d: dict, confirm: str, pin: str = "", s=None) -> dict:
    """Check everything again, then log the order (dry run) or send it (live)."""
    p = preview(conn, d, s)
    o = p["order"]
    if p["problems"]:
        raise RHError(p["problems"][0])
    if " ".join((confirm or "").upper().split()) != p["phrase"]:
        raise RHError(f"Type {p['phrase']} exactly to confirm.")
    live = p["live"]
    if live:
        check_pin(conn, pin)
    body = payload(p)
    row = {"isin": o["isin"], "symbol": o["symbol"], "side": o["side"], "kind": o["kind"], "qty": str(o["qty"]),
           "price": o["price"], "tif": o["tif"], "est_value": p["est_value"], "payload": json.dumps(body)}
    if not live:
        oid = _log(conn, **row, dry=1, state="dry run", detail="Dry run: checked and logged, not sent to Robinhood.")
        return {"id": oid, "dry": True, "state": "dry run", "phrase": p["phrase"], "payload": body}
    s = s or session()
    try:
        code, data = _post_once(s, f"{API}/orders/", body)
    except Exception as e:   # unknown outcome: log it so the status check can find it by ref_id later
        oid = _log(conn, **row, dry=0, state="unknown", detail=f"No answer from Robinhood ({type(e).__name__}). Check the app before trying again.")
        raise RHError("No answer from Robinhood. Check the Robinhood app before trying again.") from e
    if code >= 400 or not data.get("id"):
        why = data.get("detail") or "; ".join(f"{k}: {v}" for k, v in data.items() if isinstance(v, (str, list)))[:300] or f"HTTP {code}"
        oid = _log(conn, **row, dry=0, state="rejected", detail=str(why))
        raise RHError(f"Robinhood said no: {why}")
    oid = _log(conn, **row, dry=0, rh_id=data["id"], state=data.get("state"), filled_qty=data.get("cumulative_quantity"),
               avg_price=_num(data.get("average_price")), updated=_now())
    return {"id": oid, "dry": False, "state": data.get("state"), "rh_id": data["id"], "phrase": p["phrase"]}


def _row(conn, oid: int) -> dict:
    orders_db(conn)
    r = conn.execute("SELECT * FROM rh_orders WHERE id=?", (oid,)).fetchone()
    if not r:
        raise RHError("No such order.")
    return dict(r)


def refresh_order(conn, oid: int, s=None) -> dict:
    r = _row(conn, oid)
    if r["dry"] or not r["rh_id"]:
        return r
    s = s or session()
    d = s.get(f"{API}/orders/{r['rh_id']}/")
    conn.execute("UPDATE rh_orders SET state=?, filled_qty=?, avg_price=?, updated=? WHERE id=?",
                 (d.get("state"), d.get("cumulative_quantity"), _num(d.get("average_price")), _now(), oid))
    conn.commit()
    return _row(conn, oid)


def cancel_order(conn, oid: int, s=None) -> dict:
    r = _row(conn, oid)
    if r["dry"]:   # a dry run was never sent: removing it just drops it from the log
        conn.execute("DELETE FROM rh_orders WHERE id=? AND dry=1", (oid,))
        conn.commit()
        return {**r, "state": "removed"}
    if not r["rh_id"]:
        raise RHError("This order never reached Robinhood.")
    s = s or session()
    code, d = _post_once(s, f"{API}/orders/{r['rh_id']}/cancel/", {})
    if code >= 400:
        raise RHError(f"Robinhood wouldn't cancel it: {d.get('detail') or code}")
    return refresh_order(conn, oid, s)


def public(p: dict) -> dict:
    """A preview without the internal URLs, for the page."""
    return {k: v for k, v in p.items() if not k.startswith("_")}


if __name__ == "__main__" and sys.argv[1:] == ["login"]:
    _login_child()
