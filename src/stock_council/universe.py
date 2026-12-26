"""Fundamentals for every company worth screening, plus live price/volume metrics, for the Screener.

Universe = companies averaging at least ₹10 lakh traded a day over the last 20 sessions (~3,200).
Fundamentals come from Yahoo (same source and formulas as the fact sheets) and are refreshed in a
rolling way: each night the oldest ones are re-fetched, so none is more than a week old.
Price, volume and delivery metrics are computed from our own NSE/BSE files every time a screen runs.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date

import os

import numpy as np
import pandas as pd

from . import fundamentals
from .config import IS_US, MARKET, PRIMARY_EXCH

CUR, UNIT = MARKET["cur"], MARKET["unit_label"]
from .store import cache_put, connect, ensure_schema

log = logging.getLogger(__name__)
MIN_TURNOVER = 1e6  # ₹10 lakh (India) or $1M (US) traded a day, on average

SCHEMA = """
CREATE TABLE IF NOT EXISTS universe (
    isin TEXT PRIMARY KEY, symbol TEXT, bse_code TEXT, yahoo TEXT, name TEXT, sector TEXT, industry TEXT,
    shares_cr REAL, ttm_profit REAL, ttm_sales REAL, equity REAL,
    roe REAL, roe_3y REAL, roce REAL, roa REAL, de REAL, sales_cagr_3y REAL, profit_cagr_3y REAL,
    cfo_conv REAL, fcf REAL, fcf_neg_years INTEGER, asset_turnover REAL,
    updated TEXT, error TEXT
);
"""
NEW_COLS = ["opm REAL", "npm REAL", "interest_cover REAL", "q_sales_yoy REAL", "q_profit_yoy REAL",
            "div_yield REAL", "ev_ebitda REAL", "lender INTEGER",
            "insiders REAL", "institutions REAL", "short_float REAL", "short_days REAL", "short_chg REAL",
            "sales_yoy REAL", "profit_yoy REAL", "ocf REAL"]
LENDER_WORDS = ("bank", "credit services", "mortgage", "insurance - ", "financial conglomerate")


def is_lender(sector, industry) -> bool:
    """Banks, NBFCs, home-finance and insurers: deposits/borrowings are their raw material, so
    debt/equity, cash cycle and cash-conversion rules don't apply to them."""
    ind = (industry or "").lower()
    return (sector or "") == "Financial Services" and any(w in ind for w in LENDER_WORDS)

# key -> (label, group, unit, help). The order here is the order in the Screener's picker.
METRICS = {
    "price": ("Price", "Price & volume", CUR, "Last close"),
    "change_1d": ("Change today", "Price & volume", "%", "Price change on the last day"),
    "ret_1w": ("1-week return", "Price & volume", "%", ""),
    "ret_1m": ("1-month return", "Price & volume", "%", ""),
    "ret_1y": ("1-year return", "Price & volume", "%", ""),
    "ret_3m": ("3-month return", "Price & volume", "%", ""),
    "ret_6m": ("6-month return", "Price & volume", "%", ""),
    "rs_3m": ("Strength vs others, 3 mo", "Price & volume", "", "3-month return ranked against every screened stock: 100 = best"),
    "rs_6m": ("Strength vs others, 6 mo", "Price & volume", "", "6-month return ranked against every screened stock: 100 = best"),
    "from_high": ("From 52-week high", "Price & volume", "%", "0 = at the high, -20 = 20% below"),
    "vs_200dma": ("Vs 200-day average", "Price & volume", "%", "Above the 200-day average is positive"),
    "spike_x": ("Volume spike", "Price & volume", "×", "1-week average volume ÷ 1-year average"),
    "volume": ("Volume today", "Price & volume", "shares", "NSE + BSE"),
    "turnover_cr": ("Traded today", "Price & volume", f"{CUR} {UNIT}", ""),
    "delivery": ("Delivery today", "Price & volume", "%", "Share of volume actually delivered"),
    "delivery_30d": ("Delivery, 30-day average", "Price & volume", "%", ""),
    "vs_50dma": ("Vs 50-day average", "Price & volume", "%", "Above the 50-day average is positive"),
    # Accumulation (Dec 2026, Dad's "institutional buying at a bottom" prompts): see indicators.py
    "rvol": ("Volume vs 20-day", "Accumulation", "×", "Today's volume ÷ average of the 20 sessions before"),
    "rvol_3d": ("3-day volume vs 20-day", "Accumulation", "×", "Last 3 days' average volume ÷ the 20 sessions before"),
    "rvol_max": ("Volume jump, 1 or 3 days", "Accumulation", "×", "The larger of the two volume jumps"),
    "delivery_vs_5d": ("Delivery vs 5-day", "Accumulation", "pts", "Today's delivery % minus its 5-day average"),
    "deliv_qty_x": ("Delivered shares vs 5-day", "Accumulation", "×", "Shares delivered today ÷ 5-day average"),
    "cmf": ("Money flow (CMF 20)", "Accumulation", "", "Chaikin Money Flow, 20 days: -1 to +1"),
    "ad_slope": ("A/D line trend, 20 days", "Accumulation", "", "Slope of the accumulation/distribution line"),
    "obv_vs_avg": ("OBV vs its 20-day average", "Accumulation", "days", "Above 0 = on-balance volume above its average"),
    "ema_cross_days": ("Days since 5/20 EMA cross", "Accumulation", "days", "0 = 5-day EMA crossed above 20-day today"),
    "ema5_vs_20": ("5-day EMA vs 20-day EMA", "Accumulation", "%", ""),
    "rsi": ("RSI (14)", "Accumulation", "", "Wilder's 14-day RSI"),
    "rsi_low_20": ("Lowest RSI, 20 days", "Accumulation", "", "Below 35 = came out of oversold"),
    "close_pos": ("Close in day's range", "Accumulation", "%", "100 = closed at the high"),
    "candle": ("Close vs open", "Accumulation", "%", "Above 0 = green candle"),
    "vs_avwap": ("Vs VWAP from the low", "Accumulation", "%", "Price vs volume-weighted price since the 60-day low"),
    "mcap": ("Market cap", "Size & value", f"{CUR} {UNIT}", ""),
    "pe": ("P/E", "Size & value", "", "Market cap ÷ last 12 months' profit"),
    "pb": ("P/B", "Size & value", "", "Market cap ÷ book value"),
    "peg": ("PEG", "Size & value", "", "P/E ÷ 3-year profit growth"),
    "roe": ("ROE", "Quality", "%", "Last year, on average equity"),
    "roe_3y": ("ROE, 3-year average", "Quality", "%", ""),
    "roce": ("ROCE", "Quality", "%", ""),
    "roa": ("ROA", "Quality", "%", ""),
    "de": ("Debt / equity", "Quality", "", "Latest balance sheet"),
    "sales_cagr_3y": ("Sales growth, 3 yr", "Growth", "%", "Yearly average"),
    "profit_cagr_3y": ("Profit growth, 3 yr", "Growth", "%", "Yearly average"),
    "sales_yoy": ("Sales growth, last year", "Growth", "%", "Latest year vs the year before"),
    "profit_yoy": ("Profit growth, last year", "Growth", "%", "Latest year vs the year before"),
    "q_sales_yoy": ("Quarter sales vs year ago", "Growth", "%", "Latest quarter vs same quarter last year"),
    "q_profit_yoy": ("Quarter profit vs year ago", "Growth", "%", "Latest quarter vs same quarter last year"),
    "opm": ("Operating margin", "Quality", "%", "EBITDA ÷ sales, last year"),
    "npm": ("Net margin", "Quality", "%", "Profit ÷ sales, last year"),
    "interest_cover": ("Interest cover", "Quality", "×", "Operating profit ÷ interest"),
    "div_yield": ("Dividend yield", "Size & value", "%", "Last 12 months"),
    "ev_ebitda": ("EV / EBITDA", "Size & value", "×", "Enterprise value ÷ EBITDA"),
    "cfo_conv": ("Profit turning into cash", "Cash", "%", "Operating cash ÷ (profit + depreciation)"),
    "promoter": ("Promoter holding", "Owners", "%", "Latest quarter"),
    "promoter_chg": ("Promoter change, 1 yr", "Owners", "pts", "Percentage points vs a year ago"),
    "pledge": ("Promoter shares pledged", "Owners", "%", "Share of promoter holding pledged"),
    "promoter_chg_q": ("Promoter change, last quarter", "Owners", "pts", "vs the quarter before"),
    "fii": ("Foreign funds (FII)", "Owners", "%", ""),
    "fii_chg_q": ("FII change, last quarter", "Owners", "pts", "vs the quarter before"),
    "dii_chg_q": ("DII change, last quarter", "Owners", "pts", "vs the quarter before"),
    "smart_chg_q": ("Best of promoter/FII/DII change, last quarter", "Owners", "pts", "Above 0 = at least one of them bought"),
    "public_ni": ("Public (non-institutions)", "Owners", "%", "Retail, HNIs and companies: not promoters, not funds"),
    "public_ni_chg_q": ("Public change, last quarter", "Owners", "pts", "Below 0 = public is selling"),
    "dii": ("Indian funds (DII)", "Owners", "%", ""),
    "funds": ("All funds (FII + DII)", "Owners", "%", ""),
    "funds_chg": ("Funds change, 1 yr", "Owners", "pts", "FII + DII vs a year ago"),
    "ocf": ("Operating cash flow", "Cash", f"{CUR} {UNIT}", "Cash from operations, last year"),
    "fcf": ("Free cash flow", "Cash", f"{CUR} {UNIT}", "Last year"),
    "fcf_neg_years": ("Years of negative free cash", "Cash", "of 3", ""),
}

