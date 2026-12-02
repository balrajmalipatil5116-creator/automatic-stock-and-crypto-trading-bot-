"""Auto-trade mode: the dashboard's "Auto bot" switch.

MANUAL (default, every time the server starts): nothing happens unless you click Buy / Sell and then Yes.
AUTO: a background thread scans your watchlist every AUTO_LOOP_SECONDS, asks the trained model (signal_view)
for the chance the price rises, and then
    - BUYS  when the chance is at or above the buy line  (and risk rules allow it)
    - SELLS when you hold it and the chance is at or below the sell line
Orders go through trading.propose() / trading.confirm(), so every safety check is still applied:
DRY_RUN, MAX_ORDER_USD, buying power, stop-loss on buys, max open positions, daily-loss halt.

Auto mode is never saved: restarting the server always starts in MANUAL.
"""
import collections
import datetime
import threading
import time

import config
import crypto_engine
import market_data
import risk
import signal_log
import signal_view
import trading

_lock = threading.RLock()
_log = collections.deque(maxlen=200)
_stop = threading.Event()
_thread = None
_symbols_fn = lambda: []            # set by the server: returns the current watchlist symbols
_sim_pos = {}                       # DRY_RUN ledger: symbol -> qty (so rehearsal mode can "hold" shares)
_last_trade = {}                    # symbol -> time of the bot's last order
_day = {"date": None, "trades": 0}
_state = {"mode": "manual", "started_at": None, "last_scan": None, "next_scan": None,
          "scanning": False, "halted": None, "market_open": None, "scan": []}

MAX_SYMBOLS = 15


class AutoError(Exception):
    pass


def configure(symbols_fn):
    global _symbols_fn
    _symbols_fn = symbols_fn
    crypto_engine.configure(symbols_fn)


def _event(kind, text, symbol=None, **extra):
    with _lock:
        _log.appendleft({"ts": time.time(), "kind": kind, "symbol": symbol, "text": text, **extra})


# ------------------------------------------------------------------------------------------ account helpers
def _client():
    if config.DRY_RUN or not config.ALPACA_API_KEY or not config.ALPACA_SECRET_KEY:
        return None
    from alpaca.trading.client import TradingClient
    return TradingClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY, paper=config.ALPACA_PAPER)


def _us_market_open_guess() -> bool:
    """Used only when there is no Alpaca clock to ask (e.g. rehearsal mode without keys)."""
    try:
        import pytz
        now = datetime.datetime.now(pytz.timezone("US/Eastern"))
    except Exception:
        return True
    if now.weekday() >= 5:
        return False
    return datetime.time(9, 30) <= now.time() < datetime.time(16, 0)


def _market_open(client) -> bool:
    if client is not None:
        try:
            return bool(client.get_clock().is_open)
        except Exception:
            pass
    return _us_market_open_guess()


def _held(client) -> dict:
    """symbol -> whole shares currently held (the rehearsal ledger when DRY_RUN is on)."""
    if client is None:
        with _lock:
            return {k: v for k, v in _sim_pos.items() if v > 0}
    return {p.symbol: int(float(p.qty)) for p in client.get_all_positions()
            if int(float(p.qty)) > 0 and not market_data.is_crypto(market_data.normalize_symbol(str(p.symbol).replace("/", "")))}


def _daily_halt(client) -> bool:
    if client is None:
        return False
    try:
        acct = client.get_account()
        return risk.daily_loss_breached(float(acct.last_equity), float(acct.equity))
    except Exception:
        return False


# ------------------------------------------------------------------------------------------ one scan
def _place(side, sym, qty, p_up, price, reason=None):
    why = reason or f"{p_up * 100:.0f}% chance of a rise"
    note = f"Auto bot: {why}"
    try:
        prop = trading.propose(sym, side, qty, source="auto", note=note)
        done = trading.confirm(prop["id"], True)
    except trading.TradeError as e:
        _event("error", f"{side.upper()} {qty:g} {sym} refused: {e}", sym)
        return False
    if done["status"] != "executed":
        _event("error", f"{side.upper()} {qty:g} {sym} did not go through: {done.get('result')}", sym)
        return False
    if config.DRY_RUN:
        with _lock:
            _sim_pos[sym] = _sim_pos.get(sym, 0) + (qty if side == "buy" else -qty)
    with _lock:
        _last_trade[sym] = time.time()
        _day["trades"] += 1
    _event("trade", f"{side.upper()} {qty:g} x {sym} @ ~${price:,.2f} ({why}). "
                    f"{done.get('result') or ''}".strip(), sym, side=side, qty=qty, price=price)
    return True


