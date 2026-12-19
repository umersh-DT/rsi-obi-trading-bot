"""Standalone CLI runner for backtesting RSI(14) Short-Only + Order Flow Imbalance (OFI)."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

from bot.backtester import load_backtest_universe, run_backtest
from bot.binance_client import BinanceFuturesClient


def _print_summary(label: str, res: dict[str, Any]) -> None:
    print(f"\n=== {label} ===")
    if "error" in res and not res.get("equity_curve"):
        print(f"ERROR: {res['error']}")
        return

    print(f"Window:        {res['window_start']} -> {res['window_end']} UTC")
    print(
        f"Config:        Open {res['opening_timeframe'].upper()} | Close {res['closing_timeframe'].upper()} "
        f"| Coins: {res['symbols_scanned']} | Bars: {res.get('lookback_bars', 500)}"
    )
    if res.get("use_imbalance_filter"):
        print(
            f"OFI Filter:    max_entry_imbalance <= {res['max_entry_imbalance']:+.2f} "
            f"(filtered out {res.get('filtered_by_imbalance', 0)} RSI signals)"
        )
    print(
        f"Capital:       ${res['initial_capital_usdt']:.2f} -> ${res['final_equity_usdt']:.2f} "
        f"({res['net_pnl_usdt']:+.2f} USDT / {res['net_return_pct']:+.2f}%)"
    )
    print(
        f"Trades:        {res['total_closed_trades']} closed ({res['wins']}W / {res['losses']}L, "
        f"Win Rate {res['win_rate_pct']:.1f}%) | Open at end: {res['open_at_end_count']}"
    )
    print(
        f"Risk/Reward:   Profit Factor {res['profit_factor']:.2f} | Max Drawdown {res['max_drawdown_pct']:.2f}%"
    )
    if res.get("trades"):
        print("\nRecent / Sample Closed Trades (up to 10):")
        for tr in res["trades"][:10]:
            ofi_s = f"{tr.get('entry_imbalance', 0.0):+.2f}"
            print(
                f"  {tr['opened_at']} -> {tr['closed_at']} | {tr['symbol']:12s} | "
                f"RSI {tr['entry_rsi']:5.1f}->{tr['exit_rsi']:5.1f} | OFI {ofi_s} | "
                f"PnL {tr['pnl_usdt']:+7.2f} USDT ({tr['pnl_pct']:+6.2f}%)"
            )


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Run historical RSI(14) + OFI Short backtest.")
    parser.add_argument("--open-tf", default="4h")
    parser.add_argument("--close-tf", default="4h")
    parser.add_argument("--entry-rsi", type=float, default=90.0)
    parser.add_argument("--exit-rsi", type=float, default=60.0)
    parser.add_argument("--capital", type=float, default=500.0)
    parser.add_argument("--pct", type=float, default=10.0)
    parser.add_argument("--max-trades", type=int, default=2)
    parser.add_argument("--max-coins", type=int, default=30)
    parser.add_argument("--bars", type=int, default=1000)
    parser.add_argument("--symbols", default="")
    parser.add_argument("--use-imbalance", action="store_true")
    parser.add_argument("--max-imbalance", type=float, default=0.0)
    parser.add_argument("--sl-pct", type=float, default=0.0, help="Stop-loss percent (0 = disabled)")
    parser.add_argument(
        "--compare",
        action="store_true",
        help="Compare baseline RSI-only vs. OFI thresholds & stop-loss side-by-side.",
    )
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    custom_symbols = (
        [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if args.symbols.strip()
        else None
    )

    client = BinanceFuturesClient()
    try:
        if args.compare:
            preloaded = await load_backtest_universe(
                client,
                opening_timeframe=args.open_tf,
                closing_timeframe=args.close_tf,
                max_coins=args.max_coins,
                custom_symbols=custom_symbols,
                mode="paper",
                lookback_bars=args.bars,
            )
            configs: list[tuple[str, bool, float, float]] = [
                ("Baseline (RSI only)", False, 1.0, args.sl_pct),
                ("OFI <=  0.00", True, 0.00, args.sl_pct),
                ("OFI <= -0.01", True, -0.01, args.sl_pct),
                ("OFI <= -0.02", True, -0.02, args.sl_pct),
                ("OFI <= -0.03", True, -0.03, args.sl_pct),
                ("OFI <= -0.05", True, -0.05, args.sl_pct),
                ("RSI only + SL 20%", False, 1.0, 20.0),
                ("OFI <=  0.00 + SL 20%", True, 0.00, 20.0),
                ("OFI <= -0.02 + SL 20%", True, -0.02, 20.0),
            ]
            rows: list[tuple[str, dict[str, Any]]] = []
            for label, use_ofi, max_ofi, sl_pct in configs:
                res = await run_backtest(
                    client,
                    opening_timeframe=args.open_tf,
                    closing_timeframe=args.close_tf,
                    entry_rsi=args.entry_rsi,
                    exit_rsi=args.exit_rsi,
                    initial_capital=args.capital,
                    capital_pct_per_trade=args.pct,
                    max_open_trades=args.max_trades,
                    max_coins=args.max_coins,
                    custom_symbols=custom_symbols,
                    mode="paper",
                    lookback_bars=args.bars,
                    use_imbalance_filter=use_ofi,
                    max_entry_imbalance=max_ofi,
                    stop_loss_pct=sl_pct,
                    preloaded_data=preloaded,
                )
                rows.append((label, res))

            print(
                f"\n=== COMPARISON: RSI({args.entry_rsi:.0f}->{args.exit_rsi:.0f}) "
                f"{args.open_tf.upper()}/{args.close_tf.upper()} | {args.bars} bars | {args.max_coins} coins ==="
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
            _print_summary(rows[0][0], rows[0][1])
            return

        res = await run_backtest(
            client,
            opening_timeframe=args.open_tf,
            closing_timeframe=args.close_tf,
            entry_rsi=args.entry_rsi,
            exit_rsi=args.exit_rsi,
            initial_capital=args.capital,
            capital_pct_per_trade=args.pct,
            max_open_trades=args.max_trades,
            max_coins=args.max_coins,
            custom_symbols=custom_symbols,
            mode="paper",
            lookback_bars=args.bars,
            use_imbalance_filter=args.use_imbalance,
            max_entry_imbalance=args.max_imbalance,
            stop_loss_pct=args.sl_pct,
        )
        _print_summary(
            f"RSI({args.entry_rsi:.0f}->{args.exit_rsi:.0f}) {args.open_tf.upper()}/{args.close_tf.upper()}",
            res,
        )
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2)
            print(f"\nSaved full JSON report to {args.json_out}")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(_main())