# Plain words for each measure: what it is and what a good number looks like. Shown under each choice in the
# Screener's picker and on the results' column headers (hover on a computer, the "?" on a phone). Nov 2026.
HELP = {
    "price": "The share price at the last close.",
    "change_1d": "How much the price moved on the last trading day.",
    "ret_1w": "How much the price moved over the last week.",
    "ret_1m": "How much the price moved over the last month.",
    "ret_1y": "How much the price moved over the last year.",
    "ret_3m": "How much the price moved over the last 3 months.",
    "ret_6m": "How much the price moved over the last 6 months.",
    "rs_3m": "How the 3-month price move ranks against every other screened stock, from 0 (worst) to 100 (best). 80 means it beat 80% of them.",
    "rs_6m": "How the 6-month price move ranks against every other screened stock, from 0 (worst) to 100 (best). 80 means it beat 80% of them. Strong recent winners have tended to keep beating the market for a few months (Dec 2026 backtest).",
    "from_high": "How far the price is below its highest point of the last year. 0 means it is at the high; -20 means 20% below.",
    "vs_200dma": "Price compared with its average over the last 200 trading days. Above 0 means the longer trend is up.",
    "spike_x": "This week's trading compared with a normal week this past year. 3× means three times the usual number of shares changed hands.",
    "volume": "Number of shares traded on the last day.",
    "turnover_cr": "Value of all shares traded on the last day.",
    "delivery": "Of the shares traded today, the share that buyers actually kept rather than sold again the same day. High (40%+) usually means real buying; low means day-trading.",
    "delivery_30d": "The same delivery share, averaged over the last 30 trading days: the stock's normal level.",
    "vs_50dma": "Price compared with its average over the last 50 trading days.",
    "rvol": "Today's volume compared with the 20 trading days before. 2.5× or more is the kind of jump big buyers leave behind.",
    "rvol_3d": "The last 3 days' average volume compared with the 20 days before them: catches buying spread over a few days.",
    "rvol_max": "The bigger of the two: today's volume jump or the 3-day volume jump.",
    "delivery_vs_5d": "Today's delivery share minus its average over the 5 days before, in points. Above 0 means more of today's buying was kept, not day-traded.",
    "deliv_qty_x": "Shares actually delivered today compared with the 5 days before.",
    "cmf": "Chaikin Money Flow over 20 days: is the stock closing near the day's high on big volume (above 0) or near the low (below 0)? Above 0.05 suggests steady buying.",
    "ad_slope": "Whether the accumulation/distribution line has been rising (above 0) or falling over the last 20 days, in days of normal volume per day.",
    "obv_vs_avg": "On-balance volume compared with its 20-day average, in days of normal volume. Above 0 means volume on up days is winning.",
    "ema_cross_days": "How many trading days ago the 5-day average (EMA) crossed above the 20-day one. 0 = today. Blank if it is below now or crossed more than 20 days ago.",
    "ema5_vs_20": "How far the 5-day EMA is above (or below) the 20-day EMA.",
    "rsi": "Momentum from 0 to 100. Under 30-35 is oversold, over 70 is overbought; 45-65 is fresh strength without being stretched.",
    "rsi_low_20": "The lowest RSI in the last 20 days. Under 35 with today's RSI above 50 means it came back from oversold.",
    "close_pos": "Where the stock closed within the day's range: 100 = at the high, 0 = at the low. Over 75 means buyers held it up into the close.",
    "candle": "Close compared with the day's open. Above 0 is a green candle.",
    "vs_avwap": "Price compared with the average price paid (by volume) since the lowest low of the last 60 days. Above 0 means buyers from the bottom are in profit.",
    "sales_yoy": "Sales in the latest year compared with the year before.",
    "profit_yoy": "Profit in the latest year compared with the year before. Blank if the year before was a loss.",
    "ocf": "Cash the business brought in from operations in the latest year. Above 0 is a must for most screens.",
    "promoter_chg_q": "Change in the founders' share since the quarter before, in percentage points.",
    "fii_chg_q": "Change in foreign funds' share since the quarter before, in percentage points.",
    "dii_chg_q": "Change in Indian funds' share since the quarter before, in percentage points.",
    "smart_chg_q": "The biggest of the promoter, FII and DII changes since the quarter before. Above 0 means at least one of them added.",
    "public_ni": "Share held by the public outside the funds: retail, HNIs and companies (Screener's 'Public').",
    "public_ni_chg_q": "Change in the public's share since the quarter before. Below 0 means smaller holders are selling, often to the funds or promoters.",
    "mcap": "What the whole company is worth at today's price: share price × number of shares.",
    "pe": "How many years of today's profit you pay for at this price. Lower is cheaper; compare with similar companies. Under 20 is cheap for most, over 40 is expensive.",
    "pb": "Price compared with the company's net worth on its books. Under 3 is usually reasonable; banks are judged mostly by this.",
    "peg": "P/E divided by profit growth: is the price fair for how fast it grows? Under 1 is attractive, over 2 is pricey.",
    "roe": "Profit made for every 100 of the owners' money in the business. Over 15% is good, over 20% is excellent.",
    "roe_3y": "ROE averaged over three years: shows whether good returns are steady or a one-off.",
    "roce": "Profit made on all the money in the business, borrowed money included. Over 15% is good.",
    "roa": "Profit made on everything the company owns. Over 10% is strong; banks are lower by nature.",
    "de": "Borrowed money compared with the owners' money. Under 0.5 is safe, over 1 is a lot. Banks and lenders are skipped, as borrowing is their business.",
    "sales_cagr_3y": "How fast sales grew each year over the last three years. Over 15% a year is strong.",
    "profit_cagr_3y": "How fast profit grew each year over the last three years. Over 15% a year is strong.",
    "q_sales_yoy": "Latest quarter's sales compared with the same quarter last year.",
    "q_profit_yoy": "Latest quarter's profit compared with the same quarter last year.",
    "opm": "Of every 100 of sales, what is left after running costs, before interest and tax. Higher means pricing power.",
    "npm": "Of every 100 of sales, what is left as final profit.",
    "interest_cover": "How many times operating profit covers the interest bill. Under 3 is a warning sign.",
    "div_yield": "Dividends paid over the last year, as a share of today's price.",
    "ev_ebitda": "Price of the whole business (debt included) compared with its yearly operating profit. Under 10 is cheap for most companies.",
    "cfo_conv": "How much of the reported profit actually came in as cash. Over 80% is healthy; low can mean profits that exist only on paper.",
    "promoter": "Share of the company held by its founders or controlling group.",
    "promoter_chg": "Change in the founders' share over the last year, in percentage points. Falling can be a warning.",
    "pledge": "Share of the founders' shares pledged as loan security. Above 0 is a risk; over 20% is a red flag.",
    "fii": "Share held by foreign investment funds.",
    "dii": "Share held by Indian mutual funds, insurers and banks.",
    "funds": "Share held by all investment funds, foreign and Indian.",
    "funds_chg": "Change in the funds' share over the last year, in percentage points. Rising means big investors are buying.",
    "fcf": "Cash left after running the business and paying for new plant and equipment, last year.",
    "fcf_neg_years": "In how many of the last three years the company spent more cash than it made. 0 is best.",
    "insiders": "Share held by the company's officers, directors and owners of over 10%.",
    "institutions": "Share held by funds and other institutions.",
    "short_float": "Share of tradable shares that investors have borrowed and sold, betting the price will fall. Over 10% is high.",
    "offex": "Share of today's trading done away from the exchanges (dark pools, retail brokers). The US stand-in for delivery.",
    "offex_20d": "Off-exchange share over the last 20 trading days.",
    "offex_chg": "Off-exchange share compared with its usual level. Below 0 means more trading moved onto the exchanges.",
    "short_days": "Days it would take short sellers to buy back their shares at normal volume. Over 5 is high.",
    "short_chg": "Change in shares sold short over the last month. Falling means fewer bets against the stock.",
    "insiders_chg": "Shares bought minus shares sold by insiders on the open market in the last 3 months, as a share of the company.",
    "insiders_net": "Money insiders put in (buys) minus money they took out (sales) in the last 3 months.",
    "institutions_chg": "Change in funds' holdings over the latest reported quarter. Rising means funds are buying.",
}

