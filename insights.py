"""Extra read-only data for the dashboard:
  explain(symbol)    why the model says what it says (how much each factor moves the probability)
  equity_curve(per)  portfolio value over time (+ S&P 500 / SPY for comparison) and simple stats
  risk_snapshot()    how close you are to each safety limit
  perf_stats()       Sharpe / VaR / CVaR computed from real daily account history (None if not enough data)

Nothing here can place an order. Every function returns plain dicts and never raises: if something is
unavailable the dict says so (ok: False / demo: True) and the dashboard shows that honestly.
"""
import math
import random
import threading
import time

import numpy as np
import pandas as pd

import config

_lock = threading.Lock()
_cache = {}


def _cached(key, ttl, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now + ttl, val)
    return val


def _client():
    try:
        import trading
        return trading._trading_client()
    except Exception:
        return None


# ============================================================================================ explain
def _pct(v, sign=True):
    return f"{v * 100:+.2f}%" if sign else f"{v * 100:.2f}%"


def _sig(v):
    return f"{v:+.1f}σ"


# column -> (label, formatter, plain-language hint for what a HIGH value means)
FEATURE_INFO = {
    "ret_1": ("Last 5-min move", _pct, "very recent push"),
    "ret_3": ("Move, last 15 min", _pct, "short-term push"),
    "ret_6": ("Move, last 30 min", _pct, "momentum"),
    "ret_12": ("Move, last hour", _pct, "hourly momentum"),
    "ret_30": ("Move, last 2.5 hours", _pct, "longer momentum"),
    "sma_ratio": ("Fast vs slow average", _pct, "trend direction"),
    "px_vs_slow": ("Price vs slow average", _pct, "stretch from trend"),
    "rsi": ("RSI (14)", lambda v: f"{v:.0f}", "strength of recent buying"),
    "vol_20": ("Volatility", lambda v: _pct(v, False), "how jumpy the price is"),
    "vol_z": ("Volume vs normal", _sig, "unusual activity"),
    "range_pct": ("Bar range", lambda v: _pct(v, False), "size of the last candle"),
    "vol_ratio": ("Volatility trend", _pct, "is it speeding up?"),
    "ret_z": ("Move size vs normal", _sig, "how unusual the move is"),
    "dist_hi20": ("Distance below recent high", _pct, "room under the 20-bar high"),
    "dist_lo20": ("Distance above recent low", _pct, "cushion over the 20-bar low"),
    "vol_trend": ("Volume trend", _pct, "is volume rising?"),
    "mkt_ret_6": ("Market (SPY) move, 30 min", _pct, "what the whole market is doing"),
    "mkt_ret_30": ("Market (SPY) move, 2.5 h", _pct, "market momentum"),
    "mkt_vol_20": ("Market volatility", lambda v: _pct(v, False), "how nervous the market is"),
    "mkt_trend": ("Market trend", _pct, "market vs its average"),
    "rel_ret_6": ("Stock vs market, 30 min", _pct, "beating or lagging the market"),
}
GROUPS = {"tod": ("Time of day", ["tod_sin", "tod_cos"])}


def explain(symbol: str) -> dict:
    symbol = symbol.upper()
    return _cached(("explain", symbol), 20, lambda: _explain(symbol))


def _explain(symbol: str) -> dict:
    try:
        import market_data
        if market_data.is_crypto(symbol):
            return {"ok": False, "symbol": symbol, "reason": "The AI model is trained on US stocks, so it does not score coins. "
                    "Crypto signals use a simple trend + RSI rule (see the readings above)."}
        import model_signal
        import signal_view
        df = signal_view._bars(symbol)
        if df is None or len(df) < 60:
            return {"ok": False, "symbol": symbol, "reason": "Not enough recent 5-minute bars (market may be closed)."}
        b = model_signal._load()
        cols = list(b["features"])
        d = model_signal.features_for(df, b)
        X = d[cols]
        x = X.iloc[[-1]]
        if x.isna().any(axis=None):
            return {"ok": False, "symbol": symbol, "reason": "Not enough history yet for every factor."}
        ref = X.dropna().iloc[-250:].median()

        # one row = the real situation, then one row per factor with ONLY that factor set to its usual value
        units, rows = [], [x]
        used = set()
        for key, (label, members) in GROUPS.items():
            members = [m for m in members if m in cols]
            if members:
                units.append((key, label, members))
                used.update(members)
        for c in cols:
            if c not in used:
                units.append((c, FEATURE_INFO.get(c, (c, lambda v: f"{v:.3f}", ""))[0], [c]))
        for _, _, members in units:
            r = x.copy()
            for m in members:
                r[m] = ref[m]
            rows.append(r)
        rows.append(pd.DataFrame([ref.values], columns=cols))      # everything usual = the baseline
        P = b["model"].predict_proba(pd.concat(rows, ignore_index=True))[:, 1]
        p_now, p_base = float(P[0]), float(P[-1])

        out = []
        for i, (key, label, members) in enumerate(units):
            delta = p_now - float(P[i + 1])
            if key == "tod":
                t = pd.to_datetime(df["date"].iloc[-1])
                value, hint = t.strftime("%H:%M"), "time of the trading day"
            else:
                _, fmt, hint = FEATURE_INFO.get(key, (key, lambda v: f"{v:.3f}", ""))
                value = fmt(float(x[key].iloc[0]))
            out.append({"key": key, "label": label, "value": value, "hint": hint,
                        "delta": round(delta * 100, 2)})
        out.sort(key=lambda r: abs(r["delta"]), reverse=True)
        return {"ok": True, "symbol": symbol, "p_up": round(p_now, 4), "p_base": round(p_base, 4),
                "factors": out[:7], "n_factors": len(units), "bar_time": str(df["date"].iloc[-1])}
    except Exception as e:
        return {"ok": False, "symbol": symbol, "reason": f"Couldn't explain this signal: {str(e)[:100]}"}


