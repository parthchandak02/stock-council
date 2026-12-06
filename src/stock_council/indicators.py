"""Daily-bar indicators for the Screener's accumulation measures (Dec 2026, from Dad's "institutional
buying at a bottom" prompts).

Every function takes wide frames: one row per trading day (oldest first), one column per company, so
the whole market is computed at once. A company that did not trade on a day has NaN there.
Formulas follow the usual charting definitions (Chartink / TradingView), so numbers can be checked there.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(close: pd.DataFrame, n: int) -> pd.DataFrame:
    """Exponential average, weight 2/(n+1), started from the first close."""
    return close.ewm(span=n, adjust=False).mean()


def cross_age(fast: pd.DataFrame, slow: pd.DataFrame, lookback: int = 20) -> pd.Series:
    """Sessions since `fast` last crossed above `slow`: 0 = crossed on the last day. Blank when fast is
    below slow now, or the cross is older than `lookback` sessions."""
    valid = fast.notna() & slow.notna()
    above = (fast > slow) & valid
    # a cross needs a day before it with both averages known and fast not above (a new listing isn't a cross)
    up = above & ~above.shift(1, fill_value=False) & valid.shift(1, fill_value=False)
    tail = up.tail(lookback + 1).to_numpy()[::-1]         # newest first
    hit = tail.any(axis=0)
    age = np.where(hit, tail.argmax(axis=0), np.nan).astype(float)
    return pd.Series(np.where(above.iloc[-1].to_numpy(), age, np.nan), index=fast.columns)


def rsi(close: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    """Wilder's RSI: first average = simple mean of the first n gains/losses, then
    avg = (avg × (n-1) + today) / n. Days a company did not trade are skipped (no change)."""
    c = close.ffill()
    d = c.diff().to_numpy()
    rows, cols = d.shape
    out = np.full((rows, cols), np.nan)
    count = np.zeros(cols)
    sg, sl = np.zeros(cols), np.zeros(cols)
    ag, al = np.full(cols, np.nan), np.full(cols, np.nan)
    for t in range(rows):
        x = d[t]
        ok = ~np.isnan(x)
        g, l = np.where(ok, np.maximum(x, 0), 0), np.where(ok, np.maximum(-x, 0), 0)
        count += ok
        warm = ok & (count <= n)
        sg += np.where(warm, g, 0)
        sl += np.where(warm, l, 0)
        seed = ok & (count == n)
        ag = np.where(seed, sg / n, ag)
        al = np.where(seed, sl / n, al)
        step = ok & (count > n)
        ag = np.where(step, (ag * (n - 1) + g) / n, ag)
        al = np.where(step, (al * (n - 1) + l) / n, al)
        with np.errstate(divide="ignore", invalid="ignore"):
            r = np.where(al == 0, np.where(ag == 0, 50.0, 100.0), 100 - 100 / (1 + ag / al))
        out[t] = np.where(count >= n, r, np.nan)
    return pd.DataFrame(out, index=close.index, columns=close.columns)


def money_flow_volume(high, low, close, vol) -> pd.DataFrame:
    """Chaikin: ((C-L) - (H-C)) / (H-L) × volume; 0 on a day with no range (H = L)."""
    rng = high - low
    mult = ((close - low) - (high - close)) / rng.where(rng > 0)
    return mult.where(rng > 0, 0.0).where(close.notna()) * vol


def cmf(high, low, close, vol, n: int = 20) -> pd.DataFrame:
    """Chaikin Money Flow: sum of money-flow volume over n days ÷ sum of volume."""
    mfv = money_flow_volume(high, low, close, vol)
    v = vol.where(close.notna())
    # a missing day file (e.g. BSE's on 30 Nov 2026) must not blank a stock for n days: allow a few gaps
    mp = max(1, n - n // 4)
    return mfv.rolling(n, min_periods=mp).sum() / v.rolling(n, min_periods=mp).sum()


def ad_line(high, low, close, vol) -> pd.DataFrame:
    """Accumulation/Distribution line: running total of money-flow volume."""
    return money_flow_volume(high, low, close, vol).fillna(0).cumsum().where(close.notna())


def slope(frame: pd.DataFrame, n: int = 20) -> pd.Series:
    """Least-squares slope per day over the last n rows (per column)."""
    y = frame.tail(n)
    t = pd.Series(np.arange(len(y), dtype=float), index=y.index)
    ok = y.notna()
    tm = (ok.mul(t, axis=0)).sum() / ok.sum()
    ym = y.mean()
    dt = ok.mul(t, axis=0) - ok * tm
    return ((dt * (y - ym)).sum() / (dt ** 2).sum()).where(ok.sum() >= n // 2)


def obv(close: pd.DataFrame, vol: pd.DataFrame) -> pd.DataFrame:
    """On-balance volume: add the day's volume on an up close, subtract it on a down close."""
    c = close.ffill()
    sign = np.sign(c.diff()).fillna(0)
    return (sign * vol.fillna(0)).cumsum().where(close.notna())