if IS_US:   # US ownership: no promoter/pledge; insiders, institutions and short interest instead
    for k in ("promoter", "promoter_chg", "pledge", "fii", "dii", "funds", "funds_chg", "delivery", "delivery_30d",
              "delivery_vs_5d", "deliv_qty_x", "promoter_chg_q", "fii_chg_q", "dii_chg_q", "smart_chg_q", "public_ni", "public_ni_chg_q"):  # no delivery data in the US
        METRICS.pop(k, None)
    METRICS.update({
        "insiders": ("Insider holding", "Owners", "%", "Officers, directors, 10% owners"),
        "institutions": ("Institutional holding", "Owners", "%", "Funds and other institutions"),
        "short_float": ("Short interest", "Owners", "% float", "Shares sold short, % of float"),
        "offex": ("Off-exchange today", "Price & volume", "%", "Share of volume traded off the exchanges (FINRA); US stand-in for delivery"),
        "offex_20d": ("Off-exchange, 20-day", "Price & volume", "%", "Off-exchange share over the last 20 days"),
        "offex_chg": ("Off-exchange vs usual", "Price & volume", "pts", "20-day off-exchange share minus its 1-year median; below 0 = more trading on the exchanges"),
        "short_days": ("Days to cover", "Owners", "days", "Short position ÷ average daily volume"),
        "short_chg": ("Short interest change, 1 mo", "Owners", "%", "This month's short position vs last month's"),
        "insiders_chg": ("Insider buying, 3 mo", "Owners", "pts", "Open-market buys minus sales by officers, directors and 10% owners (Form 4), last 3 months, % of shares"),
        "insiders_net": ("Insider net buying, 3 mo", "Owners", f"{CUR} M", "Value bought minus value sold on the open market (Form 4), last 3 months"),
        "institutions_chg": ("Funds change, last quarter", "Owners", "pts", "Change in funds' holdings over the latest reported quarter (13F; funds that filed both quarters), % of shares"),
    })

