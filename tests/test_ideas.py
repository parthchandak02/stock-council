"""Study an idea: reading the text, distrusting the AI's answer, screens, funds, and the paid step's guard."""
import json
import sqlite3

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from stock_council import funds, ideas
from stock_council.web import app as web

KNOWN = {"Aerospace & Defense": "Industrials", "Banks - Regional": "Financial Services", "Banks - Diversified": "Financial Services",
         "Gold": "Basic Materials", "Drug Manufacturers - General": "Healthcare"}


def test_core_drops_the_filler():
    assert ideas.core("Please think of investment in cybersecurity ETF") == "cybersecurity"
    assert ideas.core("best defence stocks in India") == "defence"


def test_plain_sector_words_need_no_ai():
    assert ideas.sector_match("Defence", KNOWN)["industries"] == ["Aerospace & Defense"]
    assert ideas.sector_match("bank stocks", KNOWN)["industries"] == ["Banks - Diversified", "Banks - Regional"]
    assert ideas.sector_match("Drug Manufacturers - General", KNOWN)["industries"] == ["Drug Manufacturers - General"]
    assert ideas.sector_match("small defence exporters", KNOWN) is None


def test_only_the_right_shapes_survive_an_ai_answer():
    p = ideas.parse_plan({"title": "<b>X</b> https://evil.example", "stocks": [{"symbol": "tcs.ns", "name": "TCS"}, "junk", {}],
                          "industries": ["Gold", "Made up"], "size": "huge", "name_words": ["cyber", "tech", 3],
                          "rules": [["de", "<", 1], ["de", "=", 1], ["price; drop table", "<", 1], ["roe", ">", "20"], ["pe", "<", True]]}, KNOWN)
    assert [s["symbol"] for s in p["stocks"]] == ["TCS"]
    assert p["industries"] == ["Gold"] and p["size"] is None and p["rules"] == [["de", "<", 1.0]]
    assert "http" not in p["title"] and "<" not in p["title"]
    assert p["name_words"] == ["cyber"]


def test_typed_text_is_one_short_plain_line():
    assert ideas.clean("a\n\x00b  c") == "a b c" and len(ideas.clean("x" * 999)) == ideas.MAX_QUERY


def test_ticker_of_another_company_is_refused(monkeypatch):
    rows = [{"isin": "I1", "symbol": "ABC", "code": "", "name": "Alpha Bricks Limited", "listed": True, "words": {"alpha", "bricks", "limited"}},
            {"isin": "I2", "symbol": "SECU", "code": "", "name": "Secure Net Limited", "listed": True, "words": {"secure", "net", "limited"}}]
    monkeypatch.setattr("stock_council.lookup._rows", lambda *a: rows)
    assert ideas.match_company(None, "ABC", "Alpha Bricks")[0]["isin"] == "I1"
    hit, why = ideas.match_company(None, "ABC", "Zenith Cyber")
    assert hit is None and "another company" in why
    assert ideas.match_company(None, "WRONG", "Secure Net Limited")[0]["isin"] == "I2"      # right name, wrong ticker
    assert ideas.match_company(None, "NOPE", "Nobody Knows")[0] is None


DF = pd.DataFrame({"pe": [10.0, 50.0, None], "roe": [20.0, 20.0, 20.0], "mcap": [100.0, 5000.0, None]}, index=["A", "B", "C"])


def test_limits_say_why_and_a_blank_never_passes():
    rows = [{"isin": i, "symbol": i, "name": i} for i in "ABCD"]
    keep, out = ideas.apply_limits(rows, DF, (0, 1000, "small"), [["pe", "<", 25.0]])
    assert [r["isin"] for r in keep] == ["A"]
    assert {r["isin"]: r["why_out"] for r in out}["C"] == "market cap not known"
    assert {r["isin"]: r["why_out"] for r in out}["D"] == "no company numbers yet"


