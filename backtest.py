"""Clean CLI Backtester: compares RSI(14) Short vs. Order Flow Imbalance (OFI) and exports Excel CSVs."""

from __future__ import annotations

import argparse
import asyncio
import csv
from pathlib import Path
from typing import Any

from bot.backtester import load_backtest_universe, run_backtest
from bot.binance_client import BinanceFuturesClient

REPORTS_DIR = Path(__file__).resolve().parent / "reports"


def _save_comparison_csv(rows: list[tuple[str, dict[str, Any]]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "variant",
        "window_start",
        "window_end",
        "coins_scanned",
        "closed_trades",
        "skipped_by_ofi",
        "wins",
        "losses",
        "win_rate_pct",
        "initial_capital_usdt",
        "final_equity_usdt",
        "net_pnl_usdt",
        "net_return_pct",
        "profit_factor",
        "max_drawdown_pct",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for label, r in rows:
            w.writerow(
                [
                    label,
                    r.get("window_start", ""),
                    r.get("window_end", ""),
                    r.get("symbols_scanned", 0),
                    r.get("total_closed_trades", 0),
                    r.get("filtered_by_imbalance", 0),
                    r.get("wins", 0),
                    r.get("losses", 0),
                    r.get("win_rate_pct", 0.0),
                    r.get("initial_capital_usdt", 0.0),
                    r.get("final_equity_usdt", 0.0),
                    r.get("net_pnl_usdt", 0.0),
                    r.get("net_return_pct", 0.0),
                    r.get("profit_factor", 0.0),
                    r.get("max_drawdown_pct", 0.0),
                ]
            )


def _save_trades_csv(variant_label: str, trades: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "variant",
        "side",
        "symbol",
        "opened_at_utc",
        "closed_at_utc",
        "opening_tf",
        "closing_tf",
        "entry_price",
        "exit_price",
        "entry_rsi",
        "entry_ofi",
        "exit_rsi",
        "margin_usdt",
        "pnl_usdt",
        "pnl_pct",
        "reason",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for tr in trades:
            w.writerow(
                [
                    variant_label,
                    tr.get("side", "SHORT"),
                    tr["symbol"],
                    tr["opened_at"],
                    tr["closed_at"],
                    tr["opening_tf"],
                    tr["closing_tf"],
                    tr["entry_price"],
                    tr["exit_price"],
                    tr["entry_rsi"],
                    tr.get("entry_imbalance", 0.0),
                    tr["exit_rsi"],
                    tr["margin_usdt"],
                    tr["pnl_usdt"],
                    tr["pnl_pct"],
                    tr["reason"],
                ]
            )


async def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Backtest RSI(14) Short strategy vs. Order Flow Imbalance (exports CSVs for Excel)."
    )
    parser.add_argument(
        "--side",
        default="short",
        choices=["short", "long", "both"],
        help="Strategy direction: short (RSI>90), long (RSI<25), or both",
    )
    parser.add_argument("--open-tf", default="4h", help="Opening timeframe (4h or 1d)")
    parser.add_argument("--close-tf", default="4h", help="Closing timeframe (15m, 1h, 4h, 1d)")
    parser.add_argument("--entry-rsi", type=float, default=90.0, help="Short entry RSI (default 90)")
    parser.add_argument("--exit-rsi", type=float, default=60.0, help="Short exit RSI (default 60)")
    parser.add_argument("--long-entry-rsi", type=float, default=25.0, help="Long entry RSI (default 25)")
    parser.add_argument("--long-exit-rsi", type=float, default=55.0, help="Long exit RSI (default 55)")
    parser.add_argument("--capital", type=float, default=500.0, help="Starting capital USDT")
    parser.add_argument("--pct", type=float, default=10.0, help="Capital percent per trade")
    parser.add_argument("--max-trades", type=int, default=2, help="Max concurrent open trades")
    parser.add_argument("--max-coins", type=int, default=30, help="Number of top coins to scan")
    parser.add_argument("--bars", type=int, default=1500, help="Historical candles per coin")
    parser.add_argument(
        "--wait-close",
        action="store_true",
        help="Strict zero-lookahead mode: only enter/exit on closed candles at bar.close",
    )
    parser.add_argument(
        "--symbols",
        default="",
        help="Optional comma-separated coins (e.g. BTCUSDT,ETHUSDT,SOLUSDT,AVAXUSDT,DOGEUSDT)",
    )
    args = parser.parse_args()

    custom_symbols = (
        [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if args.symbols.strip()
        else None
    )

    client = BinanceFuturesClient()
    try:
        print(
            f"Loading {args.bars} bars ({args.open_tf.upper()}/{args.close_tf.upper()}) "
            f"from Binance public API..."
        )
        preloaded = await load_backtest_universe(
            client,
            opening_timeframe=args.open_tf,
            closing_timeframe=args.close_tf,
            max_coins=args.max_coins,
            custom_symbols=custom_symbols,
            mode="paper",
            lookback_bars=args.bars,
        )
        if not preloaded:
            print("ERROR: Could not load historical data from Binance.")
            return

        side_upper = args.side.upper()
        if side_upper == "LONG":
            # (label, use_ofi, short_max_ofi, long_min_ofi, sl_pct)
            configs = [
                ("Baseline (RSI < 25)", False, 1.0, -1.0, 0.0),
                ("OFI >=  0.00", True, 0.00, 0.00, 0.0),
                ("OFI >= +0.02", True, -0.02, 0.02, 0.0),
                ("OFI >= +0.05", True, -0.05, 0.05, 0.0),
                ("OFI >= +0.10", True, -0.10, 0.10, 0.0),
                ("OFI >= +0.05 + SL 20%", True, -0.05, 0.05, 20.0),
            ]
        elif side_upper == "BOTH":
            configs = [
                ("Baseline (RSI only)", False, 1.0, -1.0, 0.0),
                ("OFI +/- 0.00", True, 0.00, 0.00, 0.0),
                ("OFI +/- 0.02", True, -0.02, 0.02, 0.0),
                ("OFI +/- 0.05", True, -0.05, 0.05, 0.0),
                ("OFI +/- 0.05 + SL 20%", True, -0.05, 0.05, 20.0),
            ]
        else:
            configs = [
                ("Baseline (RSI > 90)", False, 1.0, -1.0, 0.0),
                ("OFI <=  0.00", True, 0.00, 0.00, 0.0),
                ("OFI <= -0.02", True, -0.02, 0.02, 0.0),
                ("OFI <= -0.05", True, -0.05, 0.05, 0.0),
                ("RSI only + SL 20%", False, 1.0, -1.0, 20.0),
                ("OFI <=  0.00 + SL 20%", True, 0.00, 0.00, 20.0),
            ]

        rows: list[tuple[str, dict[str, Any]]] = []
        for label, use_ofi, max_s_ofi, min_l_ofi, sl_pct in configs:
            res = await run_backtest(
                client,
                opening_timeframe=args.open_tf,
                closing_timeframe=args.close_tf,
                entry_rsi=args.entry_rsi,
                exit_rsi=args.exit_rsi,
                long_entry_rsi=args.long_entry_rsi,
                long_exit_rsi=args.long_exit_rsi,
                initial_capital=args.capital,
                capital_pct_per_trade=args.pct,
                max_open_trades=args.max_trades,
                max_coins=args.max_coins,
                custom_symbols=custom_symbols,
                mode="paper",
                lookback_bars=args.bars,
                use_imbalance_filter=use_ofi,
                max_entry_imbalance=max_s_ofi,
                min_long_imbalance=min_l_ofi,
                stop_loss_pct=sl_pct,
                side=side_upper,
                intrabar_trigger=not args.wait_close,
                preloaded_data=preloaded,
            )
            rows.append((label, res))

        title_rule = (
            f"LONG RSI(<{args.long_entry_rsi:.0f}->={args.long_exit_rsi:.0f})"
            if side_upper == "LONG"
            else (
                f"BOTH Short(>{args.entry_rsi:.0f}->{args.exit_rsi:.0f}) & Long(<{args.long_entry_rsi:.0f}->{args.long_exit_rsi:.0f})"
                if side_upper == "BOTH"
                else f"SHORT RSI(>{args.entry_rsi:.0f}->{args.exit_rsi:.0f})"
            )
        )
        mode_tag = "CLOSE-ONLY (Zero Lookahead)" if args.wait_close else "INTRABAR"
        print(
            f"\n=== {title_rule} | {args.open_tf.upper()}/{args.close_tf.upper()} "
            f"| {mode_tag} | {len(preloaded)} coins | {args.bars} bars ==="
        )
        header = (
            f"{'Variant':22s} | {'Trades':6s} | {'Skipped':7s} | {'WinRate':7s} | "
            f"{'Net PnL':10s} | {'Return':8s} | {'PF':5s} | {'MaxDD':6s}"
        )
        print(header)
        print("-" * len(header))
        for label, r in rows:
            print(
                f"{label:22s} | {r['total_closed_trades']:6d} | "
                f"{r.get('filtered_by_imbalance', 0):7d} | {r['win_rate_pct']:6.1f}% | "
                f"{r['net_pnl_usdt']:+9.2f} | {r['net_return_pct']:+7.2f}% | "
                f"{r['profit_factor']:5.2f} | {r['max_drawdown_pct']:5.2f}%"
            )

        comp_csv = REPORTS_DIR / "backtest_comparison.csv"
        trades_csv = REPORTS_DIR / "backtest_trades.csv"
        _save_comparison_csv(rows, comp_csv)
        _save_trades_csv(rows[0][0], rows[0][1].get("trades", []), trades_csv)

        print(f"\nExcel-ready CSVs saved:")
        print(f"  1. {comp_csv}")
        print(f"  2. {trades_csv}")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(_main())
