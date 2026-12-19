# Binance Futures RSI(14) + Order Flow / Order Book Imbalance
## Strategy Audit, Backtest Research & Winning Setup Report

**Prepared:** December 19, 2026  
**Repository:** `https://github.com/umersh-DT/rsi-obi-trading-bot`  
**Market Tested:** Binance USDⓈ-M Perpetual Futures (USDT Pairs, `0.05%` taker fee per side)

---

## 1. Executive Summary

We took your original **Binance Futures RSI(14) > 90 Short-Only Bot**, audited its code and backtester, upgraded the engine to support **paginated history (1,500+ bars)**, **Order Flow Imbalance (OFI)**, **live L2 Order Book Imbalance (OBI)**, **Long setups**, **RSI Divergence**, and **liquidation-accurate leverage modeling**, and ran a series of **zero-lookahead** historical backtests.

### Bottom-Line Findings
1. **Original `4H RSI > 90` Short-Only (no filter)** lost **`-12.82%`** (`17.46%` max drawdown) on volatile Binance Futures altcoins because shorting parabolic pumps blindly gets run over by runaway squeezes.
2. **Adding an Order Flow Imbalance (`OFI +/- 2%`) filter** consistently separated exhaustion reversals from active momentum squeezes, flipping the Short strategy positive (`+1.87%` to `+3.59%`) and cutting drawdown dramatically—though `RSI > 90` shorts alone are rare (~1–2 trades/month).
3. **Adding a `LONG` side on Top Losers** (**Bullish RSI Divergence `<= 25` + Green Reversal Candle + `OFI >= +2%`**) proved to be the strongest, highest-frequency zero-lookahead edge (**`+17.65%`**, `68.5%` win rate, Profit Factor **`1.68`**, Max Drawdown **`8.01%`**).
4. **The Winning Combo** (**SHORT** Top 25 Gainers on `4H RSI > 90` + `OFI <= -2%` **AND** **LONG** Top 25 Losers on Bullish Divergence `<= 25` + Green Reversal + `OFI >= +2%`) delivered **`+28.0%`** at `1x` (`7.1%` max drawdown, Profit Factor **`2.01`**) and **`+58.3%`** at balanced `5x` Cross with `4%` margin (`14.2%` max drawdown, `0` liquidations) across **62 trades** with **zero lookahead bias**.

---

## 2. Audit of the Original Code & Key Upgrades Made

### What Worked Well in the Original Code
- **Exact Wilder's RMA RSI(14)** in `bot/indicators.py` matching Binance & TradingView charts.
- **Clean 1-coin-1-trade lock** and decimal lot-size rounding (`LOT_SIZE` / `MIN_NOTIONAL`).

### Issues Found & Fixed Before Testing
1. **Security / Live-Mode Safety:** The original archive's `data/config.json` had `"mode": "live"`, `"running": true`, and plaintext Binance API keys. We sanitized it, defaulted the clean repo to `paper` mode (`running: false`), and added `.gitignore` + `.env.example` so keys can never be committed. *(Note: please rotate those original Binance API keys if they are still active.)*
2. **Backtester History Cap:** Original `bot/backtester.py` only fetched `500` candles with no pagination. We added `fetch_klines_paginated(...)` to pull `1,500+` bars per coin and `load_backtest_universe(...)` so multi-variant sweeps preload data once without triggering Binance `HTTP 418` rate limits.
3. **Same-Candle Lookahead Bug:** Original backtester allowed an intrabar entry and exit to trigger on the exact same OHLC candle. We fixed exit resolution to start strictly after the entry candle (`cbar.open_time > tr.entry_time_ms`) and added a strict **`--wait-close`** mode (0% lookahead).
4. **Added Imbalance Metrics:**
   - **OFI (Order Flow Imbalance):** Computed from Binance kline `taker_buy_quote_volume / quote_volume` in `[-1, +1]` (used in historical backtests & closed-candle signals).
   - **Live L2 OBI (Order Book Imbalance):** Computed from Binance `/fapi/v1/depth` top-20 bid vs. ask notional (logged live to `reports/live_obi_signals.csv`).
5. **Top Gainers & Top Losers Scanner:** Original scanner only prioritized gainers; we added `fetch_top_gainers_and_losers(...)` to watch both sides of the market simultaneously.

---

## 3. Backtest Results Across All Tested Strategies

All tests below used `$500` starting capital, max `2` concurrent open trades, `0.05%` taker fee per side, and Binance Futures `4H` candles (`1,500` bars, ~96-day common window across active listings).