PRESETS = [
    # Dec 2026 backtest (2011-2026, ~1,550 NSE stocks): the top 20% by 6-month return, in an uptrend and near the
    # high, beat the average stock by ~2.5% per 60 trading days, in both halves of the period and in down markets.
    {"id": "trend", "name": "Trend leaders", "desc": "Top 20% over 6 months, rising, near the high",
     "cols": ["rs_6m", "ret_6m", "vs_200dma", "from_high"],
     "rules": [["rs_6m", ">", 80], ["vs_200dma", ">", 0], ["vs_50dma", ">", 0], ["from_high", ">", -15], ["mcap", ">", 500]]},
    {"id": "volume-shock", "name": "Volume shock", "desc": "Big volume on solid businesses",
     # delivery (Nov 2026): about half of the bare volume spikes were mostly same-day trading (5-14% delivered);
     # 30%+ keeps ~4 a day over the last 20 sessions, never none
     "rules": [["spike_x", ">", 6], ["volume", ">", 10000], ["mcap", ">", 500], ["pe", "<", 40], ["roe", ">", 12], ["de", "<", 1],
               ["delivery", ">", 30]]},
    {"id": "quality", "name": "Quality at a fair price", "desc": "High returns, low debt, not expensive",
     "rules": [["roe", ">", 15], ["roce", ">", 15], ["de", "<", 0.5], ["pe", "<", 30], ["mcap", ">", 500]]},
    {"id": "growers", "name": "Fast growers", "desc": "Sales and profit up 20%+ a year",
     "rules": [["sales_cagr_3y", ">", 20], ["profit_cagr_3y", ">", 20], ["roe", ">", 12], ["mcap", ">", 500]]},
    {"id": "breakout", "name": "Near the high, with volume", "desc": "Within 5% of 52-week high on 2× volume",
     "rules": [["from_high", ">", -5], ["spike_x", ">", 2], ["delivery", ">", 40], ["mcap", ">", 500]]},
    {"id": "cash", "name": "Cash machines", "desc": "Profit that turns into cash",
     "rules": [["cfo_conv", ">", 90], ["fcf_neg_years", "<", 1], ["de", "<", 0.5], ["roe", ">", 15]]},
] + [
    # Dad's two Gemini prompts (6 Dec 2026): big buyers stepping in at a bottom, and retail selling to funds.
    # Rules are "above"/"below", so "at least 20% off the high" is from_high below -20, "crossed in the last 3
    # sessions" is ema_cross_days below 3 (0, 1 or 2), and "RVOL today or 3-day" uses the larger of the two.
    {"id": "bottom-strict", "name": "Bottom buying (strict)", "desc": "Every rule, tight: 2.5× volume",
     "cols": ["from_high", "rvol", "delivery", "cmf", "rsi", "ema_cross_days"],
     "rules": (BOTTOM := [["price", ">", 50], ["mcap", ">", 1000], ["from_high", "<", -20], ["ema_cross_days", "<", 3],
                         ["rvol_max", ">", 2.5], ["candle", ">", 0], ["close_pos", ">", 75], ["cmf", ">", 0.05],
                         ["obv_vs_avg", ">", 0], ["rsi", ">", 45], ["rsi", "<", 65], ["delivery_vs_5d", ">", 0],
                         ["pledge", "<", 20]])},
    {"id": "bottom", "name": "Bottom buying", "desc": "Volume and buying at a low",
     "cols": ["from_high", "rvol", "delivery", "cmf", "rsi", "ema_cross_days"],
     "rules": (BOTTOM_RELAXED := [r for r in [["ema_cross_days", "<", 5] if r[0] == "ema_cross_days" else
                                             ["rvol_max", ">", 1.5] if r[0] == "rvol_max" else r for r in BOTTOM]
                                 if r[0] != "close_pos"])},
    {"id": "smart-money", "name": "Smart money", "desc": "Public sells, funds buy",
     "cols": ["from_high", "sales_yoy", "profit_yoy", "public_ni_chg_q", "fii_chg_q", "dii_chg_q", "promoter_chg_q"],
     "rules": (SMART := [["mcap", ">", 1000], ["sales_yoy", ">", 10], ["sales_cagr_3y", ">", 10], ["profit_yoy", ">", 10],
                        ["profit_cagr_3y", ">", 10], ["ocf", ">", 0], ["public_ni_chg_q", "<", 0], ["smart_chg_q", ">", 0],
                        ["from_high", "<", -20], ["vs_50dma", ">", -10]])},
]

if IS_US:   # the same ideas sized for the US ($ millions), plus US-flavoured ones
    PRESETS = [
        {"id": "trend", "name": "Trend leaders", "desc": "Top 20% over 6 months, rising, near the high",
         "cols": ["rs_6m", "ret_6m", "vs_200dma", "from_high"],
         "rules": [["rs_6m", ">", 80], ["vs_200dma", ">", 0], ["vs_50dma", ">", 0], ["from_high", ">", -15], ["mcap", ">", 1000]]},
        {"id": "volume-shock", "name": "Volume shock", "desc": "Big volume on solid businesses",
         # India's six rules, sized for the US: weekly volume spikes are smaller in big US stocks, so 2.5x
         # finds about as many a day (9 on average over 20 days to 25 Nov 2026, never none) as 6x does in India.
         "rules": [["spike_x", ">", 2.5], ["turnover_cr", ">", 1], ["mcap", ">", 300], ["pe", "<", 40], ["roe", ">", 12], ["de", "<", 1]]},
        {"id": "quality", "name": "Quality at a fair price", "desc": "High returns, low debt, not expensive",
         "rules": [["roe", ">", 15], ["roce", ">", 15], ["de", "<", 0.5], ["pe", "<", 30], ["mcap", ">", 1000]]},
        {"id": "growers", "name": "Fast growers", "desc": "Sales and profit up 20%+ a year",
         "rules": [["sales_cagr_3y", ">", 20], ["profit_cagr_3y", ">", 20], ["roe", ">", 12], ["mcap", ">", 300]]},
        {"id": "breakout", "name": "Near the high, with volume", "desc": "Within 5% of 52-week high on 2× volume",
         "rules": [["from_high", ">", -5], ["spike_x", ">", 2], ["mcap", ">", 300]]},
        {"id": "cash", "name": "Cash machines", "desc": "Profit that turns into cash",
         "rules": [["cfo_conv", ">", 90], ["fcf_neg_years", "<", 1], ["de", "<", 0.5], ["roe", ">", 15]]},
        {"id": "squeeze", "name": "Short squeeze watch", "desc": "Heavily shorted, volume surging",
         "rules": [["short_float", ">", 15], ["spike_x", ">", 2], ["mcap", ">", 300]]},
    ]

_db_lock = threading.Lock()


