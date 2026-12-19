# RSI(14) + Order Flow / Order Book Imbalance Bot (CLI Edition)

A clean, lightweight Python CLI toolkit to **backtest** and **paper-test** our refined Binance USDⓈ-M Perpetual Futures strategy—with **Excel-ready CSV reports** and zero web-dashboard clutter.

---

## Winning Strategy Rules (Zero-Lookahead Backtested)
1. **SHORT (Top 25 Gainers):** Closed `4H RSI(14) > 90` **and** `OFI <= -0.02` (`-2%` selling flow) → Close at `4H RSI <= 60`.
2. **LONG (Top 25 Losers):** **Bullish RSI Divergence (`<= 25`) + Green Reversal Candle** **and** `OFI >= +0.02` (`+2%` buying flow) → Close at `4H RSI >= 50`.
3. **Risk & Leverage (Configurable):** Defaults to balanced **`5x` Cross with `4%` margin** (`20%` exposure/trade, max `2` open). Adjustable via `--leverage`, `--pct`, and `--sl-pct`.

---

## What API Keys Are Needed?
- **Backtesting (`backtest.py`):** **None** (public Binance data)
- **Paper Mode + Live OBI Tracking (`paper_obi_tracker.py`):** **None** (public Binance data)
- **Testnet / Live Trading (later):** Binance Futures API Key & Secret in `.env` (see [.env.example](.env.example); enable **Futures** only, never Withdrawals).

---

## Quick Start Commands

### 1. Run Live Paper Bot (Top 25 Gainers & Losers)
Balanced default (`5x` Cross, `4%` margin):
```powershell
.\.venv\Scripts\python.exe paper_obi_tracker.py
```
Safest (`1x`, `10%` margin) or Aggressive Paper Test (`20x`, `2%`–`4%` margin):
```powershell
.\.venv\Scripts\python.exe paper_obi_tracker.py --leverage 1 --pct 10
.\.venv\Scripts\python.exe paper_obi_tracker.py --leverage 20 --pct 2
```

### 2. Run Historical Backtest + Export Excel CSVs
```powershell
.\.venv\Scripts\python.exe backtest.py --side both --wait-close --max-coins 30 --bars 1500
```
Exports `reports/backtest_comparison.csv` and `reports/backtest_trades.csv`.

### 3. View Your Live Paper OBI Summary
```powershell
.\.venv\Scripts\python.exe report.py
```

### 4. Run Unit Tests
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
