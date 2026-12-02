"""Candles + quotes for the dashboard.

Source order (first one that returns data wins):
  1. Alpaca  (IEX feed, real-time on a free account)  - needs keys in .env
  2. Yahoo   (yfinance, a few seconds delayed)         - no keys needed
  3. SIMULATED (only for well-known tickers, clearly labelled in the UI)

No framework imports here so it can be tested on its own.
"""
import math
import threading
import time
from datetime import datetime, timedelta, timezone

import config

# tf -> (alpaca amount, alpaca unit, yahoo interval, yahoo period, bar seconds, alpaca lookback days,
#        yahoo period for the "live" refresh)
TIMEFRAMES = {
    "1m":  dict(amount=1,  unit="Minute", yf="1m",  yf_period="5d",  secs=60,    days=4,   live_period="1d"),
    "5m":  dict(amount=5,  unit="Minute", yf="5m",  yf_period="5d",  secs=300,   days=8,   live_period="1d"),
    "15m": dict(amount=15, unit="Minute", yf="15m", yf_period="1mo", secs=900,   days=20,  live_period="5d"),
    "1h":  dict(amount=1,  unit="Hour",   yf="60m", yf_period="3mo", secs=3600,  days=90,  live_period="5d"),
    "1d":  dict(amount=1,  unit="Day",    yf="1d",  yf_period="1y",  secs=86400, days=400, live_period="5d"),
}
MAX_CANDLES = 1000

KNOWN_BASE = {
    "AAPL": 214.35, "NVDA": 128.40, "AMD": 156.80, "MSFT": 448.10, "TSLA": 242.10,
    "PLTR": 43.80, "LLY": 915.20, "GOOGL": 178.0, "AMZN": 185.0, "META": 520.0,
    "NFLX": 650.0, "SPY": 540.0, "QQQ": 470.0, "INTC": 30.0, "AVGO": 160.0,
}

POLL_MS = {"alpaca": 2000, "yahoo": 5000, "simulated": 1000}

_lock = threading.Lock()
_cache = {}          # key -> (expires_at, value)
_down_until = {}     # source -> timestamp until which we skip it after a failure
_alpaca_client = None


# ----------------------------------------------------------------------------- helpers
# Crypto pairs are written like Yahoo does ("BTC-USD") everywhere in the app; Alpaca wants "BTC/USD" (see alpaca_symbol).
# Typing just BTC, ETH, SOL... means the coin (note: BTC and ETH are also tickers of two Grayscale ETFs; the coin wins here).
CRYPTO_QUICK = {"BTC", "ETH", "SOL", "DOGE", "LTC", "AVAX", "SHIB", "BCH"}
CRYPTO_BASES = CRYPTO_QUICK | {"LINK", "UNI", "AAVE", "DOT", "MKR", "SUSHI", "YFI", "BAT", "CRV", "GRT", "XTZ"}


def normalize_symbol(raw: str) -> str:
    """'btc', 'BTC/USD', 'BTCUSD', '$eth' -> 'BTC-USD' / 'ETH-USD'. Anything else is just upper-cased."""
    s = (raw or "").upper().strip().lstrip("$").replace("/", "-").replace(" ", "")
    if s in CRYPTO_QUICK:
        return s + "-USD"
    if "-" not in s and s.endswith("USD") and s[:-3] in CRYPTO_BASES:
        return s[:-3] + "-USD"
    return s


def is_crypto(symbol: str) -> bool:
    s = (symbol or "").upper()
    return s.endswith("-USD") and s[:-4] in CRYPTO_BASES


def alpaca_symbol(symbol: str) -> str:
    return symbol.upper().replace("-", "/") if is_crypto(symbol) else symbol.upper()


def _r(v):
    """Round a price: 2 decimals normally, more for coins worth less than $1."""
    v = float(v)
    return round(v, 2) if v >= 1 else round(v, 6)


def valid_symbol(symbol: str) -> bool:
    s = symbol or ""
    if is_crypto(s):
        return True
    return 1 <= len(s) <= 6 and all(c.isalpha() or c in ".-" for c in s) and s[0].isalpha()


def _cached(key, ttl, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now + ttl, val)
        if len(_cache) > 500:
            for k in [k for k, v in _cache.items() if v[0] < now]:
                _cache.pop(k, None)
    return val