def db():
    conn = connect()
    ensure_schema(conn, "universe", SCHEMA)
    if not getattr(db, "_migrated", False):
        for col in NEW_COLS:
            try:
                conn.execute(f"ALTER TABLE universe ADD COLUMN {col}")
            except Exception:
                pass
        conn.commit()
        db._migrated = True
    return conn


def candidates(conn) -> pd.DataFrame:
    if IS_US:
        return _candidates_us(conn)
    return _candidates_in(conn)


def _candidates_us(conn) -> pd.DataFrame:
    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM daily WHERE exch='US' ORDER BY date DESC LIMIT 20")]
    q = f"""SELECT d.isin, SUM(d.turnover)/{len(dates)}.0 AS avg_t, s.ticker AS symbol, s.cik AS bse_code,
              s.yahoo, s.name FROM daily d JOIN us_symbols s ON s.ticker = d.isin
            WHERE d.date IN ({",".join("?" * len(dates))}) GROUP BY d.isin HAVING avg_t >= ?"""
    return pd.read_sql_query(q, conn, params=(*dates, MIN_TURNOVER))


def _candidates_in(conn) -> pd.DataFrame:
    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM daily WHERE exch='NSE' ORDER BY date DESC LIMIT 20")]
    q = f"""SELECT isin, SUM(turnover)/{len(dates)}.0 AS avg_t,
              MAX(CASE WHEN exch='NSE' THEN symbol END) AS nse, MAX(CASE WHEN exch='BSE' THEN code END) AS bse_code,
              MAX(CASE WHEN exch='BSE' THEN symbol END) AS bse, MAX(CASE WHEN exch='BSE' THEN name END) AS bse_name,
              MAX(CASE WHEN exch='NSE' THEN name END) AS nse_name
            FROM daily WHERE date IN ({",".join("?" * len(dates))}) GROUP BY isin HAVING avg_t >= ?"""
    df = pd.read_sql_query(q, conn, params=(*dates, MIN_TURNOVER))
    df["yahoo"] = np.where(df["nse"].notna(), df["nse"] + ".NS", df["bse"] + ".BO")
    df["symbol"] = df["nse"].fillna(df["bse"])
    df["name"] = df["bse_name"].fillna(df["nse_name"])
    return df


COLS = ["isin", "symbol", "bse_code", "yahoo", "name", "sector", "industry", "shares_cr", "ttm_profit", "ttm_sales",
        "equity", "roe", "roe_3y", "roce", "roa", "de", "sales_cagr_3y", "profit_cagr_3y", "cfo_conv", "fcf",
        "fcf_neg_years", "asset_turnover", "updated", "error", "opm", "npm", "interest_cover", "q_sales_yoy",
        "q_profit_yoy", "div_yield", "ev_ebitda", "lender", "insiders", "institutions", "short_float", "short_days", "short_chg",
        "sales_yoy", "profit_yoy", "ocf"]


def _row(c: pd.Series, f: dict | None, err: str | None) -> tuple:
    a0 = (f or {}).get("annual", [{}])[0] if (f or {}).get("annual") else {}
    neg = sum(1 for a in ((f or {}).get("annual") or [])[:3] if (a.get("free_cash_flow") or 0) < 0)
    eq = (f["market_cap_cr"] / f["pb"]) if f and f.get("pb") and f.get("market_cap_cr") else None
    g = (f or {}).get
    return (c["isin"], c["symbol"], c["bse_code"], c["yahoo"], c["name"], g("sector"), g("industry"),
            g("shares_cr"), g("ttm_net_profit"), g("ttm_sales"), eq,
            g("roe_pct"), g("roe_3y_avg_pct"), g("roce_pct"), g("roa_pct"), g("debt_to_equity"),
            g("sales_cagr_3y_pct"), g("profit_cagr_3y_pct"), a0.get("cfo_to_profit_plus_dep_pct"),
            a0.get("free_cash_flow"), neg if f else None, g("asset_turnover"), date.today().isoformat(), err,
            g("opm_pct"), g("npm_pct"), g("interest_cover"), g("q_sales_yoy_pct"), g("q_profit_yoy_pct"),
            g("div_yield_pct"), g("ev_ebitda"), int(is_lender(g("sector"), g("industry"))) if f else None,
            g("insiders_pct"), g("institutions_pct"), g("short_pct_float"), g("short_ratio_days"), g("short_chg_1m_pct"),
            *_yearly(f))


def _growth(new, old):
    if new is None or old is None or old <= 0:   # from a loss or zero, growth % means nothing
        return None
    return round((new / old - 1) * 100, 1)


def _yearly(f: dict | None) -> tuple:
    """Last year's sales and profit growth and operating cash flow, from the yearly results."""
    a = (f or {}).get("annual") or []
    if not a:
        return (None, None, None)
    a0, a1 = a[0], (a[1] if len(a) > 1 else {})
    return (_growth(a0.get("sales"), a1.get("sales")), _growth(a0.get("net_profit"), a1.get("net_profit")),
            a0.get("operating_cash_flow"))


def fill_yearly_from_cache(conn=None) -> int:
    """One-off (Dec 2026): fill sales_yoy / profit_yoy / ocf for every company from the fundamentals already
    cached, so the new measures work tonight instead of after a week of rolling refreshes."""
    import json
    conn = conn or db()
    n = 0
    for r in conn.execute("SELECT u.isin, c.value FROM universe u JOIN cache c ON c.key = 'fund:' || u.yahoo "
                          "WHERE u.error IS NULL").fetchall():
        conn.execute("UPDATE universe SET sales_yoy=?, profit_yoy=?, ocf=? WHERE isin=?", (*_yearly(json.loads(r[1])), r[0]))
        n += 1
    conn.commit()
    return n


