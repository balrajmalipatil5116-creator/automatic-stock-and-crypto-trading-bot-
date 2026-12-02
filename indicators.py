import numpy as np
import pandas as pd


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["sma_fast"] = df["close"].rolling(10).mean()
    df["sma_slow"] = df["close"].rolling(30).mean()
    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - 100 / (1 + rs)
    df["ret_1"] = df["close"].pct_change()
    df["vol_20"] = df["ret_1"].rolling(20).std()
    return df


def rule_signal(df: pd.DataFrame) -> dict:
    """Simple fallback strategy: trend + RSI filter."""
    last = df.iloc[-1]
    if pd.isna(last["sma_slow"]) or pd.isna(last["rsi"]):
        return {"action": "HOLD", "confidence": 0.0, "reason": "not enough data"}
    if last["sma_fast"] > last["sma_slow"] and last["rsi"] < 70:
        return {"action": "BUY", "confidence": 0.7, "reason": "uptrend, RSI not overbought"}
    if last["sma_fast"] < last["sma_slow"] or last["rsi"] > 80:
        return {"action": "SELL", "confidence": 0.7, "reason": "trend broke or overbought"}
    return {"action": "HOLD", "confidence": 0.5, "reason": "no edge"}
