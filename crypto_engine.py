"""The crypto bot: its own engine, separate from the stock bot (autotrade.py).

Why separate: coins trade 24/7, cost ~0.15-0.25% per trade (stocks ~0%), and the stock model was never trained on them.
So coins get their own thread, their own timing and their own limits. Both engines still send orders through
trading.propose()/confirm(), so DRY_RUN, MAX_ORDER_USD and buying-power checks apply to both.

Two loops run side by side:
  DECISION loop - once per new 5-minute candle (CRYPTO_DECISION_SECONDS). Reads the candles, applies the trend + RSI rule and
                  decides BUY / SELL / HOLD. Only a new candle can change that answer, so asking more often gains nothing.
  RISK loop     - every CRYPTO_RISK_SECONDS (10 s). Does NOT look at candles: it only compares the latest price with the
                  stop-loss of each coin you hold, and sells at once if it is hit. This is what protects you between candles.

Stop-loss: Alpaca cannot attach one to a coin order, so the engine watches it itself. The distance adapts to the coin's recent
volatility (CRYPTO_VOL_MULT x the 5-minute standard deviation, never below AUTO_CRYPTO_STOP_PCT or above CRYPTO_MAX_STOP_PCT) and
trails the highest price since the buy. A stop is a market sell: in a crash it fills at the price available, not the stop price.
The engine is only protecting you while this server is running and the internet works.

Opt-in, never saved: restarting the server always starts with the crypto bot OFF.
"""
import collections
import datetime
import threading
import time

import config
import market_data
import risk
import signal_log
import signal_view
import trading

_lock = threading.RLock()
_order_lock = threading.Lock()          # decision loop and risk loop never send orders at the same moment
_log = collections.deque(maxlen=100)
_gen = 0                                # bumped on every enable/disable so old threads exit
_wake = threading.Event()
_threads = []
_sim = {}                               # DRY_RUN ledger: symbol -> {"qty", "entry"}
_meta = {}                              # symbol -> {"peak", "stop_pct"} for coins the engine bought (or is protecting)
_last_trade = {}
_day = {"date": None, "trades": 0}
_s = {"enabled": False, "started_at": None, "last_decision": None, "next_decision": None, "deciding": False,
      "last_risk": None, "risk_ok": None, "halted": None, "scan": [], "holdings": []}
_feed_fail = {"n": 0}

MAX_COINS_SCANNED = 6


class CryptoError(Exception):
    pass


def configure(symbols_fn):
    global _symbols_fn
    _symbols_fn = symbols_fn


_symbols_fn = lambda: []


def _event(kind, text, symbol=None, **extra):
    with _lock:
        _log.appendleft({"ts": time.time(), "kind": kind, "symbol": symbol, "text": text, "engine": "crypto", **extra})


# ------------------------------------------------------------------------------------------ account helpers
def _client():
    if config.DRY_RUN or not config.ALPACA_API_KEY or not config.ALPACA_SECRET_KEY:
        return None
    from alpaca.trading.client import TradingClient
    return TradingClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY, paper=config.ALPACA_PAPER)


def _daily_halt(client) -> bool:
    if client is None:
        return False
    try:
        a = client.get_account()
        return risk.daily_loss_breached(float(a.last_equity), float(a.equity))
    except Exception:
        return False


def _held(client) -> dict:
    """coin symbol (BTC-USD) -> {"qty", "entry"} for coins currently held."""
    if client is None:
        with _lock:
            return {k: dict(v) for k, v in _sim.items() if v["qty"] > 1e-9}
    out = {}
    for p in client.get_all_positions():
        sym = market_data.normalize_symbol(str(p.symbol).replace("/", ""))
        if market_data.is_crypto(sym) and float(p.qty) > 1e-9:
            out[sym] = {"qty": float(p.qty), "entry": float(p.avg_entry_price)}
    return out


def _price(sym):
    """Latest real price, or None. A simulated price is never used to trade or to trigger a stop."""
    q = market_data.get_price(sym)
    if q and q.get("price") and q.get("source") != "simulated":
        return float(q["price"])
    return None


