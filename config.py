import os
from dotenv import load_dotenv

load_dotenv()


def _b(name, default):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes")


ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "").strip()
ALPACA_PAPER = _b("ALPACA_PAPER", True)
LIVE_TRADING = _b("LIVE_TRADING", False)
DRY_RUN = _b("DRY_RUN", True)

SYMBOLS = [s.strip().upper() for s in os.getenv("SYMBOLS", "AAPL").split(",") if s.strip()]
LOOP_SECONDS = int(os.getenv("LOOP_SECONDS", 300))
MIN_CONFIDENCE = float(os.getenv("MIN_CONFIDENCE", 0.65))

MAX_POSITION_USD = float(os.getenv("MAX_POSITION_USD", 1000))
MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", 3))
STOP_LOSS_PCT = float(os.getenv("STOP_LOSS_PCT", 0.01))
MAX_DAILY_LOSS_PCT = float(os.getenv("MAX_DAILY_LOSS_PCT", 0.02))

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")

SIGNAL_MODE = os.getenv("SIGNAL_MODE", "model").strip().lower()
MODEL_BUY_PROB = float(os.getenv("MODEL_BUY_PROB", 0.60))
MODEL_SELL_PROB = float(os.getenv("MODEL_SELL_PROB", 0.40))

# --- Chat bot / LLM providers (first one with a key is used) ---
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
CHAT_PROVIDER = os.getenv("CHAT_PROVIDER", "auto").strip().lower()   # auto | gemini | openai | anthropic
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
# Tried in order if the primary model is retired/unavailable (404) - so a model deprecation never breaks the chat.
GEMINI_FALLBACK_MODELS = [m.strip() for m in os.getenv(
    "GEMINI_FALLBACK_MODELS", "gemini-flash-latest,gemini-3-flash,gemini-2.5-flash-lite").split(",") if m.strip()]
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

# --- Trade approval (nothing is ever bought/sold without an explicit "yes") ---
APPROVAL_TTL_SECONDS = int(os.getenv("APPROVAL_TTL_SECONDS", 120))          # chat / manual orders
BOT_APPROVAL_TTL_SECONDS = int(os.getenv("BOT_APPROVAL_TTL_SECONDS", 900))  # orders proposed by bot.py
MAX_ORDER_USD = float(os.getenv("MAX_ORDER_USD", 10000))                    # hard cap per order
ASTB_SERVER_URL = os.getenv("ASTB_SERVER_URL", "http://127.0.0.1:8000").rstrip("/")
BOT_PROPOSAL_COOLDOWN = int(os.getenv("BOT_PROPOSAL_COOLDOWN", 1800))       # don't re-ask for same stock too often

# --- Auto bot (dashboard "Auto bot" switch; see autotrade.py) ---
AUTO_LOOP_SECONDS = int(os.getenv("AUTO_LOOP_SECONDS", 60))                 # how often the bot scans the watchlist
AUTO_COOLDOWN_SECONDS = int(os.getenv("AUTO_COOLDOWN_SECONDS", 900))        # min gap between bot orders on one stock
AUTO_MAX_TRADES_PER_DAY = int(os.getenv("AUTO_MAX_TRADES_PER_DAY", 20))     # hard stop on bot orders per day
AUTO_REQUIRE_MARKET_OPEN = _b("AUTO_REQUIRE_MARKET_OPEN", True)
AUTO_ALLOW_LIVE = _b("AUTO_ALLOW_LIVE", False)                              # auto trading on a real-money account

# --- Crypto (24/7). The stock model is not used for coins; the optional crypto bot uses a trend + RSI rule. ---
AUTO_CRYPTO_ORDER_USD = float(os.getenv("AUTO_CRYPTO_ORDER_USD", 50))              # size of each bot crypto buy
AUTO_CRYPTO_MAX_POSITIONS = int(os.getenv("AUTO_CRYPTO_MAX_POSITIONS", 2))
AUTO_CRYPTO_STOP_PCT = float(os.getenv("AUTO_CRYPTO_STOP_PCT", 0.02))              # software stop-loss (checked every scan)
AUTO_CRYPTO_COOLDOWN_SECONDS = int(os.getenv("AUTO_CRYPTO_COOLDOWN_SECONDS", 900))   # min gap between two bot orders on one coin (stop-loss ignores it)

# --- Crypto engine (crypto_engine.py): its own thread, separate from the stock bot ---
CRYPTO_DECISION_SECONDS = int(os.getenv("CRYPTO_DECISION_SECONDS", 300))   # buy/sell decisions: once per new 5-minute candle
CRYPTO_RISK_SECONDS = int(os.getenv("CRYPTO_RISK_SECONDS", 10))            # stop-loss check on the latest price (only works while a coin is held)
CRYPTO_MIN_GAP_PCT = float(os.getenv("CRYPTO_MIN_GAP_PCT", 0.003))         # buy only if fast average is this far above slow (0.003 = 0.3%): filters weak trends
CRYPTO_TRAILING = _b("CRYPTO_TRAILING", True)                              # stop follows the highest price since the buy
CRYPTO_VOL_MULT = float(os.getenv("CRYPTO_VOL_MULT", 4))                   # stop distance = this x recent 5-min volatility ...
CRYPTO_MAX_STOP_PCT = float(os.getenv("CRYPTO_MAX_STOP_PCT", 0.06))        # ... but never below AUTO_CRYPTO_STOP_PCT or above this
CRYPTO_MAX_TRADES_PER_DAY = int(os.getenv("CRYPTO_MAX_TRADES_PER_DAY", 20))

# --- Login (auth.py) ---
AUTH_REQUIRED = _b("AUTH_REQUIRED", True)                                  # set false to turn the login page off
ALLOW_SIGNUP = _b("ALLOW_SIGNUP", True)                                    # false: only the first user (and users you add with add_user.py)
SESSION_DAYS = int(os.getenv("SESSION_DAYS", 7))
ASTB_BOT_TOKEN = os.getenv("ASTB_BOT_TOKEN", "").strip()                   # lets bot.py talk to the locked server (put the same value in .env)