def _try_source(name, fn):
    """Run fn(); on failure mark the source as down for 60s so we don't hang on every poll."""
    if _down_until.get(name, 0) > time.time():
        return None
    try:
        return fn()
    except Exception:
        _down_until[name] = time.time() + 60
        return None


def has_alpaca_keys() -> bool:
    return bool(config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY)


def _get_alpaca():
    global _alpaca_client
    if _alpaca_client is None:
        from alpaca.data.historical import StockHistoricalDataClient
        _alpaca_client = StockHistoricalDataClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY)
    return _alpaca_client


# ----------------------------------------------------------------------------- alpaca
def _alpaca_candles(symbol, tf, lookback_seconds=None):
    if not has_alpaca_keys():
        return None
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    spec = TIMEFRAMES[tf]
    unit = getattr(TimeFrameUnit, spec["unit"])
    start = datetime.now(timezone.utc) - (
        timedelta(seconds=lookback_seconds) if lookback_seconds else timedelta(days=spec["days"]))
    req = StockBarsRequest(symbol_or_symbols=symbol, timeframe=TimeFrame(spec["amount"], unit),
                           start=start, feed=DataFeed.IEX)
    df = _get_alpaca().get_stock_bars(req).df
    if df is None or df.empty:
        return []
    df = df.reset_index()
    out = []
    for _, r in df.iterrows():
        out.append({"time": int(r["timestamp"].timestamp()), "open": round(float(r["open"]), 2),
                    "high": round(float(r["high"]), 2), "low": round(float(r["low"]), 2),
                    "close": round(float(r["close"]), 2)})
    return out


def _alpaca_quotes(symbols):
    if not has_alpaca_keys():
        return None
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    req = StockBarsRequest(symbol_or_symbols=list(symbols), timeframe=TimeFrame.Day,
                           start=datetime.now(timezone.utc) - timedelta(days=10), feed=DataFeed.IEX)
    df = _get_alpaca().get_stock_bars(req).df
    if df is None or df.empty:
        return {}
    out = {}
    for sym, g in df.reset_index().groupby("symbol"):
        closes = [float(x) for x in g["close"].tolist()]
        if not closes:
            continue
        prev = closes[-2] if len(closes) > 1 else closes[-1]
        out[sym] = {"price": round(closes[-1], 2),
                    "change_pct": round((closes[-1] / prev - 1) * 100, 2) if prev else 0.0}
    return out


# ----------------------------------------------------------------------------- yahoo
def _yahoo_candles(symbol, tf, live=False):
    import yfinance as yf

    spec = TIMEFRAMES[tf]
    period = spec["live_period"] if live else spec["yf_period"]
    df = yf.Ticker(symbol).history(period=period, interval=spec["yf"], prepost=False, auto_adjust=False)
    if df is None or df.empty:
        return []
    out = []
    for ts, r in df.iterrows():
        if r["Open"] != r["Open"] or r["Close"] != r["Close"]:  # NaN rows
            continue
        out.append({"time": int(ts.timestamp()), "open": _r(r["Open"]), "high": _r(r["High"]),
                    "low": _r(r["Low"]), "close": _r(r["Close"])})
    return out


def _yahoo_quote(symbol):
    import yfinance as yf
    fi = yf.Ticker(symbol).fast_info
    price, prev = fi["last_price"], fi["previous_close"]
    if not price or price != price:
        return None
    return {"price": _r(price),
            "change_pct": round((float(price) / float(prev) - 1) * 100, 2) if prev else 0.0}


# ----------------------------------------------------------------------------- simulated
def _sim_price(symbol, t):
    """Deterministic smooth price curve: same (symbol, time) always gives the same price,
    so candles are stable between requests and the newest candle moves as time passes."""
    base = KNOWN_BASE[symbol]
    seed = sum(ord(c) * (i + 1) for i, c in enumerate(symbol))
    p = [(seed * 0.37 * (k + 1)) % (2 * math.pi) for k in range(4)]
    f = (0.012 * math.sin(t / 5400 + p[0]) + 0.006 * math.sin(t / 1300 + p[1])
         + 0.003 * math.sin(t / 310 + p[2]) + 0.0015 * math.sin(t / 77 + p[3])
         + 0.0004 * math.sin(t / 9 + p[0]) + 0.0003 * math.sin(t / 3.1 + p[1]))   # fast terms: visible ticks
    return base * (1 + f)


