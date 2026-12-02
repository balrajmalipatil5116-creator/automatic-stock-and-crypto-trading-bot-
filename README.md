# ASTB: Explainable AI Trading Terminal

**See why before you trade.**

ASTB is a paper-trading terminal for stocks and crypto. It predicts whether a price will rise in the next 30 minutes, and it shows the reasons behind every prediction, so you can question the signal instead of trusting it blindly. Orders run on Alpaca **paper trading** (no real money).

Built by **Team Quant Sherlocks** (Project ID **PCA10**) at RV Institute of Technology and Management (RVITM) for wHACKiest 2026 and Protatva'26.

**Demo video:** https://youtu.be/HkxwNOt18yM

> Educational project. Paper money only. Not financial advice.

---

## Why we built it

SEBI's study found that over 91% of individual F&O traders lost money in FY25, a combined loss of about ₹1.05 lakh crore. Many of them trade on tips or black-box signals they cannot check. ASTB pairs every prediction with its reasons, tests the model honestly, and keeps a human in control by default.

## Features

- **AI signal with reasons:** a probability that the price rises, plus how much each factor (momentum, volume, volatility, time of day) pushed it up or down.
- **Live chart and trading panel:** candlestick chart with drawing tools, and executed orders and model calls marked on the chart.
- **Manual by default:** every order needs your Yes. Auto bot mode is opt-in.
- **Stock bot and crypto engine:** the stock bot scans your watchlist; the crypto engine runs 24/7 on its own thread and checks its stop-loss every 10 seconds.
- **Safety gate:** 1% stop-loss, 2% daily loss halt, order size cap, at most 3 open positions, and a 120-second approval window.
- **Risk view:** Sharpe ratio, VaR and CVaR from real daily account history.
- **World markets map:** which exchanges are open now, with times in your timezone.
- **Chat assistant** for questions about your portfolio and signals.

## How it works

1. **Data:** 5-minute bars from Alpaca, 18 stock features plus 5 market features from SPY (23 inputs).
2. **Label:** the price rises more than 0.1% within 6 bars (30 minutes). Base rate is about 37.5%.
3. **Model:** logistic regression and gradient boosting, soft voting, sigmoid calibration.
4. **Validation:** purged walk-forward cross-validation with a 12-bar embargo, a 25% hold-out set, a bootstrap confidence interval, and a random-data check.
5. **Explanation:** each factor is swapped for its normal value, and the change in probability is that factor's contribution.
6. **Safety gate and execution:** orders pass the safety gate, then go to Alpaca paper trading.

## Results (honest numbers)

| Check | Result |
|---|---|
| Hold-out AUC | 0.572 |
| AUC on random data (leakage check) | about 0.50 |
| Base rate of a rise | 37.5% |

The edge is small but real. ASTB is a decision aid, not a money machine. Limits: long-only, the crypto rule (SMA 10/30 plus RSI) is not backtested, and everything runs on paper money.

## Tech stack

Python and FastAPI backend, SQLite, scikit-learn, Alpaca API, and a vanilla JavaScript frontend with TradingView Lightweight Charts.

## Run it locally

1. Install Python 3.10 or newer.
2. Create a virtual environment and install the requirements.
3. Create a `.env` file with your own Alpaca **paper** trading keys. Never commit this file.
4. Start the server (for example `uvicorn main:app --reload`) and open http://127.0.0.1:8000/.

Without keys the app runs in demo mode with sample data.

## Repository note

This repository is shared for evaluation. See `LICENSE`: all rights reserved, no copying or reuse without written permission.

## Team Quant Sherlocks

- Balraj Malipatil
- Abhishek
- Darshan

Guide: [ADD: Guide name]
