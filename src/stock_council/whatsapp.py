"""Evening WhatsApp message through Hermes.

The app writes the text to a local socket; a small Hermes-side script sends it to one fixed group
("Invest · Stock & ETF Screen"). The app cannot choose the recipient.
"""
from __future__ import annotations

import os
import socket
from datetime import date

from .config import MARKET
from .council import call_label

SOCKET = os.environ.get("SC_WHATSAPP_SOCKET", "/run/stock-council-hermes.sock")
EMOJI = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡", "NO CONSENSUS": "⚪"}
WORD = {"BUY": "BUY", "SELL": "SELL", "HOLD": "HOLD", "NO CONSENSUS": "SPLIT"}


def stack_lines(fn: dict) -> list[str]:
    """A stacked evening screen (several screens together, Dec 2026): which screens every stock passed, and which
    were left out tonight because no stock passed them too."""
    if not fn.get("stack"):
        return []
    used = [x["name"] for x in fn["stack"] if x["key"] in (fn.get("applied") or [])]
    out = [f"Passed all {len(used)}: " + ", ".join(used) if len(used) > 1 else f"Passed: {used[0]}" if used else ""]
    if fn.get("skipped"):
        out.append("Left out tonight (no stock passed them too): " + ", ".join(fn["skipped"]))
    return [x for x in out if x]


def order_lines(fn: dict) -> list[str]:
    """How the list is ordered (India: by trend, 2 Jan 2027) and, in the US, the watchlist warning."""
    out = []
    mk = fn.get("market") or {}
    if MARKET["code"] == "us" and mk.get("below"):
        out.append(f"👀 Watchlist, not buys: {mk.get('index') or 'S&P 500'} is {-mk['vs']:.1f}% below its 200-day average")
    if fn.get("order") == "trend":
        out.append("Strongest 6-month trend first")
    return out


def build_message(run: dict, picks: list[dict], site: str = "") -> str:
    from .web.view import nice_name
    day = date.fromisoformat(run["day"]).strftime("%a %-d %b")
    fn = run.get("funnel") or {}
    lines = [f"*Sabha* · {day}" + (f" · {fn['new']} new, {fn['carried']} still on the list" if fn.get("carried") else ""),
             (f"{len(picks)} stock{'s' if len(picks) != 1 else ''} from \"{fn['screen']}\" ({fn.get('matches', '?')} of {fn.get('companies') or 0:,} companies match)" if fn.get('screen') else f"{len(picks)} stock{'s' if len(picks) != 1 else ''} passed ({run.get('spikes') or fn.get('spikes') or '?'} volume spikes)"),
             *stack_lines(fn), *order_lines(fn), ""]
    for p in picks:
        v = p.get("verdict") or {}
        call = v.get("call") or ("ERROR" if p.get("error") else "-")
        name = nice_name(p.get("name") or p.get("symbol"))[:28]
        price = f"{MARKET['cur']}{p['price']:,.0f}" if p.get("price") else ""
        if p.get("error") or not v:
            lines.append(f"⚠️ {name} {price} · analysis failed")
        else:
            word = call_label(v).upper() if call in WORD else call
            since = ""
            if p.get("carried_day"):
                since = " · since " + date.fromisoformat(p["carried_day"]).strftime("%a")
            if call == "NO CONSENSUS":   # Dec 2026: split votes did worst of all calls; tell Dad to skip them
                lines.append(f"⚪ {name} {price} · SKIP (models split) · {v.get('avg_score', '-')}{since}")
            else:
                lines.append(f"{EMOJI.get(call, '⚪')} {name} {price} · {word} {v.get('agree', 0)}/{v.get('voters', 0)} · {v.get('avg_score', '-')}{since}")
    if not picks:
        lines.append("No stock passed every filter today.")
    if site:
        lines += ["", f"{site}/run/{run['id']}"]
    return "\n".join(lines)


def send(text: str, timeout: float = 45) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(SOCKET)
        s.sendall(text.encode("utf-8")[:3500])
        s.shutdown(socket.SHUT_WR)
        reply = s.recv(200).decode("utf-8", "replace").strip()
    if reply != "ok":
        raise RuntimeError(f"WhatsApp send failed: {reply or 'no reply'}")
