"""Multi-coin, multi-timeframe intrabar historical backtester for RSI(14) > 90 Short strategy."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from bot.binance_client import BinanceFuturesClient, KlineBar
from bot.config import DEFAULT_EXCLUDED_STABLECOINS, SUPPORTED_TIMEFRAMES
from bot.indicators import compute_rsi_and_target_series

TAKER_FEE = 0.0005  # 0.05% per side on Binance USDⓈ-M Futures


def _ms_to_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M"
    )


@dataclass
class _SimOpenTrade:
    symbol: str
    entry_time_ms: int
    entry_price: float
    quantity: float
    margin_usdt: float
    entry_fee: float
    opening_tf: str
    closing_tf: str
    entry_rsi: float
    entry_imbalance: float = 0.0
    side: str = "SHORT"


async def _fetch_extended_klines(
    client: BinanceFuturesClient,
    symbol: str,
    interval: str,
    target_bars: int = 1000,
    mode: str = "paper",
) -> list[KlineBar]:
    return await client.fetch_klines_paginated(
        symbol=symbol,
        interval=interval,
        target_bars=max(250, min(3000, int(target_bars))),
        mode=mode,
    )


async def load_backtest_universe(
    binance: BinanceFuturesClient,
    *,
    opening_timeframe: str = "4h",
    closing_timeframe: str = "4h",
    max_coins: int = 25,
    custom_symbols: Optional[list[str]] = None,
    mode: str = "paper",
    lookback_bars: int = 1000,
) -> list[tuple[str, list[KlineBar], list[KlineBar]]]:
    """Fetch historical klines once so multiple strategy variants can be compared with zero extra API calls."""
    open_tf = opening_timeframe if opening_timeframe in SUPPORTED_TIMEFRAMES else "4h"
    close_tf = (
        open_tf
        if closing_timeframe == "same"
        else (closing_timeframe if closing_timeframe in SUPPORTED_TIMEFRAMES else open_tf)
    )

    if custom_symbols:
        symbols = [s.strip().upper() for s in custom_symbols if s.strip()][:40]
    else:
        excluded = set(DEFAULT_EXCLUDED_STABLECOINS)
        tickers = await binance.fetch_active_usdt_tickers(
            mode=mode, min_quote_volume=5_000_000.0, excluded_symbols=excluded
        )
        symbols = [t["symbol"] for t in tickers[: max(5, min(50, max_coins))]]

    sem = asyncio.Semaphore(8)

    async def load_symbol_data(
        sym: str,
    ) -> Optional[tuple[str, list[KlineBar], list[KlineBar]]]:
        async with sem:
            try:
                obars = await _fetch_extended_klines(
                    binance, sym, open_tf, target_bars=lookback_bars, mode=mode
                )
                if len(obars) < 60:
                    return None
                if close_tf == open_tf:
                    cbars = obars
                else:
                    cbars = await _fetch_extended_klines(
                        binance, sym, close_tf, target_bars=lookback_bars, mode=mode
                    )
                    if len(cbars) < 60:
                        return None
                return sym, obars, cbars
            except Exception:
                return None

    loaded = await asyncio.gather(*(load_symbol_data(s) for s in symbols))
    return [item for item in loaded if item is not None]


async def run_backtest(
    binance: BinanceFuturesClient,
    *,
    opening_timeframe: str = "4h",
    closing_timeframe: str = "4h",
    entry_rsi: float = 90.0,
    exit_rsi: float = 60.0,
    initial_capital: float = 500.0,
    capital_pct_per_trade: float = 10.0,
    max_open_trades: int = 2,
    rsi_period: int = 14,
    intrabar_trigger: bool = True,
    max_coins: int = 25,
    custom_symbols: Optional[list[str]] = None,
    mode: str = "paper",
    lookback_bars: int = 1000,
    use_imbalance_filter: bool = False,
    max_entry_imbalance: float = 0.0,
    stop_loss_pct: float = 0.0,
    side: str = "SHORT",
    long_entry_rsi: float = 25.0,
    long_exit_rsi: float = 55.0,
    min_long_imbalance: float = 0.05,
    preloaded_data: Optional[list[tuple[str, list[KlineBar], list[KlineBar]]]] = None,
) -> dict[str, Any]:
    """Simulate portfolio RSI(14) Short / Long / Both strategy across historical Binance candles."""
    side_mode = side.upper().strip()
    if side_mode not in ("SHORT", "LONG", "BOTH"):
        side_mode = "SHORT"
    allow_short = side_mode in ("SHORT", "BOTH")
    allow_long = side_mode in ("LONG", "BOTH")
    open_tf = opening_timeframe if opening_timeframe in SUPPORTED_TIMEFRAMES else "4h"
    close_tf = (
        open_tf
        if closing_timeframe == "same"
        else (closing_timeframe if closing_timeframe in SUPPORTED_TIMEFRAMES else open_tf)
    )

    if preloaded_data is not None:
        valid_data = preloaded_data
    else:
        valid_data = await load_backtest_universe(
            binance,
            opening_timeframe=open_tf,
            closing_timeframe=close_tf,
            max_coins=max_coins,
            custom_symbols=custom_symbols,
            mode=mode,
            lookback_bars=lookback_bars,
        )
    if not valid_data:
        return {
            "error": "Could not load historical klines from Binance.",
            "trades": [],
            "equity_curve": [],
        }

    # Build chronological event stream of entry opportunities and closing series per symbol
    warmup = max(50, rsi_period * 3)
    closing_map: dict[
        str,
        tuple[
            list[KlineBar],
            list[Optional[float]],
            list[Optional[float]],
            list[Optional[float]],
        ],
    ] = {}
    entry_events: list[dict[str, Any]] = []

    window_start_ms: Optional[int] = None
    window_end_ms: Optional[int] = None
    filtered_by_imbalance = 0

    for sym, obars, cbars in valid_data:
        c_closes = [b.close for b in cbars]
        c_rsis, c_target_short_exit = compute_rsi_and_target_series(
            c_closes, exit_rsi, period=rsi_period
        )
        _, c_target_long_exit = compute_rsi_and_target_series(
            c_closes, long_exit_rsi, period=rsi_period
        )
        closing_map[sym] = (cbars, c_rsis, c_target_short_exit, c_target_long_exit)

        min_close_covered_ms = cbars[warmup].open_time
        if window_start_ms is None or min_close_covered_ms > window_start_ms:
            window_start_ms = min_close_covered_ms
        if window_end_ms is None or cbars[-1].close_time > window_end_ms:
            window_end_ms = cbars[-1].close_time

        o_closes = [b.close for b in obars]
        o_rsis, o_target_short = compute_rsi_and_target_series(
            o_closes, entry_rsi, period=rsi_period
        )
        _, o_target_long = compute_rsi_and_target_series(
            o_closes, long_entry_rsi, period=rsi_period
        )

        in_overbought_wave = False
        in_oversold_wave = False
        for idx in range(warmup, len(obars)):
            bar = obars[idx]
            if bar.close_time < min_close_covered_ms:
                continue

            close_rsi = o_rsis[idx]
            bar_ofi = round(bar.taker_imbalance, 4)

            if allow_short:
                p90 = o_target_short[idx]
                triggered = False
                fill_price = bar.close
                trig_rsi = close_rsi or 0.0
                trig_time_ms = bar.close_time

                if intrabar_trigger and p90 is not None and bar.high > p90:
                    triggered = True
                    fill_price = max(bar.open, p90 * 1.0005)
                    trig_rsi = max(entry_rsi + 0.15, close_rsi or (entry_rsi + 0.15))
                    trig_time_ms = (bar.open_time + bar.close_time) // 2
                elif close_rsi is not None and close_rsi > entry_rsi:
                    triggered = True
                    fill_price = bar.close
                    trig_rsi = close_rsi
                    trig_time_ms = bar.close_time

                if triggered and not in_overbought_wave:
                    if use_imbalance_filter and bar_ofi > max_entry_imbalance:
                        filtered_by_imbalance += 1
                    else:
                        entry_events.append(
                            {
                                "time_ms": trig_time_ms,
                                "symbol": sym,
                                "side": "SHORT",
                                "price": fill_price,
                                "rsi": round(trig_rsi, 2),
                                "imbalance": bar_ofi,
                            }
                        )
                        in_overbought_wave = True
                elif (close_rsi is not None and close_rsi < entry_rsi) and not triggered:
                    in_overbought_wave = False

            if allow_long:
                p25 = o_target_long[idx]
                triggered_l = False
                fill_price_l = bar.close
                trig_rsi_l = close_rsi or 100.0
                trig_time_ms_l = bar.close_time

                if intrabar_trigger and p25 is not None and bar.low < p25:
                    triggered_l = True
                    fill_price_l = min(bar.open, p25) if bar.open < p25 else p25 * 1.0005
                    trig_rsi_l = min(long_entry_rsi - 0.15, close_rsi or (long_entry_rsi - 0.15))
                    trig_time_ms_l = (bar.open_time + bar.close_time) // 2
                elif close_rsi is not None and close_rsi < long_entry_rsi:
                    triggered_l = True
                    fill_price_l = bar.close
                    trig_rsi_l = close_rsi
                    trig_time_ms_l = bar.close_time

                if triggered_l and not in_oversold_wave:
                    if use_imbalance_filter and bar_ofi < min_long_imbalance:
                        filtered_by_imbalance += 1
                    else:
                        entry_events.append(
                            {
                                "time_ms": trig_time_ms_l,
                                "symbol": sym,
                                "side": "LONG",
                                "price": fill_price_l,
                                "rsi": round(trig_rsi_l, 2),
                                "imbalance": bar_ofi,
                            }
                        )
                        in_oversold_wave = True
                elif (close_rsi is not None and close_rsi > long_entry_rsi) and not triggered_l:
                    in_oversold_wave = False

    entry_events.sort(key=lambda e: (e["time_ms"], -abs(e["rsi"] - 50.0)))

    # Simulate portfolio chronologically with max_open_trades (2) & 10% capital per trade
    wallet = float(initial_capital)
    peak_wallet = wallet
    max_drawdown_pct = 0.0
    active_trades: list[_SimOpenTrade] = []
    closed_trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []

    if window_start_ms:
        equity_curve.append(
            {"time": _ms_to_utc(window_start_ms), "equity": round(wallet, 2)}
        )

    def resolve_exits_up_to(cutoff_ms: int) -> None:
        nonlocal wallet, peak_wallet, max_drawdown_pct, active_trades
        # Check each open trade on its closing_timeframe candles up to cutoff_ms
        exits_to_apply: list[tuple[int, _SimOpenTrade, float, float, str]] = []
        still_open: list[_SimOpenTrade] = []

        for tr in active_trades:
            cbars, c_rsis, c_t_short_exit, c_t_long_exit = closing_map[tr.symbol]
            exited = False
            for idx, cbar in enumerate(cbars):
                if cbar.open_time <= tr.entry_time_ms:
                    continue
                if cbar.open_time > cutoff_ms:
                    break

                crsi = c_rsis[idx]
                if tr.side == "LONG":
                    p_ex = c_t_long_exit[idx]
                    if stop_loss_pct > 0.0:
                        sl_price = tr.entry_price * (1.0 - stop_loss_pct / 100.0)
                        if cbar.low <= sl_price:
                            exit_p = min(cbar.open, sl_price)
                            exit_t = min(cutoff_ms, (cbar.open_time + cbar.close_time) // 2)
                            exits_to_apply.append(
                                (
                                    exit_t,
                                    tr,
                                    exit_p,
                                    crsi if crsi is not None else tr.entry_rsi,
                                    f"Stop-Loss hit (-{stop_loss_pct:.1f}%)",
                                )
                            )
                            exited = True
                            break
                    if intrabar_trigger and p_ex is not None and cbar.high >= p_ex:
                        exit_p = max(cbar.open, p_ex)
                        exit_t = min(cutoff_ms, (cbar.open_time + cbar.close_time) // 2)
                        exits_to_apply.append(
                            (
                                exit_t,
                                tr,
                                exit_p,
                                max(long_exit_rsi, crsi or long_exit_rsi),
                                f"{tr.closing_tf.upper()} RSI touched ≥ {long_exit_rsi:.0f}",
                            )
                        )
                        exited = True
                        break
                    elif crsi is not None and crsi >= long_exit_rsi and cbar.close_time <= cutoff_ms:
                        exits_to_apply.append(
                            (
                                cbar.close_time,
                                tr,
                                cbar.close,
                                crsi,
                                f"{tr.closing_tf.upper()} RSI closed {crsi:.2f} ≥ {long_exit_rsi:.0f}",
                            )
                        )
                        exited = True
                        break
                else:
                    p60 = c_t_short_exit[idx]
                    if stop_loss_pct > 0.0:
                        sl_price = tr.entry_price * (1.0 + stop_loss_pct / 100.0)
                        if cbar.high >= sl_price:
                            exit_p = max(cbar.open, sl_price)
                            exit_t = min(cutoff_ms, (cbar.open_time + cbar.close_time) // 2)
                            exits_to_apply.append(
                                (
                                    exit_t,
                                    tr,
                                    exit_p,
                                    crsi if crsi is not None else tr.entry_rsi,
                                    f"Stop-Loss hit (+{stop_loss_pct:.1f}%)",
                                )
                            )
                            exited = True
                            break

                    if intrabar_trigger and p60 is not None and cbar.low <= p60:
                        exit_p = min(cbar.open, p60)
                        exit_t = min(cutoff_ms, (cbar.open_time + cbar.close_time) // 2)
                        exits_to_apply.append(
                            (
                                exit_t,
                                tr,
                                exit_p,
                                min(exit_rsi, crsi or exit_rsi),
                                f"{tr.closing_tf.upper()} RSI touched ≤ {exit_rsi:.0f}",
                            )
                        )
                        exited = True
                        break
                    elif crsi is not None and crsi <= exit_rsi and cbar.close_time <= cutoff_ms:
                        exits_to_apply.append(
                            (
                                cbar.close_time,
                                tr,
                                cbar.close,
                                crsi,
                                f"{tr.closing_tf.upper()} RSI closed {crsi:.2f} ≤ {exit_rsi:.0f}",
                            )
                        )
                        exited = True
                        break

            if not exited:
                still_open.append(tr)

        exits_to_apply.sort(key=lambda item: item[0])
        for exit_t, tr, exit_p, ex_rsi, reason in exits_to_apply:
            gross_pnl = (
                (exit_p - tr.entry_price) * tr.quantity
                if tr.side == "LONG"
                else (tr.entry_price - exit_p) * tr.quantity
            )
            exit_fee = (exit_p * tr.quantity) * TAKER_FEE
            net_pnl = gross_pnl - tr.entry_fee - exit_fee
            pnl_pct = (net_pnl / tr.margin_usdt) * 100.0 if tr.margin_usdt > 0 else 0.0
            wallet += gross_pnl - exit_fee
            if wallet > peak_wallet:
                peak_wallet = wallet
            dd = ((peak_wallet - wallet) / peak_wallet) * 100.0 if peak_wallet > 0 else 0.0
            if dd > max_drawdown_pct:
                max_drawdown_pct = dd

            closed_trades.append(
                {
                    "symbol": tr.symbol,
                    "side": tr.side,
                    "opening_tf": tr.opening_tf,
                    "closing_tf": tr.closing_tf,
                    "opened_at": _ms_to_utc(tr.entry_time_ms),
                    "closed_at": _ms_to_utc(exit_t),
                    "entry_price": tr.entry_price,
                    "exit_price": exit_p,
                    "margin_usdt": round(tr.margin_usdt, 2),
                    "entry_rsi": tr.entry_rsi,
                    "entry_imbalance": tr.entry_imbalance,
                    "exit_rsi": round(ex_rsi, 2),
                    "pnl_usdt": round(net_pnl, 2),
                    "pnl_pct": round(pnl_pct, 2),
                    "reason": reason,
                }
            )
            equity_curve.append({"time": _ms_to_utc(exit_t), "equity": round(wallet, 2)})

        active_trades = still_open

    for ev in entry_events:
        t_ms = ev["time_ms"]
        resolve_exits_up_to(t_ms)

        if len(active_trades) >= max_open_trades:
            continue
        if any(tr.symbol == ev["symbol"] for tr in active_trades):
            continue

        used_margin = sum(tr.margin_usdt for tr in active_trades)
        avail = wallet - used_margin
        margin = wallet * (capital_pct_per_trade / 100.0)
        if margin <= 5.0 or margin > avail * 0.98:
            continue

        qty = margin / ev["price"]
        entry_fee = margin * TAKER_FEE
        wallet -= entry_fee

        active_trades.append(
            _SimOpenTrade(
                symbol=ev["symbol"],
                entry_time_ms=t_ms,
                entry_price=ev["price"],
                quantity=qty,
                margin_usdt=margin,
                entry_fee=entry_fee,
                opening_tf=open_tf,
                closing_tf=close_tf,
                entry_rsi=ev["rsi"],
                entry_imbalance=ev.get("imbalance", 0.0),
                side=ev.get("side", "SHORT"),
            )
        )

    # Resolve any remaining exits up to the end of available data
    if window_end_ms:
        resolve_exits_up_to(window_end_ms + 1)

    # Mark-to-market any trades still open at the very end of the dataset
    open_at_end: list[dict[str, Any]] = []
    unrealized_end = 0.0
    for tr in active_trades:
        cbars, c_rsis, _, _ = closing_map[tr.symbol]
        last_p = cbars[-1].close
        last_rsi = c_rsis[-1]
        raw_upnl = (
            (last_p - tr.entry_price) * tr.quantity
            if tr.side == "LONG"
            else (tr.entry_price - last_p) * tr.quantity
        )
        upnl = raw_upnl - (last_p * tr.quantity * TAKER_FEE)
        unrealized_end += upnl
        open_at_end.append(
            {
                "symbol": tr.symbol,
                "opened_at": _ms_to_utc(tr.entry_time_ms),
                "entry_price": tr.entry_price,
                "current_price": last_p,
                "entry_rsi": tr.entry_rsi,
                "current_closing_rsi": round(last_rsi, 2) if last_rsi is not None else None,
                "unrealized_pnl_usdt": round(upnl, 2),
            }
        )

    final_equity = wallet + unrealized_end
    if window_end_ms:
        equity_curve.append(
            {"time": _ms_to_utc(window_end_ms), "equity": round(final_equity, 2)}
        )

    wins = [t for t in closed_trades if t["pnl_usdt"] > 0]
    losses = [t for t in closed_trades if t["pnl_usdt"] <= 0]
    gross_profit = sum(t["pnl_usdt"] for t in wins)
    gross_loss = abs(sum(t["pnl_usdt"] for t in losses))
    profit_factor = (
        round(gross_profit / gross_loss, 2)
        if gross_loss > 0
        else (99.9 if gross_profit > 0 else 0.0)
    )
    win_rate = (len(wins) / len(closed_trades) * 100.0) if closed_trades else 0.0
    net_return_usdt = final_equity - initial_capital
    net_return_pct = (net_return_usdt / initial_capital * 100.0) if initial_capital > 0 else 0.0

    return {
        "symbols_scanned": len(valid_data),
        "side": side_mode,
        "lookback_bars": lookback_bars,
        "use_imbalance_filter": use_imbalance_filter,
        "max_entry_imbalance": max_entry_imbalance,
        "filtered_by_imbalance": filtered_by_imbalance,
        "stop_loss_pct": stop_loss_pct,
        "opening_timeframe": open_tf,
        "closing_timeframe": close_tf,
        "window_start": _ms_to_utc(window_start_ms) if window_start_ms else "",
        "window_end": _ms_to_utc(window_end_ms) if window_end_ms else "",
        "initial_capital_usdt": round(initial_capital, 2),
        "final_equity_usdt": round(final_equity, 2),
        "net_pnl_usdt": round(net_return_usdt, 2),
        "net_return_pct": round(net_return_pct, 2),
        "total_closed_trades": len(closed_trades),
        "open_at_end_count": len(open_at_end),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": profit_factor,
        "max_drawdown_pct": round(max_drawdown_pct, 2),
        "trades": list(reversed(closed_trades)),
        "open_at_end": open_at_end,
        "equity_curve": equity_curve,
    }
