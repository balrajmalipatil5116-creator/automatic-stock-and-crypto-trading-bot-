"""Orders that only happen after confirm(..., approve=True).

Flow:  propose()  ->  (user clicks Yes / types "yes")  ->  confirm(id, approve=True)  ->  order sent
                                                       ->  confirm(id, approve=False) -> nothing sent
A proposal can be approved exactly once and expires automatically. Nothing in this module
sends an order except confirm(..., approve=True). The auto bot and bot.py sells call that
same function; they do not talk to Alpaca themselves.

Pending proposals are stored in astb.db. Each submission uses a stable client_order_id so a
restart can see whether Alpaca already accepted it and will not send it a second time.
"""
import collections
import json
import logging
import os
import threading
import time
import uuid

import broker
import config
import db
import market_data

log = logging.getLogger("astb.trading")

_lock = threading.Lock()
PROPOSALS = {}          # id -> dict
MAX_QTY = 10000
HISTORY = collections.deque(maxlen=500)   # executed orders (newest last): drawn as arrows on the chart
HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trades_log.jsonl")


def _load_history():
    """Executed orders are saved to trades_log.jsonl so the chart arrows survive a server restart."""
    try:
        with open(HISTORY_PATH, encoding="utf-8") as f:
            for line in f:
                try:
                    HISTORY.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass


class TradeError(Exception):
    pass


def _trading_client():
    try:
        return broker.trading_client(for_orders=True)
    except broker.BrokerError as e:
        raise TradeError(str(e))


def _load_open_proposals():
    try:
        for p in db.open_proposals():
            PROPOSALS[p["id"]] = p
    except Exception:
        log.exception("could not restore proposals from the database")


def _broker_order_id(p):
    """Alpaca order id for this proposal, or None if Alpaca has no such order.

    Raises when Alpaca cannot be reached, so the caller can leave the proposal
    in 'executing' and try again on the next start.
    """
    cid = p.get("client_order_id")
    if not cid or p.get("dry_run"):
        return None
    client = _trading_client()
    if client is None:
        return None
    try:
        order = client.get_order_by_client_id(cid)
    except Exception as e:
        msg = str(e).lower()
        if "404" in msg or "not found" in msg or "40410000" in msg:
            return None
        raise
    return str(getattr(order, "id", ""))[:8] or "matched"


def _recover_interrupted():
    """Finish proposals that were claimed but not recorded, without sending them again."""
    for p in list(PROPOSALS.values()):
        if p["status"] != "executing":
            continue
        if p.get("dry_run") or not p.get("client_order_id"):
            p["status"] = "failed"
            p["result"] = "Interrupted after approval. No order was sent again."
            db.save_proposal(p)
            continue
        try:
            found = _broker_order_id(p)
        except Exception:
            log.exception("could not check Alpaca for proposal %s; it stays executing", p["id"])
            continue
        if found:
            p["status"] = "executed"
            p["result"] = f"Recovered existing Alpaca order {found}."
            _append_history(p)
        else:
            p["status"] = "failed"
            p["result"] = "Interrupted after approval. No matching Alpaca order exists, so it was not sent again."
        db.save_proposal(p)


_load_history()
_load_open_proposals()
_recover_interrupted()


def _public(p):
    d = dict(p)
    d["seconds_left"] = max(0, int(p["expires_at"] - time.time())) if p["status"] == "pending" else 0
    return d


def _expire_old():
    now = time.time()
    expired = []
    for p in PROPOSALS.values():
        if p["status"] == "pending" and p["expires_at"] <= now:
            p["status"] = "expired"
            p["result"] = "Expired before it was confirmed. No order was placed."
            expired.append(p)
    for p in expired:
        try:
            db.save_proposal(p)
        except Exception:
            log.exception("could not save expired proposal %s", p["id"])
    # keep memory small; the rows stay in astb.db
    if len(PROPOSALS) > 200:
        for k in sorted(PROPOSALS, key=lambda k: PROPOSALS[k]["created_at"])[:100]:
            if PROPOSALS[k]["status"] != "executing":
                PROPOSALS.pop(k, None)


