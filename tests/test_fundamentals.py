"""Accounts are converted to the market's currency once, and only when they are really in another one."""
import pandas as pd

from stock_council.fundamentals import statements_in_home_currency, summary_ttm_profit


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


def summary(ni, quarter=20260930, year=20260331):
    return {"netIncomeToCommon": ni, "mostRecentQuarter": quarter, "lastFiscalYearEnd": year}


def test_twelve_month_profit_from_the_summary():
    from stock_council.fundamentals import CR
    assert summary_ttm_profit(summary(80102 * CR), 1.0, 70479) == 80102          # HDFC Bank
    assert summary_ttm_profit(summary(4078 * CR), 1.0, None) == 4078             # Nestle India: last year blank
    assert summary_ttm_profit(summary(100 * CR), 0.15, 14) == 15                 # converted like the accounts


def test_summary_profit_not_used_when_unsafe():
    from stock_council.fundamentals import CR
    assert summary_ttm_profit({}, 1.0, 100) is None
    assert summary_ttm_profit(summary(100 * CR, quarter=20260331), 1.0, 90) is None   # nothing newer than the year
    assert summary_ttm_profit(summary(-196 * CR), 1.0, 896) is None              # other sign
    assert summary_ttm_profit(summary(500 * CR), 1.0, 100) is None               # 5x last year