def refresh(limit: int | None = None, max_age_days: int = 7, force: list[str] | None = None,
            pause: float = 0.6, only: list[str] | None = None) -> dict:
    """Fetch fundamentals for companies that are missing, failed (retried after a day) or older than
    max_age_days; `force` = ISINs to refresh now (e.g. results just out); `only` = these symbols now, no others.

    One at a time with a short pause: Yahoo answers a burst with empty data, which must not be
    mistaken for "this company has no financials". Several empties in a row -> long pause."""
    conn = db()
    cands = candidates(conn)
    have = {r["isin"]: (r["updated"], r["error"]) for r in conn.execute("SELECT isin, updated, error FROM universe")}
    today = date.today()

    def due(i):
        if max_age_days <= 0 or (force and i in force):   # 0 = re-fetch everything, failures included
            return True
        if i not in have:
            return True
        upd, err = have[i]
        age = (today - date.fromisoformat(upd)).days
        return age >= (1 if err else max_age_days)

    todo = cands[cands["symbol"].isin(only)] if only else cands[[due(i) for i in cands["isin"]]]
    todo = todo.assign(_age=[(have.get(i) or ("0000-00-00",))[0] for i in todo["isin"]]).sort_values("_age")
    if limit:
        todo = todo.head(limit)
    stats = {"universe": len(cands), "todo": len(todo), "ok": 0, "failed": 0}
    empties = 0
    for i, (_, c) in enumerate(todo.iterrows()):
        f, err = None, None
        for attempt in range(3):
            try:
                f = fundamentals.fetch(c["yahoo"], with_sector=True)
                empties = 0
                if IS_US:   # official yearly numbers from 10-K filings replace Yahoo's where the SEC has them
                    row = conn.execute("SELECT cik FROM us_symbols WHERE ticker=?", (c["isin"],)).fetchone()
                    if row and row["cik"]:
                        from .sec_financials import upgrade
                        f = upgrade(f, row["cik"])
                break
            except LookupError as e:
                err = str(e)[:200]
                empties += 1
                if empties >= 5:           # looks like throttling, not missing data
                    log.warning("universe: %d empty replies in a row, pausing", empties)
                    time.sleep(120)
                    empties = 0
                    continue
                break
            except Exception as e:
                err = str(e)[:200]
                time.sleep(10 * (attempt + 1))
        had = have.get(c["isin"])
        if not f and had and not had[1]:
            # Yahoo refusing us (26 Dec 2026: 12 of 12 failed in a test) must not blank good numbers. The row
            # keeps its old date, so it is first in line next time.
            stats["failed"] += 1
            stats["kept"] = stats.get("kept", 0) + 1
            time.sleep(pause)
            continue
        with _db_lock:
            conn.execute(f"INSERT OR REPLACE INTO universe ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})",
                         _row(c, f, None if f else err))
            if f:
                cache_put(conn, f"fund:{c['yahoo']}", f)
            conn.commit()
            if f and IS_US:
                snapshot_owners(conn, c["isin"])
        stats["ok" if f else "failed"] += 1
        if i and i % 100 == 0:
            log.info("universe: %d/%d (%d failed)", i, len(todo), stats["failed"])
        time.sleep(pause)
    return stats


_pm_cache: dict = {}


_pm_lock = __import__("threading").Lock()


def price_metrics(conn) -> tuple[str, pd.DataFrame]:
    """A year of prices boiled down to one row per company. Takes ~20 s, so it is built once per trading day
    and kept three ways: in memory, on disk (survives restarts; shared with the evening job, which builds it
    right after the day's prices land), and behind a lock (visitors wait for the one build in progress
    instead of each starting their own)."""
    from .config import DATA_DIR, MARKET
    day = conn.execute("SELECT max(date) FROM daily").fetchone()[0]
    rows = conn.execute("SELECT count(*) FROM daily WHERE date=?", (day,)).fetchone()[0]
    latest = f"{day}-{rows}-v6"  # prices still arriving for the day -> a new key, never a frozen half-day
    if IS_US:                    # FINRA's file lands after our prices: its arrival is a new key too
        from .offex import latest_day
        latest += "-" + (latest_day(conn) or "none")
    if _pm_cache.get("day") == latest:
        return _pm_cache["val"]
    with _pm_lock:
        if _pm_cache.get("day") == latest:
            return _pm_cache["val"]
        f = DATA_DIR / f"price-metrics-{MARKET['code']}-{latest}.pkl"
        val = None
        if f.exists():
            try:
                val = pd.read_pickle(f)
            except Exception:
                val = None
        if val is None:
            val = _price_metrics(conn)
            try:
                tmp = f.with_suffix(f".{os.getpid()}.tmp")   # two processes never share a temp file
                pd.to_pickle(val, tmp)
                tmp.replace(f)                       # atomic: readers never see half a file
                for old in DATA_DIR.glob(f"price-metrics-{MARKET['code']}-*.pkl"):
                    if old != f:
                        old.unlink(missing_ok=True)
            except Exception as e:
                log.warning("price metrics not saved to disk: %s", e)
        _pm_cache.update(day=latest, val=val)
        return val


def _offex(conn, vol: pd.DataFrame, since: str) -> pd.DataFrame:
    """US stand-in for delivery: off-exchange share of volume (FINRA), its 20-day level, and that level
    against the stock's own last year (percentage points). Latest FINRA day may be a day behind prices."""
    try:
        o = pd.read_sql_query("SELECT date, symbol isin, off_vol FROM offex WHERE date >= ?", conn, params=(since,))
    except Exception:
        return pd.DataFrame()
    if o.empty:
        return pd.DataFrame()
    off = o.pivot_table(index="date", columns="isin", values="off_vol", aggfunc="sum").sort_index()
    v = vol.reindex(index=off.index, columns=off.columns)
    pct = (off / v * 100).where((v > 0) & (off <= v * 1.05)).clip(upper=100)   # bad days (volume revised) drop out
    roll = (off.rolling(20, min_periods=10).sum() / v.where(off.notna()).rolling(20, min_periods=10).sum() * 100).clip(upper=100)
    return pd.DataFrame({"offex": pct.iloc[-1], "offex_20d": roll.iloc[-1],
                         "offex_chg": roll.iloc[-1] - roll.median()})