def propose(symbol, side, qty, source="chat", note=""):
    """Create a pending order. Does NOT place anything."""
    symbol = market_data.normalize_symbol(symbol)
    crypto = market_data.is_crypto(symbol)
    side = (side or "").lower().strip()
    if side not in ("buy", "sell"):
        raise TradeError("Side must be buy or sell.")
    if not market_data.valid_symbol(symbol):
        raise TradeError(f"'{symbol}' doesn't look like a valid ticker.")
    try:
        qty = float(qty)
    except (TypeError, ValueError):
        raise TradeError("Quantity must be a number.")
    if crypto:
        qty = round(qty, 6)                   # coins can be fractional
        if qty <= 0 or qty > MAX_QTY:
            raise TradeError(f"Quantity must be more than 0 and at most {MAX_QTY}.")
    else:
        if qty != int(qty):
            raise TradeError("Quantity must be a whole number of shares.")
        qty = int(qty)
        if qty < 1 or qty > MAX_QTY:
            raise TradeError(f"Quantity must be between 1 and {MAX_QTY}.")

    q = market_data.get_price(symbol)
    if not q:
        raise TradeError(f"I couldn't find a price for {symbol}, so I won't prepare an order for it.")
    price = float(q["price"])
    est_cost = round(price * qty, 2)
    if crypto and est_cost < 1:
        raise TradeError(f"That is only about ${est_cost:.2f}. Crypto orders should be at least $1.")
    if side == "buy" and est_cost > config.MAX_ORDER_USD:
        raise TradeError(f"That order is about ${est_cost:,.2f}, above your per-order limit of "
                         f"${config.MAX_ORDER_USD:,.0f} (MAX_ORDER_USD).")

    client = None
    market_open = None
    if not config.DRY_RUN:
        client = _trading_client()
        if client is None:
            raise TradeError("Trading isn't connected: add ALPACA_API_KEY / ALPACA_SECRET_KEY to your .env "
                             "(or set DRY_RUN=true to rehearse without sending orders).")
    if client is not None:
        try:
            market_open = True if crypto else bool(client.get_clock().is_open)     # crypto trades 24/7
            if side == "buy":
                acct = client.get_account()
                bp = float((getattr(acct, "non_marginable_buying_power", None) if crypto else None) or acct.buying_power)
                if est_cost > bp:
                    raise TradeError(f"Not enough buying power: need about ${est_cost:,.2f}, have ${bp:,.2f}.")
            else:
                held = 0.0
                want = market_data.alpaca_symbol(symbol).replace("/", "")      # positions come back as BTCUSD
                for pos in client.get_all_positions():
                    if pos.symbol.replace("/", "") == want:
                        held = float(pos.qty)
                if held + 1e-9 < qty:
                    raise TradeError(f"You hold {held:g} of {symbol}, so you can't sell {qty:g}.")
        except TradeError:
            raise
        except Exception as e:  # network / auth problems should not silently pass
            raise TradeError(f"Couldn't verify your account with Alpaca: {e}")

    notes = []
    if crypto:
        fee = round(est_cost * 0.0025, 2)
        notes.append(f"Crypto trades 24/7. Alpaca's lowest fee tier is about 0.15% to 0.25% per trade (around ${fee:,.2f} here).")
        if side == "buy":
            notes.append("This app doesn't attach a stop-loss to crypto orders, so losses are not capped unless you sell.")
    ttl = config.BOT_APPROVAL_TTL_SECONDS if source == "bot" else config.APPROVAL_TTL_SECONDS
    now = time.time()
    with _lock:
        _expire_old()
        for p in PROPOSALS.values():       # same stock + side already waiting -> reuse it
            if p["status"] == "pending" and p["symbol"] == symbol and p["side"] == side and p["qty"] == qty:
                return _public(p)
        pid = uuid.uuid4().hex[:12]
        p = {
            "id": pid, "symbol": symbol, "side": side, "qty": qty, "est_price": market_data._r(price),
            "est_cost": est_cost, "price_source": q.get("source"),
            "stop_price": round(price * (1 - config.STOP_LOSS_PCT), 2) if side == "buy" and not crypto else None,
            "stop_pct": config.STOP_LOSS_PCT * 100 if side == "buy" and not crypto else None,
            "crypto": crypto, "notes": notes,
            "market_open": market_open, "dry_run": bool(config.DRY_RUN), "paper": bool(config.ALPACA_PAPER),
            "source": source, "note": note, "status": "pending", "created_at": now, "expires_at": now + ttl,
            "result": None,
        }
        PROPOSALS[pid] = p
        return _public(p)


