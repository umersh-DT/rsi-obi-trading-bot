# RSI(14) + Order Book Imbalance Short Bot (CLI Edition)

A clean, lightweight Python CLI toolkit to **backtest** and **paper-test** the **RSI(14) > 90 Short-Only** strategy with **Order Book Imbalance (OBI)** on Binance USDⓈ-M Perpetual Futures—with **Excel-ready CSV reports** and zero web-dashboard clutter.

---

## Strategy Rules (Plain English)
1. **Entry (`SHORT`, `1x` Cross Margin):** When a coin's `4H` (or `1D`) **RSI(14) > 90**, open a short (`10%` of capital per trade, max `2` open trades).
2. **Order Book Imbalance (OBI) Check:** Reads Binance's live `/fapi/v1/depth` order book right before entry:
   - `OBI < 0` → Sellers outweigh buyers (favorable for shorting)
   - `OBI > 0` → Buyers outweigh sellers (pump may still have momentum)
3. **Exit:** Close automatically when **RSI(14) <= 60** (or optional stop-loss).

---

## What API Keys Are Needed?
- **Backtesting (`backtest.py`):** **None** (uses public Binance data)
- **Live Paper + Order Book Tracking (`paper_obi_tracker.py`):** **None** (uses public live prices & `/fapi/v1/depth`)
- **Testnet / Live Trading (later, only after proving edge):** Binance Futures API Key & Secret in `.env` (see [.env.example](.env.example); enable **Futures** only, never Withdrawals).

---

## The 3 Commands You Need

### 1. Run Historical Backtest + Export Excel CSVs
Compares Baseline (RSI only) vs. Order Flow Imbalance (OFI) thresholds & Stop-Loss, and saves `reports/backtest_comparison.csv` and `reports/backtest_trades.csv`:
```powershell
.\.venv\Scripts\python.exe backtest.py --open-tf 4h --close-tf 4h --entry-rsi 90 --exit-rsi 60 --max-coins 30 --bars 1500
```
Test on specific coins (reproducible every time):
```powershell
.\.venv\Scripts\python.exe backtest.py --symbols BTCUSDT,ETHUSDT,SOLUSDT,AVAXUSDT,DOGEUSDT,XRPUSDT,LINKUSDT,SUIUSDT,ADAUSDT,NEARUSDT --bars 1500
```

### 2. Run Live Paper Mode + Order Book Imbalance Tracker
Watches Binance Futures live in your terminal (shows the top 5 hottest RSI coins + their live OBI) and logs every `RSI > 90` entry & `RSI <= 60` exit to `reports/live_obi_signals.csv`:
```powershell
.\.venv\Scripts\python.exe paper_obi_tracker.py
```
*(Optional: add `--filter-obi --max-obi -0.10` to only open trades when sellers dominate the order book.)*

### 3. View Your Live OBI Results Summary
Prints win rate and profit/loss split by **Sellers Dominating** vs. **Buyers Dominating**:
```powershell
.\.venv\Scripts\python.exe report.py
```

---

## Run Unit Tests
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
