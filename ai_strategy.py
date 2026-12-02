"""Signal dispatcher used by bot.py:  get_signal(symbol, df, in_position) -> {action, confidence, reason}.
SIGNAL_MODE in .env:  model (trained ML model) | rules (SMA/RSI) | claude / gemini / llm (ask the AI)."""
import json
import re

import config


def get_signal(symbol, df, in_position: bool) -> dict:
    mode = config.SIGNAL_MODE
    if mode == "model":
        import model_signal
        return model_signal.get_signal(df, in_position)
    if mode in ("claude", "gemini", "llm"):
        return _llm_signal(symbol, df, in_position)
    from indicators import rule_signal
    return rule_signal(df)


def _llm_signal(symbol, df, in_position) -> dict:
    import llm
    last = df.iloc[-1]
    recent = df["close"].tail(12).round(2).tolist()
    prompt = (
        f"Stock {symbol}. Recent 5-minute closes (oldest->newest): {recent}. "
        f"SMA10={last.get('sma_fast'):.2f} SMA30={last.get('sma_slow'):.2f} RSI14={last.get('rsi'):.1f}. "
        f"We {'HOLD' if in_position else 'do NOT hold'} a position. "
        'Reply with JSON only: {"action":"BUY|SELL|HOLD","confidence":0-1,"reason":"short"}'
    )
    try:
        text, _ = llm.chat([{"role": "user", "content": prompt}],
                           "You are a cautious quantitative trading analyst. Output JSON only.", temperature=0.1)
        j = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
        action = str(j.get("action", "HOLD")).upper()
        if action not in ("BUY", "SELL", "HOLD"):
            action = "HOLD"
        return {"action": action, "confidence": float(j.get("confidence", 0)), "reason": str(j.get("reason", ""))[:120]}
    except Exception as e:
        return {"action": "HOLD", "confidence": 0.0, "reason": f"AI signal unavailable: {e}"}


class AIStrategyAgent:
    """Optional: ask the AI for a written thesis on a stock."""

    def analyze_market_thesis(self, symbol, portfolio_context):
        import llm
        prompt = (f"Analyze the stock {symbol}. Context: {portfolio_context}. "
                  "Give a concise thesis update with risk parameters and action items.")
        try:
            return llm.chat([{"role": "user", "content": prompt}],
                            "You are a professional AI stock trading assistant.", temperature=0.2)[0]
        except Exception as e:
            return f"AI request failed: {e}"


if __name__ == "__main__":
    print(AIStrategyAgent().analyze_market_thesis("AMD", {"VaR_1D": -18420, "Position": "3.89% NAV"}))