def _scan():
    client = _client()
    today = datetime.date.today()
    with _lock:
        if _day["date"] != today:
            _day.update(date=today, trades=0)
    is_open = _market_open(client)
    with _lock:
        _state["market_open"] = is_open
    rows = []
    halted = _daily_halt(client)
    if config.AUTO_REQUIRE_MARKET_OPEN and not is_open:
        with _lock:
            _state["scan"] = rows
            _state["halted"] = "US stock market is closed: the stock bot waits for the open (coins have their own crypto bot)."
        return

    held = _held(client)
    with _lock:
        _state["halted"] = (f"Daily loss limit ({config.MAX_DAILY_LOSS_PCT * 100:g}%) reached: no new buys today."
                            if halted else None)

    for sym in [x for x in _symbols_fn() if not market_data.is_crypto(x)][:MAX_SYMBOLS]:
        if _stop.is_set():
            return
        try:
            v = signal_view.get_view(sym)
            if not v.get("ok"):
                rows.append({"symbol": sym, "p_up": None, "decision": "no signal", "why": v.get("reason", "")})
                continue
            p, price = float(v["p_up"]), float(v.get("price") or 0)
            if price <= 0:
                q = market_data.get_price(sym)
                price = float(q["price"]) if q else 0
            qty_held = held.get(sym, 0)
            decision, why = "hold", "between the buy and sell lines"
            cooling = time.time() - _last_trade.get(sym, 0) < config.AUTO_COOLDOWN_SECONDS

            if p >= v["buy_at"]:
                if qty_held > 0:
                    why = "already holding it"
                elif halted:
                    why = "daily loss limit reached"
                elif not risk.can_open(len(held)):
                    why = f"already at {config.MAX_OPEN_POSITIONS} open positions"
                elif cooling:
                    why = "waiting after the last order"
                elif _day["trades"] >= config.AUTO_MAX_TRADES_PER_DAY:
                    why = "daily trade limit reached"
                else:
                    qty = risk.position_size(price)
                    if qty < 1:
                        why = "price is above the per-position budget"
                    elif _place("buy", sym, qty, p, price):
                        decision, why = "bought", f"{qty} shares"
                        held[sym] = qty
                    else:
                        decision, why = "buy failed", "see activity log"
                if decision == "hold":
                    decision = "wanted to buy"
            elif p <= v["sell_at"]:
                if qty_held < 1:
                    why = "nothing to sell"
                elif cooling:
                    why = "waiting after the last order"
                elif _place("sell", sym, qty_held, p, price):
                    decision, why = "sold", f"{qty_held} shares"
                    held.pop(sym, None)
                else:
                    decision, why = "sell failed", "see activity log"
                if decision == "hold":
                    decision = "wanted to sell"
            rows.append({"symbol": sym, "p_up": round(p, 3), "decision": decision, "why": why, "held": qty_held})
            act = {"bought": "BUY", "wanted to buy": "BUY", "sold": "SELL", "wanted to sell": "SELL"}.get(decision, "HOLD")
            signal_log.record(sym, price, qty_held, act, p, source="auto", note=f"{decision}: {why}")
        except Exception as e:
            rows.append({"symbol": sym, "p_up": None, "decision": "error", "why": str(e)[:80]})
            _event("error", f"{sym}: {e}", sym)
    with _lock:
        _state["scan"] = rows


def _loop():
    _event("info", "Auto bot started. Scanning your watchlist.")
    while not _stop.is_set():
        with _lock:
            _state["scanning"] = True
        try:
            _scan()
        except Exception as e:
            _event("error", f"Scan failed: {e}")
        with _lock:
            _state["scanning"] = False
            _state["last_scan"] = time.time()
            _state["next_scan"] = time.time() + config.AUTO_LOOP_SECONDS
        _stop.wait(config.AUTO_LOOP_SECONDS)
    with _lock:
        _state["next_scan"] = None


# ------------------------------------------------------------------------------------------ public API
def enable():
    global _thread
    with _lock:
        if _state["mode"] == "auto" and _thread and _thread.is_alive():
            return
    if not config.ALPACA_PAPER and not config.AUTO_ALLOW_LIVE:
        raise AutoError("Auto trading is blocked on a live (real-money) account. "
                        "Set AUTO_ALLOW_LIVE=true in .env if you really want that.")
    if not config.DRY_RUN and not (config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY):
        raise AutoError("The bot needs your Alpaca keys in .env (or set DRY_RUN=true to rehearse).")
    if not config.ALPACA_PAPER and not config.LIVE_TRADING and not config.DRY_RUN:
        raise AutoError("Refusing to use a LIVE account. Set LIVE_TRADING=true if you really mean it.")
    _stop.clear()
    with _lock:
        _state.update(mode="auto", started_at=time.time(), halted=None)
        _thread = threading.Thread(target=_loop, name="astb-autotrade", daemon=True)
        _thread.start()


def disable():
    global _thread
    _stop.set()
    with _lock:
        was_auto = _state["mode"] == "auto"
        _state.update(mode="manual", scanning=False, next_scan=None)
    if was_auto:
        _event("info", "Auto bot stopped. Back to manual: every order needs your Yes.")
    t = _thread
    if t and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=0.2)
    _thread = None


def set_crypto(enabled: bool):
    """Kept for the dashboard's crypto switch: the coins now run in their own engine (crypto_engine.py)."""
    try:
        crypto_engine.set_enabled(enabled)
    except crypto_engine.CryptoError as e:
        raise AutoError(str(e))


def status() -> dict:
    with _lock:
        return {
            **_state, "crypto": crypto_engine.status(), "scan": list(_state["scan"]) + crypto_engine.status()["scan"],
            "log": sorted(list(_log)[:40] + crypto_engine.recent_log(40), key=lambda e: -e["ts"])[:40],
            "interval": config.AUTO_LOOP_SECONDS, "symbols": list(_symbols_fn())[:MAX_SYMBOLS],
            "trades_today": _day["trades"],
            "limits": {"buy_at": config.MODEL_BUY_PROB, "sell_at": config.MODEL_SELL_PROB,
                       "position_usd": config.MAX_POSITION_USD, "max_positions": config.MAX_OPEN_POSITIONS,
                       "stop_loss_pct": config.STOP_LOSS_PCT * 100, "daily_loss_pct": config.MAX_DAILY_LOSS_PCT * 100,
                       "max_trades_per_day": config.AUTO_MAX_TRADES_PER_DAY,
                       "cooldown_s": config.AUTO_COOLDOWN_SECONDS,
                       "paper": bool(config.ALPACA_PAPER), "dry_run": bool(config.DRY_RUN)},
        }
