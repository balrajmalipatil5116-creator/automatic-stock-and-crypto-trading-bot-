"""AI stock trading bot on Alpaca (free paper trading). Long-only."""
import json
import logging
import sys
import time
import urllib.request

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import QueryOrderStatus
from alpaca.trading.requests import GetOrdersRequest

import ai_strategy
import config
import data_alpaca
import risk
import signal_log
from indicators import add_indicators

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")


def connect() -> TradingClient:
    if not config.ALPACA_API_KEY or not config.ALPACA_SECRET_KEY:
        sys.exit("Missing ALPACA_API_KEY / ALPACA_SECRET_KEY in .env")
    if not config.ALPACA_PAPER and not config.LIVE_TRADING:
        sys.exit("Refusing to use a LIVE account. Set LIVE_TRADING=true if you really mean it.")
    client = TradingClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY, paper=config.ALPACA_PAPER)
    acct = client.get_account()
    log.info("Connected. paper=%s DRY_RUN=%s equity=%s", config.ALPACA_PAPER, config.DRY_RUN, acct.equity)
    return client


_last_proposed = {}   # symbol -> time we last asked, so you aren't nagged every loop


def buy(client, symbol: str, qty: int, price: float, reason: str = "") -> bool:
    """The bot NEVER buys on its own. It sends a proposal to the dashboard server, and the order is only
    placed if you click Yes in the chat window. Returns True only if an order was actually sent (never here)."""
    now = time.time()
    if now - _last_proposed.get(symbol, 0) < config.BOT_PROPOSAL_COOLDOWN:
        return False
    body = json.dumps({"symbol": symbol, "side": "buy", "qty": qty, "source": "bot",
                       "note": reason}).encode()
    req = urllib.request.Request(config.ASTB_SERVER_URL + "/api/trade/propose", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-ASTB-Client": "1",
                                          "X-ASTB-Bot-Token": config.ASTB_BOT_TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
        _last_proposed[symbol] = now
        log.info("BUY %s x%d @~%.2f proposed - waiting for your approval in the dashboard chat", symbol, qty, price)
    except Exception as e:
        log.warning("Could not ask for approval for %s (is `uvicorn server:app` running at %s?): %s. "
                    "No order was placed.", symbol, config.ASTB_SERVER_URL, e)
    return False


def sell(client, symbol: str):
    log.info("SELL (close) %s %s", symbol, "(DRY RUN)" if config.DRY_RUN else "")
    if config.DRY_RUN:
        return
    open_orders = client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[symbol]))
    for o in open_orders:
        client.cancel_order_by_id(o.id)
    time.sleep(1)
    client.close_position(symbol)


def run():
    client = connect()
    start_eq = float(client.get_account().equity)

    try:
        while True:
            clock = client.get_clock()
            if not clock.is_open:
                log.info("Market closed; next open %s", clock.next_open)
                time.sleep(config.LOOP_SECONDS)
                continue

            eq = float(client.get_account().equity)
            halted = risk.daily_loss_breached(start_eq, eq)
            if halted:
                log.error("Daily loss limit hit (%.2f -> %.2f). No new entries.", start_eq, eq)

            held = {p.symbol: int(float(p.qty)) for p in client.get_all_positions()}
            for sym in config.SYMBOLS:
                try:
                    raw = data_alpaca.get_bars(sym, days=6)
                    if raw.empty:
                        log.warning("%s: no bars", sym)
                        continue
                    df = add_indicators(raw)
                    price = float(df["close"].iloc[-1])
                    qty_held = held.get(sym, 0)
                    sig = ai_strategy.get_signal(sym, df, qty_held > 0)
                    log.info("%s px=%.2f held=%d -> %s (%.2f) %s", sym, price, qty_held,
                             sig["action"], sig["confidence"], sig["reason"])
                    signal_log.record(sym, price, qty_held, sig["action"], sig.get("p_up"),
                                      source="bot", note=sig["reason"])

                    if sig["confidence"] < config.MIN_CONFIDENCE:
                        continue
                    if sig["action"] == "BUY" and qty_held == 0 and not halted \
                            and risk.can_open(len(held)):
                        qty = risk.position_size(price)
                        if qty > 0:
                            if buy(client, sym, qty, price, reason=sig["reason"]):
                                held[sym] = qty
                    elif sig["action"] == "SELL" and qty_held > 0:
                        sell(client, sym)
                        held.pop(sym, None)
                except Exception as e:
                    log.exception("%s failed: %s", sym, e)

            time.sleep(config.LOOP_SECONDS)
    except KeyboardInterrupt:
        log.info("Stopped by user.")


if __name__ == "__main__":
    run()
