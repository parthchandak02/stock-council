"""Settings Dad can edit on the site: screen filters, the prompt, and which models sit on the council."""
from __future__ import annotations

import json

from .config import DEFAULT_FILTERS
from .council import ADDED_V2, COUNCIL, DEFAULT_PROMPT
from .store import ensure_schema

from .config import IS_US, MARKET

DEFAULT_SCHEDULE = {"enabled": True, "time": MARKET["default_time"], "days": [0, 1, 2, 3, 4], "max_stocks": 20,
                    "screen": "preset:volume-shock"}  # Mon=0, market time; screen = which Screener screen runs
DEFAULT_EMAIL = {"enabled": False, "to": [], "cc": []}
DEFAULT_WHATSAPP = {"enabled": not IS_US}   # India: Dad's group. US: site only (for now)
DEFAULT_TELEMETRY = {"show_costs": True}   # show what each AI call cost, on every page

SCHEMA = "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated TEXT)"


def _council(rows: dict) -> tuple[list[dict], list[dict], str]:
    """(every member incl. switched-off ones, the members who vote, default thinking level)."""
    thinking = rows.get("thinking") or "medium"
    saved = rows.get("models") or [dict(m) for m in COUNCIL]
    if rows.get("council_version", 1) < 2:      # saved before Mistral and GLM joined: add them once
        have = {m["model"] for m in saved}
        saved = saved + [dict(m) for m in ADDED_V2 if m["model"] not in have]
    full = [{"name": m["name"], "model": m["model"], "effort": m.get("effort") or "default",
             "enabled": m.get("enabled", True)} for m in saved]
    voting = [{"name": m["name"], "model": m["model"], "effort": thinking if m["effort"] == "default" else m["effort"]}
              for m in full if m["enabled"]]
    return full, voting or [dict(m) for m in COUNCIL], thinking


def get_settings(conn) -> dict:
    ensure_schema(conn, "settings", SCHEMA)
    rows = {r["key"]: json.loads(r["value"]) for r in conn.execute("SELECT key, value FROM settings")}
    council_all, voting, thinking = _council(rows)
    return {
        "filters": {**DEFAULT_FILTERS, **rows.get("filters", {})},
        "prompt": rows.get("prompt") or DEFAULT_PROMPT,
        "models": voting,                 # the members who vote, each with its thinking level
        "council_all": council_all,       # for Settings: every member, including ones switched off
        "thinking": thinking,
        "screens": rows.get("screens") or [],
        # Broker orders by email (values live in the database, not in this public repo)
        "broker_to": rows.get("broker_to") or "",
        "accounts": rows.get("accounts") or [],
        "gmail_account": rows.get("gmail_account") or "",
        # Evening run and email (editable in Settings; the server checks every 15 minutes)
        "schedule": {**DEFAULT_SCHEDULE, **(rows.get("schedule") or {})},
        "email": {**DEFAULT_EMAIL, **(rows.get("email") or {})},
        "whatsapp": {**DEFAULT_WHATSAPP, **(rows.get("whatsapp") or {})},
        "telemetry": {**DEFAULT_TELEMETRY, **(rows.get("telemetry") or {})},
        "screener_state": rows.get("screener_state") or {},   # last screen used + each screen's edited rules
    }


def save_setting(conn, key: str, value) -> None:
    ensure_schema(conn, "settings", SCHEMA)
    conn.execute("INSERT OR REPLACE INTO settings VALUES (?,?,datetime('now'))", (key, json.dumps(value)))
    conn.commit()


def evening_screen(st: dict) -> dict:
    """The Screener screen the evening run uses, as it currently reads in the Screener (edits included).

    "combo:a,b,c" (Dec 2026, Parth: stack Dad's screens, as long as at least one stock comes out) = several
    screens that must all pass, in priority order. "stack" lists them; the evening run drops the last ones while
    the stack finds nothing (daily.stacked_funnel). "rules" is every screen's rules together."""
    key = (st.get("schedule") or {}).get("screen") or "preset:volume-shock"
    if key.startswith("combo:"):
        stack = [_one_screen(st, k) for k in key[6:].split(",") if k]
        if stack:
            return {"key": key, "name": " + ".join(x["name"] for x in stack), "stack": stack,
                    "rules": [r for x in stack for r in x["rules"]], "edited": any(x["edited"] for x in stack),
                    "link": "screens=" + ",".join(x["key"].partition(":")[2] if x["key"].startswith("preset:") else x["key"] for x in stack)}
        key = "preset:volume-shock"
    return _one_screen(st, key)


def _one_screen(st: dict, key: str) -> dict:
    from .universe import PRESETS
    kind, _, ident = key.partition(":")
    base = None
    if kind == "s":
        base = next((x for x in st.get("screens") or [] if x["id"] == ident), None)
    if base is None:
        key = key if kind == "preset" and any(p["id"] == ident for p in PRESETS) else "preset:" + PRESETS[0]["id"]
        base = next(p for p in PRESETS if "preset:" + p["id"] == key)
    edits = (st.get("screener_state") or {}).get("edits") or {}
    return {"key": key, "name": base["name"], "rules": edits[key] if key in edits else base["rules"], "edited": key in edits,
            "link": ("preset=" + key[7:]) if key.startswith("preset:") else ("s=" + key[2:])}
