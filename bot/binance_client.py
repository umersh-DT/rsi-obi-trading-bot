"""Async Binance USDⓈ-M Perpetual Futures client (Live, Testnet, and Public Mainnet Data)."""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Any, Optional
from urllib.parse import urlencode

import httpx


FAPI_MAINNET = "https://fapi.binance.com"
FAPI_TESTNET = "https://testnet.binancefuture.com"
VISION_MAINNET = "https://data-api.binance.vision"


@dataclass
class SymbolSpec:
    symbol: str
    step_size: Decimal
    min_qty: Decimal
    min_notional: Decimal
    price_precision: int = 4

    def round_quantity(self, raw_qty: float) -> tuple[float, str]:
        qty_dec = Decimal(str(max(0.0, raw_qty)))
        if self.step_size > 0:
            steps = (qty_dec / self.step_size).to_integral_value(rounding=ROUND_DOWN)
            rounded = steps * self.step_size
        else:
            rounded = qty_dec.quantize(Decimal("0.0001"), rounding=ROUND_DOWN)

        if rounded < self.min_qty:
            return 0.0, "0"

        formatted = format(rounded.normalize(), "f")
        if "." in formatted:
            formatted = formatted.rstrip("0").rstrip(".") or "0"
        return float(rounded), formatted


@dataclass
class KlineBar:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: int
    quote_volume: float
    is_closed: bool
    taker_buy_volume: float = 0.0
    taker_buy_quote_volume: float = 0.0

    @property
    def taker_imbalance(self) -> float:
        """Taker Order Flow Imbalance (OFI) in [-1.0, +1.0]: (buy - sell) / total."""
        if self.quote_volume > 0.0 and self.taker_buy_quote_volume > 0.0:
            ratio = self.taker_buy_quote_volume / self.quote_volume
            return max(-1.0, min(1.0, 2.0 * ratio - 1.0))
        if self.volume > 0.0 and self.taker_buy_volume > 0.0:
            ratio = self.taker_buy_volume / self.volume
            return max(-1.0, min(1.0, 2.0 * ratio - 1.0))
        return 0.0


class BinanceFuturesAPIError(RuntimeError):
    def __init__(self, code: int | str, message: str) -> None:
        super().__init__(f"Binance API [{code}]: {message}")
        self.code = code
        self.api_message = message


