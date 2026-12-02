"""Powers the dashboard's "AI signal" panel: runs the trained model on the latest 5-minute bars of a stock and
returns the probability plus plain-language readings of the key features. Falls back to the simple rules
strategy (SMA + RSI) if the model file can't be loaded, and says so in the response."""
import time
import threading

import pandas as pd

import config
import market_data
from features import build_features
from indicators import rule_signal

_lock = threading.Lock()
_cache = {}          # symbol -> (expires_at, payload)
TTL = 20             # seconds; the model works on 5-minute bars so there is no point in recomputing faster


def _bars(symbol: str) -> pd.DataFrame:
    """5-minute bars with volume: Alpaca if keys exist (stocks), otherwise Yahoo (always for crypto)."""
    if config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY and not market_data.is_crypto(symbol):
        try:
            import data_alpaca
            df = data_alpaca.get_bars(symbol, days=6)
            if df is not None and len(df) >= 60:
                return df
        except Exception:
            pass
    import yfinance as yf
    h = yf.Ticker(symbol).history(period="5d", interval="5m", prepost=False, auto_adjust=False)
    if h is None or h.empty:
        return pd.DataFrame()
    h = h.reset_index()
    tcol = h.columns[0]
    out = pd.DataFrame({"date": pd.to_datetime(h[tcol]).dt.tz_localize(None), "open": h["Open"], "high": h["High"],
                        "low": h["Low"], "close": h["Close"], "volume": h["Volume"]})
    return out.dropna().reset_index(drop=True)


def _word(value, cuts, words):
    for c, w in zip(cuts, words):
        if value < c:
            return w
    return words[-1]


def _readings(row) -> list:
    """Plain-language readings of the features that matter most when explaining a signal."""
    r6, rsi, sr, vz = float(row["ret_6"]), float(row["rsi"]), float(row["sma_ratio"]), float(row["vol_z"])
    vol = float(row["vol_20"])
    return [
        {"label": "Momentum, last 30 min", "value": f"{r6 * 100:+.2f}%",
         "tone": "up" if r6 > 0.0005 else "down" if r6 < -0.0005 else "flat",
         "note": "rising" if r6 > 0.0005 else "falling" if r6 < -0.0005 else "flat"},
        {"label": "Trend, fast vs slow average", "value": f"{sr * 100:+.2f}%",
         "tone": "up" if sr > 0 else "down", "note": "uptrend" if sr > 0 else "downtrend"},
        {"label": "RSI (14)", "value": f"{rsi:.0f}",
         "tone": "down" if rsi > 70 else "up" if rsi < 30 else "flat",
         "note": _word(rsi, (30, 45, 55, 70), ("oversold", "weak", "neutral", "strong", "overbought"))},
        {"label": "Volume vs normal", "value": f"{vz:+.1f}σ",
         "tone": "flat", "note": "unusually busy" if vz > 2 else "quiet" if vz < -1 else "normal"},
        {"label": "Volatility (20 bars)", "value": f"{vol * 100:.2f}%",
         "tone": "flat", "note": _word(vol, (0.0008, 0.002), ("calm", "moderate", "choppy"))},
    ]


def get_view(symbol: str) -> dict:
    symbol = symbol.upper()
    now = time.time()
    with _lock:
        hit = _cache.get(symbol)
        if hit and hit[0] > now:
            return hit[1]

    base = {"symbol": symbol, "buy_at": config.MODEL_BUY_PROB, "sell_at": config.MODEL_SELL_PROB,
            "limits": {"stop_loss_pct": config.STOP_LOSS_PCT * 100, "daily_loss_pct": config.MAX_DAILY_LOSS_PCT * 100,
                       "max_order_usd": config.MAX_ORDER_USD, "max_positions": config.MAX_OPEN_POSITIONS,
                       "paper": bool(config.ALPACA_PAPER), "dry_run": bool(config.DRY_RUN)}}
    try:
        df = _bars(symbol)
        if len(df) < 60:
            payload = {**base, "ok": False, "reason": "Not enough recent 5-minute bars (market may be closed)."}
        else:
            d = build_features(df)
            row = d.iloc[-1]
            if market_data.is_crypto(symbol):
                # The model was trained on US stock hours, so it is not used for crypto: plain trend + RSI rule instead.
                rs = rule_signal(d)
                payload = {**base, "ok": True, "engine": "rules", "p_up": None, "rule_action": rs["action"],
                           "engine_note": rs["reason"], "crypto": True,
                           "trend_gap": float(row["sma_ratio"]), "vol_20": float(row["vol_20"])}
            else:
                try:
                    import model_signal
                    b = model_signal._load()
                    x = model_signal.features_for(df, b).iloc[[-1]][b["features"]]
                    if x.isna().any(axis=None):
                        raise ValueError("not enough history for every feature yet")
                    p = float(b["model"].predict_proba(x)[0, 1])
                    payload = {**base, "ok": True, "engine": "model", "p_up": round(p, 4)}
                except Exception as e:      # model missing / incompatible -> rules, clearly labelled
                    rs = rule_signal(d)
                    p = {"BUY": 0.7, "SELL": 0.3}.get(rs["action"], 0.5)
                    payload = {**base, "ok": True, "engine": "rules", "p_up": p, "engine_note": rs["reason"],
                               "model_error": str(e)[:120]}
            payload["readings"] = _readings(row)
            payload["price"] = market_data._r(row["close"])
            payload["bar_time"] = str(row["date"])
    except Exception as e:
        payload = {**base, "ok": False, "reason": f"Couldn't read market data: {str(e)[:100]}"}

    with _lock:
        _cache[symbol] = (now + TTL, payload)
    return payload