def _price_metrics(conn) -> tuple[str, pd.DataFrame]:
    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM daily WHERE exch=? ORDER BY date DESC LIMIT 252", (PRIMARY_EXCH,))]
    df = pd.read_sql_query(
        "SELECT date, isin, SUM(volume) vol, SUM(turnover) t, SUM(deliv_qty) dq, SUM(CASE WHEN deliv_qty IS NOT NULL THEN volume END) dv, "
        f"COALESCE(MAX(CASE WHEN exch='{PRIMARY_EXCH}' THEN close END), MAX(close)) close, "
        f"COALESCE(MAX(CASE WHEN exch='{PRIMARY_EXCH}' THEN prev_close END), MAX(prev_close)) prev, "
        f"COALESCE(MAX(CASE WHEN exch='{PRIMARY_EXCH}' THEN open END), MAX(open)) open, "
        f"COALESCE(MAX(CASE WHEN exch='{PRIMARY_EXCH}' THEN high END), MAX(high)) high, "
        f"COALESCE(MAX(CASE WHEN exch='{PRIMARY_EXCH}' THEN low END), MAX(low)) low "
        f"FROM daily WHERE date >= ? GROUP BY date, isin", conn, params=(dates[-1],))
    for c in ("vol", "t", "dq", "dv", "close", "prev", "open", "high", "low"):   # floats: 0/0 must give NaN, not raise (US has no delivery data)
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    from .actions import adjust
    df = adjust(df, conn, price_cols=("close", "prev", "open", "high", "low"), volume_cols=("vol", "dq", "dv"))
    today = dates[0]
    close = df.pivot_table(index="date", columns="isin", values="close", aggfunc="last").sort_index()
    piv = {k: df.pivot_table(index="date", columns="isin", values=k, aggfunc="last").sort_index()
                .reindex(index=close.index, columns=close.columns) for k in ("open", "high", "low")}
    high = piv["high"].fillna(close)   # a day without a high/low on file counts as a flat day at the close
    low = piv["low"].fillna(close)
    opn = piv["open"].fillna(close)
    vol = df.pivot_table(index="date", columns="isin", values="vol", aggfunc="sum").sort_index()
    dq = df.pivot_table(index="date", columns="isin", values="dq", aggfunc=lambda x: x.sum(min_count=1)).sort_index()
    dv = df.pivot_table(index="date", columns="isin", values="dv", aggfunc=lambda x: x.sum(min_count=1)).sort_index()   # volume on exchanges that reported delivery
    g = df[df["date"] == today].groupby("isin")
    last = pd.DataFrame({"close": g["close"].last(), "prev": g["prev"].last(), "vol": g["vol"].sum(),
                         "t": g["t"].sum(), "dq": g["dq"].sum(min_count=1), "dv": g["dv"].sum(min_count=1)})   # no delivery data -> NaN, not 0%

    def ret(n):
        base = close.iloc[-n - 1] if len(close) > n else close.iloc[0]
        return (close.iloc[-1] / base - 1) * 100

    out = pd.DataFrame({
        "price": close.iloc[-1],
        "change_1d": (last["close"] / last["prev"] - 1) * 100,
        "ret_1w": ret(5), "ret_1m": ret(21), "ret_3m": ret(63), "ret_6m": ret(126), "ret_1y": ret(len(close) - 1),
        # 52-week high = highest intraday high of the last 250 sessions (Screener / Chartink definition; Dec 2026,
        # was the highest close before)
        "from_high": (close.iloc[-1] / high.tail(250).max() - 1) * 100,
        "vs_200dma": (close.iloc[-1] / close.tail(200).mean() - 1) * 100,
        "spike_x": vol.tail(5).mean() / vol.mean(),
        "volume": last["vol"], "turnover_cr": last["t"] / MARKET["unit"],
        "delivery": last["dq"] / last["dv"] * 100,
        "delivery_30d": (dq.tail(30).sum() / dv.tail(30).where(dq.tail(30).notna()).sum()) * 100,
    })
    from .indicators import accumulation
    vol_w = vol.reindex(index=close.index, columns=close.columns)
    acc = accumulation(opn, high, low, close, vol_w,
                       None if IS_US else dq.reindex(index=close.index, columns=close.columns),
                       None if IS_US else dv.reindex(index=close.index, columns=close.columns))
    out = out.join(acc, how="left")
    if IS_US:
        out = out.join(_offex(conn, vol, dates[-1]), how="left")
        for k in ("offex", "offex_20d", "offex_chg"):   # no FINRA data yet: blank columns, never missing ones
            if k not in out.columns:
                out[k] = float("nan")
    # 3-month trend for list sparklines: ~63 closes, thinned to 32 points
    tail = close.tail(63)
    out["spark"] = pd.Series({k: [round(float(x), 4) for x in tail[k].dropna().values[::2]] for k in tail.columns})
    out = out[out.index.isin(last.index)]
    return today, out


def missing_financials(conn) -> int:
    """Companies that trade enough to be screened but have no financials yet (mostly recent listings), so
    no screen can pick them. India counts equity shares only (ISIN type 01), not bonds or fund units."""
    q = "SELECT count(*) FROM universe WHERE error IS NOT NULL"
    if not IS_US:
        q += " AND isin LIKE 'INE%' AND substr(isin, 8, 2) = '01'"
    try:
        return conn.execute(q).fetchone()[0]
    except Exception:
        return 0


def table(conn) -> tuple[str, pd.DataFrame]:
    """Every universe company with fundamentals and today's price metrics, as one frame."""
    db()   # make sure the table (and newer columns) exist, e.g. on a brand-new market database
    today, pm = price_metrics(conn)
    u = pd.read_sql_query("SELECT * FROM universe WHERE error IS NULL", conn).set_index("isin")
    df = u.join(pm, how="inner")
    for n in ("3m", "6m"):   # Dec 2026 backtest: relative strength was the steadiest signal over 16 years in India
        df[f"rs_{n}"] = df[f"ret_{n}"].rank(pct=True) * 100
    if IS_US:
        return today, _owner_changes(conn, _valuation(df))
    try:
        from .ownership import db as _odb
        _odb()
        o = pd.read_sql_query("SELECT isin, promoter, promoter_1y, pledge, fii, dii, fii_1y, dii_1y, public_ni, "
                              "promoter_1q, fii_1q, dii_1q, public_ni_1q FROM ownership", conn).set_index("isin")
        df = df.join(o, how="left")
        df["promoter_chg_q"] = df["promoter"] - df["promoter_1q"]
        df["fii_chg_q"] = df["fii"] - df["fii_1q"]
        df["dii_chg_q"] = df["dii"] - df["dii_1q"]
        df["smart_chg_q"] = df[["promoter_chg_q", "fii_chg_q", "dii_chg_q"]].max(axis=1, skipna=True)
        df["public_ni_chg_q"] = df["public_ni"] - df["public_ni_1q"]
        df["promoter_chg"] = df["promoter"] - df["promoter_1y"]
        df["funds"] = df["fii"] + df["dii"]
        df["funds_chg"] = df["funds"] - (df["fii_1y"] + df["dii_1y"])
    except Exception as e:
        log.warning("ownership not joined: %s", e)
    return today, _valuation(df)


OWNER_HIST = """CREATE TABLE IF NOT EXISTS owner_hist (
    isin TEXT NOT NULL, day TEXT NOT NULL, insiders REAL, institutions REAL, short_float REAL,
    PRIMARY KEY (isin, day))"""


def snapshot_owners(conn, isin: str | None = None) -> int:
    """US: keep a dated copy of each company's ownership so changes over time can be screened
    (Yahoo only gives today's numbers). One row per company per day."""
    ensure_schema(conn, "owner_hist", OWNER_HIST)
    q = ("INSERT OR REPLACE INTO owner_hist SELECT isin, updated, insiders, institutions, short_float FROM universe "
         "WHERE error IS NULL AND (insiders IS NOT NULL OR institutions IS NOT NULL)" + (" AND isin=?" if isin else ""))
    n = conn.execute(q, (isin,) if isin else ()).rowcount
    conn.commit()
    return n


