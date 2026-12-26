"""Accounts are converted to the market's currency once, and only when they are really in another one."""
import pandas as pd

from stock_council.fundamentals import statements_in_home_currency


def income(sales):
    return pd.DataFrame({"2026-03-31": [sales], "2025-03-31": [sales * 0.9]}, index=["Total Revenue"])


def test_labelled_dollars_but_already_rupees():      # HCL Technologies
    assert statements_in_home_currency(income(1.30e12), {"totalRevenue": 14.8e9}, 92.4)


def test_really_in_dollars_is_still_converted():     # Infosys
    assert not statements_in_home_currency(income(20.0e9), {"totalRevenue": 20.4e9}, 92.8)


def test_small_rate_works_both_ways():               # a yuan reporter on the US site
    assert not statements_in_home_currency(income(18e9), {"totalRevenue": 17e9}, 0.15)
    assert statements_in_home_currency(income(2.6e9), {"totalRevenue": 17e9}, 0.15)


def test_unknown_or_near_one_changes_nothing():
    assert not statements_in_home_currency(income(1e9), {}, 92.4)
    assert not statements_in_home_currency(income(1.3e9), {"totalRevenue": 1e9}, 1.3)
