# Binance Futures RSI(14) + Order Book Imbalance Short Bot

Automated **RSI(14) > 90 Short-Only** trading bot, **Live L2 Order Book Imbalance (OBI)** filter, and **Historical Backtester** for Binance USDⓈ-M Perpetual Futures.

---

## Strategy Rules (Plain English)
1. **Market:** Active Binance USDⓈ-M Perpetual Futures (USDT pairs, stablecoins excluded).
2. **Entry (`SHORT`, `1x` Cross Margin):** Opens a short when `RSI(14) > 90` on the opening timeframe (`4h` and/or `1d`).
3. **Order Book Imbalance Filter (Optional):** Checks live Binance `/fapi/v1/depth` bids vs. asks right before entering and only shorts when selling pressure dominates (`OBI <= threshold`, e.g. `-0.10`).
4. **Exit:** Closes automatically when `RSI(14) <= 60` on the closing timeframe (or if optional stop-loss triggers).
5. **Risk Controls:** `10%` of capital per trade, max `2` concurrent open trades (configurable), strict 1-trade-per-coin lock.

---

## What API Keys Are Needed?

| Mode | API Keys Needed? | Notes |
| :--- | :--- | :--- |
| **Historical Backtesting** | **None** | Uses public Binance klines |
| **Paper Trading + Live OBI Logging** | **None** | Uses public live prices & `/fapi/v1/depth` |
| **Binance Futures Testnet** | Testnet API Key + Secret | From `testnet.binancefuture.com` |
| **Binance Live Trading** | Live Futures API Key + Secret | Enable **Futures** only; **never** enable Withdrawals |
| **Telegram Alerts** *(optional)* | Bot Token + Chat ID | From `@BotFather` |

See [.env.example](.env.example) for environment variable names. Never commit `.env` or `data/` (both are ignored by `.gitignore`).

---

## Quick Start (VS Code / Windows)

```powershell
# 1. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Start the Web Dashboard (defaults to safe Paper Mode, Paused, no password)
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8088 --reload
```

Open **http://127.0.0.1:8088** in your browser.

---

## Running Backtests & OBI Paper Tests

### 1. Historical Backtest Comparison (CLI)
Compare baseline RSI-only vs. Order Flow Imbalance (OFI) thresholds and stop-losses:
```powershell
.\.venv\Scripts\python.exe run_backtest_cli.py --open-tf 4h --close-tf 4h --entry-rsi 90 --exit-rsi 60 --max-coins 30 --bars 1500 --compare
```

### 2. Live Order Book Imbalance Paper Test
1. Start the dashboard in **Paper** mode and click **Start Auto-Trading**.
2. Every real `RSI > 90` signal automatically logs its live L2 Order Book Imbalance and final PnL to `data/obi_signals.csv`.
3. View the summary table anytime:
```powershell
.\.venv\Scripts\python.exe summarize_obi_log.py
```

### 3. Run Unit Tests
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
