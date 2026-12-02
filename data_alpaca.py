"""Free 5-minute stock bars from Alpaca (IEX feed, included with a free account)."""
from datetime import datetime, timedelta, timezone

import pandas as pd

import config

_client = None


def _get_client():
    global _client
    if _client is None:
        from alpaca.data.historical import StockHistoricalDataClient
        _client = StockHistoricalDataClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY)
    return _client


def get_bars(symbol: str, days: int = 6) -> pd.DataFrame:
    """Returns columns: date, open, high, low, close, volume (regular hours, New York time)."""
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    req = StockBarsRequest(
        symbol_or_symbols=symbol,
        timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=datetime.now(timezone.utc) - timedelta(days=days),
        feed=DataFeed.IEX,
    )
    df = _get_client().get_stock_bars(req).df
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.reset_index().rename(columns={"timestamp": "date"})
    df["date"] = pd.to_datetime(df["date"], utc=True).dt.tz_convert("America/New_York").dt.tz_localize(None)
    t = df["date"].dt.time
    df = df[(t >= pd.Timestamp("09:30").time()) & (t < pd.Timestamp("16:00").time())]
    return df[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)
