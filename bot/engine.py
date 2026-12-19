"""Core automated multi-coin RSI(14) scanner and Short position execution engine."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from bot.binance_client import BinanceFuturesAPIError, BinanceFuturesClient
from bot.config import (
    AlertRecord,
    BotConfig,
    BotState,
    CLOSING_TIMEFRAMES,
    ClosedTradeRecord,
    OPENING_TIMEFRAMES,
    PositionRecord,
    SUPPORTED_TIMEFRAMES,
    load_config,
    load_state,
    save_config,
    save_state,
)
from bot.indicators import (
    WilderBaseState,
    build_wilder_base_state,
    compute_latest_rsi,
    estimate_price_for_target_rsi,
    fast_rsi_from_base,
    fast_target_price_from_base,
)
from bot.obi_logger import log_obi_event
from bot.telegram_notifier import TelegramNotifier

TAKER_FEE_RATE = 0.0005  # Binance USDⓈ-M Perpetual Futures standard 0.05% taker fee


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class TradingEngine:
    """Manages background scanning, 2-slot short execution, and 1.5s real-time RSI monitoring."""

    def __init__(self) -> None:
        self.config: BotConfig = load_config()
        self.state: BotState = load_state(self.config.paper_starting_balance)
        self.binance = BinanceFuturesClient()
        self.telegram = TelegramNotifier()

        self._trade_lock = asyncio.Lock()
        self._scan_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._scanner_task: Optional[asyncio.Task[None]] = None
        self._position_task: Optional[asyncio.Task[None]] = None

        # Closed-candle Wilder RMA cache: (mode, symbol, tf) -> WilderBaseState
        self._wilder_cache: dict[tuple[str, str, str], WilderBaseState] = {}
        self._last_obi_skip_log: dict[str, float] = {}
        self._opening_symbols: set[str] = set()
        self._exchange_open_symbols: set[str] = set()

        # Live scanner snapshot for Web Control Panel
        self.scanner_rows: list[dict[str, Any]] = []
        self.last_scan_at: Optional[str] = None
        self.last_scan_duration_s: float = 0.0
        self.is_scanning: bool = False
        self.total_pairs_available: int = 0
        self.live_account_balance: Optional[dict[str, float]] = None
        self._balance_fetched_at: float = 0.0
        self._balance_cached_mode: str = ""
        self.last_error: Optional[str] = None

    def _active_open_symbols_set(self, mode: str) -> set[str]:
        local_syms = {
            p.symbol.upper().strip()
            for p in self.state.open_positions
            if p.mode == mode
        }
        ex_syms = self._exchange_open_symbols if mode in ("live", "testnet") else set()
        return local_syms | ex_syms | set(self._opening_symbols)

    async def _get_or_load_wilder_base(
        self, symbol: str, tf: str, mode: str
    ) -> tuple[Optional[WilderBaseState], Optional[float]]:
        """Return cached closed-candle Wilder base state (or fetch 250 klines if uncached/expired)."""
        now_ms = int(time.time() * 1000)
        key = (mode, symbol, tf)
        cached = self._wilder_cache.get(key)
        if (
            cached is not None
            and now_ms < cached.bar_close_time_ms
            and cached.period == self.config.rsi_period
        ):
            return cached, None

        bars = await self.binance.fetch_klines(symbol, tf, limit=250, mode=mode)
        if len(bars) < self.config.rsi_period + 2:
            return None, None

        closed_closes = [b.close for b in bars[:-1]]
        base = build_wilder_base_state(
            closed_closes,
            bar_close_time_ms=bars[-1].close_time,
            period=self.config.rsi_period,
        )
        if base is not None:
            self._wilder_cache[key] = base
        return base, bars[-1].close

    async def start_background_loops(self) -> None:
        self._stop_event.clear()
        if self._scanner_task is None or self._scanner_task.done():
            self._scanner_task = asyncio.create_task(self._scanner_loop())
        if self._position_task is None or self._position_task.done():
            self._position_task = asyncio.create_task(self._fast_realtime_tick_loop())
        if not hasattr(self, "_hourly_task") or self._hourly_task is None or self._hourly_task.done():
            self._hourly_task = asyncio.create_task(self._hourly_status_loop())

    async def shutdown(self) -> None:
        self._stop_event.set()
        hourly = getattr(self, "_hourly_task", None)
        for task in (self._scanner_task, self._position_task, hourly):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        await self.binance.close()

    async def _hourly_status_loop(self) -> None:
        """Send concise open-trade PnL status (e.g. EDENUSDT +2.24 USDT) every 60m to Telegram."""
        await asyncio.sleep(5.0)
        while not self._stop_event.is_set():
            try:
                cfg = self.config
                mode_pos = [p for p in self.state.open_positions if p.mode == cfg.mode]
                if mode_pos and cfg.telegram_enabled and cfg.telegram_hourly_status:
                    now_t = time.time()
                    interval_s = max(5, int(cfg.telegram_status_interval_minutes)) * 60
                    if self.state.last_hourly_status_epoch <= 0.0:
                        self.state.last_hourly_status_epoch = now_t
                        save_state(self.state)
                    elif (now_t - self.state.last_hourly_status_epoch) >= interval_s:
                        await self.send_hourly_trade_status(force=False)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.last_error = f"Hourly status error: {exc}"
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                pass

    async def send_hourly_trade_status(self, force: bool = False) -> tuple[bool, str]:
        cfg = self.config
        mode_pos = [p for p in self.state.open_positions if p.mode == cfg.mode]
        if not mode_pos:
            return (False, "No open trades right now.") if force else (False, "")

        msg = self.telegram.format_hourly_status(mode_pos)
        self.state.last_hourly_status_epoch = time.time()
        if force:
            ok, detail = await self.telegram.send(
                cfg.effective_telegram_token(),
                cfg.effective_telegram_chat_id(),
                msg,
            )
            save_state(self.state)
            return ok, (f"Sent to Telegram: {msg.replace(chr(10), ' | ')}" if ok else detail)

        await self._record_alert(
            "info",
            "Hourly Trade Status",
            msg.replace("\n", " · "),
            telegram_html=msg,
        )
        return True, msg

    async def _maybe_trigger_extreme_rsi_alert(
        self, sym: str, tf: str, rsi_val: Optional[float]
    ) -> None:
        if rsi_val is None:
            return
        cfg = self.config
        thresh = float(cfg.telegram_extreme_rsi_threshold)
        key = f"{sym}:{tf}"
        if rsi_val < (thresh - 1.0):
            if self.state.extreme_rsi_alerted.pop(key, None):
                save_state(self.state)
            return

        if (
            cfg.telegram_extreme_rsi_enabled
            and rsi_val >= thresh
            and not self.state.extreme_rsi_alerted.get(key)
        ):
            self.state.extreme_rsi_alerted[key] = True
            tg_msg = self.telegram.format_extreme_rsi_cross(
                symbol=sym, timeframe=tf, threshold=thresh, actual_rsi=rsi_val
            )
            await self._record_alert(
                "warning",
                f"RSI {thresh:g} Alert: {sym}",
                tg_msg,
                telegram_html=tg_msg,
            )

    async def _scanner_loop(self) -> None:
        # Refresh 24h volume universe & any newly rotated candles every ~20s
        await asyncio.sleep(0.2)
        while not self._stop_event.is_set():
            try:
                await self.run_market_scan(execute_entries=self.config.running)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.last_error = f"Scanner error: {exc}"
            wait_s = max(10, int(self.config.scan_interval_seconds))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass

    async def _fast_realtime_tick_loop(self) -> None:
        """1.0-second real-time tick syncing Binance positionRisk PnL and all scanner RSIs."""
        await asyncio.sleep(1.0)
        while not self._stop_event.is_set():
            try:
                await self.run_fast_price_tick()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.last_error = f"Realtime tick error: {exc}"
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    async def run_fast_price_tick(self) -> None:
        """Update all cached coins & active positions every 1.0s."""
        cfg = self.config
        t0 = time.perf_counter()
        live_prices = await self.binance.fetch_all_live_prices(mode=cfg.mode)
        if not live_prices:
            return

        # 1. Sync open positions (including live Binance /fapi/v2/positionRisk PnL)
        if self.state.open_positions or (
            cfg.mode in ("live", "testnet")
            and cfg.effective_binance_key()
            and cfg.effective_binance_secret()
        ):
            await self.monitor_open_positions(live_prices=live_prices)

        # 2. Update all scanner rows instantaneously from cached Wilder base states
        if self.scanner_rows and not self.is_scanning and not cfg.wait_candle_close_entry:
            active_open_tfs = [
                tf for tf in cfg.opening_timeframes if tf in OPENING_TIMEFRAMES
            ] or ["4h"]
            now_ms = int(time.time() * 1000)
            open_syms = self._active_open_symbols_set(cfg.mode)
            extreme_crosses: list[tuple[str, str, float]] = []

            for row in self.scanner_rows:
                sym = row["symbol"]
                lp = live_prices.get(sym)
                if lp is None or lp <= 0:
                    continue
                row["price"] = lp

                for tf in active_open_tfs:
                    base = self._wilder_cache.get((cfg.mode, sym, tf))
                    if base is not None and now_ms < base.bar_close_time_ms:
                        rsi_val = round(fast_rsi_from_base(base, lp), 2)
                        row[f"rsi_{tf}"] = rsi_val
                        reset_key = f"{sym}:{tf}"
                        if (
                            rsi_val < cfg.entry_rsi_threshold
                            and self.state.awaiting_rsi_reset.get(reset_key)
                        ):
                            self.state.awaiting_rsi_reset.pop(reset_key, None)
                        extreme_crosses.append((sym, tf, rsi_val))

                valid_active = [
                    (tf, row.get(f"rsi_{tf}"))
                    for tf in active_open_tfs
                    if row.get(f"rsi_{tf}") is not None
                ]
                if valid_active:
                    best_tf, best_rsi = max(valid_active, key=lambda x: x[1] or 0.0)
                    is_open = sym.upper().strip() in open_syms
                    row["max_active_tf"] = best_tf
                    row["max_active_rsi"] = best_rsi
                    row["distance_to_90"] = round(cfg.entry_rsi_threshold - (best_rsi or 0.0), 2)
                    row["already_open"] = is_open
                    row["signal_ready"] = (not is_open) and ((best_rsi or 0.0) > cfg.entry_rsi_threshold)

            self.scanner_rows.sort(key=lambda r: r["max_active_rsi"] or 0.0, reverse=True)
            self.last_scan_at = _utc_iso()
            self.last_scan_duration_s = round(time.perf_counter() - t0, 2)

            for ex_sym, ex_tf, ex_rsi in extreme_crosses:
                await self._maybe_trigger_extreme_rsi_alert(ex_sym, ex_tf, ex_rsi)

            if cfg.running:
                candidates = [r for r in self.scanner_rows if r["signal_ready"] and not r.get("already_open")]
                for cand in candidates:
                    mode_positions = [
                        p for p in self.state.open_positions if p.mode == cfg.mode
                    ]
                    if len(mode_positions) >= cfg.max_open_trades:
                        break
                    await self.try_open_short(
                        symbol=cand["symbol"],
                        opening_tf=cand["max_active_tf"],
                        trigger_rsi=cand["max_active_rsi"],
                        reference_price=cand["price"],
                    )

    # -------------------------------------------------------------------------
    # Alerts & Telegram Helper
    # -------------------------------------------------------------------------

    async def _record_alert(
        self,
        level: str,
        title: str,
        message: str,
        telegram_html: Optional[str] = None,
    ) -> None:
        tg_sent = False
        if (
            telegram_html
            and self.config.telegram_enabled
            and self.config.effective_telegram_token()
            and self.config.effective_telegram_chat_id()
        ):
            ok, _ = await self.telegram.send(
                self.config.effective_telegram_token(),
                self.config.effective_telegram_chat_id(),
                telegram_html,
            )
            tg_sent = ok

        alert = AlertRecord(
            id=uuid.uuid4().hex[:10],
            timestamp=_utc_iso(),
            level=level,  # type: ignore[arg-type]
            title=title,
            message=message,
            telegram_sent=tg_sent,
        )
        self.state.alerts.insert(0, alert)
        save_state(self.state)

    # -------------------------------------------------------------------------
    # Account Equity & Capital Sizing (10% Capital, 1x Cross, Configurable Max Trades)
    # -------------------------------------------------------------------------

    async def get_account_summary(self, force_refresh: bool = False) -> dict[str, Any]:
        mode = self.config.mode
        used_margin = sum(
            p.margin_usdt for p in self.state.open_positions if p.mode == mode
        )
        unrealized = sum(
            p.unrealized_pnl_usdt for p in self.state.open_positions if p.mode == mode
        )

        if mode in ("testnet", "live"):
            key = self.config.effective_binance_key()
            sec = self.config.effective_binance_secret()
            if key and sec:
                now_t = time.time()
                need_fetch = (
                    force_refresh
                    or self.live_account_balance is None
                    or self._balance_cached_mode != mode
                    or (now_t - self._balance_fetched_at) > 3.0
                )
                try:
                    if need_fetch:
                        bal = await self.binance.get_usdt_futures_balance(key, sec, mode)
                        self.live_account_balance = bal
                        self._balance_fetched_at = now_t
                        self._balance_cached_mode = mode
                    else:
                        bal = self.live_account_balance  # type: ignore[assignment]
                    wallet = bal["wallet_balance"]
                    avail = bal["available_balance"]
                    equity = wallet + unrealized
                    per_trade = wallet * (self.config.capital_pct_per_trade / 100.0)
                    return {
                        "mode": mode,
                        "wallet_balance_usdt": round(wallet, 2),
                        "equity_usdt": round(equity, 2),
                        "used_margin_usdt": round(used_margin, 2),
                        "available_balance_usdt": round(avail, 2),
                        "unrealized_pnl_usdt": round(unrealized, 2),
                        "per_trade_capital_usdt": round(per_trade, 2),
                        "connected": True,
                    }
                except Exception as exc:
                    self.last_error = str(exc)
                    if self.live_account_balance and self._balance_cached_mode == mode:
                        wallet = self.live_account_balance["wallet_balance"]
                        avail = self.live_account_balance["available_balance"]
                        return {
                            "mode": mode,
                            "wallet_balance_usdt": round(wallet, 2),
                            "equity_usdt": round(wallet + unrealized, 2),
                            "used_margin_usdt": round(used_margin, 2),
                            "available_balance_usdt": round(avail, 2),
                            "unrealized_pnl_usdt": round(unrealized, 2),
                            "per_trade_capital_usdt": round(wallet * (self.config.capital_pct_per_trade / 100.0), 2),
                            "connected": True,
                        }

            return {
                "mode": mode,
                "wallet_balance_usdt": 0.0,
                "equity_usdt": 0.0,
                "used_margin_usdt": round(used_margin, 2),
                "available_balance_usdt": 0.0,
                "unrealized_pnl_usdt": round(unrealized, 2),
                "per_trade_capital_usdt": 0.0,
                "connected": False,
            }

        # Paper mode (Cross margin simulation matching Binance walletBalance)
        wallet = self.state.paper_balance_usdt
        equity = wallet + unrealized
        avail = max(0.0, equity - used_margin)
        per_trade = wallet * (self.config.capital_pct_per_trade / 100.0)
        return {
            "mode": "paper",
            "wallet_balance_usdt": round(wallet, 2),
            "equity_usdt": round(equity, 2),
            "used_margin_usdt": round(used_margin, 2),
            "available_balance_usdt": round(avail, 2),
            "unrealized_pnl_usdt": round(unrealized, 2),
            "per_trade_capital_usdt": round(per_trade, 2),
            "connected": True,
        }

    def _daily_loss_exceeded(self, wallet_balance: float) -> bool:
        if self.config.daily_loss_limit_pct <= 0.0 or wallet_balance <= 0.0:
            return False
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        today_pnl = sum(
            t.realized_pnl_usdt
            for t in self.state.closed_trades
            if t.mode == self.config.mode and t.closed_at.startswith(today_prefix)
        )
        max_loss = -abs(wallet_balance * (self.config.daily_loss_limit_pct / 100.0))
        return today_pnl <= max_loss

    # -------------------------------------------------------------------------
    # Market-Wide RSI(14) Scanner (4H and/or 1D)
    # -------------------------------------------------------------------------

    async def run_market_scan(self, execute_entries: bool = True) -> list[dict[str, Any]]:
        if self._scan_lock.locked():
            return self.scanner_rows

        async with self._scan_lock:
            self.is_scanning = True
            t0 = time.perf_counter()
            try:
                cfg = self.config
                excluded = {s.upper().strip() for s in cfg.excluded_symbols if s}
                tickers = await self.binance.fetch_active_usdt_tickers(
                    mode=cfg.mode,
                    min_quote_volume=cfg.min_quote_volume_24h,
                    excluded_symbols=excluded,
                )
                self.total_pairs_available = len(tickers)
                selected = tickers[: max(10, min(400, cfg.max_symbols_to_scan))]

                active_open_tfs = [
                    tf for tf in cfg.opening_timeframes if tf in OPENING_TIMEFRAMES
                ] or ["4h"]

                # Always fetch active opening timeframes; also fetch both 4h & 1d for top movers display
                tfs_to_fetch = list(dict.fromkeys(active_open_tfs))
                sem = asyncio.Semaphore(12)

                async def scan_one(ticker: dict[str, Any]) -> Optional[dict[str, Any]]:
                    sym = ticker["symbol"]
                    tf_rsis: dict[str, Optional[float]] = {"4h": None, "1d": None}
                    tf_est_90: dict[str, Optional[float]] = {"4h": None, "1d": None}
                    latest_close = ticker["lastPrice"]

                    async with sem:
                        for tf in tfs_to_fetch:
                            try:
                                if cfg.wait_candle_close_entry:
                                    bars = await self.binance.fetch_klines(
                                        sym, tf, limit=250, mode=cfg.mode
                                    )
                                    if len(bars) < cfg.rsi_period + 2:
                                        continue
                                    closes = [b.close for b in bars if b.is_closed]
                                    rsi_val = compute_latest_rsi(closes, period=cfg.rsi_period)
                                    est90 = estimate_price_for_target_rsi(
                                        closes[:-1], cfg.entry_rsi_threshold, period=cfg.rsi_period
                                    )
                                else:
                                    base, kline_last = await self._get_or_load_wilder_base(
                                        sym, tf, cfg.mode
                                    )
                                    if base is None:
                                        continue
                                    if kline_last is not None:
                                        latest_close = kline_last
                                    rsi_val = fast_rsi_from_base(base, latest_close)
                                    est90 = fast_target_price_from_base(
                                        base, cfg.entry_rsi_threshold
                                    )

                                tf_rsis[tf] = round(rsi_val, 2) if rsi_val is not None else None
                                tf_est_90[tf] = est90

                                # Clear RSI reset lock once RSI dips back below threshold
                                reset_key = f"{sym}:{tf}"
                                if (
                                    rsi_val is not None
                                    and rsi_val < cfg.entry_rsi_threshold
                                    and self.state.awaiting_rsi_reset.get(reset_key)
                                ):
                                    self.state.awaiting_rsi_reset.pop(reset_key, None)
                            except Exception:
                                continue

                    valid_active_rsis = [
                        (tf, tf_rsis[tf])
                        for tf in active_open_tfs
                        if tf_rsis.get(tf) is not None
                    ]
                    if not valid_active_rsis:
                        return None

                    best_tf, best_rsi = max(valid_active_rsis, key=lambda item: item[1] or 0.0)
                    is_open = sym.upper().strip() in self._active_open_symbols_set(cfg.mode)
                    return {
                        "symbol": sym,
                        "price": latest_close,
                        "change_24h_pct": round(ticker["priceChangePercent"], 2),
                        "quote_volume_24h": round(ticker["quoteVolume"], 0),
                        "rsi_4h": tf_rsis["4h"],
                        "rsi_1d": tf_rsis["1d"],
                        "max_active_tf": best_tf,
                        "max_active_rsi": best_rsi,
                        "distance_to_90": round(cfg.entry_rsi_threshold - (best_rsi or 0.0), 2),
                        "est_price_for_90": tf_est_90.get(best_tf),
                        "already_open": is_open,
                        "signal_ready": (not is_open) and ((best_rsi or 0.0) > cfg.entry_rsi_threshold),
                    }

                results = await asyncio.gather(*(scan_one(t) for t in selected))
                rows = [r for r in results if r is not None]
                rows.sort(key=lambda r: r["max_active_rsi"] or 0.0, reverse=True)

                self.scanner_rows = rows
                self.last_scan_at = _utc_iso()
                self.last_scan_duration_s = round(time.perf_counter() - t0, 2)
                self.last_error = None

                for r in rows:
                    for tf in active_open_tfs:
                        await self._maybe_trigger_extreme_rsi_alert(
                            r["symbol"], tf, r.get(f"rsi_{tf}")
                        )

                # Trigger entries on coins with RSI > 90 (Immediate live trigger)
                if execute_entries and cfg.running:
                    candidates = [r for r in rows if r["signal_ready"] and not r.get("already_open")]
                    for cand in candidates:
                        mode_positions = [
                            p for p in self.state.open_positions if p.mode == cfg.mode
                        ]
                        if len(mode_positions) >= cfg.max_open_trades:
                            break
                        await self.try_open_short(
                            symbol=cand["symbol"],
                            opening_tf=cand["max_active_tf"],
                            trigger_rsi=cand["max_active_rsi"],
                            reference_price=cand["price"],
                        )

                return rows
            finally:
                self.is_scanning = False

    # -------------------------------------------------------------------------
    # Open Short Execution (SELL Only, Strict 1-Coin-1-Trade Lock, 1x Cross)
    # -------------------------------------------------------------------------

    async def try_open_short(
        self,
        *,
        symbol: str,
        opening_tf: str,
        trigger_rsi: float,
        reference_price: float,
        is_simulated_signal: bool = False,
    ) -> tuple[bool, str]:
        symbol = symbol.upper().strip()
        if symbol in self._opening_symbols:
            return False, f"{symbol} order is already in flight."

        async with self._trade_lock:
            if symbol in self._opening_symbols:
                return False, f"{symbol} order is already in flight."
            self._opening_symbols.add(symbol)
            try:
                cfg = self.config
                mode = cfg.mode
                mode_positions = [p for p in self.state.open_positions if p.mode == mode]

                if len(mode_positions) >= cfg.max_open_trades:
                    return False, f"Max open trades ({cfg.max_open_trades}) already reached."

                # Strict 1-Coin-1-Trade lock: never open another trade on a coin while it is still open
                if any(p.symbol.upper().strip() == symbol for p in mode_positions):
                    return False, f"{symbol} already has an active open trade (1-coin-1-trade lock)."

                if mode in ("testnet", "live") and symbol in self._exchange_open_symbols:
                    return False, f"{symbol} already has an active open position on Binance."

                ob_snapshot: Optional[dict[str, float]] = None
                if not is_simulated_signal:
                    reset_key = f"{symbol}:{opening_tf}"
                    if cfg.require_rsi_reset_for_reentry and self.state.awaiting_rsi_reset.get(reset_key):
                        return (
                            False,
                            f"{symbol} awaiting {opening_tf.upper()} RSI reset below {cfg.entry_rsi_threshold} before re-entry.",
                        )

                    last_close_ts = self.state.last_closed_epoch.get(symbol, 0.0)
                    if cfg.cooldown_minutes > 0 and (time.time() - last_close_ts) < cfg.cooldown_minutes * 60:
                        return False, f"{symbol} is in post-close cooldown."

                    ob_snapshot = await self.binance.fetch_order_book_imbalance(
                        symbol=symbol,
                        limit=cfg.obi_depth_levels,
                        mode=mode,
                    )
                    if (
                        cfg.obi_filter_enabled
                        and ob_snapshot is not None
                        and ob_snapshot["obi"] > cfg.obi_max_entry_threshold
                    ):
                        now_s = time.time()
                        if now_s - self._last_obi_skip_log.get(symbol, 0.0) >= 300.0:
                            self._last_obi_skip_log[symbol] = now_s
                            log_obi_event(
                                event="SKIPPED_BY_OBI",
                                symbol=symbol,
                                mode=mode,
                                opening_tf=opening_tf,
                                closing_tf=cfg.closing_timeframe,
                                entry_rsi=round(trigger_rsi, 2),
                                entry_price=reference_price,
                                entry_obi=ob_snapshot["obi"],
                                bid_notional_usdt=ob_snapshot["bid_notional"],
                                ask_notional_usdt=ob_snapshot["ask_notional"],
                                spread_bps=ob_snapshot["spread_bps"],
                                note=f"OBI {ob_snapshot['obi']:+.3f} > max {cfg.obi_max_entry_threshold:+.3f}",
                            )
                        return (
                            False,
                            f"{symbol} skipped by L2 Order Book Imbalance filter "
                            f"(OBI {ob_snapshot['obi']:+.3f} > max {cfg.obi_max_entry_threshold:+.3f}; "
                            f"bids ${ob_snapshot['bid_notional']:,.0f} vs asks ${ob_snapshot['ask_notional']:,.0f}).",
                        )

                acct = await self.get_account_summary(force_refresh=True)
                wallet_bal = acct["wallet_balance_usdt"]
                avail_bal = acct["available_balance_usdt"]

                if wallet_bal <= 0:
                    return False, f"Account balance is 0 USDT in {mode.upper()} mode."

                if self._daily_loss_exceeded(wallet_bal):
                    return False, "Daily loss kill-switch limit reached; new entries paused for today."

                margin_usdt = wallet_bal * (cfg.capital_pct_per_trade / 100.0)
                if margin_usdt > avail_bal * 0.99:
                    margin_usdt = avail_bal * 0.98
                notional_usdt = margin_usdt * cfg.leverage

                specs = await self.binance.ensure_exchange_specs(mode=mode)
                spec = specs.get(symbol)
                raw_qty = notional_usdt / reference_price
                if spec:
                    qty, qty_str = spec.round_quantity(raw_qty)
                    min_notional = float(spec.min_notional)
                else:
                    qty = round(raw_qty, 4)
                    qty_str = f"{qty:g}"
                    min_notional = 5.0

                actual_notional = qty * reference_price
                if qty <= 0 or actual_notional < min_notional:
                    return (
                        False,
                        f"Order size {actual_notional:.2f} USDT for {symbol} is below Binance MIN_NOTIONAL ({min_notional:.2f} USDT).",
                    )

                closing_tf = (
                    opening_tf
                    if cfg.closing_timeframe == "same"
                    else cfg.closing_timeframe
                )
                if closing_tf not in SUPPORTED_TIMEFRAMES:
                    closing_tf = opening_tf

                order_id: Optional[str] = None
                fill_price = reference_price
                filled_qty = qty

                if mode in ("testnet", "live"):
                    key = cfg.effective_binance_key()
                    sec = cfg.effective_binance_secret()
                    if not key or not sec:
                        return False, f"Configure Binance API Key & Secret in Settings for {mode.upper()} mode."
                    try:
                        # Exchange-level double-trade check directly against Binance /fapi/v2/positionRisk
                        if await self.binance.has_open_exchange_position(symbol, key, sec, mode):
                            self._exchange_open_symbols.add(symbol)
                            return (
                                False,
                                f"Blocked double trade: {symbol} already has an open position on Binance.",
                            )

                        order_res = await self.binance.place_open_short_order(
                            symbol=symbol,
                            quantity_str=qty_str,
                            margin_mode=cfg.margin_mode,
                            leverage=cfg.leverage,
                            api_key=key,
                            api_secret=sec,
                            mode=mode,
                        )
                        self._balance_fetched_at = 0.0
                        self._exchange_open_symbols.add(symbol)
                        order_id = str(order_res.get("orderId", ""))
                        avg_p = float(order_res.get("avgPrice", 0.0) or 0.0)
                        exec_q = float(order_res.get("executedQty", 0.0) or 0.0)
                        if avg_p > 0:
                            fill_price = avg_p
                        if exec_q > 0:
                            filled_qty = exec_q
                    except BinanceFuturesAPIError as exc:
                        await self._record_alert(
                            "error",
                            f"Order Rejected: {symbol}",
                            str(exc),
                        )
                        return False, str(exc)

                final_notional = filled_qty * fill_price
                final_margin = final_notional / max(1, cfg.leverage)
                entry_fee = final_notional * TAKER_FEE_RATE

                if mode == "paper":
                    self.state.paper_balance_usdt = round(
                        self.state.paper_balance_usdt - entry_fee, 4
                    )

                # Compute initial closing timeframe RSI immediately
                closing_rsi: Optional[float] = None
                est_exit_price: Optional[float] = None
                try:
                    base, klast = await self._get_or_load_wilder_base(symbol, closing_tf, mode)
                    if base is not None:
                        lp = klast if klast is not None else fill_price
                        closing_rsi = round(fast_rsi_from_base(base, lp), 2)
                        est_exit_price = fast_target_price_from_base(base, cfg.exit_rsi_threshold)
                except Exception:
                    pass

                if len(mode_positions) == 0:
                    self.state.last_hourly_status_epoch = time.time()

                pos = PositionRecord(
                    id=uuid.uuid4().hex[:10],
                    symbol=symbol,
                    side="SHORT",
                    mode=mode,
                    entry_price=fill_price,
                    current_price=fill_price,
                    mark_price=fill_price,
                    quantity=filled_qty,
                    notional_usdt=round(final_notional, 2),
                    margin_usdt=round(final_margin, 2),
                    leverage=cfg.leverage,
                    margin_mode=cfg.margin_mode,
                    opening_timeframe=opening_tf,
                    closing_timeframe=closing_tf,
                    entry_rsi=round(trigger_rsi, 2),
                    current_opening_rsi=round(trigger_rsi, 2),
                    current_closing_rsi=closing_rsi,
                    target_exit_rsi=cfg.exit_rsi_threshold,
                    estimated_exit_price=est_exit_price,
                    last_price_pnl_usdt=0.0,
                    entry_fee_usdt=round(entry_fee, 4),
                    opened_at=_utc_iso(),
                    order_id=order_id,
                    is_simulated_signal=is_simulated_signal,
                    entry_obi=ob_snapshot["obi"] if ob_snapshot else None,
                    entry_bid_notional=ob_snapshot["bid_notional"] if ob_snapshot else None,
                    entry_ask_notional=ob_snapshot["ask_notional"] if ob_snapshot else None,
                    entry_spread_bps=ob_snapshot["spread_bps"] if ob_snapshot else None,
                )
                self.state.open_positions.append(pos)
                save_state(self.state)
                if not is_simulated_signal:
                    log_obi_event(
                        event="OPENED",
                        trade_id=pos.id,
                        symbol=symbol,
                        mode=mode,
                        opening_tf=opening_tf,
                        closing_tf=closing_tf,
                        entry_rsi=pos.entry_rsi,
                        entry_price=pos.entry_price,
                        entry_obi=pos.entry_obi,
                        bid_notional_usdt=pos.entry_bid_notional,
                        ask_notional_usdt=pos.entry_ask_notional,
                        spread_bps=pos.entry_spread_bps,
                        note="OBI filter ON" if cfg.obi_filter_enabled else "OBI filter OFF (observing)",
                    )

                active_count = len([p for p in self.state.open_positions if p.mode == mode])
                sim_tag = " (Paper Test Signal)" if is_simulated_signal else ""
                tg_html = self.telegram.format_position_opened(
                    mode=mode,
                    symbol=symbol,
                    entry_price=fill_price,
                    notional_usdt=final_notional,
                    quantity=filled_qty,
                    opening_tf=opening_tf,
                    entry_rsi=trigger_rsi,
                    closing_tf=closing_tf,
                    exit_rsi_target=cfg.exit_rsi_threshold,
                    active_slots=active_count,
                    max_slots=cfg.max_open_trades,
                )
                await self._record_alert(
                    "open",
                    f"SHORT Opened: {symbol}{sim_tag}",
                    (
                        f"Sold {symbol} @ {fill_price:g} USDT ({final_notional:.2f} USDT, 1x Cross) | "
                        f"Entry {opening_tf.upper()} RSI: {trigger_rsi:.2f} → Auto-close on "
                        f"{closing_tf.upper()} RSI ≤ {cfg.exit_rsi_threshold:.0f}"
                    ),
                    telegram_html=tg_html,
                )
                return True, f"Opened SHORT on {symbol} @ {fill_price:g} USDT"
            finally:
                self._opening_symbols.discard(symbol)

    # -------------------------------------------------------------------------
    # Monitor Open Positions & Sync Exact Binance Mobile App PnL Every 1.0s
    # -------------------------------------------------------------------------

    async def monitor_open_positions(
        self, live_prices: Optional[dict[str, float]] = None
    ) -> None:
        cfg = self.config
        mode = cfg.mode
        ex_shorts: Optional[dict[str, dict[str, Any]]] = None

        # In Live / Testnet mode, pull exact unRealizedProfit & markPrice straight from Binance
        if mode in ("live", "testnet"):
            key = cfg.effective_binance_key()
            sec = cfg.effective_binance_secret()
            if key and sec:
                try:
                    ex_shorts, ex_any = await self.binance.fetch_live_positions_map(
                        key, sec, mode
                    )
                    self._exchange_open_symbols = ex_any

                    # Adopt any manual SHORT opened on Binance Mobile App so it shows live & cannot be double-opened
                    tracked_syms = {
                        p.symbol.upper().strip()
                        for p in self.state.open_positions
                        if p.mode == mode
                    }
                    default_open_tf = (
                        cfg.opening_timeframes[0]
                        if cfg.opening_timeframes
                        else "4h"
                    )
                    default_close_tf = (
                        default_open_tf
                        if cfg.closing_timeframe == "same"
                        else cfg.closing_timeframe
                    )
                    for sym, ex_info in ex_shorts.items():
                        if sym not in tracked_syms and sym not in self._opening_symbols:
                            self.state.open_positions.append(
                                PositionRecord(
                                    id=uuid.uuid4().hex[:10],
                                    symbol=sym,
                                    side="SHORT",
                                    mode=mode,
                                    entry_price=ex_info["entry_price"],
                                    current_price=ex_info["mark_price"] or ex_info["entry_price"],
                                    mark_price=ex_info["mark_price"],
                                    quantity=ex_info["quantity"],
                                    notional_usdt=round(ex_info["notional_usdt"], 2),
                                    margin_usdt=round(ex_info["margin_usdt"], 2),
                                    leverage=ex_info["leverage"],
                                    margin_mode=ex_info["margin_mode"],
                                    opening_timeframe=default_open_tf,
                                    closing_timeframe=default_close_tf,
                                    entry_rsi=cfg.entry_rsi_threshold,
                                    target_exit_rsi=cfg.exit_rsi_threshold,
                                    unrealized_pnl_usdt=round(ex_info["unrealized_pnl"], 2),
                                    opened_at=_utc_iso(),
                                )
                            )
                except Exception as exc:
                    self.last_error = f"Exchange position sync: {exc}"
                    ex_shorts = None

        positions_snapshot = list(self.state.open_positions)

        for pos in positions_snapshot:
            try:
                sym_u = pos.symbol.upper().strip()

                # Detect if user closed this position manually on Binance Mobile App
                if (
                    ex_shorts is not None
                    and pos.mode == mode
                    and sym_u not in ex_shorts
                    and sym_u not in self._opening_symbols
                ):
                    exit_p = (
                        live_prices.get(sym_u, pos.current_price)
                        if live_prices
                        else pos.current_price
                    )
                    net_pnl = (pos.entry_price - exit_p) * pos.quantity
                    pnl_pct = (net_pnl / pos.margin_usdt * 100.0) if pos.margin_usdt > 0 else 0.0
                    self.state.open_positions = [
                        p for p in self.state.open_positions if p.id != pos.id
                    ]
                    self.state.closed_trades.insert(
                        0,
                        ClosedTradeRecord(
                            id=pos.id,
                            symbol=sym_u,
                            side="SHORT",
                            mode=pos.mode,
                            entry_price=pos.entry_price,
                            exit_price=exit_p,
                            quantity=pos.quantity,
                            notional_usdt=pos.notional_usdt,
                            margin_usdt=pos.margin_usdt,
                            opening_timeframe=pos.opening_timeframe,
                            closing_timeframe=pos.closing_timeframe,
                            entry_rsi=pos.entry_rsi,
                            exit_rsi=pos.current_closing_rsi,
                            realized_pnl_usdt=round(net_pnl, 2),
                            realized_pnl_pct=round(pnl_pct, 2),
                            exit_reason="Closed on Binance App",
                            opened_at=pos.opened_at,
                            closed_at=_utc_iso(),
                        ),
                    )
                    self._balance_fetched_at = 0.0
                    continue

                if (
                    live_prices is not None
                    and sym_u in live_prices
                    and not cfg.wait_candle_close_exit
                ):
                    live_price = live_prices[sym_u]
                    cbase, _ = await self._get_or_load_wilder_base(
                        sym_u, pos.closing_timeframe, pos.mode
                    )
                    if cbase is None:
                        continue
                    closing_rsi = fast_rsi_from_base(cbase, live_price)
                    est_exit_price = fast_target_price_from_base(
                        cbase, cfg.exit_rsi_threshold
                    )
                    opening_rsi = closing_rsi
                    if pos.opening_timeframe != pos.closing_timeframe:
                        obase, _ = await self._get_or_load_wilder_base(
                            sym_u, pos.opening_timeframe, pos.mode
                        )
                        if obase is not None:
                            opening_rsi = fast_rsi_from_base(obase, live_price)
                        else:
                            opening_rsi = pos.current_opening_rsi
                else:
                    cbars = await self.binance.fetch_klines(
                        sym_u, pos.closing_timeframe, limit=250, mode=pos.mode
                    )
                    if len(cbars) < cfg.rsi_period + 2:
                        continue

                    live_price = cbars[-1].close
                    cbase = build_wilder_base_state(
                        [b.close for b in cbars[:-1]],
                        bar_close_time_ms=cbars[-1].close_time,
                        period=cfg.rsi_period,
                    )
                    if cbase is not None:
                        self._wilder_cache[(pos.mode, sym_u, pos.closing_timeframe)] = cbase

                    if cfg.wait_candle_close_exit:
                        exit_closes = [b.close for b in cbars if b.is_closed]
                    else:
                        exit_closes = [b.close for b in cbars]

                    closing_rsi = compute_latest_rsi(exit_closes, period=cfg.rsi_period)
                    est_exit_price = estimate_price_for_target_rsi(
                        [b.close for b in cbars][:-1],
                        cfg.exit_rsi_threshold,
                        period=cfg.rsi_period,
                    )

                    opening_rsi = closing_rsi
                    if pos.opening_timeframe != pos.closing_timeframe:
                        try:
                            obars = await self.binance.fetch_klines(
                                sym_u, pos.opening_timeframe, limit=250, mode=pos.mode
                            )
                            if len(obars) >= cfg.rsi_period + 2:
                                opening_rsi = compute_latest_rsi(
                                    [b.close for b in obars], period=cfg.rsi_period
                                )
                        except Exception:
                            opening_rsi = pos.current_opening_rsi

                # Sync exact Binance unRealizedProfit & markPrice when connected to Binance
                if ex_shorts is not None and pos.mode == mode and sym_u in ex_shorts:
                    ex = ex_shorts[sym_u]
                    pos.entry_price = ex["entry_price"]
                    pos.quantity = ex["quantity"]
                    pos.mark_price = ex["mark_price"]
                    pos.notional_usdt = round(ex["notional_usdt"], 2)
                    pos.margin_usdt = round(ex["margin_usdt"], 2)
                    exact_binance_pnl = ex["unrealized_pnl"]
                    last_p_pnl = (pos.entry_price - live_price) * pos.quantity
                    pos.unrealized_pnl_usdt = round(exact_binance_pnl, 2)
                    pos.last_price_pnl_usdt = round(last_p_pnl, 2)
                else:
                    last_p_pnl = (pos.entry_price - live_price) * pos.quantity
                    pos.mark_price = live_price
                    pos.unrealized_pnl_usdt = round(last_p_pnl, 2)
                    pos.last_price_pnl_usdt = round(last_p_pnl, 2)

                pnl_pct = (
                    (pos.unrealized_pnl_usdt / pos.margin_usdt) * 100.0
                    if pos.margin_usdt > 0
                    else 0.0
                )

                pos.current_price = live_price
                pos.current_closing_rsi = (
                    round(closing_rsi, 2) if closing_rsi is not None else None
                )
                pos.current_opening_rsi = (
                    round(opening_rsi, 2) if opening_rsi is not None else None
                )
                pos.target_exit_rsi = cfg.exit_rsi_threshold
                pos.estimated_exit_price = est_exit_price
                pos.unrealized_pnl_pct = round(pnl_pct, 2)

                should_close = False
                close_reason = ""

                if (
                    closing_rsi is not None
                    and closing_rsi <= cfg.exit_rsi_threshold
                    and not pos.is_simulated_signal
                ):
                    should_close = True
                    close_reason = (
                        f"{pos.closing_timeframe.upper()} RSI(14) touched "
                        f"{closing_rsi:.2f} (≤ {cfg.exit_rsi_threshold:.0f})"
                    )
                elif (
                    closing_rsi is not None
                    and closing_rsi <= cfg.exit_rsi_threshold
                    and pos.is_simulated_signal
                    and pos.entry_rsi > cfg.exit_rsi_threshold
                ):
                    should_close = True
                    close_reason = (
                        f"{pos.closing_timeframe.upper()} RSI(14) touched "
                        f"{closing_rsi:.2f} (≤ {cfg.exit_rsi_threshold:.0f})"
                    )

                # Check exit condition 2: Optional Emergency Stop-Loss %
                if not should_close and cfg.emergency_stop_loss_pct > 0.0:
                    adverse_move_pct = ((live_price - pos.entry_price) / pos.entry_price) * 100.0
                    if adverse_move_pct >= cfg.emergency_stop_loss_pct:
                        should_close = True
                        close_reason = (
                            f"Emergency Stop-Loss triggered (+{adverse_move_pct:.2f}% adverse move)"
                        )

                if should_close and cfg.running:
                    await self.close_position(
                        position_id=pos.id,
                        reason=close_reason,
                        exit_rsi=closing_rsi,
                        reference_price=live_price,
                    )
            except Exception as exc:
                self.last_error = f"Monitor {pos.symbol}: {exc}"

        save_state(self.state)

    async def close_position(
        self,
        *,
        position_id: str,
        reason: str = "Manual Market Close",
        exit_rsi: Optional[float] = None,
        reference_price: Optional[float] = None,
    ) -> tuple[bool, str]:
        async with self._trade_lock:
            target: Optional[PositionRecord] = next(
                (p for p in self.state.open_positions if p.id == position_id), None
            )
            if target is None:
                return False, "Position not found or already closed."

            cfg = self.config
            exit_price = reference_price or target.current_price

            if target.mode in ("testnet", "live"):
                key = cfg.effective_binance_key()
                sec = cfg.effective_binance_secret()
                if not key or not sec:
                    return False, "Missing Binance API credentials to close live order."
                try:
                    order_res = await self.binance.place_close_short_order(
                        symbol=target.symbol,
                        fallback_qty=target.quantity,
                        api_key=key,
                        api_secret=sec,
                        mode=target.mode,
                    )
                    self._balance_fetched_at = 0.0
                    if order_res:
                        avg_p = float(order_res.get("avgPrice", 0.0) or 0.0)
                        if avg_p > 0:
                            exit_price = avg_p
                except BinanceFuturesAPIError as exc:
                    await self._record_alert(
                        "error", f"Close Failed: {target.symbol}", str(exc)
                    )
                    return False, str(exc)

            gross_pnl = (target.entry_price - exit_price) * target.quantity
            exit_fee = (exit_price * target.quantity) * TAKER_FEE_RATE
            total_fees = target.entry_fee_usdt + exit_fee
            # entry_fee was already deducted from paper_balance_usdt on entry
            net_pnl = gross_pnl - total_fees
            pnl_pct = (
                (net_pnl / target.margin_usdt) * 100.0 if target.margin_usdt > 0 else 0.0
            )

            if target.mode == "paper":
                self.state.paper_balance_usdt = round(
                    self.state.paper_balance_usdt + gross_pnl - exit_fee, 4
                )

            # Prevent immediate loop re-entry if opening TF RSI is still above 90
            if (
                target.current_opening_rsi is not None
                and target.current_opening_rsi >= cfg.entry_rsi_threshold
            ):
                self.state.awaiting_rsi_reset[
                    f"{target.symbol}:{target.opening_timeframe}"
                ] = True
            self.state.last_closed_epoch[target.symbol] = time.time()

            closed_rec = ClosedTradeRecord(
                id=target.id,
                symbol=target.symbol,
                side="SHORT",
                mode=target.mode,
                entry_price=target.entry_price,
                exit_price=exit_price,
                quantity=target.quantity,
                notional_usdt=target.notional_usdt,
                margin_usdt=target.margin_usdt,
                opening_timeframe=target.opening_timeframe,
                closing_timeframe=target.closing_timeframe,
                entry_rsi=target.entry_rsi,
                exit_rsi=round(exit_rsi, 2) if exit_rsi is not None else target.current_closing_rsi,
                realized_pnl_usdt=round(net_pnl, 2),
                realized_pnl_pct=round(pnl_pct, 2),
                fees_usdt=round(total_fees, 4),
                exit_reason=reason,
                opened_at=target.opened_at,
                closed_at=_utc_iso(),
            )
            self.state.open_positions = [
                p for p in self.state.open_positions if p.id != position_id
            ]
            self.state.closed_trades.insert(0, closed_rec)
            save_state(self.state)
            if not target.is_simulated_signal:
                log_obi_event(
                    event="CLOSED",
                    trade_id=target.id,
                    symbol=target.symbol,
                    mode=target.mode,
                    opening_tf=target.opening_timeframe,
                    closing_tf=target.closing_timeframe,
                    entry_rsi=target.entry_rsi,
                    entry_price=target.entry_price,
                    entry_obi=target.entry_obi,
                    bid_notional_usdt=target.entry_bid_notional,
                    ask_notional_usdt=target.entry_ask_notional,
                    spread_bps=target.entry_spread_bps,
                    exit_price=exit_price,
                    exit_rsi=closed_rec.exit_rsi,
                    pnl_usdt=closed_rec.realized_pnl_usdt,
                    pnl_pct=closed_rec.realized_pnl_pct,
                    note=reason,
                )

            remaining = len([p for p in self.state.open_positions if p.mode == target.mode])
            tg_html = self.telegram.format_position_closed(
                mode=target.mode,
                symbol=target.symbol,
                entry_price=target.entry_price,
                exit_price=exit_price,
                opening_tf=target.opening_timeframe,
                closing_tf=target.closing_timeframe,
                exit_rsi=closed_rec.exit_rsi,
                pnl_usdt=closed_rec.realized_pnl_usdt,
                pnl_pct=closed_rec.realized_pnl_pct,
                reason=reason,
                active_slots=remaining,
                max_slots=cfg.max_open_trades,
            )
            sign = "+" if closed_rec.realized_pnl_usdt >= 0 else ""
            await self._record_alert(
                "close",
                f"SHORT Closed: {target.symbol} ({sign}{closed_rec.realized_pnl_usdt:.2f} USDT)",
                (
                    f"Closed {target.symbol} @ {exit_price:g} USDT | "
                    f"PnL: {sign}{closed_rec.realized_pnl_usdt:.2f} USDT ({sign}{closed_rec.realized_pnl_pct:.2f}%) | "
                    f"Reason: {reason}"
                ),
                telegram_html=tg_html,
            )
            return True, f"Closed {target.symbol} ({sign}{closed_rec.realized_pnl_usdt:.2f} USDT)"

    async def update_position_closing_timeframe(
        self, position_id: str, new_closing_tf: str
    ) -> tuple[bool, str]:
        if new_closing_tf not in CLOSING_TIMEFRAMES:
            return False, f"Unsupported closing timeframe: {new_closing_tf}"

        pos = next((p for p in self.state.open_positions if p.id == position_id), None)
        if pos is None:
            return False, "Position not found."

        concrete_tf = (
            pos.opening_timeframe if new_closing_tf == "same" else new_closing_tf
        )
        pos.closing_timeframe = concrete_tf
        save_state(self.state)
        # Immediately refresh RSI on the newly selected closing timeframe
        await self.monitor_open_positions()
        return (
            True,
            f"Updated {pos.symbol} closing timeframe to {concrete_tf.upper()} (closes when RSI ≤ {self.config.exit_rsi_threshold:.0f}).",
        )

    async def simulate_paper_test_trade(
        self, symbol: Optional[str] = None
    ) -> tuple[bool, str]:
        """Open a Paper test short on the highest-RSI coin so user can test alerts & UI flow."""
        if self.config.mode != "paper":
            return False, "Switch to Paper mode to run a simulated test signal."

        if not self.scanner_rows:
            await self.run_market_scan(execute_entries=False)
        if not self.scanner_rows:
            return False, "No market symbols loaded yet."

        row = None
        if symbol:
            row = next((r for r in self.scanner_rows if r["symbol"] == symbol.upper()), None)
        if row is None:
            open_syms = {p.symbol for p in self.state.open_positions if p.mode == "paper"}
            row = next(
                (r for r in self.scanner_rows if r["symbol"] not in open_syms),
                self.scanner_rows[0],
            )

        # Ensure simulated entry RSI is > 60 if actual RSI is < 60 so it doesn't self-close on tick 1
        actual_rsi = row["max_active_rsi"] or 75.0
        test_entry_rsi = max(actual_rsi, 91.25)
        return await self.try_open_short(
            symbol=row["symbol"],
            opening_tf=row["max_active_tf"],
            trigger_rsi=test_entry_rsi,
            reference_price=row["price"],
            is_simulated_signal=True,
        )

    async def reset_paper_account(self, new_balance: Optional[float] = None) -> None:
        async with self._trade_lock:
            bal = (
                float(new_balance)
                if new_balance is not None and new_balance > 0
                else self.config.paper_starting_balance
            )
            self.config.paper_starting_balance = bal
            save_config(self.config)
            self.state.paper_balance_usdt = bal
            self.state.open_positions = [
                p for p in self.state.open_positions if p.mode != "paper"
            ]
            self.state.closed_trades = [
                t for t in self.state.closed_trades if t.mode != "paper"
            ]
            self.state.awaiting_rsi_reset.clear()
            self.state.last_closed_epoch.clear()
            save_state(self.state)
            await self._record_alert(
                "info",
                "Paper Account Reset",
                f"Paper wallet balance reset to {bal:.2f} USDT with 0 open trades.",
            )