def _sim_candles(symbol, tf, count):
    if symbol not in KNOWN_BASE:
        return None
    secs = TIMEFRAMES[tf]["secs"]
    now = time.time()
    last_bucket = int(now // secs) * secs
    out = []
    for i in range(count - 1, -1, -1):
        t0 = last_bucket - i * secs
        t1 = min(t0 + secs, now)
        samples = [_sim_price(symbol, t0 + (t1 - t0) * k / 8) for k in range(9)]
        wick = KNOWN_BASE[symbol] * 0.0006 * (1 + ((t0 // secs) * 7919 % 5) / 5)
        o, c = samples[0], samples[-1]
        out.append({"time": int(t0), "open": round(o, 2), "high": round(max(samples) + wick, 2),
                    "low": round(min(samples) - wick, 2), "close": round(c, 2)})
    return out


# ----------------------------------------------------------------------------- public API
def get_candles(symbol, tf="5m", live=False):
    """-> {"candles": [...], "source": "alpaca|yahoo|simulated", "poll_ms": int} or None if no data.
    live=True returns only the last few candles (cheap, for the polling loop)."""
    symbol = normalize_symbol(symbol)
    if tf not in TIMEFRAMES or not valid_symbol(symbol):
        return None
    spec = TIMEFRAMES[tf]
    ttl = 0.8 if live else 10

    def work():
        look = spec["secs"] * 8 if live else None
        if tf in ("1h", "1d") and live:
            look = spec["secs"] * 6 + 86400 * 3
        elif live:
            look = max(look, 900) + 86400  # a day of slack so we still get the last session when market is closed
        c = None if is_crypto(symbol) else _try_source("alpaca", lambda: _alpaca_candles(symbol, tf, look))
        if c:
            return c[-(5 if live else MAX_CANDLES):], "alpaca"
        c = _try_source("yahoo", lambda: _yahoo_candles(symbol, tf, live))
        if c:
            return c[-(5 if live else MAX_CANDLES):], "yahoo"
        c = _sim_candles(symbol, tf, 5 if live else 120)
        if c:
            return c, "simulated"
        return None

    res = _cached(("candles", symbol, tf, live), ttl, work)
    if not res:
        return None
    candles, source = res
    return {"candles": candles, "source": source, "poll_ms": POLL_MS[source]}


def get_quotes(symbols):
    """-> {SYMBOL: {"price", "change_pct", "source"}} (symbols with no data are omitted)."""
    symbols = [normalize_symbol(s) for s in symbols if valid_symbol(normalize_symbol(s))]
    result, missing = {}, []
    for s in symbols:
        hit = _cache.get(("quote", s))
        if hit and hit[0] > time.time():
            result[s] = hit[1]
        else:
            missing.append(s)
    if not missing:
        return result

    fresh = {}
    stock_missing = [m for m in missing if not is_crypto(m)]
    got = (_try_source("alpaca", lambda: _alpaca_quotes(stock_missing)) or {}) if stock_missing else {}
    for s, q in got.items():
        fresh[s] = {**q, "source": "alpaca"}
    for s in [m for m in missing if m not in fresh]:
        q = _try_source("yahoo", lambda s=s: _yahoo_quote(s))
        if q:
            fresh[s] = {**q, "source": "yahoo"}
    for s in [m for m in missing if m not in fresh]:
        if s in KNOWN_BASE:
            now = time.time()
            p = _sim_price(s, now)
            fresh[s] = {"price": round(p, 2),
                        "change_pct": round((p / KNOWN_BASE[s] - 1) * 100, 2), "source": "simulated"}
    with _lock:
        for s, q in fresh.items():
            _cache[("quote", s)] = (time.time() + 10, q)
    result.update(fresh)
    return result


def get_price(symbol):
    q = get_quotes([symbol]).get(normalize_symbol(symbol))
    return q


def reset_cache():
    with _lock:
        _cache.clear()
        _down_until.clear()
