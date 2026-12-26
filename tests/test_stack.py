"""Evening stack (combo:a,b,c): every screen in priority order; while nothing passes, drop the last screen."""
from stock_council import daily, universe
from stock_council.settings import evening_screen

ST = {"schedule": {"screen": "combo:preset:volume-shock,s:abc,preset:bottom"},
      "screens": [{"id": "abc", "name": "Check list", "rules": [["roe", ">", 17]]}],
      "screener_state": {"edits": {"preset:bottom": [["rsi", ">", 45]]}}}


def test_combo_reads_each_screen_with_its_edits():
    ev = evening_screen(ST)
    assert [x["key"] for x in ev["stack"]] == ["preset:volume-shock", "s:abc", "preset:bottom"]
    assert ev["stack"][2]["rules"] == [["rsi", ">", 45]]          # the Screener edit is used
    assert ev["name"].startswith("Volume shock + Check list")
    assert ev["rules"][-1] == ["rsi", ">", 45]
    assert ev["link"] == "screens=volume-shock,s:abc,bottom"


def test_single_screen_unchanged():
    ev = evening_screen({"schedule": {"screen": "preset:quality"}})
    assert ev["key"] == "preset:quality" and "stack" not in ev and ev["link"] == "preset=quality"


def test_adds_screens_in_order_and_skips_one_that_leaves_nothing(monkeypatch):
    seen = []

    def fake(rules, conn):     # a and c together leave one stock; anything with b leaves none
        keys = [r[0] for r in rules]
        seen.append(keys)
        return {"universe": 10, "hits": [] if "b" in keys else [{"isin": "X"}], "steps": []}
    monkeypatch.setattr(universe, "funnel", fake)
    scr = {"key": "combo:a,b,c", "name": "A + B + C", "rules": [],
           "stack": [{"key": k, "name": k.upper(), "rules": [[k, ">", 0]]} for k in "abc"]}
    ran, res, log = daily.stacked_funnel(scr, None)
    assert seen == [["a"], ["a", "b"], ["a", "c"]]
    assert ran["name"] == "A + C" and ran["rules"] == [["a", ">", 0], ["c", ">", 0]]
    assert log["applied"] == ["a", "c"] and log["skipped"] == ["B"]
    assert [t["matches"] for t in log["tries"]] == [1, 0, 1]
    assert res["hits"]


def test_first_screen_always_applies(monkeypatch):
    monkeypatch.setattr(universe, "funnel", lambda rules, conn: {"universe": 10, "hits": [], "steps": []})
    scr = {"key": "combo:a,b", "name": "A + B", "rules": [],
           "stack": [{"key": k, "name": k.upper(), "rules": [[k, ">", 0]]} for k in "ab"]}
    ran, res, log = daily.stacked_funnel(scr, None)
    assert ran["name"] == "A" and log["applied"] == ["a"] and not res["hits"]


def test_whatsapp_lists_applied_and_skipped_screens():
    from stock_council.whatsapp import build_message
    fn = {"screen": "Volume shock + Check list", "matches": 4, "companies": 2802,
          "stack": [{"key": "a", "name": "Volume shock"}, {"key": "b", "name": "Check list"}, {"key": "c", "name": "Smart money"}],
          "applied": ["a", "b"], "skipped": ["Smart money"]}
    text = build_message({"id": 1, "day": "2026-12-11", "funnel": fn}, [])
    assert "Passed all 2: Volume shock, Check list" in text
    assert "Left out tonight (no stock passed them too): Smart money" in text
    assert "Passed" not in build_message({"id": 1, "day": "2026-12-11", "funnel": {"screen": "Volume shock"}}, [])


def test_us_list_keeps_one_metals_stock():
    hits = [{"symbol": "OGC", "industry": "Gold"}, {"symbol": "PGR", "industry": "Insurance - Property & Casualty"},
            {"symbol": "WPM", "industry": "Other Precious Metals & Mining"}, {"symbol": "HMY", "industry": "Gold"},
            {"symbol": "FANG", "industry": "Oil & Gas E&P"}, {"symbol": "X", "industry": None}]
    kept, dropped = daily.cap_metals(hits)
    assert [h["symbol"] for h in kept] == ["OGC", "PGR", "FANG", "X"]
    assert dropped == ["WPM", "HMY"]
    assert daily.cap_metals([{"symbol": "A", "industry": "Software"}]) == ([{"symbol": "A", "industry": "Software"}], [])


def test_whatsapp_split_vote_says_skip():
    from stock_council.whatsapp import build_message
    picks = [{"symbol": "META", "name": "Meta", "price": 7.6,
              "verdict": {"call": "NO CONSENSUS", "agree": 4, "voters": 9, "avg_score": 4.7}},
             {"symbol": "TCS", "name": "TCS", "price": 2600,
              "verdict": {"call": "BUY", "flavour": "Stepwise Buy", "agree": 7, "voters": 9, "avg_score": 6.6}}]
    text = build_message({"id": 1, "day": "2026-12-24", "funnel": {"screen": "x"}}, picks)
    assert "⚪ Meta" in text and "SKIP (models split) · 4.7" in text and "4/9" not in text
    assert "BUY IN STEPS 7/9" in text
