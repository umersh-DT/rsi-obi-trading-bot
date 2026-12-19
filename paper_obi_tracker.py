"""Top Gainers & Top Losers Paper Bot:
- SHORT (Top Gainers): 4H RSI > 90 + OFI <= -0.02 -> Close RSI <= 60
- LONG  (Top Losers):  Bullish RSI Divergence (<= 25) + Green Reversal Candle + OFI >= +0.02 -> Close RSI >= 50

Defaults to balanced 5x Cross (4% margin = 20% exposure per trade, max 2 open).
Configurable via --leverage, --pct, and --sl-pct. No API keys required in Paper Mode.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from bot.binance_client import BinanceFuturesClient, KlineBar
from bot.config import BASE_DIR, DEFAULT_EXCLUDED_STABLECOINS
from bot.indicators import compute_rsi_series
from bot.obi_logger import OBI_LOG_PATH, log_obi_event

STATE_PATH = BASE_DIR / "data" / "paper_both_state.json"
TAKER_FEE = 0.0005  # 0.05% per side on notional


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _load_state(starting_balance: float) -> dict[str, Any]:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"balance_usdt": float(starting_balance), "open_positions": [], "closed_count": 0}


def _save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _has_bullish_divergence(
    bars: list[KlineBar],
    rsis: list[Optional[float]],
    idx: int,
    rsi_zone: float = 25.0,
    min_gap: int = 3,
    max_lookback: int = 25,
) -> bool:
    """Bullish Divergence: Lower Price Low + Higher RSI Low + Green Reversal Candle."""
    if idx < 25:
        return False
    cur_rsi = rsis[idx]
    if cur_rsi is None or cur_rsi > (rsi_zone + 10.0):
        return False
    # Reversal confirmation: green candle closing above previous close
    if not (bars[idx].close > bars[idx].open and bars[idx].close > bars[idx - 1].close):
        return False

    cur_trough = min(bars[idx].low, bars[idx - 1].low)
    start = max(15, idx - max_lookback)
    end = idx - min_gap
    if end <= start:
        return False

    best_j = -1
    best_rsi = 101.0
    for j in range(start, end + 1):
        rj = rsis[j]
        if rj is not None and rj <= rsi_zone and rj < best_rsi:
            best_rsi = rj
            best_j = j

    if best_j == -1:
        return False
    return cur_trough < bars[best_j].low and cur_rsi >= (best_rsi + 2.0)


async def _scan_symbol(
    client: BinanceFuturesClient,
    ticker: dict[str, Any],
    interval: str,
    long_zone: float,
    intrabar: bool,
    sem: asyncio.Semaphore,
) -> dict[str, Any] | None:
    sym = ticker["symbol"]
    async with sem:
        try:
            bars = await client.fetch_klines(sym, interval=interval, limit=120, mode="paper")
            if len(bars) < 40:
                return None
            ref_bars = bars if intrabar else [b for b in bars if b.is_closed]
            if len(ref_bars) < 30:
                return None
            rsis = compute_rsi_series([b.close for b in ref_bars], period=14)
            cur_rsi = rsis[-1]
            if cur_rsi is None:
                return None
            ofi = ref_bars[-1].taker_imbalance
            bull_div = _has_bullish_divergence(
                ref_bars, rsis, len(ref_bars) - 1, rsi_zone=long_zone
            )
            return {
                "symbol": sym,
                "price": bars[-1].close,
                "change_24h": float(ticker["priceChangePercent"]),
                "rsi": round(cur_rsi, 2),
                "ofi": round(ofi, 4),
                "bull_div": bull_div,
                "bar_time": ref_bars[-1].close_time,
            }
        except Exception:
            return None


async def _run(args: argparse.Namespace) -> None:
    state = _load_state(args.capital)
    client = BinanceFuturesClient()
    excluded = set(DEFAULT_EXCLUDED_STABLECOINS)
    sem = asyncio.Semaphore(10)

    exposure_pct = args.pct * args.leverage
    print("=" * 80)
    print("  Binance Top Gainers & Losers Bot — Winning Combo (Paper Mode)")
    print("=" * 80)
    print(
        f"  Capital:     ${state['balance_usdt']:.2f} | Margin: {args.pct:g}% x {args.leverage:g}x Cross "
        f"(= {exposure_pct:g}% exposure/trade) | Max Open: {args.max_trades}"
    )
    print(f"  Stop-Loss:   {f'{args.sl_pct:g}%' if args.sl_pct > 0 else 'Disabled (0%)'}")
    print(
        f"  SHORT Rule:  Top {args.top_n} Gainers | {args.tf.upper()} RSI > {args.short_rsi:g} "
        f"& OFI <= {-args.ofi:+.2f} -> Close RSI <= {args.short_exit:g}"
    )
    print(
        f"  LONG  Rule:  Top {args.top_n} Losers  | Bullish Div (<= {args.long_rsi:g}) + Green Rev "
        f"& OFI >= {+args.ofi:+.2f} -> Close RSI >= {args.long_exit:g}"
    )
    print(f"  Trigger:     {'Live Intrabar' if args.intrabar else 'Closed Candle (Zero Lookahead)'}")
    print(f"  CSV Log:     {OBI_LOG_PATH}")
    print("  Press CTRL+C anytime to stop.\n")

    try:
        while True:
            now_s = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
            gl = await client.fetch_top_gainers_and_losers(
                mode="paper",
                top_n=args.top_n,
                min_quote_volume=5_000_000.0,
                excluded_symbols=excluded,
            )

            by_sym: dict[str, dict[str, Any]] = {}
            for t in gl["gainers"] + gl["losers"]:
                by_sym[t["symbol"]] = t
            for pos in state["open_positions"]:
                if pos["symbol"] not in by_sym:
                    by_sym[pos["symbol"]] = {"symbol": pos["symbol"], "priceChangePercent": 0.0}

            scanned_list = await asyncio.gather(
                *(
                    _scan_symbol(client, t, args.tf, args.long_rsi, args.intrabar, sem)
                    for t in by_sym.values()
                )
            )
            scanned: dict[str, dict[str, Any]] = {
                r["symbol"]: r for r in scanned_list if r is not None
            }

            # 1. Monitor & close open positions
            still_open: list[dict[str, Any]] = []
            for pos in state["open_positions"]:
                sym = pos["symbol"]
                info = scanned.get(sym)
                if not info:
                    still_open.append(pos)
                    continue

                cur_p = info["price"]
                cur_rsi = info["rsi"]
                pos["current_price"] = cur_p
                pos["current_rsi"] = cur_rsi

                side = pos["side"]
                should_close = False
                reason = ""

                if args.sl_pct > 0:
                    if side == "SHORT" and cur_p >= pos["entry_price"] * (1.0 + args.sl_pct / 100.0):
                        should_close = True
                        reason = f"Stop-Loss +{args.sl_pct:g}%"
                    elif side == "LONG" and cur_p <= pos["entry_price"] * (1.0 - args.sl_pct / 100.0):
                        should_close = True
                        reason = f"Stop-Loss -{args.sl_pct:g}%"

                if not should_close:
                    if side == "SHORT" and cur_rsi <= args.short_exit:
                        should_close = True
                        reason = f"{args.tf.upper()} RSI {cur_rsi:.2f} <= {args.short_exit:g}"
                    elif side == "LONG" and cur_rsi >= args.long_exit:
                        should_close = True
                        reason = f"{args.tf.upper()} RSI {cur_rsi:.2f} >= {args.long_exit:g}"

                if should_close:
                    gross = (
                        (cur_p - pos["entry_price"]) * pos["qty"]
                        if side == "LONG"
                        else (pos["entry_price"] - cur_p) * pos["qty"]
                    )
                    exit_fee = (cur_p * pos["qty"]) * TAKER_FEE
                    net_pnl = gross - pos["entry_fee"] - exit_fee
                    pnl_pct = (net_pnl / pos["margin_usdt"] * 100.0) if pos["margin_usdt"] > 0 else 0.0
                    state["balance_usdt"] = round(max(0.0, state["balance_usdt"] + gross - exit_fee), 4)
                    state["closed_count"] = int(state.get("closed_count", 0)) + 1

                    log_obi_event(
                        event="CLOSED",
                        trade_id=pos["id"],
                        symbol=sym,
                        mode="paper",
                        opening_tf=args.tf,
                        closing_tf=args.tf,
                        entry_rsi=pos["entry_rsi"],
                        entry_price=pos["entry_price"],
                        entry_obi=pos.get("entry_obi"),
                        exit_price=cur_p,
                        exit_rsi=cur_rsi,
                        pnl_usdt=round(net_pnl, 2),
                        pnl_pct=round(pnl_pct, 2),
                        note=f"{side} {pos.get('leverage', 1)}x | OFI {pos.get('entry_ofi', 0):+.3f} | {reason}",
                    )
                    print(
                        f"  [CLOSED {side}] {sym} @ {cur_p:g} | RSI {cur_rsi:.2f} | "
                        f"PnL {net_pnl:+.2f} USDT ({pnl_pct:+.2f}% on margin)"
                    )
                else:
                    still_open.append(pos)
            state["open_positions"] = still_open

            # 2. Evaluate new signals
            gainer_rows = [scanned[t["symbol"]] for t in gl["gainers"] if t["symbol"] in scanned]
            loser_rows = [scanned[t["symbol"]] for t in gl["losers"] if t["symbol"] in scanned]
            gainer_rows.sort(key=lambda r: r["rsi"], reverse=True)
            loser_rows.sort(key=lambda r: r["rsi"])

            open_syms = {p["symbol"] for p in state["open_positions"]}
            signals: list[tuple[str, dict[str, Any]]] = []
            for r in gainer_rows:
                if r["symbol"] not in open_syms and r["rsi"] > args.short_rsi and r["ofi"] <= -args.ofi:
                    signals.append(("SHORT", r))
            for r in loser_rows:
                if r["symbol"] not in open_syms and r["bull_div"] and r["ofi"] >= args.ofi:
                    signals.append(("LONG", r))

            for side, r in signals:
                if len(state["open_positions"]) >= args.max_trades:
                    break
                if r["symbol"] in open_syms:
                    continue
                used = sum(p["margin_usdt"] for p in state["open_positions"])
                avail = state["balance_usdt"] - used
                margin = state["balance_usdt"] * (args.pct / 100.0)
                if margin < 5.0 or margin > avail * 0.98:
                    continue

                notional = margin * args.leverage
                ob = await client.fetch_order_book_imbalance(r["symbol"], limit=20, mode="paper")
                qty = notional / r["price"]
                entry_fee = notional * TAKER_FEE
                state["balance_usdt"] = round(max(0.0, state["balance_usdt"] - entry_fee), 4)

                pos_obj = {
                    "id": uuid.uuid4().hex[:8],
                    "symbol": r["symbol"],
                    "side": side,
                    "leverage": args.leverage,
                    "entry_price": r["price"],
                    "current_price": r["price"],
                    "qty": qty,
                    "margin_usdt": round(margin, 2),
                    "notional_usdt": round(notional, 2),
                    "entry_fee": round(entry_fee, 4),
                    "entry_rsi": r["rsi"],
                    "current_rsi": r["rsi"],
                    "entry_ofi": r["ofi"],
                    "entry_obi": ob["obi"] if ob else None,
                    "opened_at": _utc_now(),
                }
                state["open_positions"].append(pos_obj)
                open_syms.add(r["symbol"])
                log_obi_event(
                    event="OPENED",
                    trade_id=pos_obj["id"],
                    symbol=r["symbol"],
                    mode="paper",
                    opening_tf=args.tf,
                    closing_tf=args.tf,
                    entry_rsi=r["rsi"],
                    entry_price=r["price"],
                    entry_obi=pos_obj["entry_obi"],
                    bid_notional_usdt=ob["bid_notional"] if ob else None,
                    ask_notional_usdt=ob["ask_notional"] if ob else None,
                    spread_bps=ob["spread_bps"] if ob else None,
                    note=f"{side} {args.leverage}x | OFI {r['ofi']:+.3f}",
                )
                print(
                    f"  [OPENED {side} {args.leverage:g}x] {r['symbol']} @ {r['price']:g} | "
                    f"RSI {r['rsi']:.2f} | OFI {r['ofi']:+.3f} | Margin ${margin:.2f} (Notional ${notional:.2f})"
                )

            _save_state(state)

            # 3. Terminal status summary
            upnl_tot = 0.0
            for p in state["open_positions"]:
                cp = p.get("current_price", p["entry_price"])
                g = (cp - p["entry_price"]) * p["qty"] if p["side"] == "LONG" else (p["entry_price"] - cp) * p["qty"]
                upnl_tot += g
            equity = state["balance_usdt"] + upnl_tot

            print(
                f"[{now_s}] Equity: ${equity:.2f} | Open: {len(state['open_positions'])}/{args.max_trades} "
                f"| Closed: {state.get('closed_count', 0)}"
            )
            print("  Top 5 Gainers (Short Watch: RSI > 90 & OFI <= -0.02):")
            for r in gainer_rows[:5]:
                print(
                    f"    {r['symbol']:12s} | 24h {r['change_24h']:+6.1f}% | "
                    f"RSI {r['rsi']:5.2f} | OFI {r['ofi']:+.3f} | Price {r['price']:g}"
                )
            print("  Top 5 Losers  (Long  Watch: Bullish Div <= 25 + Green Rev & OFI >= +0.02):")
            for r in loser_rows[:5]:
                div_tag = " [BULL DIV!]" if r["bull_div"] else ""
                print(
                    f"    {r['symbol']:12s} | 24h {r['change_24h']:+6.1f}% | "
                    f"RSI {r['rsi']:5.2f} | OFI {r['ofi']:+.3f} | Price {r['price']:g}{div_tag}"
                )
            if state["open_positions"]:
                print("  Open Paper Positions:")
                for p in state["open_positions"]:
                    cp = p.get("current_price", p["entry_price"])
                    g = (cp - p["entry_price"]) * p["qty"] if p["side"] == "LONG" else (p["entry_price"] - cp) * p["qty"]
                    pct = (g / p["margin_usdt"] * 100.0) if p["margin_usdt"] > 0 else 0.0
                    print(
                        f"    {p['side']:5s} {p.get('leverage', 1):g}x {p['symbol']:12s} | "
                        f"Entry {p['entry_price']:g} -> {cp:g} | RSI {p.get('current_rsi', p['entry_rsi']):5.2f} | "
                        f"PnL {g:+.2f} USDT ({pct:+.2f}% on margin)"
                    )
            print("")

            if args.once:
                break
            await asyncio.sleep(max(15, args.interval))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopped cleanly. Run 'report.py' to see your results.")
    finally:
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Binance Top Gainers & Losers Paper Bot (SHORT RSI>90 + LONG Bullish Div <=25 + 2% OFI)."
    )
    parser.add_argument("--tf", default="4h", help="Timeframe (default 4h)")
    parser.add_argument("--top-n", type=int, default=25, help="Top N gainers and Top N losers")
    parser.add_argument("--short-rsi", type=float, default=90.0, help="Short entry RSI (default 90)")
    parser.add_argument("--short-exit", type=float, default=60.0, help="Short exit RSI (default 60)")
    parser.add_argument("--long-rsi", type=float, default=25.0, help="Long bullish divergence RSI zone (default 25)")
    parser.add_argument("--long-exit", type=float, default=50.0, help="Long exit RSI (default 50)")
    parser.add_argument("--ofi", type=float, default=0.02, help="OFI threshold (default 0.02 = 2 percent)")
    parser.add_argument("--capital", type=float, default=500.0, help="Starting paper capital USDT")
    parser.add_argument("--pct", type=float, default=4.0, help="Margin percent per trade (default 4)")
    parser.add_argument("--leverage", type=float, default=5.0, help="Cross leverage (default 5x; try 1, 5, 10, 20)")
    parser.add_argument("--sl-pct", type=float, default=0.0, help="Optional stop-loss percent (0 = disabled)")
    parser.add_argument("--max-trades", type=int, default=2, help="Max concurrent open trades")
    parser.add_argument("--interval", type=int, default=60, help="Scan interval in seconds")
    parser.add_argument("--intrabar", action="store_true", help="Check live forming candle instead of closed candle")
    parser.add_argument("--once", action="store_true", help="Run a single scan cycle and exit")
    args = parser.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
