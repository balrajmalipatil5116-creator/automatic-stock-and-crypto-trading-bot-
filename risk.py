import math
import config


def position_size(price: float) -> int:
    if price <= 0:
        return 0
    return max(0, math.floor(config.MAX_POSITION_USD / price))


def daily_loss_breached(start_equity: float, equity: float) -> bool:
    if start_equity <= 0:
        return False
    return (start_equity - equity) / start_equity >= config.MAX_DAILY_LOSS_PCT


def can_open(open_positions: int) -> bool:
    return open_positions < config.MAX_OPEN_POSITIONS