# ============================================================================================ equity curve
PERIODS = {"1D": ("1D", "5Min", "5d", "5m"), "1W": ("1W", "1H", "5d", "1h"), "1M": ("1M", "1D", "1mo", "1d")}


def _spy(period: str, t0: float):
    """SPY closes for the same span, normalised later by the browser. Optional: returns [] on any problem."""
    try:
        import yfinance as yf
        _, _, yperiod, yint = PERIODS[period]
        h = yf.Ticker("SPY").history(period=yperiod, interval=yint, prepost=False, auto_adjust=False)
        if h is None or h.empty:
            return []
        pts = [{"time": int(ix.timestamp()), "value": round(float(v), 4)} for ix, v in h["Close"].dropna().items()]
        return [p for p in pts if p["time"] >= t0 - 86400]
    except Exception:
        return []


def _demo_curve(period: str):
    n, step = {"1D": (78, 300), "1W": (35, 3600), "1M": (22, 86400)}[period]
    rnd = random.Random(7 + n)
    end = int(time.time()) // step * step
    v, s, eq, spy = 100000.0, 5000.0, [], []
    for i in range(n):
        t = end - (n - 1 - i) * step
        v *= 1 + rnd.gauss(0.0007, 0.0032 if period != "1M" else 0.009)
        s *= 1 + rnd.gauss(0.0004, 0.0024 if period != "1M" else 0.007)
        eq.append({"time": t, "value": round(v, 2)})
        spy.append({"time": t, "value": round(s, 2)})
    return eq, spy


def _stats(eq):
    vals = [p["value"] for p in eq if p["value"]]
    if len(vals) < 2:
        return {}
    peak, mdd = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return {"return_pct": round((vals[-1] / vals[0] - 1) * 100, 2), "max_drawdown_pct": round(mdd * 100, 2),
            "start": round(vals[0], 2), "end": round(vals[-1], 2)}


def equity_curve(period: str = "1M") -> dict:
    period = period if period in PERIODS else "1M"
    return _cached(("equity", period), 30, lambda: _equity(period))


def _equity(period: str) -> dict:
    client = _client()
    if client is not None:
        try:
            from alpaca.trading.requests import GetPortfolioHistoryRequest
            apd, atf, _, _ = PERIODS[period]
            h = client.get_portfolio_history(GetPortfolioHistoryRequest(period=apd, timeframe=atf))
            eq = [{"time": int(t), "value": round(float(v), 2)}
                  for t, v in zip(h.timestamp or [], h.equity or []) if v is not None]
            if len(eq) >= 2:
                return {"ok": True, "demo": False, "period": period, "equity": eq,
                        "benchmark": _spy(period, eq[0]["time"]), "stats": _stats(eq)}
        except Exception as e:
            err = str(e)[:100]
        else:
            err = "Alpaca has no history for this period yet."
        eq, spy = _demo_curve(period)
        return {"ok": True, "demo": True, "period": period, "equity": eq, "benchmark": spy,
                "stats": _stats(eq), "note": err}
    eq, spy = _demo_curve(period)
    return {"ok": True, "demo": True, "period": period, "equity": eq, "benchmark": spy, "stats": _stats(eq),
            "note": "Sample curve: add Alpaca keys to see your real paper account."}