def _stop_level(sym, pos) -> float:
    m = _meta.get(sym) or {}
    pct = m.get("stop_pct", config.AUTO_CRYPTO_STOP_PCT)
    ref = max(pos["entry"], m.get("peak", pos["entry"])) if config.CRYPTO_TRAILING else pos["entry"]
    return ref * (1 - pct)


def _stop_pct_for(vol_20) -> float:
    pct = config.CRYPTO_VOL_MULT * float(vol_20 or 0)
    return min(config.CRYPTO_MAX_STOP_PCT, max(config.AUTO_CRYPTO_STOP_PCT, pct))


# ------------------------------------------------------------------------------------------ orders
def _roll_day():
    today = datetime.date.today()
    with _lock:
        if _day["date"] != today:
            _day.update(date=today, trades=0)


def _place(side, sym, qty, price, reason, vol_20=None) -> bool:
    note = f"Crypto bot: {reason}"
    with _order_lock:
        try:
            prop = trading.propose(sym, side, qty, source="auto", note=note)
            done = trading.confirm(prop["id"], True)
        except trading.TradeError as e:
            _event("error", f"{side.upper()} {qty:g} {sym} refused: {e}", sym)
            return False
        if done["status"] != "executed":
            _event("error", f"{side.upper()} {qty:g} {sym} did not go through: {done.get('result')}", sym)
            return False
        with _lock:
            if config.DRY_RUN:
                pos = _sim.setdefault(sym, {"qty": 0.0, "entry": price})
                if side == "buy":
                    pos["qty"] += qty
                    pos["entry"] = price
                else:
                    pos["qty"] = max(0.0, pos["qty"] - qty)
            if side == "buy":
                _meta[sym] = {"peak": price, "stop_pct": _stop_pct_for(vol_20)}
            else:
                _meta.pop(sym, None)
            _last_trade[sym] = time.time()
            _day["trades"] += 1
    extra = f" stop {_meta[sym]['stop_pct'] * 100:.1f}% below" if side == "buy" and sym in _meta else ""
    _event("trade", f"{side.upper()} {qty:g} x {sym} @ ~${price:,.4f} ({reason}){extra}. {done.get('result') or ''}".strip(),
           sym, side=side, qty=qty, price=price)
    return True


# ------------------------------------------------------------------------------------------ RISK loop (fast)
def _risk_pass(client):
    """Latest price vs stop for every coin held. Sells immediately if breached. Returns the holdings summary."""
    held = _held(client)
    summary, ok = [], True
    for sym, pos in held.items():
        px = _price(sym)
        if px is None:
            ok = False
            continue
        m = _meta.setdefault(sym, {"peak": max(pos["entry"], px), "stop_pct": config.AUTO_CRYPTO_STOP_PCT})
        m["peak"] = max(m["peak"], px)
        stop = _stop_level(sym, pos)
        if px <= stop:
            why = f"stop-loss: price ${px:,.4f} fell to the stop ${stop:,.4f} ({m['stop_pct'] * 100:.1f}% from the high)"
            if _place("sell", sym, round(pos["qty"], 6), px, why):
                signal_log.record(sym, px, pos["qty"], "SELL", None, source="auto", note="sold: stop-loss")
                continue
        summary.append({"symbol": sym, "qty": round(pos["qty"], 6), "entry": pos["entry"], "price": px, "stop": round(stop, 6),
                        "pnl_pct": round((px / pos["entry"] - 1) * 100, 2)})
    with _lock:
        _s["last_risk"] = time.time()
        _s["risk_ok"] = ok
        _s["holdings"] = summary
    if not ok:
        _feed_fail["n"] += 1
        if _feed_fail["n"] == 3:
            _event("error", "No live price for a coin you hold: its stop-loss cannot be checked until the feed returns.")
    else:
        _feed_fail["n"] = 0


