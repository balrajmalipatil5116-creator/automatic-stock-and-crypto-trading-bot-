import logging
import os
import time

import joblib
import pandas as pd

import config
from features import MARKET_SYMBOL, build_features

log = logging.getLogger("model")
_bundle = None
_mkt = {"t": 0.0, "df": None}
MKT_TTL = 60  # seconds; SPY bars only change every 5 minutes


def _load():
    global _bundle
    if _bundle is None:
        if not os.path.exists("model.joblib"):
            raise FileNotFoundError("model.joblib not found. Run: python train_model.py")
        _bundle = joblib.load("model.joblib")
    return _bundle


def market_bars():
    """Recent SPY 5-minute bars (cached). Alpaca if keys exist, otherwise Yahoo."""
    now = time.time()
    if _mkt["df"] is not None and now - _mkt["t"] < MKT_TTL:
        return _mkt["df"]
    df = None
    if config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY:
        try:
            import data_alpaca
            df = data_alpaca.get_bars(MARKET_SYMBOL, days=6)
        except Exception as e:
            log.warning("SPY from Alpaca failed: %s", e)
    if df is None or len(df) < 40:
        try:
            import yfinance as yf
            h = yf.Ticker(MARKET_SYMBOL).history(period="5d", interval="5m", prepost=False, auto_adjust=False).reset_index()
            df = pd.DataFrame({"date": pd.to_datetime(h[h.columns[0]]).dt.tz_localize(None), "open": h["Open"],
                               "high": h["High"], "low": h["Low"], "close": h["Close"], "volume": h["Volume"]}).dropna()
        except Exception as e:
            log.warning("SPY from Yahoo failed: %s", e)
            df = None
    if df is not None and len(df) >= 40:
        _mkt.update(t=now, df=df.reset_index(drop=True))
        return _mkt["df"]
    return None


def features_for(df: pd.DataFrame, bundle=None) -> pd.DataFrame:
    """Same feature recipe the model was trained with (adds SPY market context if the model uses it)."""
    b = bundle or _load()
    mkt = market_bars() if b.get("market") else None
    return build_features(df.reset_index(drop=True), mkt)


def get_signal(df: pd.DataFrame, in_position: bool) -> dict:
    b = _load()
    d = features_for(df, b)
    row = d.iloc[[-1]][b["features"]]
    if row.isna().any(axis=None):
        why = "market data (SPY) unavailable" if b.get("market") and d[["mkt_ret_6"]].iloc[-1].isna().any() else "not enough data"
        return {"action": "HOLD", "confidence": 0.0, "reason": why}
    p = float(b["model"].predict_proba(row)[0, 1])
    if not in_position and p >= config.MODEL_BUY_PROB:
        return {"action": "BUY", "confidence": p, "p_up": p, "reason": f"model p(up)={p:.2f}"}
    if in_position and p <= config.MODEL_SELL_PROB:
        return {"action": "SELL", "confidence": 1 - p, "p_up": p, "reason": f"model p(up)={p:.2f}"}
    return {"action": "HOLD", "confidence": 0.5, "p_up": p, "reason": f"model p(up)={p:.2f}"}