def pending():
    with _lock:
        _expire_old()
        return [_public(p) for p in PROPOSALS.values() if p["status"] == "pending"]


def get(pid):
    with _lock:
        _expire_old()
        p = PROPOSALS.get(pid)
        return _public(p) if p else None


def confirm(pid, approve):
    """The ONLY function that can send an order, and only when approve is exactly True."""
    with _lock:
        _expire_old()
        p = PROPOSALS.get(pid)
        if not p:
            raise TradeError("That order request wasn't found (it may have expired).")
        if p["status"] != "pending":
            return _public(p)          # already handled: never execute twice
        if approve is not True:
            p["status"] = "declined"
            p["result"] = "You declined. No order was placed."
            return _public(p)
        p["status"] = "executing"      # claim it while still holding the lock

    try:
        result = _execute(p)
        with _lock:
            p["status"] = "executed"
            p["result"] = result
            row = {"ts": time.time(), "symbol": p["symbol"], "side": p["side"], "qty": p["qty"],
                   "price": p["est_price"], "source": p["source"], "dry_run": p["dry_run"]}
            HISTORY.append(row)
            try:
                with open(HISTORY_PATH, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
            except OSError:
                pass
    except Exception as e:
        with _lock:
            p["status"] = "failed"
            p["result"] = f"Order failed: {e}"
    return _public(p)


def _execute(p):
    sym, qty = p["symbol"], p["qty"]
    if config.DRY_RUN:
        return f"DRY RUN: would have sent {p['side'].upper()} {qty:g} x {sym}. No order was sent."
    client = _trading_client()
    if client is None:
        raise TradeError("Alpaca keys are missing.")

    from alpaca.trading.enums import OrderClass, OrderSide, QueryOrderStatus, TimeInForce
    from alpaca.trading.requests import GetOrdersRequest, MarketOrderRequest, StopLossRequest

    if p.get("crypto"):
        # crypto: plain market order, good-till-cancelled, pair written as BTC/USD
        side = OrderSide.BUY if p["side"] == "buy" else OrderSide.SELL
        order = client.submit_order(MarketOrderRequest(symbol=market_data.alpaca_symbol(sym), qty=qty, side=side,
                                                       time_in_force=TimeInForce.GTC))
        return f"Order submitted: {p['side'].upper()} {qty:g} x {sym} (id {str(order.id)[:8]}, status {order.status.value})."

    if p["side"] == "buy":
        req = MarketOrderRequest(symbol=sym, qty=qty, side=OrderSide.BUY, time_in_force=TimeInForce.GTC,
                                 order_class=OrderClass.OTO,
                                 stop_loss=StopLossRequest(stop_price=p["stop_price"]))
        order = client.submit_order(req)
        return (f"Order submitted: BUY {qty} x {sym} (id {str(order.id)[:8]}, status {order.status.value}). "
                f"Stop-loss at ${p['stop_price']:.2f}.")
    # sell: free the shares held by the protective stop first
    for o in client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[sym])):
        client.cancel_order_by_id(o.id)
    time.sleep(1)
    order = client.submit_order(MarketOrderRequest(symbol=sym, qty=qty, side=OrderSide.SELL,
                                                   time_in_force=TimeInForce.DAY))
    return f"Order submitted: SELL {qty} x {sym} (id {str(order.id)[:8]}, status {order.status.value})."


def history(symbol=None):
    with _lock:
        return [dict(h) for h in HISTORY if not symbol or h["symbol"] == symbol]
