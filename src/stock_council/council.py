"""The council: one shared news digest per stock, then every model judges the same fact sheet.

All calls go through OpenRouter (key in OPENROUTER_API_KEY). Votes are counted in code.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import os
import re
import time
from collections import Counter

import httpx

from .telemetry import log_call

log = logging.getLogger(__name__)

URL = "https://openrouter.ai/api/v1/chat/completions"

COUNCIL = [
    {"name": "Gemini", "model": "google/gemini-3.8-flash"},
    {"name": "Claude", "model": "anthropic/claude-haiku-5.5"},
    {"name": "ChatGPT", "model": "openai/gpt-6-luna"},
    {"name": "DeepSeek", "model": "deepseek/deepseek-v4.1-flash"},
    {"name": "Llama", "model": "meta-llama/llama-4-maverick"},
    {"name": "Qwen", "model": "qwen/qwen3.8-flash"},
    {"name": "Grok", "model": "x-ai/grok-4.7"},
    {"name": "Mistral", "model": "mistralai/mistral-large-4-0", "effort": "low"},
    {"name": "GLM", "model": "z-ai/glm-5.3"},
]
ADDED_V2 = COUNCIL[-2:]          # added Nov 2026; merged once into councils saved before then
EFFORTS = ["off", "low", "medium", "high"]   # how hard each model thinks before answering
NEWS_MODEL = "deepseek/deepseek-v4.1-flash"
NEWS_ENGINE = "parallel"
# The skeptic (Nov 2026): before the vote, one model writes the strongest case AGAINST the stock, and every
# voter reads it. All nine read the same sheet and news, so without it they tend to agree (22 of 22 buys
# were "Stepwise Buy" in the first week). It does not vote.
SKEPTIC_MODEL = "anthropic/claude-haiku-5.5"

# Dad's prompt (his words, Nov 2026). Editable later from the site's settings page.
DEFAULT_PROMPT = """Answer in max 12 lines, pointwise and short, and analyze thoroughly based on the following institutional criteria:
1. Cash Flow Quality of last 3 years: Operating cash flow as a % of (Net Profit + Depreciation) and Free Cash Flow (FCF) generation.
2. Working Capital & Solvency: Working capital cycle days, and whether the Debt-to-Equity ratio is coming down, stable, or rising.
3. Shareholding & Governance: Promoter, FII, DII, and retail stake direction (up/down) with explicit check on promoter pledged shares percentage.
4. Technical Analysis & Volume: Determine if the stock is in an accumulation or distribution zone, and check for any sudden volume spikes following a long consolidation phase.
5. Business Outlook & Moat: Future demand growth for products/services, 3-year sales CAGR, and industry market-share positioning.
6. Valuation & Efficiency Ratios: TTM P/E, P/B, PEG ratio, ROE, ROCE, ROA, and asset turnover.
7. Technological & AI Impact: Assess how automation, digitization, or AI affects this company's operational efficiency.
8. Final Score: Give a final result in the form of marks out of 10.
9. Actionable Recommendation: Suggest Buy / Sell / Hold / Stepwise Buy / Stepwise Sell with risk parameters."""

from .config import IS_US

if IS_US:
    DEFAULT_PROMPT = DEFAULT_PROMPT.replace(
        "3. Shareholding & Governance: Promoter, FII, DII, and retail stake direction (up/down) with explicit check on promoter pledged shares percentage.",
        "3. Ownership & Governance: insider and institutional ownership, insider buying or selling in the last 90 days (SEC Form 4), short interest, and any red flags in recent 8-K filings.")

SYSTEM = """You are one member of an investment council analysing a {where} listed company for a long-time private investor.
You receive a FACT SHEET computed from official NSE/BSE data and company filings, and a NEWS DIGEST.
Rules:
- Treat every number in the fact sheet as correct. Do not replace it with figures from memory. If you need a number that is not there, say "not in data".
- Use your own knowledge only for business outlook, industry position, moat and technology impact.
- Be decisive and specific. {context}
Return ONLY a JSON object, no other text:
{"verdict": one of "Buy" | "Stepwise Buy" | "Hold" | "Stepwise Sell" | "Sell",
 "score": number from 0 to 10 (one decimal),
 "stop_loss": price in {cur} or null,
 "entry_zone": short text or null,
 "lines": [up to 12 short strings, one per point, following the investor's criteria],
 "key_risk": one short sentence,
 "trigger_to_change_view": one short sentence}"""

SYSTEM = SYSTEM.replace("a {where}", "a US" if IS_US else "an Indian").replace(
    "{context}", "US market context, $ and $ millions; SEC filings." if IS_US else "Indian context, ₹ and crore.").replace(
    "{cur}", "$" if IS_US else "₹")

# Funds (Dec 2026): an ETF has no profit, debt or promoters of its own, so it gets its own questions.
FUND_PROMPT = """Answer in max 10 lines, pointwise and short, and judge this ETF as a long-term holding:
1. What it holds: how closely the index and the largest holdings match the theme, and whether a few names dominate.
2. Cost: the yearly fee, and whether it is high for this kind of fund.
3. Size and trading: fund size and money traded a day; is it easy to buy and sell at a fair price?
4. Price against NAV, where given: is the buyer paying more than the holdings are worth?
5. Returns: 1, 3 and 5 years, and how far it is from its high.
6. Trend: price against the 50-day and 200-day averages.
7. Outlook for the theme over the next 3 to 5 years, and what could go wrong.
8. Final score: marks out of 10.
9. Recommendation: Buy / Sell / Hold / Stepwise Buy / Stepwise Sell with risk parameters."""

FUND_SYSTEM = SYSTEM.replace("a US listed company" if IS_US else "an Indian listed company",
                             "an ETF listed in " + ("the US" if IS_US else "India")).replace(
    "computed from official NSE/BSE data and company filings", "built from exchange prices and the fund's published data").replace(
    "industry position, moat and technology impact.",
    "the fund's theme. This is a fund: never ask for its P/E, ROE, debt or promoter holding, and never mark it down for not having them.")

VOTE_GROUP = {"buy": "BUY", "stepwise buy": "BUY", "hold": "HOLD", "stepwise sell": "SELL", "sell": "SELL"}
# How a result reads on the site and in WhatsApp. A buy where most of the buyers said "Stepwise Buy" is a
# cautious buy-in-parts, not a plain buy, and says so (Nov 2026: every evening buy so far was stepwise).
LABELS = ["Buy", "Buy in steps", "Hold", "Split", "Sell in steps", "Sell"]


def call_label(v: dict | None) -> str:
    v = v or {}
    steps = str(v.get("flavour") or "").lower().startswith("stepwise")
    return {"BUY": "Buy in steps" if steps else "Buy", "SELL": "Sell in steps" if steps else "Sell",
            "HOLD": "Hold", "NO CONSENSUS": "Split"}.get(v.get("call"), "–")


def _key() -> str:
    k = os.environ.get("OPENROUTER_API_KEY")
    path = os.environ.get("SC_OPENROUTER_KEY_FILE")
    if not k and path and os.path.exists(path):
        k = open(path).read().strip()
    if not k:
        raise RuntimeError("no OpenRouter key: set OPENROUTER_API_KEY or SC_OPENROUTER_KEY_FILE")
    return k


def _chat(model: str, messages: list[dict], *, json_mode=False, plugins=None, max_tokens=12000, timeout=300,
          purpose: str = "", ctx: dict | None = None, effort: str = "medium") -> dict:
    # Thinking models spend tokens before answering: room for both, and a medium thinking budget.
    reasoning = {"enabled": False} if effort == "off" else {"effort": effort if effort in EFFORTS else "medium", "exclude": True}
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.3,
            "reasoning": reasoning, "usage": {"include": True}}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if plugins:
        body["plugins"] = plugins
    headers = {"Authorization": f"Bearer {_key()}", "X-Title": "stock-council",
               "HTTP-Referer": "https://screen.parthchandak.info"}
    last = None
    t0 = time.time()
    for attempt in range(3):
        try:
            r = httpx.post(URL, json=body, headers=headers, timeout=timeout)
            if r.status_code == 200:
                data = r.json()
                if data.get("choices"):
                    log_call(model, purpose, ctx, data.get("usage"), time.time() - t0)
                    return data
                last = f"no choices: {str(data)[:300]}"
            else:
                last = f"HTTP {r.status_code}: {r.text[:300]}"
        except httpx.HTTPError as e:
            last = str(e)
        time.sleep(4 * (attempt + 1))
    log_call(model, purpose, ctx, None, time.time() - t0, error=last or "failed")
    raise RuntimeError(f"{model}: {last}")


def news_digest(name: str, symbol: str, ctx: dict | None = None, fund: bool = False) -> dict:
    where = f"(ticker {symbol}), a US listed company" if IS_US else f"(NSE: {symbol}), an Indian listed company"
    prompt = (f"Find the most important news from the last 6 months about {name} {where}: "
              "quarterly results, order wins, capacity expansion, management commentary, fund raising, promoter actions, "
              "regulatory issues, and any reason for unusual trading volume in the last week. "
              "Reply with up to 10 dated bullet points, newest first, each with its source site. Facts only, no opinion.")
    if fund:
        prompt = (f"Find the most important news from the last 6 months about the ETF {name} (ticker {symbol}, listed in "
                  f"{'the US' if IS_US else 'India'}) and the theme it invests in: money flowing in or out, fee or index changes, "
                  "results and outlook of its largest holdings, demand, regulation, and risks for the theme. "
                  "Reply with up to 10 dated bullet points, newest first, each with its source site. Facts only, no opinion.")
    cost, tokens = 0.0, [0, 0]
    # A thinking model can spend its whole budget thinking and return no text (ZTO, 26 Nov 2026):
    # light thinking first, then once more with thinking off, and say so if there is still nothing.
    for effort in ("low", "off"):
        data = _chat(NEWS_MODEL, [{"role": "user", "content": prompt}],
                     plugins=[{"id": "web", "engine": NEWS_ENGINE, "max_results": 8}], max_tokens=8000,
                     purpose="news", ctx=ctx, effort=effort)
        msg = data["choices"][0]["message"]
        u = data.get("usage") or {}
        cost += u.get("cost") or 0
        tokens = [tokens[0] + (u.get("prompt_tokens") or 0), tokens[1] + (u.get("completion_tokens") or 0)]
        text = (msg.get("content") or "").strip()
        if text:
            break
    sources = [a["url_citation"]["url"] for a in msg.get("annotations") or [] if a.get("type") == "url_citation"]
    return {"text": text or "The news search returned nothing for this company today; judge on the fact sheet alone.",
            "sources": sources, "cost": cost, "tokens": tokens, "empty": not text}


def _parse(text: str) -> dict:
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON in reply")
    d = json.loads(m.group(0))
    v = str(d.get("verdict", "")).strip()
    d["verdict"] = v.title() if v.lower() in VOTE_GROUP else v
    try:
        d["score"] = round(float(d.get("score")), 1)
    except (TypeError, ValueError):
        d["score"] = None
    d["lines"] = [re.sub(r"^\s*(\d+[.)]|[-*•])\s*", "", str(x)) for x in (d.get("lines") or [])][:12]
    return d


def skeptic(sheet_md: str, news: str, ctx: dict | None = None, fund: bool = False) -> dict:
    """The strongest honest case against buying, from the sheet and news only. Never fails the run."""
    prompt = ("You are the skeptic on an investment council. Your only job is to make the strongest honest case "
              "AGAINST buying this stock now, so the voters hear it before they decide.\n"
              "Use only the fact sheet and news below; every point must rest on a number or fact from them.\n"
              "Look hardest at: why volume jumped and whether it was real buying (delivery or off-exchange share), "
              "price falling on the volume, valuation against growth, debt and cash flow, owners selling, pledges, "
              "and anything in the news that could go wrong.\n"
              "Reply with 3 to 6 short bullet points, most serious first. No recommendation, no score, no case for.\n\n"
              f"=== FACT SHEET ===\n{sheet_md}\n\n=== NEWS DIGEST ===\n{news}")
    if fund:
        prompt = prompt.replace("this stock now", "this ETF now").replace(
            "why volume jumped and whether it was real buying (delivery or off-exchange share), "
            "price falling on the volume, valuation against growth, debt and cash flow, owners selling, pledges, ",
            "the fee, a few holdings dominating, small size or thin trading, price above NAV, buying after a big run, "
            "how closely it really follows the theme, ")
    t0 = time.time()
    try:
        data = _chat(SKEPTIC_MODEL, [{"role": "user", "content": prompt}], max_tokens=4000,
                     purpose="skeptic", ctx=ctx, effort="low")
        text = (data["choices"][0]["message"].get("content") or "").strip()
        u = data.get("usage") or {}
        return {"text": text, "model": SKEPTIC_MODEL, "cost": u.get("cost"), "seconds": round(time.time() - t0, 1)}
    except Exception as e:
        log.warning("skeptic failed: %s", e)
        return {"text": "", "model": SKEPTIC_MODEL, "error": str(e)[:300]}


def ask_member(member: dict, prompt: str, sheet_md: str, news: str, ctx: dict | None = None, against: str = "",
               fund: bool = False) -> dict:
    t0 = time.time()
    case = (f"\n\n=== THE CASE AGAINST (from the council's skeptic; deliberately one-sided. Weigh each point "
            f"against the fact sheet: accept what holds, reject what doesn't, and say which in your lines) ===\n{against}") if against else ""
    msgs = [{"role": "system", "content": FUND_SYSTEM if fund else SYSTEM},
            {"role": "user", "content": f"{prompt}\n\n=== FACT SHEET ===\n{sheet_md}\n\n=== NEWS DIGEST ===\n{news}{case}"}]
    out = {"name": member["name"], "model": member["model"], "effort": member.get("effort") or "medium"}
    try:
        effort = member.get("effort") or "medium"
        data = _chat(member["model"], msgs, json_mode=True, purpose=member["name"], ctx=ctx, effort=effort)
        content = data["choices"][0]["message"].get("content") or ""
        try:
            out.update(_parse(content))
        except (ValueError, json.JSONDecodeError):
            # one retry without JSON mode for models that ignore it
            data = _chat(member["model"], msgs, purpose=member["name"] + " (retry)", ctx=ctx, effort=effort)
            out.update(_parse(data["choices"][0]["message"].get("content") or ""))
        u = data.get("usage") or {}
        out["cost"] = u.get("cost")
        out["tokens"] = [u.get("prompt_tokens"), u.get("completion_tokens")]
    except Exception as e:
        out["error"] = str(e)[:300]
    out["seconds"] = round(time.time() - t0, 1)
    return out


def tally(opinions: list[dict]) -> dict:
    ok = [o for o in opinions if not o.get("error") and o.get("verdict")]
    groups = Counter(VOTE_GROUP.get(o["verdict"].lower(), "HOLD") for o in ok)
    scores = [o["score"] for o in ok if o.get("score") is not None]
    if not ok:
        return {"call": "NO DATA", "agree": 0, "voters": 0}
    (top, n), *rest = groups.most_common() + [(None, 0)]
    tie = rest and rest[0][1] == n
    majority = n > len(ok) / 2
    # flavour: did the BUY camp mostly say "Stepwise"?
    flavour = Counter(o["verdict"] for o in ok if VOTE_GROUP.get(o["verdict"].lower()) == top).most_common(1)
    return {
        "call": "NO CONSENSUS" if tie or not majority else top,
        "lean": top,
        "flavour": flavour[0][0] if flavour else None,
        "agree": n, "voters": len(ok), "votes": dict(groups),
        "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
        "min_score": min(scores) if scores else None, "max_score": max(scores) if scores else None,
        "stop_losses": sorted(o["stop_loss"] for o in ok if isinstance(o.get("stop_loss"), (int, float))),
    }


def run(sheet: dict, sheet_md: str, prompt: str = DEFAULT_PROMPT, members=COUNCIL,
        on_news=None, on_opinion=None, ctx: dict | None = None) -> dict:
    """All members answer at the same time; on_opinion(list_so_far) fires as each one lands."""
    ctx = {**(ctx or {}), "isin": (ctx or {}).get("isin") or sheet.get("isin"),
           "symbol": sheet.get("nse_symbol") or sheet.get("bse_symbol")}
    fund = sheet.get("kind") == "fund"
    if fund:
        prompt = FUND_PROMPT
    news = news_digest(sheet["name"], sheet.get("nse_symbol") or sheet.get("bse_symbol"), ctx=ctx, fund=fund)
    news["against"] = skeptic(sheet_md, news["text"], ctx=ctx, fund=fund)
    if on_news:
        on_news(news)
    slots: list[dict] = [{"name": m["name"], "model": m["model"], "pending": True} for m in members]
    with cf.ThreadPoolExecutor(max_workers=len(members)) as ex:
        futs = {ex.submit(ask_member, m, prompt, sheet_md, news["text"], ctx, news["against"].get("text") or "", fund): i
                for i, m in enumerate(members)}
        for fut in cf.as_completed(futs):
            slots[futs[fut]] = fut.result()
            if on_opinion:
                on_opinion(list(slots))
    opinions = slots
    costs = [o.get("cost") or 0 for o in opinions] + [news.get("cost") or 0, news["against"].get("cost") or 0]
    return {"news": news, "opinions": opinions, "verdict": tally(opinions),
            "cost_usd": round(sum(costs), 4), "prompt": prompt}


def catalogue() -> list[dict]:
    """OpenRouter's model list (public, no key), for picking council members in Settings. Cached a day."""
    from .store import cache_get, cache_put, connect
    conn = connect()
    hit = cache_get(conn, "openrouter:models", max_age_days=1)
    if hit:
        return hit
    try:
        data = httpx.get("https://openrouter.ai/api/v1/models", timeout=30).json()["data"]
    except Exception:
        return cache_get(conn, "openrouter:models", max_age_days=10_000) or []
    out = []
    for m in data:
        p = m.get("pricing") or {}
        try:
            pin, pout = float(p.get("prompt") or 0) * 1e6, float(p.get("completion") or 0) * 1e6
        except ValueError:
            continue
        sp = m.get("supported_parameters") or []
        if pin < 0 or ":free" in m["id"] or "text" not in (m.get("architecture") or {}).get("output_modalities", ["text"]):
            continue
        # a council answer is ~2,500 tokens in and ~1,500 out (thinking included)
        out.append({"id": m["id"], "name": m.get("name") or m["id"], "in": round(pin, 3), "out": round(pout, 3),
                    "est": round((2500 * pin + 1500 * pout) / 1e6, 4), "reasoning": "reasoning" in sp,
                    "json": "response_format" in sp, "created": m.get("created", 0)})
    out.sort(key=lambda m: m["id"])
    cache_put(conn, "openrouter:models", out)
    return out