def _risk_loop(gen):
    while gen == _gen:
        try:
            _risk_pass(_client())
        except Exception as e:
            _event("error", f"Risk check failed: {str(e)[:100]}")
        if _wake.wait(config.CRYPTO_RISK_SECONDS) and gen != _gen:
            return


# ------------------------------------------------------------------------------------------ DECISION loop (per candle)
def _decide(client):
    _roll_day()
    halted = _daily_halt(client)
    with _lock:
        _s["halted"] = (f"Daily loss limit ({config.MAX_DAILY_LOSS_PCT * 100:g}%) reached: no new coin buys today."
                        if halted else None)
    coins = [x for x in _symbols_fn() if market_data.is_crypto(x)][:MAX_COINS_SCANNED]
    rows = []
    if not coins:
        rows.append({"symbol": "crypto", "p_up": None, "decision": "no coins", "why": "add BTC or ETH to your watchlist", "kind": "crypto"})
    held = _held(client)
    for sym in coins:
        try:
            v = signal_view.get_view(sym)
            if not v.get("ok"):
                rows.append({"symbol": sym, "p_up": None, "decision": "no signal", "why": v.get("reason", ""), "kind": "crypto"})
                continue
            act, price = v.get("rule_action", "HOLD"), float(v.get("price") or 0)
            gap = float(v.get("trend_gap") or 0)
            if price <= 0:
                continue
            pos = held.get(sym)
            cooling = time.time() - _last_trade.get(sym, 0) < config.AUTO_CRYPTO_COOLDOWN_SECONDS
            decision, why = "hold", v.get("engine_note", "no edge")
            if pos:
                if act == "SELL":
                    if cooling:
                        decision, why = "wanted to sell", "waiting after the last order"
                    elif _place("sell", sym, round(pos["qty"], 6), price, "trend rule says sell: " + v.get("engine_note", "")):
                        decision, why = "sold", "trend rule"
                        held.pop(sym, None)
                    else:
                        decision, why = "sell failed", "see activity log"
                else:
                    why = f"holding; stop at ${_stop_level(sym, pos):,.4f}"
            elif act == "BUY":
                if gap < config.CRYPTO_MIN_GAP_PCT:
                    decision, why = "hold", f"trend too weak ({gap * 100:.2f}% < {config.CRYPTO_MIN_GAP_PCT * 100:g}% needed to beat fees)"
                elif halted:
                    decision, why = "wanted to buy", "daily loss limit reached"
                elif len(held) >= config.AUTO_CRYPTO_MAX_POSITIONS:
                    decision, why = "wanted to buy", f"already {config.AUTO_CRYPTO_MAX_POSITIONS} coins held"
                elif cooling:
                    decision, why = "wanted to buy", "waiting after the last order"
                elif _day["trades"] >= config.CRYPTO_MAX_TRADES_PER_DAY:
                    decision, why = "wanted to buy", "daily trade limit reached"
                else:
                    qty = round(config.AUTO_CRYPTO_ORDER_USD / price, 6)
                    if qty <= 0:
                        decision, why = "hold", "order size too small for this price"
                    elif _place("buy", sym, qty, price, f"trend rule says buy (gap {gap * 100:.2f}%): " + v.get("engine_note", ""),
                                vol_20=v.get("vol_20")):
                        decision, why = "bought", f"{qty:g} coins (~${config.AUTO_CRYPTO_ORDER_USD:,.0f})"
                        held[sym] = {"qty": qty, "entry": price}
                    else:
                        decision, why = "buy failed", "see activity log"
            rows.append({"symbol": sym, "p_up": None, "decision": decision, "why": why, "kind": "crypto", "rule": act})
            logged = {"bought": "BUY", "wanted to buy": "BUY", "sold": "SELL", "wanted to sell": "SELL"}.get(decision, "HOLD")
            signal_log.record(sym, price, pos["qty"] if pos else 0, logged, None, source="auto", note=f"{decision}: {why}")
        except Exception as e:
            rows.append({"symbol": sym, "p_up": None, "decision": "error", "why": str(e)[:80], "kind": "crypto"})
            _event("error", f"{sym}: {e}", sym)
    with _lock:
        _s["scan"] = rows


