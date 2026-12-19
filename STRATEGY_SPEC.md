# Binance Futures RSI(14) Short Bot (v2.2) — Confirmed Strategy & System Document

> [!NOTE]
> All rules below are **confirmed and live** in `/home/antigravity/binance-rsi-short-bot` (`v2.2 · 1.0s EXACT SYNC`). Anytime you want to change a rule or alert format, comment here or message me in chat.

---

## 1. Confirmed Trading & Telegram Rules

| Parameter | Confirmed Rule | Notes |
| :--- | :--- | :--- |
| **Exchange & Market** | **Binance USDⓈ-M Perpetual Futures** | Scans all active liquid USDT perpetual coins (stablecoins excluded) |
| **Direction** | **SELL / SHORT Only** | Never opens Long positions |
| **Margin & Leverage** | **`1x` (No Leverage) · Cross Margin (`CROSSED`)** | Pure `1x` Cross capital |
| **Max Open Trades** | **User-Selectable (`1` – `25` Open Trades)** | Directly adjustable on the top **Quick Strategy Strip** (`4. Max Open Trades`, default `2`) |
| **1-Coin-1-Trade Lock** | **Strictly Max 1 Trade Per Coin Until Closed** | 4-layer lock (in-flight lock, local open state, scanner lock, and live Binance `/fapi/v2/positionRisk` check) — even if RSI drops from `90 → 70 → 92` while open, it **never** opens a second trade on that coin until closed |
| **Binance App PnL Parity** | **1.0s Direct `/fapi/v2/positionRisk` Sync** | Pulls exact `unRealizedProfit`, `markPrice`, `entryPrice`, and `quantity` directly from Binance Futures every `1.0s` (displays both Mark-Price PnL and Last-Price PnL) |
| **Capital Per Trade** | **`10%` of Account Capital per Trade** | Adjustable `%` on the top strip with live `USDT` preview |
| **Opening Timeframe** | **`4h` and/or `1d`** (Selectable) | Choose `4h`, `1d`, or `Both 4h & 1d` |
| **Entry Trigger** | **Immediate Live Trigger when `RSI(14) > 90`** | Enters immediately intrabar (1.0s live tick) |
| **Closing Timeframe** | **User-Selectable Timeframe** | Choose `5m`, `15m`, `30m`, `1h`, `2h`, `4h`, `1d`, or `Same as Opening TF` (editable per open trade too) |
| **Exit Trigger** | **Immediate Live Trigger when `RSI(14) <= 60`** | Closes immediately intrabar when Closing-TF `RSI(14)` touches `60` |
| **Telegram: Trade Open** | **Short 1-Line Alert** | `COINUSDT trade is open` |
| **Telegram: Trade Close** | **Short 1-Line Alert** | `COINUSDT trade closed (+X.XX USDT)` |
| **Telegram: Hourly Status** | **Every 1 Hour (When Trades Are Open)** | `COINUSDT +2.24 USDT` (or `-amount USDT`, one line per open trade) |
| **Telegram: RSI 99 Alert** | **Manual Entry Alert at `RSI >= 99`** | `COINUSDT cross RSI 99 (4H RSI 99.12)` so you can manually open an extra trade |

---

## 2. Deployment Options Included in `Download v2.2 (.zip)`

- **Windows PC:** [start_windows.bat](file:///home/antigravity/binance-rsi-short-bot/start_windows.bat)
- **Windows Dedicated Server (24/7 RDP):** [start_windows_server.bat](file:///home/antigravity/binance-rsi-short-bot/start_windows_server.bat)
- **Linux Dedicated Server (24/7 systemd):** [install_linux_server.sh](file:///home/antigravity/binance-rsi-short-bot/install_linux_server.sh)
- **cPanel + Custom Domain (`https://bot.yourdomain.com`):** [cpanel_watchdog.sh](file:///home/antigravity/binance-rsi-short-bot/cpanel_watchdog.sh) + [htaccess_cpanel_domain.txt](file:///home/antigravity/binance-rsi-short-bot/htaccess_cpanel_domain.txt) + `dashboard_password.txt`
