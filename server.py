import datetime
import math
import os
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import auth
import autotrade
import config
import crypto_engine
import db
import insights
import intents
import llm
import market_data
import signal_log
import signal_view
import trading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# NOTE: no CORS middleware on purpose. The dashboard is served by this same server, so it needs none,
# and a wildcard CORS policy would let any website you visit talk to your trading endpoints.
app = FastAPI(title="ASTB Pro Terminal Backend")

_pool = ThreadPoolExecutor(max_workers=4)


def guard(request: Request):
    """Blocks cross-site requests to state-changing endpoints (CSRF): browsers can't add a custom
    header cross-origin without a CORS preflight, which this server never approves."""
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc != request.headers.get("host"):
        raise HTTPException(status_code=403, detail="Cross-site request blocked.")
    if request.headers.get("x-astb-client") != "1":
        raise HTTPException(status_code=403, detail="Missing client header.")


# --------------------------------------------------------------------------- login (see auth.py)
_OPEN_PATHS = {"/login.html", "/api/auth/login", "/api/auth/signup", "/api/auth/me", "/favicon.ico"}


@app.middleware("http")
async def auth_gate(request: Request, call_next):
    """Everything except the login page needs a valid session cookie. bot.py may only propose orders, with a shared token."""
    path = request.url.path
    if config.AUTH_REQUIRED and path not in _OPEN_PATHS:
        user = auth.user_for(request.cookies.get(auth.COOKIE))
        bot_ok = path == "/api/trade/propose" and auth.bot_token_ok(request.headers.get("x-astb-bot-token", ""))
        if not user and not bot_ok:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Please sign in."}, status_code=401)
            return RedirectResponse("/login.html", status_code=302)
        request.state.user = user
    return await call_next(request)


class Credentials(BaseModel):
    username: str
    password: str


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _set_cookie(resp, request: Request, token: str):
    resp.set_cookie(auth.COOKIE, token, max_age=config.SESSION_DAYS * 86400, httponly=True, samesite="lax",
                    secure=request.url.scheme == "https", path="/")


@app.post("/api/auth/signup")
def auth_signup(data: Credentials, request: Request):
    guard(request)
    try:
        user = auth.signup(data.username, data.password, _ip(request))
    except auth.AuthError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    resp = JSONResponse({"user": user})
    _set_cookie(resp, request, auth.new_session(user["id"]))
    return resp


