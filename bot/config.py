"""Persistent configuration and trade state storage with atomic disk writes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
STATE_PATH = DATA_DIR / "state.json"

SUPPORTED_TIMEFRAMES = ("5m", "15m", "30m", "1h", "2h", "4h", "1d")
OPENING_TIMEFRAMES = ("4h", "1d")
CLOSING_TIMEFRAMES = ("same", "5m", "15m", "30m", "1h", "2h", "4h", "1d")

DEFAULT_EXCLUDED_STABLECOINS = [
    "USDCUSDT",
    "FDUSDUSDT",
    "TUSDUSDT",
    "USDPUSDT",
    "DAIUSDT",
    "BUSDUSDT",
    "EURUSDT",
    "AEURUSDT",
    "USTCUSDT",
]


class BotConfig(BaseModel):
    mode: Literal["paper", "testnet", "live"] = "paper"
    running: bool = False

    # Strategy parameters (confirmed user rules)
    opening_timeframes: list[str] = Field(default_factory=lambda: ["4h", "1d"])
    closing_timeframe: str = "4h"  # "same" or any in SUPPORTED_TIMEFRAMES
    rsi_period: int = 14
    entry_rsi_threshold: float = 90.0
    exit_rsi_threshold: float = 60.0
    wait_candle_close_entry: bool = False  # False = Immediate live trigger
    wait_candle_close_exit: bool = False   # False = Immediate live touch

    # Capital & Risk rules (confirmed: max 2 trades, 10% capital, 1x Cross)
    capital_pct_per_trade: float = 10.0
    max_open_trades: int = 2
    leverage: int = 1
    margin_mode: Literal["CROSSED", "ISOLATED"] = "CROSSED"
    paper_starting_balance: float = 500.0

    # Market Scanner filters
    min_quote_volume_24h: float = 5_000_000.0
    max_symbols_to_scan: int = 100
    scan_interval_seconds: int = 20
    position_check_seconds: int = 5
    excluded_symbols: list[str] = Field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_STABLECOINS)
    )

    # Multi-timeframe re-entry safety & optional hard stops
    require_rsi_reset_for_reentry: bool = True
    cooldown_minutes: int = 15
    emergency_stop_loss_pct: float = 0.0  # 0 = Disabled (pure RSI <= 60 exit)
    daily_loss_limit_pct: float = 0.0     # 0 = Disabled

    # Live L2 Order Book Imbalance (OBI) confirmation filter for SHORT entries
    obi_filter_enabled: bool = False
    obi_depth_levels: int = 20
    obi_max_entry_threshold: float = -0.10  # Require OBI <= threshold (negative = ask-heavy)

    # Telegram Notifications
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_hourly_status: bool = True
    telegram_status_interval_minutes: int = 60
    telegram_extreme_rsi_enabled: bool = True
    telegram_extreme_rsi_threshold: float = 99.0

    # Binance API Credentials
    binance_api_key: str = ""
    binance_api_secret: str = ""

    def effective_telegram_token(self) -> str:
        return (self.telegram_bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()

    def effective_telegram_chat_id(self) -> str:
        return (self.telegram_chat_id or os.getenv("TELEGRAM_CHAT_ID", "")).strip()

    def effective_binance_key(self) -> str:
        return (self.binance_api_key or os.getenv("BINANCE_API_KEY", "")).strip()

    def effective_binance_secret(self) -> str:
        return (self.binance_api_secret or os.getenv("BINANCE_API_SECRET", "")).strip()

    def masked_dict(self) -> dict[str, Any]:
        """Return safe dictionary for frontend display with masked secrets."""
        d = self.model_dump()
        tok = self.effective_telegram_token()
        key = self.effective_binance_key()
        sec = self.effective_binance_secret()
        d["telegram_bot_token"] = _mask(tok)
        d["telegram_chat_id"] = self.effective_telegram_chat_id()
        d["binance_api_key"] = _mask(key)
        d["binance_api_secret"] = _mask(sec)
        d["has_telegram_credentials"] = bool(tok and self.effective_telegram_chat_id())
        d["has_binance_credentials"] = bool(key and sec)
        return d


def _mask(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "••••••••"
    return f"{secret[:4]}••••{secret[-4:]}"


class PositionRecord(BaseModel):
    id: str
    symbol: str
    side: Literal["SHORT"] = "SHORT"
    mode: Literal["paper", "testnet", "live"] = "paper"
    entry_price: float
    current_price: float
    mark_price: Optional[float] = None
    quantity: float
    notional_usdt: float
    margin_usdt: float
    leverage: int = 1
    margin_mode: str = "CROSSED"
    opening_timeframe: str
    closing_timeframe: str  # Concrete timeframe e.g. "1h", "4h", "1d"
    entry_rsi: float
    current_opening_rsi: Optional[float] = None
    current_closing_rsi: Optional[float] = None
    target_exit_rsi: float = 60.0
    estimated_exit_price: Optional[float] = None
    unrealized_pnl_usdt: float = 0.0
    unrealized_pnl_pct: float = 0.0
    last_price_pnl_usdt: Optional[float] = None
    entry_fee_usdt: float = 0.0
    opened_at: str
    order_id: Optional[str] = None
    is_simulated_signal: bool = False
    entry_obi: Optional[float] = None
    entry_bid_notional: Optional[float] = None
    entry_ask_notional: Optional[float] = None
    entry_spread_bps: Optional[float] = None


class ClosedTradeRecord(BaseModel):
    id: str
    symbol: str
    side: Literal["SHORT"] = "SHORT"
    mode: str
    entry_price: float
    exit_price: float
    quantity: float
    notional_usdt: float
    margin_usdt: float
    opening_timeframe: str
    closing_timeframe: str
    entry_rsi: float
    exit_rsi: Optional[float] = None
    realized_pnl_usdt: float
    realized_pnl_pct: float
    fees_usdt: float = 0.0
    exit_reason: str
    opened_at: str
    closed_at: str


class AlertRecord(BaseModel):
    id: str
    timestamp: str
    level: Literal["open", "close", "info", "warning", "error"]
    title: str
    message: str
    telegram_sent: bool = False


class BotState(BaseModel):
    paper_balance_usdt: float = 500.0
    open_positions: list[PositionRecord] = Field(default_factory=list)
    closed_trades: list[ClosedTradeRecord] = Field(default_factory=list)
    alerts: list[AlertRecord] = Field(default_factory=list)
    # symbol:timeframe -> True when closed while opening TF RSI still > 90, cleared once RSI < 90
    awaiting_rsi_reset: dict[str, bool] = Field(default_factory=dict)
    # symbol -> unix epoch timestamp of last close
    last_closed_epoch: dict[str, float] = Field(default_factory=dict)
    # symbol:timeframe -> True once RSI 99 alert sent, cleared once RSI drops < threshold - 1
    extreme_rsi_alerted: dict[str, bool] = Field(default_factory=dict)
    # unix epoch of last hourly open-trade status Telegram ping
    last_hourly_status_epoch: float = 0.0


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    content = json.dumps(payload, indent=2)
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp_path, path)


def load_config() -> BotConfig:
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            return BotConfig.model_validate(raw)
        except Exception:
            pass
    cfg = BotConfig()
    save_config(cfg)
    return cfg


def save_config(cfg: BotConfig) -> None:
    _atomic_write_json(CONFIG_PATH, cfg.model_dump())


def load_state(starting_balance: float = 500.0) -> BotState:
    if STATE_PATH.exists():
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            return BotState.model_validate(raw)
        except Exception:
            pass
    st = BotState(paper_balance_usdt=starting_balance)
    save_state(st)
    return st


def save_state(state: BotState) -> None:
    # Keep alerts & closed trades bounded so state file stays lean over months of 24/7 operation
    if len(state.alerts) > 250:
        state.alerts = state.alerts[:250]
    if len(state.closed_trades) > 500:
        state.closed_trades = state.closed_trades[:500]
    _atomic_write_json(STATE_PATH, state.model_dump())
