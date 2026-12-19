"""Exact Wilder's RMA RSI(14) indicator matching Binance & TradingView charts."""

from __future__ import annotations

from typing import Optional, Sequence


def _wilder_rma_state(
    closes: Sequence[float], period: int = 14
) -> Optional[tuple[float, float]]:
    """Return (avg_gain, avg_loss) after processing all closes using Wilder's RMA."""
    if period < 1 or len(closes) < period + 1:
        return None

    gains_sum = 0.0
    losses_sum = 0.0
    for i in range(1, period + 1):
        delta = float(closes[i]) - float(closes[i - 1])
        if delta > 0.0:
            gains_sum += delta
        elif delta < 0.0:
            losses_sum -= delta

    avg_gain = gains_sum / period
    avg_loss = losses_sum / period

    for i in range(period + 1, len(closes)):
        delta = float(closes[i]) - float(closes[i - 1])
        gain = delta if delta > 0.0 else 0.0
        loss = -delta if delta < 0.0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period

    return avg_gain, avg_loss


def _rsi_from_averages(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0.0 and avg_gain == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def compute_rsi_series(
    closes: Sequence[float], period: int = 14
) -> list[Optional[float]]:
    """Compute full Wilder's RMA RSI series aligned 1:1 with `closes`."""
    n = len(closes)
    result: list[Optional[float]] = [None] * n
    if period < 1 or n < period + 1:
        return result

    gains_sum = 0.0
    losses_sum = 0.0
    for i in range(1, period + 1):
        delta = float(closes[i]) - float(closes[i - 1])
        if delta > 0.0:
            gains_sum += delta
        elif delta < 0.0:
            losses_sum -= delta

    avg_gain = gains_sum / period
    avg_loss = losses_sum / period
    result[period] = _rsi_from_averages(avg_gain, avg_loss)

    for i in range(period + 1, n):
        delta = float(closes[i]) - float(closes[i - 1])
        gain = delta if delta > 0.0 else 0.0
        loss = -delta if delta < 0.0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        result[i] = _rsi_from_averages(avg_gain, avg_loss)

    return result


def compute_latest_rsi(
    closes: Sequence[float], period: int = 14
) -> Optional[float]:
    """Compute the latest Wilder's RMA RSI value from historical + live candle closes."""
    state = _wilder_rma_state(closes, period=period)
    if state is None:
        return None
    return _rsi_from_averages(state[0], state[1])


def estimate_price_for_target_rsi(
    closed_closes: Sequence[float],
    target_rsi: float,
    period: int = 14,
) -> Optional[float]:
    """Exact algebraic price on the currently open candle required to touch `target_rsi`.

    `closed_closes` should contain all completed candle closes prior to the currently
    forming live candle (i.e. `all_closes[:-1]`).
    """
    if not (0.0 < target_rsi < 100.0):
        return None
    state = _wilder_rma_state(closed_closes, period=period)
    if state is None:
        return None

    prev_avg_gain, prev_avg_loss = state
    prev_close = float(closed_closes[-1])
    target_rs = target_rsi / (100.0 - target_rsi)

    # Check if a downward move (loss >= 0, gain = 0) reaches target_rsi
    if target_rs > 0.0:
        required_loss = ((prev_avg_gain / target_rs) - prev_avg_loss) * (period - 1)
        if required_loss >= 0.0:
            est_price = prev_close - required_loss
            return est_price if est_price > 0.0 else None

    # Otherwise check an upward move (gain >= 0, loss = 0)
    required_gain = (target_rs * prev_avg_loss - prev_avg_gain) * (period - 1)
    if required_gain >= 0.0:
        return prev_close + required_gain

    return None


def compute_rsi_and_target_series(
    closes: Sequence[float],
    target_rsi: float,
    period: int = 14,
) -> tuple[list[Optional[float]], list[Optional[float]]]:
    """Single-pass O(N) computation of Wilder's RSI series and intrabar target-RSI trigger prices."""
    n = len(closes)
    rsis: list[Optional[float]] = [None] * n
    targets: list[Optional[float]] = [None] * n
    if period < 1 or n < period + 1 or not (0.0 < target_rsi < 100.0):
        return rsis, targets

    gains_sum = 0.0
    losses_sum = 0.0
    for i in range(1, period + 1):
        delta = float(closes[i]) - float(closes[i - 1])
        if delta > 0.0:
            gains_sum += delta
        elif delta < 0.0:
            losses_sum -= delta

    avg_gain = gains_sum / period
    avg_loss = losses_sum / period
    rsis[period] = _rsi_from_averages(avg_gain, avg_loss)
    target_rs = target_rsi / (100.0 - target_rsi)

    for i in range(period + 1, n):
        prev_close = float(closes[i - 1])
        req_loss = ((avg_gain / target_rs) - avg_loss) * (period - 1)
        if req_loss >= 0.0:
            est = prev_close - req_loss
            targets[i] = est if est > 0.0 else None
        else:
            req_gain = (target_rs * avg_loss - avg_gain) * (period - 1)
            if req_gain >= 0.0:
                targets[i] = prev_close + req_gain

        delta = float(closes[i]) - prev_close
        gain = delta if delta > 0.0 else 0.0
        loss = -delta if delta < 0.0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        rsis[i] = _rsi_from_averages(avg_gain, avg_loss)

    return rsis, targets


class WilderBaseState:
    """Pre-computed Wilder RMA state from closed historical candles (valid until current candle closes)."""

    __slots__ = ("avg_gain", "avg_loss", "prev_close", "period", "bar_close_time_ms")

    def __init__(
        self,
        avg_gain: float,
        avg_loss: float,
        prev_close: float,
        period: int,
        bar_close_time_ms: int,
    ) -> None:
        self.avg_gain = avg_gain
        self.avg_loss = avg_loss
        self.prev_close = prev_close
        self.period = period
        self.bar_close_time_ms = bar_close_time_ms


def build_wilder_base_state(
    closed_closes: Sequence[float],
    bar_close_time_ms: int,
    period: int = 14,
) -> Optional[WilderBaseState]:
    state = _wilder_rma_state(closed_closes, period=period)
    if state is None:
        return None
    return WilderBaseState(
        avg_gain=state[0],
        avg_loss=state[1],
        prev_close=float(closed_closes[-1]),
        period=period,
        bar_close_time_ms=bar_close_time_ms,
    )


def fast_rsi_from_base(base: WilderBaseState, live_price: float) -> float:
    """O(1) exact live Wilder's RSI given cached closed-candle base state + live tick price."""
    delta = float(live_price) - base.prev_close
    gain = delta if delta > 0.0 else 0.0
    loss = -delta if delta < 0.0 else 0.0
    p = base.period
    ag = (base.avg_gain * (p - 1) + gain) / p
    al = (base.avg_loss * (p - 1) + loss) / p
    return _rsi_from_averages(ag, al)


def fast_target_price_from_base(
    base: WilderBaseState, target_rsi: float
) -> Optional[float]:
    if not (0.0 < target_rsi < 100.0):
        return None
    target_rs = target_rsi / (100.0 - target_rsi)
    p = base.period
    req_loss = ((base.avg_gain / target_rs) - base.avg_loss) * (p - 1)
    if req_loss >= 0.0:
        est = base.prev_close - req_loss
        return est if est > 0.0 else None
    req_gain = (target_rs * base.avg_loss - base.avg_gain) * (p - 1)
    if req_gain >= 0.0:
        return base.prev_close + req_gain
    return None