def _owner_changes(conn, df: pd.DataFrame) -> pd.DataFrame:
    """US ownership changes from SEC filings: insider net buying over 3 months (Form 4) and the change in
    funds' holdings over the latest reported quarter (13F). See us_owners.py."""
    try:
        from .us_owners import changes
        return df.join(changes(conn)[["insiders_chg", "insiders_net", "institutions_chg"]], how="left")
    except Exception as e:
        log.warning("ownership changes not joined: %s", e)
        for k in ("insiders_chg", "insiders_net", "institutions_chg"):
            df[k] = float("nan")
        return df


def _valuation(df: pd.DataFrame) -> pd.DataFrame:
    """Market cap and price ratios from today's price (both markets)."""
    df["mcap"] = df["price"] * df["shares_cr"]
    df["pe"] = np.where(df["ttm_profit"] > 0, df["mcap"] / df["ttm_profit"], np.nan)
    df["pb"] = np.where(df["equity"] > 0, df["mcap"] / df["equity"], np.nan)
    df["peg"] = np.where((df["profit_cagr_3y"] > 0) & df["pe"].notna(), df["pe"] / df["profit_cagr_3y"], np.nan)
    return df


def _cond(df: pd.DataFrame, key: str, op: str, val) -> pd.Series:
    """Which companies pass one rule. A blank measure fails, with two exceptions noted below."""
    col = df[key]
    if isinstance(val, str) and val.startswith("@"):
        if val[1:] not in df.columns:
            return pd.Series(True, index=df.index)
        other = df[val[1:]]           # compare two measures, e.g. ROE above ROCE
        cond = ((col > other) if op == ">" else (col < other)) & other.notna()
    else:
        cond = (col > val) if op == ">" else (col < val)
    cond &= col.notna()
    if key == "de" and "lender" in df.columns:
        cond |= df["lender"].fillna(0).astype(bool)   # debt/equity doesn't apply to lenders
    if key == "pledge" and op == "<":
        cond |= col.isna()   # Dec 2026: NSE reports pledge for its companies (0 = none); BSE-only ones have no figure
    return cond


def _mask(df: pd.DataFrame, rules: list) -> tuple[pd.Series, list]:
    """Companies that pass every rule, and the rules whose data didn't load (skipped, never filtered silently)."""
    mask = pd.Series(True, index=df.index)
    skipped = []
    for key, op, val in rules:
        if key not in df.columns:
            skipped.append(METRICS.get(key, (key,))[0])
            continue
        mask &= _cond(df, key, op, val)
    return mask, skipped


def combine_masks(masks: list[pd.Series]) -> pd.Series:
    """Several screens at once (Dec 2026, Dad: "screen 1 + 2 + 3"): a stock must pass every one, so each
    screen added narrows the list (Parth, 9 Dec: no "any of", it gives too many). No screens = nothing passes."""
    if not masks:
        return pd.Series(dtype=bool)
    out = masks[0].copy()
    for m in masks[1:]:
        out &= m
    return out


def run_combined(screens: list[dict], conn=None, limit: int = 200) -> dict:
    """screens = [{"key", "name", "rules"}, ...] (each with its own edits). Same result shape as run_rules, plus
    each screen's own count."""
    conn = conn or db()
    today, df = table(conn)
    hits, counts, skipped = combine_frame(df, screens)
    newest = conn.execute("SELECT max(updated), min(updated), count(*) FROM universe").fetchone()
    return {"day": today, "universe": len(df), "hits": hits.head(limit).reset_index().to_dict("records"),
            "skipped": skipped, "counts": counts, "total": len(hits),
            "fund_updated": newest[0], "fund_oldest": newest[1], "fund_count": newest[2]}


def combine_frame(df: pd.DataFrame, screens: list[dict]) -> tuple[pd.DataFrame, dict, list]:
    """The companies passing every screen (biggest first), each screen's own count, and rules skipped for
    missing data."""
    masks, skipped = [], []
    for sc in screens:
        m, sk = _mask(df, sc["rules"])
        masks.append(m)
        skipped += [x for x in sk if x not in skipped]
    hits = df[combine_masks(masks).reindex(df.index, fill_value=False)].sort_values("mcap", ascending=False)
    return hits, {sc["key"]: int(m.sum()) for sc, m in zip(screens, masks)}, skipped


def run_rules(rules: list, conn=None, limit: int = 200) -> dict:
    conn = conn or db()
    today, df = table(conn)
    total = len(df)
    mask, skipped = _mask(df, rules)
    hits = df[mask].copy()
    sort_key = next((k for k, _, _ in rules if k == "spike_x"), "mcap")
    if sort_key in hits.columns:
        hits = hits.sort_values(sort_key, ascending=False)
    hits = hits.head(limit)
    newest = conn.execute("SELECT max(updated), min(updated), count(*) FROM universe").fetchone()
    return {"day": today, "universe": total, "hits": hits.reset_index().to_dict("records"), "skipped": skipped,
            "fund_updated": newest[0], "fund_oldest": newest[1], "fund_count": newest[2]}


# The Screener lists these by default; the others stay usable by link. Screens are combined in the Screener
# ("Smart money + bottom buying" was a preset until 9 Dec 2026; its link now opens that combination).
COMBO_REDIRECTS = {"smart-money-trigger": "smart-money,bottom"}
SHOWN_PRESETS = ["trend", "volume-shock", "quality", "bottom", "smart-money", "cash"]


def rule_label(key: str, op: str, val) -> str:
    """'ROE above 12%' style text for a rule."""
    name, _, unit, _ = METRICS.get(key, (key, "", "", ""))
    if isinstance(val, str) and val.startswith("@"):
        return f"{name} {'above' if op == '>' else 'below'} {METRICS.get(val[1:], (val[1:],))[0]}"
    v = f"{val:,.0f}" if abs(val) >= 1000 else f"{val:g}"
    pre, u = "", ""
    if unit in ("%", "×"):
        u = unit
    elif unit.startswith(MARKET["cur"]):
        pre, u = MARKET["cur"], " " + unit[len(MARKET["cur"]):].strip() if unit[len(MARKET["cur"]):].strip() else ""
    elif unit:
        u = " " + unit
    return f"{name.split(' (')[0]} {'above' if op == '>' else 'below'} {pre}{v}{u}"


def funnel(rules: list, conn=None) -> dict:
    """Run a screen and count how many companies are left after each rule, in order (the evening run's
    'why these' panel). Same engine and same result as the Screener."""
    conn = conn or db()
    res = run_rules(rules, conn, limit=500)
    today, df = table(conn)
    left = pd.Series(True, index=df.index)
    steps = []
    for key, op, val in rules:
        if key not in df.columns:
            continue
        if isinstance(val, str) and val.startswith("@") and val[1:] not in df.columns:
            continue
        left &= _cond(df, key, op, val)
        steps.append([rule_label(key, op, val), int(left.sum())])
    res["steps"] = steps
    return res