### Experiment 1: Original Short-Only (`4H RSI > 90 -> 60`) vs. OFI Filter (`30` coins)
| Variant | Trades | Skipped | Win Rate | Net PnL (USDT) | Return | Profit Factor | Max Drawdown |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Baseline (RSI > 90 only)** | 21 | 0 | 47.6% | -64.11 | -12.82% | 0.60 | 17.46% |
| **OFI <= 0.00** | 14 | 40 | 57.1% | -58.93 | -11.79% | 0.50 | 16.00% |
| **OFI <= -0.02** | **8** | 73 | **62.5%** | **+9.37** | **+1.87%** | **1.64** | **3.59%** |
| **OFI <= -0.05** | **4** | 84 | **100.0%** | **+17.95** | **+3.59%** | 99.90 | **0.00%** |

**Takeaway:** Filtering for selling flow (`OFI <= -0.02`) flipped the original short strategy from `-12.82%` to profitable and slashed drawdown (`17.46% → 3.59%`), but trade frequency is low (~1–2 trades/month).

---

### Experiment 2: Adding `LONG` (`RSI < 25 -> 55`) — Strict Zero-Lookahead (`--wait-close`, `30` coins)
*(Note: Mid-candle intrabar OFI inflated returns to `+32.82%` due to end-of-candle lookahead; below are the **100% honest closed-candle** results.)*

| Variant (Combined Short > 90 & Long < 25) | Trades | Win Rate | Net PnL (USDT) | Return | Profit Factor | Max Drawdown |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Baseline (RSI only)** | 57 | 70.2% | -1.70 | -0.34% | 1.01 | 12.75% |
| **OFI +/- 0.00** | 36 | 69.4% | +18.79 | +3.76% | 1.26 | 9.80% |
| **OFI +/- 0.02 *(Sweet Spot)*** | **33** | **75.8%** | **+48.70** | **+9.74%** | **1.78** | **7.72%** |
| **OFI +/- 0.05** | 21 | 61.9% | +2.39 | +0.48% | 1.05 | 5.97% |

**Takeaway:** `+/- 0.02` (`2%` OFI) is the clear sweet spot at candle close (`+/- 0.05` is too late/strict). Frequency rose to **~2.4 trades/week**.

---

### Experiment 3: RSI Divergence (`70/30` Raw vs. Confirmed Reversal-Candle, `50` Top Gainers & Losers, Zero Lookahead)
- **Raw `70/30` Divergence (no reversal candle):** Failed across all variants (`-15.22%` to `-24.03%`, MaxDD `28%–43%`) because `RSI 70` shorts strong crypto uptrends too early.
- **Confirmed Reversal-Candle Divergence** (requiring a green reversal candle for Longs / red reversal candle for Shorts + `2%` OFI):

| Variant (`50` Top Gainers & Losers, Exit RSI 50) | Trades | /Day | Win Rate | Net PnL (USDT) | Return | Profit Factor | Max Drawdown |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`LONG <= 25` Bullish Div + Green Rev + `OFI +2%`** | **54** | **0.56** | **68.5%** | **+88.25** | **+17.65%** | **1.68** | **8.01%** |
| **`LONG <= 30` Bullish Div + Green Rev + `OFI +2%`** | 86 | 0.90 | 61.6% | +63.36 | +12.67% | 1.29 | 12.47% |
| `BOTH 75/25` Div + Rev + `OFI 2%` + `SL 15%` | 133 | 1.39 | 60.2% | +60.45 | +12.09% | 1.16 | 11.56% |
| `SHORT >= 75` Bearish Div + Red Rev + `OFI -2%` | 67 | 0.70 | 70.1% | -28.92 | -5.78% | 0.88 | 23.37% |

**Takeaway:** Confirmed **Bullish Divergence (`<= 25`) + Green Reversal + `OFI >= +2%`** is our strongest edge (`+17.65%`, PF `1.68`, `8.01%` MaxDD). On the Short side, `RSI 75` is still too early—keep Shorts strictly at **`RSI > 90` + `OFI <= -2%`**.

---

### Experiment 4: Risk & Leverage Stress Test on the Winning Combo (`50` Top Gainers & Losers, Zero Lookahead)
Testing the final winning combo (**SHORT `RSI > 90` + `OFI <= -2%`** + **LONG Bullish Div `<= 25` + Green Rev + `OFI >= +2%`**) across leverage tiers with true Binance liquidation math:

