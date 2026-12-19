"""Automated accuracy & edge-case tests for Wilder's RSI(14), 2-slot risk cap, and multi-TF closing."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import unittest

from bot.binance_client import KlineBar, SymbolSpec
from bot.config import BotConfig, BotState
from bot.engine import TradingEngine
from bot.indicators import (
    compute_latest_rsi,
    compute_rsi_series,
    estimate_price_for_target_rsi,
)


class TestBotAccuracy(unittest.IsolatedAsyncioTestCase):
    def test_wilder_rsi_and_exact_algebraic_target_price_inversion(self) -> None:
        # Build realistic oscillating price series
        closes = [
            100.0, 101.2, 102.5, 101.8, 103.4, 105.0, 104.2, 106.8,
            108.5, 107.9, 110.2, 112.4, 114.0, 113.2, 116.5, 119.0,
            122.0, 125.5, 129.0, 133.0, 138.0, 142.0, 147.0,
        ]
        rsi_now = compute_latest_rsi(closes, period=14)
        self.assertIsNotNone(rsi_now)
        assert rsi_now is not None
        self.assertGreater(rsi_now, 80.0)

        # Solve exact price on live candle for RSI = 90.0 and RSI = 60.0
        prior = closes[:-1]
        p90 = estimate_price_for_target_rsi(prior, 90.0, period=14)
        self.assertIsNotNone(p90)
        assert p90 is not None
        verified_rsi_90 = compute_latest_rsi(prior + [p90], period=14)
        assert verified_rsi_90 is not None
        self.assertAlmostEqual(verified_rsi_90, 90.0, places=6)

        p60 = estimate_price_for_target_rsi(prior, 60.0, period=14)
        self.assertIsNotNone(p60)
        assert p60 is not None
        verified_rsi_60 = compute_latest_rsi(prior + [p60], period=14)
        assert verified_rsi_60 is not None
        self.assertAlmostEqual(verified_rsi_60, 60.0, places=6)

        series = compute_rsi_series(closes, period=14)
        self.assertEqual(len(series), len(closes))
        self.assertAlmostEqual(series[-1] or 0.0, rsi_now, places=8)

    def test_binance_lot_size_decimal_rounding(self) -> None:
        spec = SymbolSpec(
            symbol="SOLUSDT",
            step_size=Decimal("0.01"),
            min_qty=Decimal("0.01"),
            min_notional=Decimal("5.0"),
        )
        qty_f, qty_s = spec.round_quantity(1.23987)
        self.assertEqual(qty_s, "1.23")
        self.assertAlmostEqual(qty_f, 1.23, places=6)

    async def test_max_two_trades_10pct_sizing_and_multi_tf_close_at_60(self) -> None:
        eng = TradingEngine()
        eng.config = BotConfig(
            mode="paper",
            running=True,
            opening_timeframes=["4h"],
            closing_timeframe="1h",
            capital_pct_per_trade=10.0,
            max_open_trades=2,
            leverage=1,
            margin_mode="CROSSED",
            paper_starting_balance=500.0,
            telegram_enabled=False,
        )
        eng.state = BotState(paper_balance_usdt=500.0)

        # Mock exchange specs & kline responses so test is deterministic
        eng.binance._symbol_specs = {
            f"COIN{i}USDT": SymbolSpec(
                symbol=f"COIN{i}USDT",
                step_size=Decimal("0.01"),
                min_qty=Decimal("0.01"),
                min_notional=Decimal("5.0"),
            )
            for i in range(1, 5)
        }
        eng.binance._specs_loaded_at = 1e12

        # Rising klines (RSI ~ 95) initially for 1h & 4h
        hot_bars = [
            KlineBar(i * 3600000, 10 + i, 11 + i, 9.9 + i, 10.0 + i * 1.5, 1000, (i + 1) * 3600000, 50000, True)
            for i in range(40)
        ]

        async def mock_hot_klines(symbol: str, interval: str, limit: int = 250, mode: str = "paper"):
            return hot_bars

        eng.binance.fetch_klines = mock_hot_klines  # type: ignore[method-assign]

        # Attempt to open 3 trades simultaneously -> must cap strictly at 2!
        ok1, _ = await eng.try_open_short(symbol="COIN1USDT", opening_tf="4h", trigger_rsi=92.4, reference_price=50.0)
        ok2, _ = await eng.try_open_short(symbol="COIN2USDT", opening_tf="4h", trigger_rsi=91.1, reference_price=25.0)
        ok3, msg3 = await eng.try_open_short(symbol="COIN3USDT", opening_tf="4h", trigger_rsi=94.0, reference_price=10.0)

        self.assertTrue(ok1)
        self.assertTrue(ok2)
        self.assertFalse(ok3)
        self.assertIn("Max open trades (2)", msg3)
        self.assertEqual(len(eng.state.open_positions), 2)

        # Trade 1 = 50.00 USDT; after 0.025 fee wallet is 499.975 -> 49.9975 / 25 = 1.9999 -> step 0.01 = 1.99 units = 49.75 USDT
        p1, p2 = eng.state.open_positions
        self.assertAlmostEqual(p1.margin_usdt, 50.0, places=2)
        self.assertAlmostEqual(p2.margin_usdt, 49.75, places=2)
        self.assertEqual(p1.opening_timeframe, "4h")
        self.assertEqual(p1.closing_timeframe, "1h")

        # Now simulate COIN1USDT cooling down on 1H timeframe to RSI <= 60 while 4H stays > 90!
        prior_closes = [b.close for b in hot_bars[:-1]]
        p_below_60 = (estimate_price_for_target_rsi(prior_closes, 58.0, period=14) or 40.0)
        cooled_1h_bars = list(hot_bars[:-1]) + [
            KlineBar(40 * 3600000, 50.0, 50.0, p_below_60, p_below_60, 1000, 41 * 3600000, 50000, False)
        ]

        async def mock_mixed_klines(symbol: str, interval: str, limit: int = 250, mode: str = "paper"):
            if symbol == "COIN1USDT" and interval == "1h":
                return cooled_1h_bars
            return hot_bars

        eng.binance.fetch_klines = mock_mixed_klines  # type: ignore[method-assign]
        await eng.monitor_open_positions()

        # COIN1USDT must auto-close on 1H RSI <= 60 while COIN2USDT remains open!
        self.assertEqual(len(eng.state.open_positions), 1)
        self.assertEqual(eng.state.open_positions[0].symbol, "COIN2USDT")
        self.assertEqual(len(eng.state.closed_trades), 1)
        self.assertEqual(eng.state.closed_trades[0].symbol, "COIN1USDT")
        self.assertLessEqual(eng.state.closed_trades[0].exit_rsi or 100.0, 60.0)

        # Verify Multi-Timeframe Re-Entry Guard blocks instant re-shorting of COIN1USDT while 4H RSI is still > 90!
        ok_reentry, msg_reentry = await eng.try_open_short(
            symbol="COIN1USDT", opening_tf="4h", trigger_rsi=92.0, reference_price=48.0
        )
        self.assertFalse(ok_reentry)
        self.assertIn("RSI reset", msg_reentry)

    async def test_imbalance_math_and_live_l2_obi_filter(self) -> None:
        buy_heavy = KlineBar(0, 10, 12, 9.5, 11.5, 100.0, 3600000, 1100.0, True, 80.0, 880.0)
        sell_heavy = KlineBar(0, 11.5, 12, 9.5, 10.0, 100.0, 3600000, 1000.0, True, 30.0, 300.0)
        self.assertAlmostEqual(buy_heavy.taker_imbalance, 0.6, places=4)
        self.assertAlmostEqual(sell_heavy.taker_imbalance, -0.4, places=4)

        eng = TradingEngine()
        eng.config = BotConfig(
            mode="paper",
            running=True,
            obi_filter_enabled=True,
            obi_max_entry_threshold=-0.10,
            telegram_enabled=False,
        )
        eng.state = BotState(paper_balance_usdt=500.0)
        eng.binance._symbol_specs = {
            "OBIUSDT": SymbolSpec("OBIUSDT", Decimal("0.01"), Decimal("0.01"), Decimal("5.0"))
        }
        eng.binance._specs_loaded_at = 1e12

        async def mock_bid_heavy(symbol: str, limit: int = 20, mode: str = "paper"):
            return {"obi": 0.25, "bid_notional": 125000.0, "ask_notional": 75000.0, "spread_bps": 1.0, "levels": 20.0}

        eng.binance.fetch_order_book_imbalance = mock_bid_heavy  # type: ignore[method-assign]
        ok_blocked, msg_blocked = await eng.try_open_short(
            symbol="OBIUSDT", opening_tf="4h", trigger_rsi=92.0, reference_price=20.0
        )
        self.assertFalse(ok_blocked)
        self.assertIn("Order Book Imbalance", msg_blocked)

        async def mock_ask_heavy(symbol: str, limit: int = 20, mode: str = "paper"):
            return {"obi": -0.30, "bid_notional": 70000.0, "ask_notional": 130000.0, "spread_bps": 1.0, "levels": 20.0}

        eng.binance.fetch_order_book_imbalance = mock_ask_heavy  # type: ignore[method-assign]
        ok_allowed, _ = await eng.try_open_short(
            symbol="OBIUSDT", opening_tf="4h", trigger_rsi=92.0, reference_price=20.0
        )
        self.assertTrue(ok_allowed)


if __name__ == "__main__":
    unittest.main()
