"""Minimal, concise Telegram push notifications for open/close, hourly PnL status, and RSI 99 alerts."""

from __future__ import annotations

from typing import Sequence
import httpx

from bot.config import PositionRecord


class TelegramNotifier:
    """Async Telegram Bot API sender using concise 1-line trader alerts."""

    BASE_URL = "https://api.telegram.org"

    async def send(
        self,
        bot_token: str,
        chat_id: str,
        text: str,
    ) -> tuple[bool, str]:
        token = (bot_token or "").strip()
        cid = (chat_id or "").strip()
        if not token or not cid:
            return False, "Telegram Bot Token or Chat ID is not configured."

        url = f"{self.BASE_URL}/bot{token}/sendMessage"
        payload = {
            "chat_id": cid,
            "text": text,
            "disable_web_page_preview": True,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, json=payload)
                data = resp.json()
                if resp.status_code == 200 and data.get("ok"):
                    return True, "Delivered to Telegram"
                desc = data.get("description", f"HTTP {resp.status_code}")
                return False, f"Telegram API error: {desc}"
        except Exception as exc:
            return False, f"Telegram connection error: {exc}"

    @staticmethod
    def format_position_opened(*, symbol: str, **_kwargs: object) -> str:
        return f"{symbol} trade is open"

    @staticmethod
    def format_position_closed(
        *, symbol: str, pnl_usdt: float, **_kwargs: object
    ) -> str:
        sign = "+" if pnl_usdt >= 0 else ""
        return f"{symbol} trade closed ({sign}{pnl_usdt:.2f} USDT)"

    @staticmethod
    def format_hourly_status(positions: Sequence[PositionRecord]) -> str:
        lines: list[str] = []
        for pos in positions:
            pnl = float(pos.unrealized_pnl_usdt)
            sign = "+" if pnl >= 0 else ""
            lines.append(f"{pos.symbol} {sign}{pnl:.2f} USDT")
        return "\n".join(lines)

    @staticmethod
    def format_extreme_rsi_cross(
        *, symbol: str, timeframe: str, threshold: float = 99.0, actual_rsi: float = 99.0
    ) -> str:
        return f"{symbol} cross RSI {threshold:g} ({timeframe.upper()} RSI {actual_rsi:.2f})"
