"""Small, deterministic parsers for chat messages. No LLM involved, so a trade can never be
triggered by a model hallucination - only by a clear command typed by the user."""
import re

import market_data

STOP = {
    "A", "I", "AI", "IT", "IS", "IN", "ON", "OF", "TO", "OR", "AN", "AS", "AT", "BE", "BY", "DO", "GO", "IF",
    "ME", "MY", "NO", "SO", "UP", "US", "WE", "THE", "AND", "FOR", "CAN", "HOW", "WHY", "WHO", "WHAT", "WHEN",
    "ARE", "YOU", "NOT", "BUY", "SELL", "NEWS", "STOCK", "STOCKS", "SECTOR", "SECTORS", "ADD", "ALL", "ANY",
    "FED", "GDP", "CPI", "ETF", "IPO", "USA", "USD", "EPS", "PE", "ATH", "OK", "YES", "HI", "HEY", "PLS",
}
FILLER = {"me", "some", "a", "an", "the", "share", "shares", "stock", "stocks", "of", "worth", "x", "my", "please",
          "units", "unit"}
MARKET_WORDS = ("stock", "share", "market", "invest", "sector", "fed ", "interest rate", "inflation", "earnings",
                "nasdaq", "s&p", "dow", "portfolio", "etf", "bull", "bear", "dividend", "trading", "ticker",
                "watchlist", "candlestick", "recommend", "buy", "sell")

YES = {"yes", "y", "yep", "yeah", "yup", "confirm", "confirmed", "approve", "approved", "go ahead", "do it",
       "place it", "place the order", "ok", "okay", "sure", "yes please", "yes buy", "yes, buy", "yes sell"}
NO = {"no", "n", "nope", "cancel", "stop", "decline", "dont", "don't", "do not", "never mind", "nevermind",
      "no thanks", "abort", "reject"}

_TRADE_START = re.compile(
    r"^\s*(?:(?:please|pls|kindly)\s+)?(?:(?:can|could|would)\s+you\s+)?(?:(?:i\s+(?:want|wanna|would like|'d like|need)\s+to)\s+)?"
    r"(buy|purchase|sell)\b(.*)$", re.I)


def is_yes(text: str) -> bool:
    t = re.sub(r"[.!]+$", "", text.strip().lower())
    return t in YES


def is_no(text: str) -> bool:
    t = re.sub(r"[.!]+$", "", text.strip().lower())
    return t in NO


def parse_trade(text: str):
    """'buy 5 NVDA', 'purchase 10 shares of aapl', 'sell all TSLA', 'buy $500 of AMD'.
    Returns {"side","symbol","qty"|None,"all":bool,"notional":float|None} or None.
    Questions like 'should I buy NVDA?' deliberately do NOT match."""
    t = text.strip()
    if t.endswith("?"):
        return None
    m = _TRADE_START.match(t)
    if not m:
        return None
    verb, rest = m.group(1).lower(), m.group(2)
    side = "sell" if verb == "sell" else "buy"

    notional = None
    nm = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", rest)
    if nm:
        notional = float(nm.group(1).replace(",", ""))
        rest = rest.replace(nm.group(0), " ", 1)

    qty, sell_all, symbol = None, False, None
    for tok in re.findall(r"\d[\d,]*(?:\.\d+)?|[A-Za-z$][A-Za-z.\-]*", rest):
        low = tok.lower().lstrip("$")
        if low in FILLER:
            continue
        if low == "all" or low == "everything":
            sell_all = True
            continue
        if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", tok):
            if qty is None:
                v = tok.replace(",", "")
                qty = float(v) if "." in v else int(v)
            continue
        if symbol is None and re.fullmatch(r"[A-Za-z][A-Za-z.\-]{0,8}", low):
            symbol = low.upper()
    if not symbol or symbol in STOP:
        return None
    symbol = market_data.normalize_symbol(symbol)
    return {"side": side, "symbol": symbol, "qty": qty, "all": sell_all, "notional": notional}


def parse_watchlist_cmd(text: str):
    """'add PLTR to watchlist' / 'remove tsla from my watchlist' -> ("add"|"remove", "PLTR") or None."""
    low = text.lower()
    if "watchlist" not in low and "watch list" not in low:
        return None
    m = re.search(r"\b(add|remove|delete)\b\s+\$?([a-z][a-z.\-/]{0,8})", low)
    if not m:
        return None
    sym = market_data.normalize_symbol(m.group(2))
    if sym in STOP or m.group(2) in ("to", "my", "the", "from"):
        return None
    return ("add" if m.group(1) == "add" else "remove", sym)


def extract_symbols(text: str, known=()):
    """Tickers mentioned in a message: $TSLA, ALL-CAPS words, or any word matching a known symbol."""
    found = []
    for m in re.finditer(r"\$([A-Za-z]{1,5})\b", text):
        found.append(m.group(1).upper())
    for m in re.finditer(r"\b[A-Z]{2,5}\b", text):
        if m.group(0) not in STOP:
            found.append(m.group(0))
    known_l = {k.upper() for k in known}
    for w in re.findall(r"[A-Za-z]{2,5}", text):
        if w.upper() in known_l:
            found.append(w.upper())
    seen, out = set(), []
    for s in found:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def is_market_related(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in MARKET_WORDS)
