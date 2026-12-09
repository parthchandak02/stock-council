"""Combining Screener screens: a stock must pass every ticked screen; one screen is just that screen; none = none."""
import pandas as pd

from stock_council.universe import combine_frame, combine_masks

DF = pd.DataFrame({"roe": [20, 20, 5, 5, None], "pe": [10, 50, 10, 50, 10], "mcap": [100, 200, 300, 400, 500]},
                  index=["A", "B", "C", "D", "E"])
HIGH_ROE = {"key": "preset:q", "name": "Quality", "rules": [["roe", ">", 15]]}
CHEAP = {"key": "s:x", "name": "Cheap", "rules": [["pe", "<", 20]]}
BIG = {"key": "preset:big", "name": "Big", "rules": [["mcap", ">", 150]]}


def test_two_screens_must_both_pass():
    hits, counts, skipped = combine_frame(DF, [HIGH_ROE, CHEAP])
    assert list(hits.index) == ["A"]
    assert counts == {"preset:q": 2, "s:x": 3}       # each screen's own count, before combining
    assert skipped == []


def test_each_screen_added_narrows():
    two = combine_frame(DF, [CHEAP, BIG])[0]
    assert list(two.index) == ["E", "C"]              # biggest first
    three = combine_frame(DF, [CHEAP, BIG, HIGH_ROE])[0]
    assert three.empty                                # A is cheap with high ROE but not big
    assert set(three.index) <= set(two.index)


def test_single_screen_is_the_screen():
    hits, counts, _ = combine_frame(DF, [CHEAP])
    assert list(hits.index) == ["E", "C", "A"]
    assert counts == {"s:x": 3}


def test_empty():
    hits, counts, _ = combine_frame(DF, [])
    assert hits.empty and counts == {}
    assert combine_masks([]).empty


def test_blank_values_fail_and_missing_data_is_reported_not_filtered():
    hits, _, skipped = combine_frame(DF, [HIGH_ROE, {"key": "k", "name": "N", "rules": [["nope", ">", 1]]}])
    assert skipped == ["nope"]
    assert sorted(hits.index) == ["A", "B"]           # E has no ROE: fails the ROE screen
