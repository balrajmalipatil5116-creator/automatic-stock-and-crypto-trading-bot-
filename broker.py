"""One Alpaca trading client for the whole process.

Dashboard reads and order submission share it. Order submission still refuses a
live account unless LIVE_TRADING=true.
"""
import threading

import config

_lock = threading.Lock()
_client = None


class BrokerError(Exception):
    pass


def keys_present() -> bool:
    return bool(config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY)


def trading_client(*, for_orders: bool = False):
    """Return the shared client, or None when keys are missing.

    for_orders=True raises BrokerError on a live account that has not been
    explicitly unlocked with LIVE_TRADING=true.
    """
    global _client
    if not keys_present():
        return None
    if for_orders and not config.ALPACA_PAPER and not config.LIVE_TRADING:
        raise BrokerError("Refusing to use a LIVE account. Set LIVE_TRADING=true if you really mean it.")
    with _lock:
        if _client is None:
            from alpaca.trading.client import TradingClient
            _client = TradingClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY, paper=config.ALPACA_PAPER)
        return _client
