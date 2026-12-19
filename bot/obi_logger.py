"""CSV logger for live L2 Order Book Imbalance (OBI) signals and trade outcomes."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from bot.config import BASE_DIR

OBI_LOG_PATH: Path = BASE_DIR / "reports" / "live_obi_signals.csv"

OBI_CSV_HEADERS = [
    "timestamp_utc",
    "event",
    "trade_id",
    "mode",
    "symbol",
    "opening_tf",
    "closing_tf",
    "entry_rsi",
    "entry_price",
    "entry_obi",
    "bid_notional_usdt",
    "ask_notional_usdt",
    "spread_bps",
    "exit_price",
    "exit_rsi",
    "pnl_usdt",
    "pnl_pct",
    "note",
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def log_obi_event(
    *,
    event: str,
    symbol: str,
    mode: str,
    opening_tf: str,
    closing_tf: str = "",
    trade_id: str = "",
    entry_rsi: Optional[float] = None,
    entry_price: Optional[float] = None,
    entry_obi: Optional[float] = None,
    bid_notional_usdt: Optional[float] = None,
    ask_notional_usdt: Optional[float] = None,
    spread_bps: Optional[float] = None,
    exit_price: Optional[float] = None,
    exit_rsi: Optional[float] = None,
    pnl_usdt: Optional[float] = None,
    pnl_pct: Optional[float] = None,
    note: str = "",
    path: Path = OBI_LOG_PATH,
) -> None:
    """Append a single signal/trade row to data/obi_signals.csv."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_header = not path.exists() or path.stat().st_size == 0

        def _fmt(val: Any) -> str:
            return "" if val is None else str(val)

        row = [
            _utc_now(),
            event,
            trade_id,
            mode,
            symbol,
            opening_tf,
            closing_tf,
            _fmt(entry_rsi),
            _fmt(entry_price),
            _fmt(entry_obi),
            _fmt(bid_notional_usdt),
            _fmt(ask_notional_usdt),
            _fmt(spread_bps),
            _fmt(exit_price),
            _fmt(exit_rsi),
            _fmt(pnl_usdt),
            _fmt(pnl_pct),
            note,
        ]
        with path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if write_header:
                writer.writerow(OBI_CSV_HEADERS)
            writer.writerow(row)
    except Exception:
        pass
