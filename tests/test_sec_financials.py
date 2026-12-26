"""US yearly accounts must be the newest ones filed, whatever tag the company uses for them."""
from stock_council import sec_financials as sf

NEW, OLD, OTHER = "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"


def facts(**tags):
    return {t: {"units": {"USD": [
        {"form": "10-K", "fp": "FY", "start": f"{y}-01-01", "end": f"{y}-12-31", "filed": f"{y + 1}-02-01", "val": v}
        for y, v in years.items()]}} for t, years in tags.items()}


def test_tag_with_the_newest_year_wins():            # NVIDIA: the first tag stopped years ago
    f = facts(**{OLD: {2020: 10, 2021: 20}, NEW: {2021: 20, 2022: 30, 2023: 40}})
    assert sf._series(f, [OLD, NEW], True) == {"2020-12-31": 10, "2021-12-31": 20, "2022-12-31": 30, "2023-12-31": 40}


def test_first_tag_wins_a_tie():
    f = facts(**{OLD: {2022: 1, 2023: 2}, NEW: {2022: 5, 2023: 6}})
    assert sf._series(f, [OLD, NEW], True) == {"2022-12-31": 1, "2023-12-31": 2}


def test_older_years_not_mixed_in_when_the_tags_measure_different_things():
    f = facts(**{OLD: {2020: 10, 2021: 20}, NEW: {2021: 90, 2022: 95}, OTHER: {2019: 7}})
    assert sf._series(f, [OLD, NEW, OTHER], True) == {"2021-12-31": 90, "2022-12-31": 95}


def test_profit_never_switches_to_a_tag_that_means_something_else():   # Interactive Brokers: outside owners' share
    f = facts(**{"NetIncomeLoss": {2021: 10, 2022: 11}, "ProfitLoss": {2022: 60, 2023: 70}})
    assert sf._series(f, ["NetIncomeLoss", "ProfitLoss"], True, strict=True) == {"2021-12-31": 10, "2022-12-31": 11}
    f = facts(**{"NetIncomeLoss": {2021: 10, 2022: 11}, "ProfitLoss": {2022: 11, 2023: 12}})      # Mastercard
    assert sf._series(f, ["NetIncomeLoss", "ProfitLoss"], True, strict=True)["2023-12-31"] == 12


def test_roce_from_yahoo_when_sec_debt_is_missing(monkeypatch):
    rows = sec_rows(2025)
    rows[0]["_debt"] = None
    monkeypatch.setattr(sf, "annual", lambda cik: rows)
    f = {"annual": [{"fy_end": "2025-12-31"}], "roce_pct": 8.8}
    assert sf.upgrade(f, "1")["roce_pct"] == 8.8
    assert sf.upgrade({**f, "roce_pct": None}, "1")["roce_pct"] is not None


def sec_rows(year):
    return [{"fy_end": f"{year - i}-12-31", "sales": 100.0, "net_profit": 10.0, "_equity": 50.0, "_debt": 0.0,
             "_ebit": 12.0, "_assets": 90.0} for i in range(4)]


def test_newer_yahoo_years_beat_old_sec_years(monkeypatch):      # Duke Energy: SEC sales tag ended in 2012
    monkeypatch.setattr(sf, "annual", lambda cik: sec_rows(2012))
    f = {"annual": [{"fy_end": "2025-12-31"}], "roe_pct": 9.7}
    assert sf.upgrade(f, "1") is f


def test_sec_years_used_when_as_new(monkeypatch):
    monkeypatch.setattr(sf, "annual", lambda cik: sec_rows(2025))
    out = sf.upgrade({"annual": [{"fy_end": "2026-01-03"}], "roe_pct": 9.7}, "1")   # same year, dated days apart
    assert out["roe_pct"] == 20.0 and out["annual_source"] == "SEC 10-K filings"
