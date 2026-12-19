"""Simple terminal Paper Trader & Live L2 Order Book Imbalance (OBI) Tracker.

No web server or API keys required. Scans Binance Futures in Paper Mode, shows the
hottest RSI coins + their live Order Book Imbalance in your terminal, and logs every
RSI > 90 entry and RSI <= 60 exit to reports/live_obi_signals.csv for Excel analysis.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone

from bot.config import save_config
from bot.engine import TradingEngine
from bot.obi_logger import OBI_LOG_PATH


async def _run(args: argparse.Namespace) -> None:
    engine = TradingEngine()
    engine.config.mode = "paper"
    engine.config.running = True
    engine.config.opening_timeframes = [args.open_tf]
    engine.config.closing_timeframe = args.close_tf
    engine.config.entry_rsi_threshold = args.entry_rsi
    engine.config.exit_rsi_threshold = args.exit_rsi
    engine.config.max_open_trades = args.max_trades
    engine.config.obi_filter_enabled = args.filter_obi
    engine.config.obi_max_entry_threshold = args.max_obi
    engine.config.obi_depth_levels = args.depth
    engine.config.telegram_enabled = False
    save_config(engine.config)

    print("=" * 72)
    print("  RSI(14) + Live Order Book Imbalance (OBI) Paper Tracker (CLI)")
    print("=" * 72)
    print(f"  Mode:        PAPER (no real money, no API key needed)")
    print(f"  Strategy:    Short on {args.open_tf.upper()} RSI > {args.entry_rsi:g} -> Close on {args.close_tf.upper()} RSI <= {args.exit_rsi:g}")
    print(f"  OBI Filter:  {'ENABLED (OBI <= ' + f'{args.max_obi:+.2f})' if args.filter_obi else 'OBSERVE ONLY (logs all RSI signals + live OBI)'}")
    print(f"  CSV Log:     {OBI_LOG_PATH}")
    print("  Press CTRL+C anytime to stop.\n")

    try:
        while True:
            now_s = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
            rows = await engine.run_market_scan(execute_entries=True)
            await engine.monitor_open_positions()

            acct = await engine.get_account_summary()
            open_pos = [p for p in engine.state.open_positions if p.mode == "paper"]

            print(
                f"[{now_s}] Scanned {len(rows)} coins | Paper Equity: ${acct['equity_usdt']:.2f} "
                f"| Open Trades: {len(open_pos)}/{engine.config.max_open_trades}"
            )

            # Show top 5 hottest RSI coins with live L2 OBI
            top5 = rows[:5]
            if top5:
                print("  Top 5 Hottest Coins:")
                for r in top5:
                    ob = await engine.binance.fetch_order_book_imbalance(
                        r["symbol"], limit=args.depth, mode="paper"
                    )
                    obi_str = f"{ob['obi']:+.3f}" if ob else "  N/A "
                    side_hint = (
                        "SELLERS" if (ob and ob["obi"] <= -0.10)
                        else ("BUYERS " if (ob and ob["obi"] >= 0.10) else "NEUTRAL")
                    )
                    print(
                        f"    {r['symbol']:12s} | Price {r['price']:<10g} | "
                        f"{args.open_tf.upper()} RSI {r['max_active_rsi']:5.2f} | "
                        f"Live OBI {obi_str} ({side_hint})"
                    )

            if open_pos:
                print("  Open Paper Shorts:")
                for p in open_pos:
                    obi_s = f"{p.entry_obi:+.3f}" if p.entry_obi is not None else "N/A"
                    print(
                        f"    {p.symbol:12s} | Entry {p.entry_price:g} -> Now {p.current_price:g} | "
                        f"Entry OBI {obi_s} | PnL {p.unrealized_pnl_usdt:+.2f} USDT ({p.unrealized_pnl_pct:+.2f}%)"
                    )

            print("")
            await asyncio.sleep(max(15, args.interval))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopped cleanly. Run 'python report.py' to see your OBI summary.")
    finally:
        await engine.binance.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Paper Mode RSI + Order Book Imbalance tracker.")
    parser.add_argument("--open-tf", default="4h", help="Opening timeframe (4h or 1d)")
    parser.add_argument("--close-tf", default="4h", help="Closing timeframe (15m, 1h, 4h, 1d)")
    parser.add_argument("--entry-rsi", type=float, default=90.0, help="Entry RSI threshold (default 90)")
    parser.add_argument("--exit-rsi", type=float, default=60.0, help="Exit RSI threshold (default 60)")
    parser.add_argument("--max-trades", type=int, default=2, help="Max open trades (default 2)")
    parser.add_argument("--filter-obi", action="store_true", help="Only enter when OBI <= --max-obi")
    parser.add_argument("--max-obi", type=float, default=-0.10, help="Max OBI threshold when --filter-obi is on")
    parser.add_argument("--depth", type=int, default=20, help="Order book depth levels (default 20)")
    parser.add_argument("--interval", type=int, default=60, help="Scan interval in seconds (default 60)")
    args = parser.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
