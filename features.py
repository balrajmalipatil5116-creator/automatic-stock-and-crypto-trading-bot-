import numpy as np
import pandas as pd
from indicators import add_indicators

FEATURES = [
    "ret_1", "ret_3", "ret_6", "ret_12", "sma_ratio", "px_vs_slow", "rsi",
    "vol_20", "vol_z", "range_pct", "tod_sin", "tod_cos",
    # regime / context features (all computable from the last ~60 bars, so live inference still works)
    "ret_30", "vol_ratio", "ret_z", "dist_hi20", "dist_lo20", "vol_trend",
]
# Whole-market context from SPY bars (a stock's 5-minute move mostly follows the market).
MKT_FEATURES = ["mkt_ret_6", "mkt_ret_30", "mkt_vol_20", "mkt_trend", "rel_ret_6"]
MARKET_SYMBOL = "SPY"


def market_features(mkt: pd.DataFrame) -> pd.DataFrame:
    """SPY bars (date, close, ...) -> market features indexed by bar time. Uses only past/current bars."""
    m = mkt.sort_values("date").drop_duplicates("date").reset_index(drop=True)
    c = m["close"]
    out = pd.DataFrame({
        "mkt_ret_6": c.pct_change(6),
        "mkt_ret_30": c.pct_change(30),
        "mkt_vol_20": c.pct_change().rolling(20).std(),
        "mkt_trend": c / c.rolling(30).mean() - 1,
    })
    out.index = pd.to_datetime(m["date"])
    return out


def build_features(df: pd.DataFrame, mkt: pd.DataFrame = None) -> pd.DataFrame:
    """df needs columns: date, open, high, low, close, volume (5-min bars).
    mkt (optional): SPY bars with the same columns; adds the MKT_FEATURES columns."""
    d = add_indicators(df).copy()
    c = d["close"]
    d["ret_3"] = c.pct_change(3)
    d["ret_6"] = c.pct_change(6)
    d["ret_12"] = c.pct_change(12)
    d["sma_ratio"] = d["sma_fast"] / d["sma_slow"] - 1
    d["px_vs_slow"] = c / d["sma_slow"] - 1
    v = d["volume"].astype(float)
    d["vol_z"] = (v - v.rolling(30).mean()) / v.rolling(30).std().replace(0, np.nan)
    d["range_pct"] = (d["high"] - d["low"]) / c
    d["ret_30"] = c.pct_change(30)
    vol5 = d["ret_1"].rolling(5).std()
    d["vol_ratio"] = vol5 / d["vol_20"].replace(0, np.nan) - 1          # is volatility expanding or fading?
    d["ret_z"] = d["ret_6"] / (d["vol_20"].replace(0, np.nan) * np.sqrt(6))   # move size in "normal move" units
    d["dist_hi20"] = c / d["high"].rolling(20).max() - 1                 # how far below the recent high
    d["dist_lo20"] = c / d["low"].rolling(20).min() - 1                  # how far above the recent low
    d["vol_trend"] = v.rolling(5).mean() / v.rolling(30).mean().replace(0, np.nan) - 1
    t = pd.to_datetime(d["date"])
    mins = t.dt.hour * 60 + t.dt.minute
    d["tod_sin"] = np.sin(2 * np.pi * mins / 1440)
    d["tod_cos"] = np.cos(2 * np.pi * mins / 1440)
    if mkt is not None and len(mkt) > 35:
        mf = market_features(mkt)
        aligned = mf.reindex(pd.to_datetime(d["date"]), method="ffill", tolerance=pd.Timedelta("10min"))
        for col in mf.columns:
            d[col] = aligned[col].values
        d["rel_ret_6"] = d["ret_6"] - d["mkt_ret_6"]          # is the stock beating or lagging the market?
    else:
        for col in MKT_FEATURES:
            d[col] = np.nan
    return d