def avwap_from_low(high, low, close, vol, n: int = 60) -> pd.Series:
    """Volume-weighted average price since the lowest low of the last n sessions (typical price
    (H+L+C)/3, the anchor day included)."""
    h, l, c, v = (x.tail(n) for x in (high, low, close, vol))
    lo = l.to_numpy()
    filled = np.where(np.isnan(lo), np.inf, lo)
    anchor = filled.argmin(axis=0)
    rows = np.arange(len(l))[:, None]
    after = rows >= anchor[None, :]
    tp = ((h + l + c) / 3).to_numpy()
    vv = v.to_numpy()
    good = after & ~np.isnan(tp) & ~np.isnan(vv)
    num = np.where(good, tp * vv, 0).sum(axis=0)
    den = np.where(good, vv, 0).sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where((den > 0) & np.isfinite(filled.min(axis=0)), num / den, np.nan)
    return pd.Series(out, index=close.columns)


def accumulation(o, h, l, c, vol, dq=None, dv=None) -> pd.DataFrame:
    """The accumulation measures for each company on the last day (one row per company)."""
    v = vol.where(c.notna())
    prev20 = v.iloc[-21:-1].mean()                       # 20 sessions before today
    rvol = v.iloc[-1] / prev20
    rvol3 = v.iloc[-3:].mean() / v.iloc[-23:-3].mean()   # last 3 days vs the 20 before them
    e5, e20 = ema(c, 5), ema(c, 20)
    r = rsi(c, 14)
    ob = obv(c, vol)
    ob = ob.ffill().where(ob.ffill().notna())            # a day without a file keeps the running total
    obv_sma = ob.rolling(20, min_periods=15).mean()
    ad = ad_line(h, l, c, vol)
    av = avwap_from_low(h, l, c, vol, 60)
    rng = (h - l).iloc[-1]
    last = c.iloc[-1]
    out = pd.DataFrame({
        "rvol": rvol, "rvol_3d": rvol3,
        "rvol_max": pd.concat([rvol, rvol3], axis=1).max(axis=1, skipna=True).where(rvol.notna() | rvol3.notna()),
        "cmf": cmf(h, l, c, vol, 20).iloc[-1],
        "ad_slope": slope(ad, 20) / prev20,               # days of normal volume added per day
        "obv_vs_avg": (ob.iloc[-1] - obv_sma.iloc[-1]) / prev20,
        "ema_cross_days": cross_age(e5, e20, 20),
        "ema5_vs_20": (e5.iloc[-1] / e20.iloc[-1] - 1) * 100,
        "rsi": r.iloc[-1],
        "rsi_low_20": r.tail(20).min(),
        "close_pos": ((last - l.iloc[-1]) / rng.where(rng > 0) * 100),
        "candle": (last / o.iloc[-1] - 1) * 100,
        "vs_avwap": (last / av - 1) * 100,
        "vs_50dma": (last / c.tail(50).mean() - 1) * 100,
    })
    if dq is not None and dv is not None:
        pct = dq / dv.where(dq.notna()) * 100
        out["delivery_vs_5d"] = pct.iloc[-1] - pct.iloc[-6:-1].mean()
        out["deliv_qty_x"] = dq.iloc[-1] / dq.iloc[-6:-1].mean()
    return out
