"""Indicator maths against small hand-worked examples (numbers worked out on paper, not by the code)."""
import math

import numpy as np
import pandas as pd
import pytest

from stock_council import indicators as ind


def frame(*cols):
    """Columns of values -> wide frame (rows = days)."""
    return pd.DataFrame({f"S{i}": c for i, c in enumerate(cols)}, dtype=float)


def test_money_flow_and_cmf():
    # day 1: H10 L8 C9.5 V100 -> ((1.5)-(0.5))/2 = 0.5 -> +50
    # day 2: H11 L9 C9   V200 -> ((0)-(2))/2  = -1  -> -200
    # day 3: H10 L10 C10 V300 -> no range           -> 0
    h, l, c, v = frame([10, 11, 10]), frame([8, 9, 10]), frame([9.5, 9, 10]), frame([100, 200, 300])
    mfv = ind.money_flow_volume(h, l, c, v)["S0"].tolist()
    assert mfv == [50, -200, 0]
    # CMF(3) = (50 - 200 + 0) / 600 = -0.25; CMF(2) on the last two = -200 / 500 = -0.4
    assert ind.cmf(h, l, c, v, 3)["S0"].iloc[-1] == pytest.approx(-0.25)
    assert ind.cmf(h, l, c, v, 2)["S0"].iloc[-1] == pytest.approx(-0.4)
    assert math.isnan(ind.cmf(h, l, c, v, 3)["S0"].iloc[1])     # not enough days yet
    assert ind.ad_line(h, l, c, v)["S0"].tolist() == [50, -150, -150]


def test_obv():
    # closes 10, 11, 11, 9, 12 with volumes 100..500: 0, +200, 0 (flat), -400, +500
    c, v = frame([10, 11, 11, 9, 12]), frame([100, 200, 300, 400, 500])
    assert ind.obv(c, v)["S0"].tolist() == [0, 200, 200, -200, 300]


def test_ema_and_cross_age():
    # EMA(3), k = 0.5, started from the first close: 10, 10, 10, 13 (16*.5 + 10*.5), 13
    c = frame([10, 10, 10, 16, 13])
    assert ind.ema(c, 3)["S0"].tolist() == [10, 10, 10, 13, 13]
    fast = frame([1, 1, 3, 3, 3], [1, 3, 3, 3, 1], [3, 3, 3, 3, 3], [1, 3, 1, 3, 3])
    slow = frame([2, 2, 2, 2, 2], [2, 2, 2, 2, 2], [2, 2, 2, 2, 2], [2, 2, 2, 2, 2])
    age = ind.cross_age(fast, slow, lookback=20)
    assert age["S0"] == 2                     # crossed on day 3 of 5 -> 2 sessions ago
    assert math.isnan(age["S1"])              # crossed, but below again now
    assert math.isnan(age["S2"])              # above all along: no cross seen
    assert age["S3"] == 1                     # crossed twice: the latest one counts
    assert math.isnan(ind.cross_age(fast, slow, lookback=1)["S0"])   # older than the lookback


def test_rsi_wilder():
    # n = 3. closes 10, 11, 12, 11, 13, 12 -> changes +1 +1 -1 +2 -1
    # seed after 3 changes: gain (1+1+0)/3 = 2/3, loss 1/3 -> RS 2 -> RSI 66.667
    # next (+2): gain (2/3*2 + 2)/3 = 10/9, loss (1/3*2)/3 = 2/9 -> RS 5 -> RSI 83.333
    # next (-1): gain (10/9*2)/3 = 20/27, loss (2/9*2 + 1)/3 = 13/27 -> RS 20/13 -> RSI 60.606
    r = ind.rsi(frame([10, 11, 12, 11, 13, 12]), 3)["S0"].tolist()
    assert all(math.isnan(x) for x in r[:3])
    assert r[3] == pytest.approx(200 / 3)
    assert r[4] == pytest.approx(250 / 3)
    assert r[5] == pytest.approx(100 - 100 / (1 + 20 / 13))


def test_rsi_all_gains_and_gaps():
    assert ind.rsi(frame([1, 2, 3, 4]), 3)["S0"].iloc[-1] == 100
    # a day not traded (NaN) counts as no change, not a gap that resets the average
    r = ind.rsi(frame([10, 11, np.nan, 12, 11, 13, 12]), 3)["S0"].dropna().tolist()
    assert len(r) == 4


def test_avwap_from_lowest_low():
    # lows 9, 7 (lowest, day 2), 8, 9 -> anchor day 2
    # typical prices (H+L+C)/3 from day 2: (9+7+8)/3 = 8, (10+8+9)/3 = 9, (11+9+10)/3 = 10; volumes 100, 200, 100
    # AVWAP = (800 + 1800 + 1000) / 400 = 9
    h, l = frame([10, 9, 10, 11]), frame([9, 7, 8, 9])
    c, v = frame([9.5, 8, 9, 10]), frame([50, 100, 200, 100])
    assert ind.avwap_from_low(h, l, c, v, n=60)["S0"] == pytest.approx(9)
    # with n = 2 only days 3-4 count: lowest low is day 3 -> (1800 + 1000) / 300
    assert ind.avwap_from_low(h, l, c, v, n=2)["S0"] == pytest.approx(2800 / 300)


def test_accumulation_row():
    # 30 quiet days then a big green day closing near the high
    n = 30
    c = [100.0] * n + [104.0]
    o = [100.0] * n + [100.0]
    h = [101.0] * n + [105.0]
    l = [99.0] * n + [99.0]
    v = [1000.0] * n + [3000.0]
    dq = [400.0] * n + [2100.0]
    out = ind.accumulation(frame(o), frame(h), frame(l), frame(c), frame(v), frame(dq), frame(v)).loc["S0"]
    assert out["rvol"] == pytest.approx(3.0)
    assert out["rvol_3d"] == pytest.approx(5000 / 3 / 1000)
    assert out["rvol_max"] == pytest.approx(3.0)
    assert out["close_pos"] == pytest.approx(5 / 6 * 100)
    assert out["candle"] == pytest.approx(4.0)
    assert out["delivery_vs_5d"] == pytest.approx(70 - 40)
    assert out["deliv_qty_x"] == pytest.approx(2100 / 400)
    assert out["ema_cross_days"] == 0        # flat EMAs until today, then the 5-day jumps above
    assert out["vs_50dma"] == pytest.approx((104 / ((100 * 30 + 104) / 31) - 1) * 100)   # only 31 days on file