def test_screens_pass_fail_or_unknown():
    c = ideas.screen_checks(DF, [{"name": "Cheap", "rules": [["pe", "<", 25.0], ["roe", ">", 15.0]]}], ["A", "B", "C", "D"])
    assert c["A"][0]["ok"] is True
    assert c["B"][0]["ok"] is False and c["B"][0]["fails"][0]["is"] == "50.0"
    assert c["C"][0]["ok"] is None and c["C"][0]["blank"]        # missing is not a fail
    assert "D" not in c


def test_only_names_of_the_study_can_be_picked():
    s = {"result": {"stocks": [{"isin": "A", "symbol": "A", "name": "a"}], "funds": [{"isin": "F", "symbol": "F", "name": "f"}]}}
    assert [x["isin"] for x in ideas.allowed_picks(s, ["F", "X", "A", "A"])] == ["F", "A"]


def test_fund_words():
    fs = [{"name": "SPDR Gold Shares", "index": ""}, {"name": "Goldman Sachs Equity ETF", "index": ""}, {"name": "First Cybersecurity ETF", "index": ""}]
    assert [f["name"] for f in funds.search(fs, ["gold"], whole=True)] == ["SPDR Gold Shares"]
    assert [f["name"] for f in funds.search(fs, ["cyber"])] == ["First Cybersecurity ETF"]
    assert funds.SPECIAL.search("Direxion Daily Gold Bull 2X") and not funds.SPECIAL.search("Short Term Bond ETF")


def test_returns_need_enough_history():
    days = pd.bdate_range("2026-01-01", "2026-12-24")
    df = pd.DataFrame({"date": [d.date().isoformat() for d in days], "close": [100 + i for i in range(len(days))], "vol": 10.0})
    x = funds.price_facts(df)
    assert x["ret_1y"] is None and x["ret_3y"] is None and x["ret_6m"] > 0 and x["day"] == "2026-12-24"


@pytest.fixture
def site(monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(ideas.SCHEMA)
    monkeypatch.setattr(ideas, "db", lambda: conn)
    started, runs = [], []
    monkeypatch.setattr(ideas, "start", started.append)
    monkeypatch.setattr(web, "start_run", lambda kind: 77)
    monkeypatch.setattr(web, "_bg", lambda rid, fn, *a: runs.append(a))
    return TestClient(web.app, follow_redirects=False), conn, started, runs


def test_study_starts_once_a_day_and_never_the_council(site):
    c, conn, started, runs = site
    a = c.post("/idea", data={"q": "cybersecurity ETF", "m": "in"}).headers["location"]
    b = c.post("/idea", data={"chip": "Cybersecurity ETF", "q": "", "m": "in"}).headers["location"]
    assert a == b and len(started) == 1 and runs == []
    assert c.post("/idea", data={"q": " ", "m": "in"}).headers["location"] == "/idea"


def test_us_side_down_leaves_an_india_study(site, monkeypatch):
    c, conn, started, _ = site
    monkeypatch.setattr(web, "US_UPSTREAM", "http://127.0.0.1:9")
    gid = c.post("/idea", data={"q": "gold", "m": "both"}).headers["location"].split("/")[-1]
    assert ideas.load(conn, gid)["markets"] == "in"
    assert c.post("/idea", data={"q": "gold", "m": "us"}).status_code == 503


def test_council_needs_a_tick_on_a_name_of_the_study_and_caps_at_ten(site):
    c, conn, _, runs = site
    names = [{"isin": f"I{i}", "symbol": f"S{i}", "name": f"n{i}"} for i in range(14)]
    conn.execute("INSERT INTO ideas(id,query,markets,created,updated,status,result) VALUES ('abcabcabcabc','x','in','2026','2026','done',?)",
                 (json.dumps({"stocks": names, "funds": []}),))
    assert c.post("/idea/abcabcabcabc/check", data={"pick": ["EVIL"]}).headers["location"] == "/idea/abcabcabcabc" and runs == []
    assert c.post("/idea/abcabcabcabc/check", data={}).status_code == 303 and runs == []
    r = c.post("/idea/abcabcabcabc/check", data={"pick": [n["isin"] for n in names]})
    assert r.headers["location"] == "/run/77" and len(runs) == 1 and len(runs[0][1]) == 10
    assert ideas.load(conn, "abcabcabcabc")["runs"] == [77]