class BinanceFuturesClient:
    """Handles public market scanning and authenticated USDⓈ-M Perpetual Futures execution."""

    def __init__(self) -> None:
        self._client: Optional[httpx.AsyncClient] = None
        self._time_offset_ms: int = 0
        self._fapi_mainnet_accessible: Optional[bool] = None
        self._symbol_specs: dict[str, SymbolSpec] = {}
        self._perp_symbols_set: set[str] = set()
        self._specs_loaded_at: float = 0.0
        self.feed_label: str = "Initializing..."

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(12.0, connect=6.0),
                limits=httpx.Limits(max_connections=30, max_keepalive_connections=15),
            )
        return self._client

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def _check_fapi_mainnet(self) -> bool:
        if self._fapi_mainnet_accessible is not None:
            return self._fapi_mainnet_accessible
        client = await self._http()
        try:
            resp = await client.get(f"{FAPI_MAINNET}/fapi/v1/ping", timeout=4.0)
            self._fapi_mainnet_accessible = resp.status_code == 200
        except Exception:
            self._fapi_mainnet_accessible = False
        return self._fapi_mainnet_accessible

    def _trading_base_url(self, mode: str) -> str:
        return FAPI_TESTNET if mode == "testnet" else FAPI_MAINNET

    async def ensure_exchange_specs(self, mode: str = "paper") -> dict[str, SymbolSpec]:
        """Load Perpetual Futures contract specs (LOT_SIZE, MIN_NOTIONAL)."""
        if self._symbol_specs and (time.time() - self._specs_loaded_at) < 1800:
            return self._symbol_specs

        client = await self._http()
        fapi_ok = await self._check_fapi_mainnet()
        if mode == "testnet":
            info_url = f"{FAPI_TESTNET}/fapi/v1/exchangeInfo"
        elif fapi_ok:
            info_url = f"{FAPI_MAINNET}/fapi/v1/exchangeInfo"
        else:
            # Load official Perpetual Futures contract specs from Binance Futures Testnet
            info_url = f"{FAPI_TESTNET}/fapi/v1/exchangeInfo"

        resp = await client.get(info_url)
        resp.raise_for_status()
        data = resp.json()

        specs: dict[str, SymbolSpec] = {}
        perp_set: set[str] = set()
        for sym_obj in data.get("symbols", []):
            if (
                sym_obj.get("quoteAsset") != "USDT"
                or sym_obj.get("contractType") != "PERPETUAL"
                or sym_obj.get("status") != "TRADING"
            ):
                continue
            sym = sym_obj["symbol"]
            perp_set.add(sym)

            step_size = Decimal("0.001")
            min_qty = Decimal("0.001")
            min_notional = Decimal("5.0")
            for flt in sym_obj.get("filters", []):
                ftype = flt.get("filterType")
                if ftype == "LOT_SIZE":
                    step_size = Decimal(str(flt.get("stepSize", "0.001")))
                    min_qty = Decimal(str(flt.get("minQty", "0.001")))
                elif ftype == "MIN_NOTIONAL":
                    min_notional = Decimal(str(flt.get("notional", "5.0")))

            specs[sym] = SymbolSpec(
                symbol=sym,
                step_size=step_size,
                min_qty=min_qty,
                min_notional=min_notional,
                price_precision=int(sym_obj.get("pricePrecision", 4)),
            )

        if specs:
            self._symbol_specs = specs
            self._perp_symbols_set = perp_set
            self._specs_loaded_at = time.time()
        return self._symbol_specs

    async def fetch_active_usdt_tickers(
        self,
        mode: str = "paper",
        min_quote_volume: float = 5_000_000.0,
        excluded_symbols: Optional[set[str]] = None,
    ) -> list[dict[str, Any]]:
        """Fetch 24h tickers for active Binance USDT Perpetual pairs."""
        await self.ensure_exchange_specs(mode=mode)
        excluded = excluded_symbols or set()
        client = await self._http()
        fapi_ok = await self._check_fapi_mainnet()

        if mode == "testnet":
            url = f"{FAPI_TESTNET}/fapi/v1/ticker/24hr"
            self.feed_label = "Binance USDⓈ-M Futures Testnet"
            filter_to_perps = True
        elif fapi_ok:
            url = f"{FAPI_MAINNET}/fapi/v1/ticker/24hr"
            self.feed_label = "Binance USDⓈ-M Futures Mainnet"
            filter_to_perps = True
        else:
            # Geo-restricted host fallback (HTTP 451 on fapi.binance.com):
            # Use official Binance Mainnet Vision data intersected with Perpetual contracts
            url = f"{VISION_MAINNET}/api/v3/ticker/24hr"
            self.feed_label = "Binance Mainnet Live Feed (Vision API)"
            filter_to_perps = True

        resp = await client.get(url)
        resp.raise_for_status()
        rows = resp.json()

        valid: list[dict[str, Any]] = []
        for item in rows:
            sym = item.get("symbol", "")
            if not sym.endswith("USDT") or sym in excluded:
                continue
            if filter_to_perps and self._perp_symbols_set and sym not in self._perp_symbols_set:
                continue
            qvol = float(item.get("quoteVolume", 0.0) or 0.0)
            last_price = float(item.get("lastPrice", 0.0) or 0.0)
            if last_price <= 0.0 or qvol < min_quote_volume:
                continue
            valid.append(
                {
                    "symbol": sym,
                    "lastPrice": last_price,
                    "priceChangePercent": float(item.get("priceChangePercent", 0.0) or 0.0),
                    "quoteVolume": qvol,
                }
            )

        # Prioritize strong upside movers (most likely to approach RSI > 90) + top liquid pairs
        valid.sort(
            key=lambda x: (x["priceChangePercent"] > 3.0, x["priceChangePercent"], x["quoteVolume"]),
            reverse=True,
        )
        return valid

    async def fetch_top_gainers_and_losers(
        self,
        mode: str = "paper",
        top_n: int = 25,
        min_quote_volume: float = 5_000_000.0,
        excluded_symbols: Optional[set[str]] = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Fetch active USDT perpetuals split into Top N 24h Gainers and Top N 24h Losers."""
        all_tickers = await self.fetch_active_usdt_tickers(
            mode=mode,
            min_quote_volume=min_quote_volume,
            excluded_symbols=excluded_symbols,
        )
        gainers = sorted(all_tickers, key=lambda x: x["priceChangePercent"], reverse=True)[:top_n]
        losers = sorted(all_tickers, key=lambda x: x["priceChangePercent"])[:top_n]
        return {"gainers": gainers, "losers": losers}

    async def fetch_klines(
        self,
        symbol: str,
        interval: str,
        limit: int = 250,
        mode: str = "paper",
        end_time: Optional[int] = None,
    ) -> list[KlineBar]:
        """Fetch historical + currently open live kline bars."""
        client = await self._http()
        fapi_ok = await self._check_fapi_mainnet()

        if mode == "testnet":
            url = f"{FAPI_TESTNET}/fapi/v1/klines"
        elif fapi_ok:
            url = f"{FAPI_MAINNET}/fapi/v1/klines"
        else:
            url = f"{VISION_MAINNET}/api/v3/klines"

        params: dict[str, Any] = {
            "symbol": symbol,
            "interval": interval,
            "limit": min(1500 if (mode == "testnet" or fapi_ok) else 1000, max(1, limit)),
        }
        if end_time is not None:
            params["endTime"] = int(end_time)

        resp = await client.get(url, params=params)
        resp.raise_for_status()
        raw = resp.json()
        now_ms = int(time.time() * 1000)

        bars: list[KlineBar] = []
        for row in raw:
            close_time = int(row[6])
            bars.append(
                KlineBar(
                    open_time=int(row[0]),
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                    volume=float(row[5]),
                    close_time=close_time,
                    quote_volume=float(row[7]),
                    is_closed=now_ms > close_time,
                    taker_buy_volume=float(row[9]) if len(row) > 9 else 0.0,
                    taker_buy_quote_volume=float(row[10]) if len(row) > 10 else 0.0,
                )
            )
        return bars

    async def fetch_klines_paginated(
        self,
        symbol: str,
        interval: str,
        target_bars: int = 1500,
        mode: str = "paper",
    ) -> list[KlineBar]:
        """Fetch extended historical klines by walking backward via endTime."""
        fapi_ok = await self._check_fapi_mainnet()
        page_limit = 1000 if not (mode == "testnet" or fapi_ok) else 1500
        remaining = max(60, int(target_bars))
        end_time: Optional[int] = None
        chunks: list[list[KlineBar]] = []

        while remaining > 0:
            batch_size = min(page_limit, remaining)
            batch = await self.fetch_klines(
                symbol=symbol,
                interval=interval,
                limit=batch_size,
                mode=mode,
                end_time=end_time,
            )
            if not batch:
                break
            chunks.append(batch)
            remaining -= len(batch)
            if len(batch) < batch_size:
                break
            next_end = batch[0].open_time - 1
            if end_time is not None and next_end >= end_time:
                break
            end_time = next_end

        if not chunks:
            return []

        merged: dict[int, KlineBar] = {}
        for chunk in reversed(chunks):
            for bar in chunk:
                merged[bar.open_time] = bar
        return [merged[t] for t in sorted(merged.keys())]

    async def fetch_order_book_imbalance(
        self,
        symbol: str,
        limit: int = 20,
        mode: str = "paper",
    ) -> Optional[dict[str, float]]:
        """Fetch live L2 order book depth and compute notional Bid/Ask imbalance in [-1, +1].

        Negative OBI => ask-heavy book (selling pressure, favorable for SHORT).
        Positive OBI => bid-heavy book (buying support, unfavorable for SHORT).
        """
        valid_limits = (5, 10, 20, 50, 100)
        depth_limit = min(valid_limits, key=lambda v: abs(v - int(limit)))

        client = await self._http()
        fapi_ok = await self._check_fapi_mainnet()
        if mode == "testnet":
            url = f"{FAPI_TESTNET}/fapi/v1/depth"
        elif fapi_ok:
            url = f"{FAPI_MAINNET}/fapi/v1/depth"
        else:
            url = f"{VISION_MAINNET}/api/v3/depth"

        try:
            resp = await client.get(url, params={"symbol": symbol, "limit": depth_limit})
            resp.raise_for_status()
            data = resp.json()
            bids = data.get("bids", [])
            asks = data.get("asks", [])
            if not bids or not asks:
                return None

            bid_notional = sum(float(p) * float(q) for p, q in bids)
            ask_notional = sum(float(p) * float(q) for p, q in asks)
            total = bid_notional + ask_notional
            if total <= 0.0:
                return None

            obi = (bid_notional - ask_notional) / total
            best_bid = float(bids[0][0])
            best_ask = float(asks[0][0])
            mid = (best_bid + best_ask) / 2.0
            spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 0 else 0.0
            return {
                "obi": round(obi, 4),
                "bid_notional": round(bid_notional, 2),
                "ask_notional": round(ask_notional, 2),
                "spread_bps": round(spread_bps, 2),
                "levels": float(depth_limit),
            }
        except Exception:
            return None

    async def fetch_all_live_prices(self, mode: str = "paper") -> dict[str, float]:
        """Fetch latest trade prices for ALL symbols in a single lightweight request (API weight 2)."""
        client = await self._http()
        fapi_ok = await self._check_fapi_mainnet()

        if mode == "testnet":
            url = f"{FAPI_TESTNET}/fapi/v1/ticker/price"
        elif fapi_ok:
            url = f"{FAPI_MAINNET}/fapi/v1/ticker/price"
        else:
            url = f"{VISION_MAINNET}/api/v3/ticker/price"

        resp = await client.get(url)
        resp.raise_for_status()
        rows = resp.json()
        return {
            item["symbol"]: float(item["price"])
            for item in rows
            if "symbol" in item and "price" in item
        }

    # -------------------------------------------------------------------------
    # Authenticated USDⓈ-M Perpetual Futures Endpoints (Testnet & Production)
    # -------------------------------------------------------------------------

    async def sync_server_time(self, mode: str) -> None:
        base = self._trading_base_url(mode)
        client = await self._http()
        resp = await client.get(f"{base}/fapi/v1/time")
        resp.raise_for_status()
        server_ms = int(resp.json()["serverTime"])
        self._time_offset_ms = server_ms - int(time.time() * 1000)

    async def _signed_request(
        self,
        method: str,
        path: str,
        api_key: str,
        api_secret: str,
        mode: str,
        params: Optional[dict[str, Any]] = None,
    ) -> Any:
        if not api_key or not api_secret:
            raise BinanceFuturesAPIError("AUTH", "Binance API Key and Secret are required.")

        base = self._trading_base_url(mode)
        client = await self._http()
        req_params: dict[str, Any] = dict(params or {})
        req_params["recvWindow"] = 10000
        req_params["timestamp"] = int(time.time() * 1000) + self._time_offset_ms

        query_str = urlencode(req_params)
        signature = hmac.new(
            api_secret.encode("utf-8"),
            query_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        full_url = f"{base}{path}?{query_str}&signature={signature}"
        headers = {"X-MBX-APIKEY": api_key}

        resp = await client.request(method, full_url, headers=headers)
        if resp.status_code == 451:
            raise BinanceFuturesAPIError(
                451,
                "fapi.binance.com returned HTTP 451 (US geo-restricted server IP). "
                "Run Live mode from a non-US server/PC or test with Binance Futures Testnet.",
            )
        data = resp.json()
        if resp.status_code >= 400:
            code = data.get("code", resp.status_code) if isinstance(data, dict) else resp.status_code
            msg = data.get("msg", resp.text) if isinstance(data, dict) else resp.text
            # Retry once if timestamp drifted (-1021)
            if code == -1021:
                await self.sync_server_time(mode)
                req_params["timestamp"] = int(time.time() * 1000) + self._time_offset_ms
                q2 = urlencode(req_params)
                sig2 = hmac.new(api_secret.encode("utf-8"), q2.encode("utf-8"), hashlib.sha256).hexdigest()
                resp2 = await client.request(method, f"{base}{path}?{q2}&signature={sig2}", headers=headers)
                data2 = resp2.json()
                if resp2.status_code < 400:
                    return data2
            raise BinanceFuturesAPIError(code, str(msg))
        return data

    async def get_usdt_futures_balance(
        self, api_key: str, api_secret: str, mode: str
    ) -> dict[str, float]:
        rows = await self._signed_request(
            "GET", "/fapi/v2/balance", api_key, api_secret, mode
        )
        for item in rows:
            if item.get("asset") == "USDT":
                return {
                    "wallet_balance": float(item.get("balance", 0.0)),
                    "cross_wallet_balance": float(item.get("crossWalletBalance", 0.0)),
                    "available_balance": float(item.get("availableBalance", 0.0)),
                }
        return {"wallet_balance": 0.0, "cross_wallet_balance": 0.0, "available_balance": 0.0}

    async def is_hedge_mode(self, api_key: str, api_secret: str, mode: str) -> bool:
        data = await self._signed_request(
            "GET", "/fapi/v1/positionSide/dual", api_key, api_secret, mode
        )
        return bool(data.get("dualSidePosition", False))

    async def prepare_symbol_margin_and_leverage(
        self,
        symbol: str,
        margin_mode: str,
        leverage: int,
        api_key: str,
        api_secret: str,
        mode: str,
    ) -> None:
        # 1. Ensure margin mode (e.g. CROSSED)
        try:
            await self._signed_request(
                "POST",
                "/fapi/v1/marginType",
                api_key,
                api_secret,
                mode,
                params={"symbol": symbol, "marginType": margin_mode},
            )
        except BinanceFuturesAPIError as exc:
            # -4046 = "No need to change margin type" (already CROSSED)
            if exc.code != -4046:
                raise

        # 2. Ensure leverage (e.g. 1x)
        await self._signed_request(
            "POST",
            "/fapi/v1/leverage",
            api_key,
            api_secret,
            mode,
            params={"symbol": symbol, "leverage": int(leverage)},
        )

    async def place_open_short_order(
        self,
        *,
        symbol: str,
        quantity_str: str,
        margin_mode: str,
        leverage: int,
        api_key: str,
        api_secret: str,
        mode: str,
    ) -> dict[str, Any]:
        await self.prepare_symbol_margin_and_leverage(
            symbol=symbol,
            margin_mode=margin_mode,
            leverage=leverage,
            api_key=api_key,
            api_secret=api_secret,
            mode=mode,
        )
        hedge = await self.is_hedge_mode(api_key, api_secret, mode)
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": "SELL",
            "type": "MARKET",
            "quantity": quantity_str,
            "newOrderRespType": "RESULT",
        }
        if hedge:
            params["positionSide"] = "SHORT"

        return await self._signed_request(
            "POST", "/fapi/v1/order", api_key, api_secret, mode, params=params
        )

    async def place_close_short_order(
        self,
        *,
        symbol: str,
        fallback_qty: float,
        api_key: str,
        api_secret: str,
        mode: str,
    ) -> Optional[dict[str, Any]]:
        """Close open SHORT position by querying exact live position size first."""
        await self.ensure_exchange_specs(mode=mode)
        hedge = await self.is_hedge_mode(api_key, api_secret, mode)
        positions = await self._signed_request(
            "GET",
            "/fapi/v2/positionRisk",
            api_key,
            api_secret,
            mode,
            params={"symbol": symbol},
        )

        live_short_qty = 0.0
        for pos in positions:
            amt = float(pos.get("positionAmt", 0.0))
            pside = pos.get("positionSide", "BOTH")
            if hedge and pside == "SHORT" and abs(amt) > 0:
                live_short_qty = abs(amt)
                break
            if not hedge and pside == "BOTH" and amt < 0:
                live_short_qty = abs(amt)
                break

        if live_short_qty <= 0.0:
            # Already closed externally on Binance
            return None

        spec = self._symbol_specs.get(symbol)
        if spec:
            _, qty_str = spec.round_quantity(live_short_qty)
        else:
            qty_str = f"{live_short_qty:g}"

        params: dict[str, Any] = {
            "symbol": symbol,
            "side": "BUY",
            "type": "MARKET",
            "quantity": qty_str,
            "newOrderRespType": "RESULT",
        }
        if hedge:
            params["positionSide"] = "SHORT"
        else:
            params["reduceOnly"] = "true"

        return await self._signed_request(
            "POST", "/fapi/v1/order", api_key, api_secret, mode, params=params
        )

    async def has_open_exchange_position(
        self, symbol: str, api_key: str, api_secret: str, mode: str
    ) -> bool:
        """Check live Binance /fapi/v2/positionRisk to guarantee 1 coin = max 1 open trade."""
        positions = await self._signed_request(
            "GET",
            "/fapi/v2/positionRisk",
            api_key,
            api_secret,
            mode,
            params={"symbol": symbol.upper().strip()},
        )
        for pos in positions:
            if abs(float(pos.get("positionAmt", 0.0) or 0.0)) > 0.0:
                return True
        return False

    async def fetch_live_positions_map(
        self, api_key: str, api_secret: str, mode: str
    ) -> tuple[dict[str, dict[str, Any]], set[str]]:
        """Return (active_short_positions_by_symbol, all_nonzero_position_symbols) from Binance."""
        rows = await self._signed_request(
            "GET", "/fapi/v2/positionRisk", api_key, api_secret, mode
        )
        shorts_map: dict[str, dict[str, Any]] = {}
        any_open_symbols: set[str] = set()

        for row in rows:
            sym = str(row.get("symbol", "")).upper().strip()
            amt = float(row.get("positionAmt", 0.0) or 0.0)
            if not sym or abs(amt) <= 0.0:
                continue
            any_open_symbols.add(sym)
            pside = str(row.get("positionSide", "BOTH")).upper()

            is_short = (pside == "BOTH" and amt < 0.0) or (pside == "SHORT" and abs(amt) > 0.0)
            if is_short:
                entry_p = float(row.get("entryPrice", 0.0) or 0.0)
                mark_p = float(row.get("markPrice", 0.0) or 0.0)
                upnl = float(row.get("unRealizedProfit", 0.0) or 0.0)
                lev = max(1, int(float(row.get("leverage", 1) or 1)))
                qty = abs(amt)
                notional = abs(float(row.get("notional", 0.0) or (qty * (mark_p or entry_p))))
                mtype = str(row.get("marginType", "cross")).upper()
                margin_mode = "ISOLATED" if "ISO" in mtype else "CROSSED"
                shorts_map[sym] = {
                    "symbol": sym,
                    "quantity": qty,
                    "entry_price": entry_p,
                    "mark_price": mark_p,
                    "unrealized_pnl": upnl,
                    "leverage": lev,
                    "notional_usdt": notional,
                    "margin_usdt": notional / lev,
                    "margin_mode": margin_mode,
                }

        return shorts_map, any_open_symbols