@app.post("/api/auth/login")
def auth_login(data: Credentials, request: Request):
    guard(request)
    try:
        user = auth.login(data.username, data.password, _ip(request))
    except auth.AuthError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    resp = JSONResponse({"user": user})
    _set_cookie(resp, request, auth.new_session(user["id"]))
    return resp


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    guard(request)
    auth.end_session(request.cookies.get(auth.COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def auth_me(request: Request):
    if not config.AUTH_REQUIRED:
        return {"user": None, "auth": False}
    user = auth.user_for(request.cookies.get(auth.COOKIE))
    if not user:
        return JSONResponse({"detail": "Please sign in.", "first_user": auth.user_count() == 0,
                             "signup": bool(config.ALLOW_SIGNUP or auth.user_count() == 0)}, status_code=401)
    return {"user": user, "auth": True, "db_mb": db.size_mb()}


def with_timeout(fn, *args, timeout=4, default=""):
    try:
        return _pool.submit(fn, *args).result(timeout=timeout)
    except Exception:
        return default


# --------------------------------------------------------------------------- watchlist
WATCHLIST = [
    {"symbol": "NVDA", "sector": "Technology"},
    {"symbol": "TSLA", "sector": "Consumer Cyclical"},
    {"symbol": "PLTR", "sector": "Technology"},
    {"symbol": "LLY", "sector": "Healthcare"},
]


def alpaca_trading_client():
    if not config.ALPACA_API_KEY or not config.ALPACA_SECRET_KEY:
        return None
    from alpaca.trading.client import TradingClient
    return TradingClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY, paper=config.ALPACA_PAPER)


@app.get("/api/watchlist")
def get_watchlist():
    quotes = market_data.get_quotes([w["symbol"] for w in WATCHLIST])
    out = []
    for w in WATCHLIST:
        q = quotes.get(w["symbol"])
        out.append({"symbol": w["symbol"], "sector": w.get("sector", "Watchlist"),
                    "price": q["price"] if q else None, "change_pct": q["change_pct"] if q else None,
                    "source": q["source"] if q else None})
    return out


class SymbolPayload(BaseModel):
    symbol: str


def _add_symbol(sym: str):
    sym = market_data.normalize_symbol(sym)
    if not market_data.valid_symbol(sym):
        raise HTTPException(status_code=400, detail=f"'{sym}' is not a valid ticker.")
    if any(w["symbol"] == sym for w in WATCHLIST):
        return "exists", sym
    if not market_data.get_price(sym):
        raise HTTPException(status_code=404, detail=f"No market data found for {sym}.")
    WATCHLIST.append({"symbol": sym, "sector": "Crypto" if market_data.is_crypto(sym) else "Watchlist"})
    return "added", sym


@app.post("/api/watchlist/add")
def add_to_watchlist(data: SymbolPayload, request: Request):
    guard(request)
    status, sym = _add_symbol(data.symbol)
    return {"status": status, "symbol": sym, "watchlist": get_watchlist()}


@app.post("/api/watchlist/remove")
def remove_from_watchlist(data: SymbolPayload, request: Request):
    guard(request)
    WATCHLIST[:] = [w for w in WATCHLIST if w["symbol"] != market_data.normalize_symbol(data.symbol)]
    return {"status": "removed", "watchlist": get_watchlist()}


# --------------------------------------------------------------------------- portfolio
@app.get("/api/metrics")
def get_metrics():
    demo = {"nav": 1248392, "return_pct": 18.4, "sharpe": 1.42, "var_95": -18420, "cvar_95": -27850,
            "demo": True, "estimated": True}
    client = alpaca_trading_client()
    if not client:
        return demo
    try:
        acct = client.get_account()
        equity = float(acct.equity)
        last_equity = float(acct.last_equity)
        return_pct = ((equity - last_equity) / last_equity) * 100 if last_equity > 0 else 0.0
        out = {"nav": round(equity, 2), "return_pct": round(return_pct, 2), "sharpe": 1.42,
               "var_95": round(-0.0148 * equity, 2), "cvar_95": round(-0.0223 * equity, 2),
               "demo": False, "estimated": True}   # placeholders until the account has ~3 weeks of daily history
        ps = insights.perf_stats()
        if ps:                                       # real numbers computed from your account's daily equity
            out.update(sharpe=ps["sharpe"], var_95=round(ps["var_pct"] * equity, 2),
                       cvar_95=round(ps["cvar_pct"] * equity, 2), estimated=False)
        return out
    except Exception:
        return demo


@app.get("/api/signal/{symbol}")
def get_signal_view(symbol: str):
    """What the trained model currently thinks about this stock (for the AI signal panel)."""
    symbol = market_data.normalize_symbol(symbol)
    symbol = symbol.upper()
    if not market_data.valid_symbol(symbol):
        raise HTTPException(status_code=400, detail="Invalid ticker.")
    return signal_view.get_view(symbol)


@app.get("/api/holdings")
def get_holdings():
    client = alpaca_trading_client()
    default_holdings = [
        {"symbol": "AAPL", "last": 214.35, "pnl_pct": 20.29, "weight": 7.21, "target": 240.0, "entry": 178.20, "conviction": "High", "narrative": "Resilient ecosystem expansion with AI Apple Intelligence integration drive."},
        {"symbol": "NVDA", "last": 128.40, "pnl_pct": 39.41, "weight": 8.74, "target": 155.0, "entry": 92.10, "conviction": "High", "narrative": "Dominant compute monopoly in AI data centers; Blackwell architecture demand."},
        {"symbol": "AMD", "last": 156.80, "pnl_pct": 18.34, "weight": 3.89, "target": 190.0, "entry": 132.50, "conviction": "Medium", "narrative": "Share gains in datacenter CPUs/GPUs vs NVDA/INTC. Thesis relies on MI300 adoption."},
        {"symbol": "MSFT", "last": 448.10, "pnl_pct": 17.92, "weight": 5.74, "target": 490.0, "entry": 380.00, "conviction": "High", "narrative": "Enterprise Copilot monetization paired with multi-year Azure cloud momentum."},
    ]
    if not client:
        return default_holdings
    try:
        positions = client.get_all_positions()
        if not positions:
            return default_holdings
        return [{
            "symbol": p.symbol, "last": round(float(p.current_price), 2),
            "pnl_pct": round(float(p.unrealized_plpc) * 100, 2),
            "weight": round(float(p.market_value) / 10000, 2),
            "target": round(float(p.current_price) * 1.2, 2), "entry": round(float(p.avg_entry_price), 2),
            "conviction": "High" if float(p.unrealized_plpc) > 0.1 else "Medium",
            "narrative": f"Active position in {p.symbol}. Autonomous risk & momentum telemetry online.",
        } for p in positions]
    except Exception:
        return default_holdings


# --------------------------------------------------------------------------- live candlesticks
def _candles_response(symbol: str, tf: str, live: bool):
    symbol = market_data.normalize_symbol(symbol)
    symbol = symbol.upper()
    if tf not in market_data.TIMEFRAMES:
        raise HTTPException(status_code=400, detail="tf must be one of " + ", ".join(market_data.TIMEFRAMES))
    if not market_data.valid_symbol(symbol):
        raise HTTPException(status_code=400, detail="Invalid ticker.")
    res = market_data.get_candles(symbol, tf, live=live)
    if not res:
        raise HTTPException(status_code=404, detail=f"No market data found for {symbol}.")
    return {"symbol": symbol, "tf": tf, "bar_seconds": market_data.TIMEFRAMES[tf]["secs"], **res}


@app.get("/api/chart/{symbol}")
def get_candlesticks(symbol: str, tf: str = "5m"):
    """Full history for the chosen timeframe (used when you pick a stock / timeframe)."""
    return _candles_response(symbol, tf, live=False)


@app.get("/api/chart/{symbol}/live")
def get_live_candles(symbol: str, tf: str = "5m"):
    """Last few candles only. The browser polls this every 1-5s and updates the chart in place."""
    return _candles_response(symbol, tf, live=True)


# --------------------------------------------------------------------------- trading (approval required)
class ProposePayload(BaseModel):
    symbol: str
    side: str
    qty: float
    source: str = "manual"
    note: str = ""


class ConfirmPayload(BaseModel):
    proposal_id: str
    approve: bool


@app.post("/api/trade/propose")
def trade_propose(data: ProposePayload, request: Request):
    """Prepares an order. Nothing is sent to the broker here."""
    guard(request)
    source = data.source if data.source in ("manual", "chat", "bot") else "manual"
    try:
        return {"proposal": trading.propose(data.symbol, data.side, data.qty, source, data.note[:300])}
    except trading.TradeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/trade/confirm")
def trade_confirm(data: ConfirmPayload, request: Request):
    """approve=true places the order, approve=false cancels it. Each proposal works once."""
    guard(request)
    try:
        return {"proposal": trading.confirm(data.proposal_id, data.approve)}
    except trading.TradeError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/api/trade/history")
def trade_history(symbol: str = ""):
    """Orders that were actually executed (manual, chat, or the auto bot): drawn as markers on the chart."""
    sym = market_data.normalize_symbol(symbol) if symbol else None
    return {"trades": insights.merge_broker_trades(trading.history(sym), sym)}


# --------------------------------------------------------------------------- auto bot (manual <-> auto switch)
autotrade.configure(lambda: [w["symbol"] for w in WATCHLIST])


class AutoModePayload(BaseModel):
    mode: str
    ack: bool = False        # the browser sends true only after you confirmed the "turn on auto bot" dialog


class CryptoBotPayload(BaseModel):
    enabled: bool
    confirm: bool = False


@app.post("/api/autotrade/crypto")
def autotrade_crypto(data: CryptoBotPayload, request: Request):
    """Opt in/out of the bot also trading crypto (rule-based). Turning it ON needs confirm=true."""
    guard(request)
    if data.enabled and not data.confirm:
        raise HTTPException(status_code=400, detail="Turning the crypto bot on needs your confirmation.")
    try:
        crypto_engine.set_enabled(data.enabled)
    except crypto_engine.CryptoError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return autotrade.status()


@app.get("/api/autotrade/status")
def autotrade_status():
    return autotrade.status()


@app.post("/api/autotrade/mode")
def autotrade_mode(data: AutoModePayload, request: Request):
    guard(request)
    if data.mode == "auto":
        if not data.ack:
            raise HTTPException(status_code=400, detail="Auto mode needs your explicit confirmation.")
        try:
            autotrade.enable()
        except autotrade.AutoError as e:
            raise HTTPException(status_code=400, detail=str(e))
    elif data.mode == "manual":
        autotrade.disable()
    else:
        raise HTTPException(status_code=400, detail="mode must be 'manual' or 'auto'.")
    return autotrade.status()


@app.get("/api/trade/pending")
def trade_pending():
    return {"pending": trading.pending()}


# --------------------------------------------------------------------------- chat
class HistoryItem(BaseModel):
    role: str
    content: str


class ChatMessage(BaseModel):
    message: str
    symbol: str = "NVDA"
    history: list[HistoryItem] = []


def _held_qty(symbol: str):
    client = alpaca_trading_client()
    if client is None:
        return None
    try:
        want = market_data.alpaca_symbol(symbol).replace("/", "")
        for p in client.get_all_positions():
            if p.symbol.replace("/", "") == want:
                q = float(p.qty)
                return q if market_data.is_crypto(symbol) else int(q)
        return 0
    except Exception:
        return None


def _handle_trade_command(t):
    sym, side = t["symbol"], t["side"]
    q = market_data.get_price(sym)
    if not q:
        if not (t["qty"] or t["notional"] or t["all"]):
            return None      # e.g. "buy the dip": not really an order, let the AI answer
        return {"reply": f"I couldn't find a stock called **{sym}**, so I haven't prepared any order."}
    qty = t["qty"]
    if t["all"] and side == "sell":
        qty = _held_qty(sym)
        if not qty:
            return {"reply": f"I couldn't find any **{sym}** shares in your account to sell."}
    elif t["notional"] and not qty:
        qty = round(t["notional"] / q["price"], 6) if market_data.is_crypto(sym) else math.floor(t["notional"] / q["price"])
        if not market_data.is_crypto(sym) and qty < 1:
            return {"reply": f"${t['notional']:,.0f} is less than one share of **{sym}** (about ${q['price']:,.2f})."}
    if not qty:
        return {"reply": f"How many shares of **{sym}** would you like to {side}? Try: *{side} 5 {sym}*."}
    try:
        p = trading.propose(sym, side, qty, source="chat")
    except trading.TradeError as e:
        return {"reply": f"I can't prepare that order: {e}"}
    return {"reply": "I've prepared this order. **Nothing is placed unless you confirm.**",
            "action": {"type": "confirm_trade", "proposal": p}}


def _system_prompt(symbol: str, market_ctx: str) -> str:
    wl = ", ".join(w["symbol"] for w in WATCHLIST) or "(empty)"
    today = datetime.date.today().strftime("%A, %d %B %Y")
    return f"""You are ASTB AI, a friendly, knowledgeable assistant living inside a stock-trading dashboard.

You can answer questions on ANY topic (science, coding, maths, writing, health, travel, history, everyday life, \
and of course markets) - answer them properly and directly, as a general-purpose assistant would. You are also an \
expert in US equities, macro (Fed, rates, inflation), sectors and technical analysis (candlesticks, RSI, moving averages).

Today is {today}. The user is currently viewing {symbol}. Their watchlist: {wl}.

Rules:
- Be accurate. If you don't know something or can't verify it live, say so instead of guessing. You don't have \
live web access beyond the market context below.
- Keep answers clear and reasonably concise; use markdown (bold, bullet lists, code blocks) when it helps.
- For investing questions give balanced analysis and risks. You may state views, but remind the user briefly \
that it's not financial advice and they decide.
- You CANNOT place trades yourself. If the user wants to buy or sell, tell them to type a command like \
"buy 5 NVDA" or "sell 2 AAPL" - the dashboard will then ask them to confirm before anything happens. \
Never claim an order was placed.
- If asked to add a stock to the watchlist, tell them to type "add TICKER to watchlist".
{market_ctx}"""


def _offline_reply(msg: str, symbol: str) -> str:
    low = msg.lower()
    note = ("\n\n_The AI chat isn't connected yet. Add `GEMINI_API_KEY`, `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` "
            "to your `.env` file and restart the server to enable answers on any topic._")
    if "sector" in low or "invest" in low or "profitable" in low:
        return ("**Sectors with strong recent momentum (static example, not live):**\n"
                "1. **Technology & AI hardware**\n2. **Healthcare / GLP-1 drugs**\n3. **Energy & power infrastructure**\n\n"
                "Type *add NVDA to watchlist* to track a stock live." + note)
    return f"I can still run commands (*buy 5 {symbol}*, *add TSLA to watchlist*), but I can't answer open questions yet." + note


def _fallback_reply(msg: str, symbol: str, market_ctx: str) -> str:
    """Used only when every AI provider failed: show something useful instead of a raw error."""
    if market_ctx:
        return ("I couldn't reach the AI right now, but here is the live data I have:\n"
                + market_ctx.replace("LIVE MARKET CONTEXT (use only if relevant to the question):", "").strip()
                + "\n\nPlease ask again in a moment for a full answer.")
    return "I couldn't reach the AI service just now. Please send your question again in a few seconds."


@app.post("/api/chat")
def chat_desk(data: ChatMessage, request: Request):
    guard(request)
    msg = data.message.strip()[:4000]
    if not msg:
        raise HTTPException(status_code=400, detail="Empty message.")
    sym_in = market_data.normalize_symbol(data.symbol)
    symbol = sym_in if market_data.valid_symbol(sym_in) else "NVDA"

    # 1) watchlist commands
    cmd = intents.parse_watchlist_cmd(msg)
    if cmd:
        action, sym = cmd
        if action == "add":
            try:
                status, sym = _add_symbol(sym)
            except HTTPException as e:
                return {"reply": f"I couldn't add **{sym}**: {e.detail}"}
            text = f"**{sym}** is already on your watchlist." if status == "exists" else \
                   f"**{sym}** has been added to your watchlist. Click it to see its live candlesticks."
        else:
            WATCHLIST[:] = [w for w in WATCHLIST if w["symbol"] != sym]
            text = f"**{sym}** was removed from your watchlist."
        return {"reply": text, "watchlist_changed": True, "select": sym if action == "add" else None}

    # 2) buy / sell commands -> always go through the confirmation step
    trade = intents.parse_trade(msg)
    if trade:
        handled = _handle_trade_command(trade)
        if handled is not None:
            return handled

    # 3) everything else -> the AI
    market_ctx = ""
    syms = intents.extract_symbols(msg, known=[w["symbol"] for w in WATCHLIST])
    if syms or intents.is_market_related(msg):
        from market_news import get_macro_market_news, get_ticker_news
        target = syms[0] if syms else symbol
        ticker_news = with_timeout(get_ticker_news, target, 3, timeout=4)
        macro_news = with_timeout(get_macro_market_news, 3, timeout=4)
        quote = market_data.get_price(target)
        qline = f"\nLatest price for {target}: ${quote['price']} ({quote['change_pct']:+}% today)" if quote else ""
        market_ctx = f"\nLIVE MARKET CONTEXT (use only if relevant to the question):{qline}\n{ticker_news}\n{macro_news}\n"

    history = [h.model_dump() for h in data.history]
    if not history or history[-1]["role"] != "user" or history[-1]["content"].strip() != msg:
        history.append({"role": "user", "content": msg})
    try:
        reply, provider = llm.chat(history, _system_prompt(symbol, market_ctx))
        return {"reply": reply, "provider": provider}
    except llm.LLMUnavailable as e:
        if llm.available_provider():     # a key exists but every provider/model failed
            print(f"[chat] LLM failed: {e}")   # details go to the server log, not the user's chat
            return {"reply": _fallback_reply(msg, symbol, market_ctx)}
        return {"reply": _offline_reply(msg, symbol)}


@app.get("/api/chat/status")
def chat_status():
    return {"provider": llm.available_provider()}


@app.get("/api/model/stats")
def model_stats():
    """Test-set results saved by train_model.py (model_stats.json)."""
    import json
    path = os.path.join(BASE_DIR, "model_stats.json")
    if not os.path.exists(path):
        return {"available": False}
    with open(path) as f:
        return {"available": True, **json.load(f)}


@app.get("/api/bot/signals")
def bot_signals(n: int = 100, symbol: str = ""):
    """Every decision the bot / auto bot made: time, stock, price, chance of a rise, action."""
    return {"signals": signal_log.recent(max(1, min(n, 500)), symbol.upper() or None)}


# --------------------------------------------------------------------------- insights (read-only)
@app.get("/api/explain/{symbol}")
def explain_signal(symbol: str):
    """Why the model says what it says: how much each factor moves the probability."""
    symbol = market_data.normalize_symbol(symbol)
    if not market_data.valid_symbol(symbol):
        raise HTTPException(status_code=400, detail="Invalid ticker.")
    return insights.explain(symbol)


@app.get("/api/equity")
def equity_curve(period: str = "1M"):
    """Portfolio value over time (with SPY for comparison). Sample data if Alpaca isn't connected."""
    return insights.equity_curve(period.upper())


@app.get("/api/risk")
def risk_snapshot():
    """How close the account is to each safety limit (drives the dashboard's gauges)."""
    return insights.risk_snapshot()


app.mount("/", StaticFiles(directory=os.path.join(BASE_DIR, "static"), html=True), name="static")