def _next_candle_time(now=None) -> float:
    """Start of the next decision window + a few seconds so the new candle exists on the data provider."""
    step = max(60, config.CRYPTO_DECISION_SECONDS)
    now = now or time.time()
    return (now // step + 1) * step + 5


def _decision_loop(gen):
    _event("info", f"Crypto bot started: decisions every {config.CRYPTO_DECISION_SECONDS // 60} min (new candle), "
                   f"stop-loss checked every {config.CRYPTO_RISK_SECONDS} s.")
    first = True
    while gen == _gen:
        with _lock:
            _s["deciding"] = True
        try:
            _decide(_client())
        except Exception as e:
            _event("error", f"Decision pass failed: {str(e)[:100]}")
        nxt = _next_candle_time()
        with _lock:
            _s["deciding"] = False
            _s["last_decision"] = time.time()
            _s["next_decision"] = nxt
        first = False
        while gen == _gen and time.time() < nxt:
            _wake.wait(min(1.0, max(0.05, nxt - time.time())))
    with _lock:
        _s["next_decision"] = None


# ------------------------------------------------------------------------------------------ public API
def enable():
    global _gen
    if not config.ALPACA_PAPER and not config.AUTO_ALLOW_LIVE:
        raise CryptoError("Auto trading is blocked on a live (real-money) account.")
    if not config.DRY_RUN and not (config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY):
        raise CryptoError("The crypto bot needs your Alpaca keys in .env (or set DRY_RUN=true to rehearse).")
    if not config.ALPACA_PAPER and not config.LIVE_TRADING and not config.DRY_RUN:
        raise CryptoError("Refusing to use a LIVE account. Set LIVE_TRADING=true if you really mean it.")
    with _lock:
        if _s["enabled"]:
            return
        _gen += 1
        gen = _gen
        _s.update(enabled=True, started_at=time.time(), halted=None)
        _threads[:] = [threading.Thread(target=_decision_loop, args=(gen,), name="astb-crypto-decide", daemon=True),
                       threading.Thread(target=_risk_loop, args=(gen,), name="astb-crypto-risk", daemon=True)]
        for t in _threads:
            t.start()


def disable():
    global _gen
    with _lock:
        was = _s["enabled"]
        _gen += 1                        # old threads see a new generation and exit
        _s.update(enabled=False, deciding=False, next_decision=None)
    _wake.set()
    _wake.clear()
    if was:
        _event("info", "Crypto bot stopped. Coins are manual only. Coins you already hold stay open and are NOT watched any more.")


def set_enabled(enabled: bool):
    enable() if enabled else disable()


def status() -> dict:
    with _lock:
        return {"enabled": _s["enabled"], "order_usd": config.AUTO_CRYPTO_ORDER_USD,
                "max_positions": config.AUTO_CRYPTO_MAX_POSITIONS, "stop_pct": config.AUTO_CRYPTO_STOP_PCT * 100,
                "stop_max_pct": config.CRYPTO_MAX_STOP_PCT * 100, "trailing": config.CRYPTO_TRAILING,
                "cooldown_s": config.AUTO_CRYPTO_COOLDOWN_SECONDS, "min_gap_pct": config.CRYPTO_MIN_GAP_PCT * 100,
                "decision_s": config.CRYPTO_DECISION_SECONDS, "risk_s": config.CRYPTO_RISK_SECONDS,
                "started_at": _s["started_at"], "last_decision": _s["last_decision"], "next_decision": _s["next_decision"],
                "deciding": _s["deciding"], "last_risk": _s["last_risk"], "risk_ok": _s["risk_ok"],
                "halted": _s["halted"], "scan": list(_s["scan"]), "holdings": list(_s["holdings"]),
                "trades_today": _day["trades"], "max_trades_per_day": config.CRYPTO_MAX_TRADES_PER_DAY}


def recent_log(n=40) -> list:
    with _lock:
        return list(_log)[:n]
