"""Combining Screener screens: all of / any of, one screen, none."""
import pandas as pd

from stock_council.universe import combine_frame, combine_masks

DF = pd.DataFrame({"roe": [20, 20, 5, 5, None], "pe": [10, 50, 10, 50, 10], "mcap": [100, 200, 300, 400, 500]},
                  index=["A", "B", "C", "D", "E"])
HIGH_ROE = {"key": "preset:q", "name": "Quality", "rules": [["roe", ">", 15]]}
CHEAP = {"key": "s:x", "name": "Cheap", "rules": [["pe", "<", 20]]}


def test_all_of():
    hits, counts, skipped = combine_frame(DF, [HIGH_ROE, CHEAP], "all")
    assert list(hits.index) == ["A"]
    assert counts == {"preset:q": 2, "s:x": 3}
    assert hits.loc["A", "matched"] == ["Quality", "Cheap"]
    assert skipped == []


def test_any_of_tags_and_order():
    hits, _, _ = combine_frame(DF, [HIGH_ROE, CHEAP], "any")
    # A passes both (first); then by market cap: E (pe only, blank ROE fails), C, B
    assert list(hits.index) == ["A", "E", "C", "B"]
    assert hits.loc["B", "matched"] == ["Quality"]
    assert hits.loc["E", "matched"] == ["Cheap"]


def test_single_screen_is_the_screen():
    hits, counts, _ = combine_frame(DF, [CHEAP], "all")
    assert sorted(hits.index) == ["A", "C", "E"]
    assert combine_frame(DF, [CHEAP], "any")[0].index.tolist() == hits.index.tolist()
    assert counts == {"s:x": 3}


def test_empty():
    hits, counts, _ = combine_frame(DF, [], "all")
    assert hits.empty and counts == {}
    assert combine_masks([], "any").empty


def test_missing_data_is_reported_not_filtered():
    hits, _, skipped = combine_frame(DF, [HIGH_ROE, {"key": "k", "name": "N", "rules": [["nope", ">", 1]]}], "all")
    assert skipped == ["nope"]
    assert sorted(hits.index) == ["A", "B"]
