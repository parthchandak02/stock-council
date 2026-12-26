"""A failed fetch keeps the numbers a company already has; `only` refreshes nothing else."""
import pandas as pd

from stock_council import fundamentals, universe


def setup(monkeypatch, fetch):
    conn = universe.db()
    conn.execute("DELETE FROM universe")
    conn.execute("INSERT INTO universe (isin, symbol, yahoo, roe, updated) VALUES ('A', 'AAA', 'AAA', 21, '2026-01-01')")
    conn.commit()
    cands = pd.DataFrame([{"isin": i, "symbol": i * 3, "bse_code": None, "yahoo": i * 3, "name": i} for i in "AB"])
    monkeypatch.setattr(universe, "candidates", lambda c: cands)
    monkeypatch.setattr(universe, "IS_US", False)
    monkeypatch.setattr(universe.time, "sleep", lambda s: None)
    monkeypatch.setattr(fundamentals, "fetch", fetch)
    return conn


def fail(*a, **k):
    raise LookupError("no financials on Yahoo")


def test_failed_fetch_keeps_good_numbers(monkeypatch):
    conn = setup(monkeypatch, fail)
    out = universe.refresh(pause=0)
    a = conn.execute("SELECT roe, updated, error FROM universe WHERE isin='A'").fetchone()
    assert tuple(a) == (21, "2026-01-01", None)
    assert conn.execute("SELECT error FROM universe WHERE isin='B'").fetchone()[0]      # nothing to keep: noted
    assert out["failed"] == 2 and out["kept"] == 1


def test_only_touches_the_listed_symbols(monkeypatch):
    seen = []
    setup(monkeypatch, lambda y, **k: seen.append(y) or fail())
    universe.refresh(pause=0, only=["BBB"])
    assert set(seen) == {"BBB"}