def perf_stats():
    """Sharpe, 1-day VaR 95% and CVaR 95% from real daily account equity. None when there isn't enough data."""
    def go():
        client = _client()
        if client is None:
            return None
        try:
            from alpaca.trading.requests import GetPortfolioHistoryRequest
            h = client.get_portfolio_history(GetPortfolioHistoryRequest(period="3M", timeframe="1D"))
            v = np.array([x for x in (h.equity or []) if x is not None], dtype=float)
            v = v[v > 0]
            if len(v) < 16:
                return None
            r = np.diff(v) / v[:-1]
            if float(np.std(r)) < 1e-9:
                return None
            q = float(np.percentile(r, 5))
            tail = r[r <= q]
            return {"sharpe": round(float(np.mean(r) / np.std(r, ddof=1) * math.sqrt(252)), 2),
                    "var_pct": q, "cvar_pct": float(np.mean(tail)) if len(tail) else q, "days": int(len(r))}
        except Exception:
            return None
    return _cached(("perf",), 300, go)


# ============================================================================================ risk gauges
def risk_snapshot() -> dict:
    return _cached(("risk",), 10, _risk)


def _risk() -> dict:
    out = {"loss_limit_pct": config.MAX_DAILY_LOSS_PCT * 100, "max_positions": config.MAX_OPEN_POSITIONS,
           "max_position_usd": config.MAX_POSITION_USD, "paper": bool(config.ALPACA_PAPER),
           "dry_run": bool(config.DRY_RUN), "demo": True, "day_pnl_pct": 0.0, "equity": None,
           "positions": 0, "exposure_usd": 0.0, "trades_today": 0,
           "max_trades_per_day": config.AUTO_MAX_TRADES_PER_DAY, "halted": None}
    try:
        import autotrade
        st = autotrade.status()
        out["trades_today"] = st.get("trades_today", 0)
        out["halted"] = st.get("halted")
        out["mode"] = st.get("mode")
        out["positions"] = len(getattr(autotrade, "_sim_pos", {}) or {})
    except Exception:
        pass
    client = _client()
    if client is not None and not config.DRY_RUN:
        try:
            acct = client.get_account()
            eq, last = float(acct.equity), float(acct.last_equity)
            pos = client.get_all_positions()
            out.update(demo=False, equity=round(eq, 2), day_pnl_pct=round((eq - last) / last * 100, 2) if last > 0 else 0.0,
                       positions=len(pos), exposure_usd=round(sum(abs(float(p.market_value)) for p in pos), 2))
        except Exception:
            pass
    elif client is not None:
        try:
            acct = client.get_account()
            eq, last = float(acct.equity), float(acct.last_equity)
            out.update(equity=round(eq, 2), day_pnl_pct=round((eq - last) / last * 100, 2) if last > 0 else 0.0,
                       demo=False, note="Rehearsal mode: positions shown are the bot's pretend ones.")
        except Exception:
            pass
    return out


# ============================================================================================ trade arrows
def merge_broker_trades(local, symbol=None):
    """Executed orders for the chart arrows: this app's own log plus orders Alpaca actually filled.
    The broker list adds orders you didn't place through the app, and the stop-loss sells Alpaca fires by itself.
    Duplicates (same side + size within 3 minutes of one of our own rows) are dropped."""
    out = list(local or [])
    client = _client()
    if client is None or config.DRY_RUN:
        return sorted(out, key=lambda t: t["ts"])
    try:
        import market_data
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest
        req = GetOrdersRequest(status=QueryOrderStatus.CLOSED, limit=200,
                               symbols=[market_data.alpaca_symbol(symbol)] if symbol else None)
        orders = _cached(("orders", symbol or "*"), 20, lambda: client.get_orders(req))
        for o in orders:
            if not getattr(o, "filled_at", None) or not o.filled_qty or float(o.filled_qty) <= 0:
                continue
            sym = market_data.normalize_symbol(str(o.symbol))
            side = "buy" if str(getattr(o.side, "value", o.side)).lower().endswith("buy") else "sell"
            qty = float(o.filled_qty)
            ts = o.filled_at.timestamp()
            if any(t["symbol"] == sym and t["side"] == side and abs(t["ts"] - ts) < 180 and abs(float(t["qty"]) - qty) < 1e-6
                   for t in out):
                continue
            stop = "stop" in str(getattr(o.order_type, "value", o.order_type)).lower()
            out.append({"ts": ts, "symbol": sym, "side": side, "qty": int(qty) if qty == int(qty) else qty,
                        "price": float(o.filled_avg_price or 0), "source": "stop-loss" if stop else "broker", "dry_run": False})
    except Exception:
        pass
    return sorted(out, key=lambda t: t["ts"])