| Setup | Trades | Liquidations | Win Rate | Final Equity (`$500` start) | Return | Profit Factor | Max Drawdown |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`1x` CROSSED, `10%` margin** *(10% exposure — Safest)* | 62 | 0 | 69.4% | **$640.20** | **+28.0%** | **2.01** | **7.1%** |
| **`5x` CROSSED, `4%` margin** *(20% exposure — Balanced)* | 62 | 0 | 69.4% | **$791.68** | **+58.3%** | **1.91** | **14.2%** |
| `10x` CROSSED, `4%` margin *(40% exposure)* | 62 | 0 | 69.4% | $1,115.77 | +123.2% | 1.75 | 28.3% |
| `20x` CROSSED, `2%` margin *(40% exposure)* | 62 | 0 | 69.4% | $1,115.77 | +123.2% | 1.75 | 28.3% |
| `20x` CROSSED, `4%` margin *(80% exposure — High Risk)* | 62 | 0 | 69.4% | $1,694.23 | +238.8% | 1.49 | **55.4%** |
| `20x` ISOLATED, `4%` margin *(~4.5% liq — Avoid)* | 106 | **59** | 43.4% | $572.47 | +14.5% | 1.06 | 38.9% |

**Key Risk Takeaways:**
- **`20x ISOLATED` with no SL fails** (59/106 trades liquidated on normal `4.5%` wicks).
- **`20x CROSSED` with `4%` margin** equals `80%` wallet exposure per trade (`160%` with 2 trades open) and suffered a **`55.4%` drawdown**—one sudden market-wide `-60%` crash could wipe out the account.
- **`1x` (`10%` margin)** is the cleanest low-risk baseline (`+28.0%`, `7.1%` MaxDD), and **`5x` Cross (`4%` margin = `20%` exposure)** is the balanced sweet spot (`+58.3%`, `14.2%` MaxDD, `0` liquidations).

---

## 4. The Winning Strategy Summary

| Rule | SHORT Side | LONG Side |
| :--- | :--- | :--- |
| **Universe** | Top 25 24h Gainers (USDT Perps, Vol >= `$5M`) | Top 25 24h Losers (USDT Perps, Vol >= `$5M`) |
| **Entry Signal** | Closed `4H RSI(14) > 90` | Bullish RSI Divergence (`<= 25`) + Green Reversal Candle |
| **Imbalance Filter** | `OFI <= -0.02` (`-2%` selling flow) | `OFI >= +0.02` (`+2%` buying flow) |
| **Exit Signal** | `4H RSI(14) <= 60` | `4H RSI(14) >= 50` |
| **Position Sizing** | `4%` margin × `5x` Cross (`20%` exp) — or `10%` × `1x` | `4%` margin × `5x` Cross (`20%` exp) — or `10%` × `1x` |
| **Max Open Trades** | `2` total across both sides (strict 1 trade per coin) | `2` total across both sides (strict 1 trade per coin) |

---

## 5. How to Reproduce & Backtest It Yourself

No Binance API keys are required for backtesting or Paper Mode.

### Step 1: Clone & Install
```bash
git clone https://github.com/umersh-DT/rsi-obi-trading-bot.git
cd rsi-obi-trading-bot
python -m venv .venv
# Windows:
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# Mac/Linux:
./.venv/bin/pip install -r requirements.txt
```

### Step 2: Run Zero-Lookahead Backtests (Exports Excel CSVs)
```powershell
# Compare Short-only (original) vs OFI filter:
.\.venv\Scripts\python.exe backtest.py --side short --wait-close --max-coins 30 --bars 1500

# Compare Combined Short + Long with OFI:
.\.venv\Scripts\python.exe backtest.py --side both --wait-close --max-coins 30 --bars 1500
```
Outputs are automatically saved to `reports/backtest_comparison.csv` and `reports/backtest_trades.csv` (open directly in Excel).

### Step 3: Run the Winning Combo in Live Paper Mode
```powershell
# Balanced default (5x Cross, 4% margin):
.\.venv\Scripts\python.exe paper_obi_tracker.py

# Or safest 1x (10% margin):
.\.venv\Scripts\python.exe paper_obi_tracker.py --leverage 1 --pct 10

# View live Paper OBI performance summary anytime:
.\.venv\Scripts\python.exe report.py
```

### Recommended Next Step Before Live Capital
Run `paper_obi_tracker.py` in **Paper Mode** for **2–4 weeks** (20–30 live closed trades) to verify real-world slippage, 8-hour funding rates, and live L2 Order Book Imbalance (`reports/live_obi_signals.csv`) match the historical backtest before committing real funds.
