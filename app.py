"""FastAPI application and REST API for the Binance Futures RSI(14) Short Bot."""

from __future__ import annotations

import base64
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from bot.backtester import run_backtest
from bot.config import (
    CLOSING_TIMEFRAMES,
    OPENING_TIMEFRAMES,
    save_config,
)
from bot.engine import TradingEngine

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

engine = TradingEngine()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await engine.start_background_loops()
    try:
        yield
    finally:
        await engine.shutdown()


app = FastAPI(
    title="Binance Futures RSI(14) Short Bot",
    version="2.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def dashboard_password_guard(request: Request, call_next):
    expected_pw = os.getenv("BOT_DASHBOARD_PASSWORD", "").strip()
    if not expected_pw:
        pw_file = BASE_DIR / "dashboard_password.txt"
        if pw_file.exists():
            try:
                expected_pw = pw_file.read_text(encoding="utf-8").strip()
            except Exception:
                expected_pw = ""
    if not expected_pw:
        return await call_next(request)

    expected_user = os.getenv("BOT_DASHBOARD_USER", "admin").strip() or "admin"
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Basic "):
        try:
            decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
            user, _, pw = decoded.partition(":")
            if secrets.compare_digest(user, expected_user) and secrets.compare_digest(
                pw, expected_pw
            ):
                return await call_next(request)
        except Exception:
            pass

    return Response(
        content="Authentication required",
        status_code=401,
        headers={"WWW-Authenticate": 'Basic realm="Binance RSI-14 Short Bot"'},
    )


STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
    cfg = engine.config
    mode = cfg.mode
    account = await engine.get_account_summary()

    open_pos = [p.model_dump() for p in engine.state.open_positions if p.mode == mode]
    closed = [t.model_dump() for t in engine.state.closed_trades if t.mode == mode]

    total_realized = round(sum(t["realized_pnl_usdt"] for t in closed), 2)
    wins = sum(1 for t in closed if t["realized_pnl_usdt"] > 0)
    win_rate = round((wins / len(closed)) * 100.0, 1) if closed else 0.0

    return {
        "config": cfg.masked_dict(),
        "account": account,
        "engine": {
            "running": cfg.running,
            "is_scanning": engine.is_scanning,
            "last_scan_at": engine.last_scan_at,
            "last_scan_duration_s": engine.last_scan_duration_s,
            "total_pairs_available": engine.total_pairs_available,
            "scanned_count": len(engine.scanner_rows),
            "feed_label": engine.binance.feed_label,
            "last_error": engine.last_error,
        },
        "stats": {
            "open_slots": len(open_pos),
            "max_slots": cfg.max_open_trades,
            "total_realized_pnl_usdt": total_realized,
            "total_closed_trades": len(closed),
            "win_rate_pct": win_rate,
        },
        "open_positions": open_pos,
        "closed_trades": closed[:100],
        "alerts": [a.model_dump() for a in engine.state.alerts[:60]],
        "scanner": engine.scanner_rows[:80],
    }


class ConfigUpdatePayload(BaseModel):
    mode: Optional[str] = None
    running: Optional[bool] = None
    opening_timeframes: Optional[list[str]] = None
    closing_timeframe: Optional[str] = None
    apply_closing_tf_to_open: bool = True
    entry_rsi_threshold: Optional[float] = None
    exit_rsi_threshold: Optional[float] = None
    wait_candle_close_entry: Optional[bool] = None
    wait_candle_close_exit: Optional[bool] = None
    capital_pct_per_trade: Optional[float] = None
    max_open_trades: Optional[int] = None
    leverage: Optional[int] = None
    margin_mode: Optional[str] = None
    paper_starting_balance: Optional[float] = None
    min_quote_volume_24h: Optional[float] = None
    max_symbols_to_scan: Optional[int] = None
    scan_interval_seconds: Optional[int] = None
    require_rsi_reset_for_reentry: Optional[bool] = None
    cooldown_minutes: Optional[int] = None
    emergency_stop_loss_pct: Optional[float] = None
    daily_loss_limit_pct: Optional[float] = None
    obi_filter_enabled: Optional[bool] = None
    obi_depth_levels: Optional[int] = None
    obi_max_entry_threshold: Optional[float] = None
    telegram_enabled: Optional[bool] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    telegram_hourly_status: Optional[bool] = None
    telegram_status_interval_minutes: Optional[int] = None
    telegram_extreme_rsi_enabled: Optional[bool] = None
    telegram_extreme_rsi_threshold: Optional[float] = None
    binance_api_key: Optional[str] = None
    binance_api_secret: Optional[str] = None


@app.post("/api/config")
async def update_config(payload: ConfigUpdatePayload) -> dict[str, Any]:
    cfg = engine.config
    prev_open_tfs = list(cfg.opening_timeframes)
    prev_mode = cfg.mode

    if payload.mode in ("paper", "testnet", "live"):
        cfg.mode = payload.mode  # type: ignore[assignment]
    if payload.running is not None:
        cfg.running = payload.running

    if payload.opening_timeframes is not None:
        valid_tfs = [tf for tf in payload.opening_timeframes if tf in OPENING_TIMEFRAMES]
        if not valid_tfs:
            raise HTTPException(status_code=400, detail="Select at least one Opening Timeframe (4h or 1d).")
        cfg.opening_timeframes = valid_tfs

    if payload.closing_timeframe is not None:
        if payload.closing_timeframe not in CLOSING_TIMEFRAMES:
            raise HTTPException(status_code=400, detail="Invalid Closing Timeframe.")
        cfg.closing_timeframe = payload.closing_timeframe
        if payload.apply_closing_tf_to_open:
            for pos in engine.state.open_positions:
                if pos.mode == cfg.mode:
                    pos.closing_timeframe = (
                        pos.opening_timeframe
                        if payload.closing_timeframe == "same"
                        else payload.closing_timeframe
                    )

    if payload.entry_rsi_threshold is not None:
        cfg.entry_rsi_threshold = max(55.0, min(99.0, float(payload.entry_rsi_threshold)))
    if payload.exit_rsi_threshold is not None:
        cfg.exit_rsi_threshold = max(10.0, min(85.0, float(payload.exit_rsi_threshold)))
    if payload.wait_candle_close_entry is not None:
        cfg.wait_candle_close_entry = payload.wait_candle_close_entry
    if payload.wait_candle_close_exit is not None:
        cfg.wait_candle_close_exit = payload.wait_candle_close_exit

    if payload.capital_pct_per_trade is not None:
        cfg.capital_pct_per_trade = max(1.0, min(50.0, float(payload.capital_pct_per_trade)))
    if payload.max_open_trades is not None:
        cfg.max_open_trades = max(1, min(25, int(payload.max_open_trades)))
    if payload.leverage is not None:
        cfg.leverage = max(1, min(20, int(payload.leverage)))
    if payload.margin_mode in ("CROSSED", "ISOLATED"):
        cfg.margin_mode = payload.margin_mode  # type: ignore[assignment]
    if payload.paper_starting_balance is not None and payload.paper_starting_balance > 0:
        cfg.paper_starting_balance = float(payload.paper_starting_balance)

    if payload.min_quote_volume_24h is not None:
        cfg.min_quote_volume_24h = max(0.0, float(payload.min_quote_volume_24h))
    if payload.max_symbols_to_scan is not None:
        cfg.max_symbols_to_scan = max(10, min(400, int(payload.max_symbols_to_scan)))
    if payload.scan_interval_seconds is not None:
        cfg.scan_interval_seconds = max(10, min(300, int(payload.scan_interval_seconds)))

    if payload.require_rsi_reset_for_reentry is not None:
        cfg.require_rsi_reset_for_reentry = payload.require_rsi_reset_for_reentry
    if payload.cooldown_minutes is not None:
        cfg.cooldown_minutes = max(0, min(1440, int(payload.cooldown_minutes)))
    if payload.emergency_stop_loss_pct is not None:
        cfg.emergency_stop_loss_pct = max(0.0, min(95.0, float(payload.emergency_stop_loss_pct)))
    if payload.daily_loss_limit_pct is not None:
        cfg.daily_loss_limit_pct = max(0.0, min(95.0, float(payload.daily_loss_limit_pct)))
    if payload.obi_filter_enabled is not None:
        cfg.obi_filter_enabled = payload.obi_filter_enabled
    if payload.obi_depth_levels is not None:
        cfg.obi_depth_levels = max(5, min(100, int(payload.obi_depth_levels)))
    if payload.obi_max_entry_threshold is not None:
        cfg.obi_max_entry_threshold = max(-0.95, min(0.95, float(payload.obi_max_entry_threshold)))

    if payload.telegram_enabled is not None:
        cfg.telegram_enabled = payload.telegram_enabled
    if payload.telegram_bot_token is not None and "••••" not in payload.telegram_bot_token:
        cfg.telegram_bot_token = payload.telegram_bot_token.strip()
    if payload.telegram_chat_id is not None:
        cfg.telegram_chat_id = payload.telegram_chat_id.strip()
    if payload.telegram_hourly_status is not None:
        cfg.telegram_hourly_status = payload.telegram_hourly_status
    if payload.telegram_status_interval_minutes is not None:
        cfg.telegram_status_interval_minutes = max(5, min(1440, int(payload.telegram_status_interval_minutes)))
    if payload.telegram_extreme_rsi_enabled is not None:
        cfg.telegram_extreme_rsi_enabled = payload.telegram_extreme_rsi_enabled
    if payload.telegram_extreme_rsi_threshold is not None:
        cfg.telegram_extreme_rsi_threshold = max(70.0, min(99.9, float(payload.telegram_extreme_rsi_threshold)))
    if cfg.telegram_bot_token and cfg.telegram_chat_id and payload.telegram_enabled is None:
        cfg.telegram_enabled = True

    if payload.binance_api_key is not None and "••••" not in payload.binance_api_key:
        cfg.binance_api_key = payload.binance_api_key.strip()
    if payload.binance_api_secret is not None and "••••" not in payload.binance_api_secret:
        cfg.binance_api_secret = payload.binance_api_secret.strip()

    save_config(cfg)

    # Refresh scanner immediately if timeframes or mode changed
    if cfg.opening_timeframes != prev_open_tfs or cfg.mode != prev_mode:
        await engine.run_market_scan(execute_entries=cfg.running)
    elif engine.state.open_positions:
        await engine.monitor_open_positions()

    return {"ok": True, "config": cfg.masked_dict()}


class TogglePayload(BaseModel):
    running: bool


@app.post("/api/bot/toggle")
async def toggle_bot(payload: TogglePayload) -> dict[str, Any]:
    engine.config.running = payload.running
    save_config(engine.config)
    state_word = "STARTED" if payload.running else "PAUSED"
    await engine._record_alert(
        "info",
        f"Bot {state_word}",
        f"Automated RSI(14) > {engine.config.entry_rsi_threshold:.0f} Short execution is now {state_word}.",
    )
    return {"ok": True, "running": engine.config.running}


@app.post("/api/scan")
async def manual_scan() -> dict[str, Any]:
    rows = await engine.run_market_scan(execute_entries=engine.config.running)
    return {"ok": True, "scanned": len(rows)}


@app.post("/api/positions/{position_id}/close")
async def manual_close_position(position_id: str) -> dict[str, Any]:
    ok, msg = await engine.close_position(
        position_id=position_id, reason="Manual Close from Control Panel"
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


class UpdateClosingTfPayload(BaseModel):
    closing_timeframe: str


@app.post("/api/positions/{position_id}/closing-tf")
async def change_position_closing_tf(
    position_id: str, payload: UpdateClosingTfPayload
) -> dict[str, Any]:
    ok, msg = await engine.update_position_closing_timeframe(
        position_id, payload.closing_timeframe
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


class SimulatePayload(BaseModel):
    symbol: Optional[str] = None


@app.post("/api/paper/simulate")
async def simulate_paper_trade(payload: SimulatePayload) -> dict[str, Any]:
    ok, msg = await engine.simulate_paper_test_trade(symbol=payload.symbol)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


class PaperResetPayload(BaseModel):
    balance: Optional[float] = None


@app.post("/api/paper/reset")
async def reset_paper(payload: PaperResetPayload) -> dict[str, Any]:
    await engine.reset_paper_account(new_balance=payload.balance)
    return {"ok": True, "balance": engine.state.paper_balance_usdt}


class TelegramTestPayload(BaseModel):
    bot_token: Optional[str] = None
    chat_id: Optional[str] = None


@app.post("/api/telegram/test")
async def test_telegram(payload: TelegramTestPayload) -> dict[str, Any]:
    cfg = engine.config
    tok = (
        payload.bot_token.strip()
        if payload.bot_token and "••••" not in payload.bot_token
        else cfg.effective_telegram_token()
    )
    cid = (
        payload.chat_id.strip()
        if payload.chat_id
        else cfg.effective_telegram_chat_id()
    )
    mode_pos = [p for p in engine.state.open_positions if p.mode == cfg.mode]
    test_text = (
        engine.telegram.format_hourly_status(mode_pos)
        if mode_pos
        else "Telegram connected"
    )
    ok, msg = await engine.telegram.send(tok, cid, test_text)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": f"Sent: {test_text.replace(chr(10), ' | ')}"}


@app.post("/api/telegram/status-now")
async def send_telegram_status_now() -> dict[str, Any]:
    ok, msg = await engine.send_hourly_trade_status(force=True)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


class BinanceVerifyPayload(BaseModel):
    mode: str = "testnet"
    api_key: Optional[str] = None
    api_secret: Optional[str] = None


@app.post("/api/binance/verify")
async def verify_binance_keys(payload: BinanceVerifyPayload) -> dict[str, Any]:
    cfg = engine.config
    target_mode = "testnet" if payload.mode == "testnet" else "live"
    key = (
        payload.api_key.strip()
        if payload.api_key and "••••" not in payload.api_key
        else cfg.effective_binance_key()
    )
    sec = (
        payload.api_secret.strip()
        if payload.api_secret and "••••" not in payload.api_secret
        else cfg.effective_binance_secret()
    )
    try:
        await engine.binance.sync_server_time(target_mode)
        bal = await engine.binance.get_usdt_futures_balance(key, sec, target_mode)
        hedge = await engine.binance.is_hedge_mode(key, sec, target_mode)
        pos_mode = "Hedge Mode (SHORT side)" if hedge else "One-Way Mode (BOTH + ReduceOnly)"
        return {
            "ok": True,
            "wallet_balance_usdt": round(bal["wallet_balance"], 2),
            "available_balance_usdt": round(bal["available_balance"], 2),
            "position_mode": pos_mode,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class BacktestRequestPayload(BaseModel):
    opening_timeframe: str = "4h"
    closing_timeframe: str = "4h"
    entry_rsi: float = 90.0
    exit_rsi: float = 60.0
    initial_capital: float = 500.0
    capital_pct_per_trade: float = 10.0
    max_open_trades: int = 2
    intrabar_trigger: bool = True
    max_coins: int = 25
    custom_symbols_csv: str = ""
    lookback_bars: int = 1000
    use_imbalance_filter: bool = False
    max_entry_imbalance: float = 0.0
    stop_loss_pct: float = 0.0


@app.post("/api/backtest")
async def execute_backtest(payload: BacktestRequestPayload) -> dict[str, Any]:
    custom_list = (
        [s.strip().upper() for s in payload.custom_symbols_csv.split(",") if s.strip()]
        if payload.custom_symbols_csv.strip()
        else None
    )
    res = await run_backtest(
        engine.binance,
        opening_timeframe=payload.opening_timeframe,
        closing_timeframe=payload.closing_timeframe,
        entry_rsi=payload.entry_rsi,
        exit_rsi=payload.exit_rsi,
        initial_capital=payload.initial_capital,
        capital_pct_per_trade=payload.capital_pct_per_trade,
        max_open_trades=payload.max_open_trades,
        intrabar_trigger=payload.intrabar_trigger,
        max_coins=payload.max_coins,
        custom_symbols=custom_list,
        mode=engine.config.mode,
        lookback_bars=payload.lookback_bars,
        use_imbalance_filter=payload.use_imbalance_filter,
        max_entry_imbalance=payload.max_entry_imbalance,
        stop_loss_pct=max(0.0, min(95.0, float(payload.stop_loss_pct))),
    )
    if "error" in res and not res.get("equity_curve"):
        raise HTTPException(status_code=400, detail=res["error"])
    return res


@app.get("/api/download-project")
async def download_project_zip():
    """Bundle clean bot source code + 1-click Windows/Mac/Linux launchers as a .zip file."""
    import io
    import zipfile
    from fastapi.responses import Response

    excluded_dirs = {"data", ".venv", "venv", "__pycache__", ".git", ".pytest_cache"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(BASE_DIR.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(BASE_DIR)
            if any(part in excluded_dirs for part in rel.parts):
                continue
            if file_path.suffix in {".pyc", ".pyo", ".tmp"}:
                continue
            zf.write(file_path, arcname=str(rel))

    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="binance-rsi-short-bot-v2.2.zip"'
        },
    )

