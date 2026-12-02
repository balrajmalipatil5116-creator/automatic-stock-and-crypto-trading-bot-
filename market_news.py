import config

ALPACA_API_KEY = config.ALPACA_API_KEY
ALPACA_SECRET_KEY = config.ALPACA_SECRET_KEY

def get_ticker_news(symbol: str, limit: int = 4) -> str:
    """Fetch real-time news headlines and updates for a specific ticker via yfinance."""
    try:
        import yfinance as yf          # imported lazily so a missing package can't break the chat
        ticker = yf.Ticker(symbol)
        news_items = getattr(ticker, "news", [])
        if not news_items:
            return f"No recent news found for ${symbol}."
        
        formatted_news = []
        for item in news_items[:limit]:
            content = item.get("content", {}) if isinstance(item.get("content"), dict) else item
            title = content.get("title") or item.get("title", "Market Update")
            publisher = content.get("provider", {}).get("displayName") or item.get("publisher", "Market News")
            formatted_news.append(f"• [{publisher}] {title}")
            
        return f"Recent News Headlines for ${symbol.upper()}:\n" + "\n".join(formatted_news)
    except Exception as e:
        return f"Could not fetch news for ${symbol}: {str(e)}"

def get_macro_market_news(limit: int = 5) -> str:
    """Fetch broader US market updates, Federal Reserve policy, and macro developments."""
    if ALPACA_API_KEY and ALPACA_SECRET_KEY:
        try:
            from alpaca.data.historical.news import NewsClient
            from alpaca.data.requests import NewsRequest
            client = NewsClient(api_key=ALPACA_API_KEY, secret_key=ALPACA_SECRET_KEY)
            request_params = NewsRequest(limit=limit)
            news = client.get_news(request_params)
            articles = [f"• ({', '.join(a.symbols) if a.symbols else 'MACRO'}) {a.headline}" for a in news.news]
            return "Live Benzinga Market News Stream:\n" + "\n".join(articles)
        except Exception:
            pass
    
    # Fallback to SPY benchmark news for macro US market context
    return get_ticker_news("SPY", limit=limit)