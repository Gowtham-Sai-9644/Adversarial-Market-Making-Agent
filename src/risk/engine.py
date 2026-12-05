"""Thread-safe pre-trade and equity-halt RiskEngine."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import threading
from typing import Iterable

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RiskConfig:
    """Hard risk boundaries enforced atomically before any order enters the market."""

    max_long: float = 30.0
    max_short: float = 30.0
    max_order_size: float = 10.0
    max_notional: float = 4000.0
    max_daily_loss: float = 150.0
    max_drawdown: float = 200.0
    stale_ms: int = 1000
    price_band_bps: float = 300.0


class RiskEngine:
    """Thread-safe risk engine (RLock) enforcing limits, bands, staleness, and halts."""

    def __init__(self, config: RiskConfig | None = None, initial_equity: float = 0.0) -> None:
        self.cfg = config or RiskConfig()
        self._lock = threading.RLock()
        self.start_equity: float = initial_equity
        self.peak_equity: float = initial_equity
        self.halted: bool = False
        self.halt_reason: str = ""

    def reset(self, initial_equity: float = 0.0) -> None:
        with self._lock:
            self.start_equity = initial_equity
            self.peak_equity = initial_equity
            self.halted = False
            self.halt_reason = ""

    def on_equity(self, equity: float) -> bool:
        """Update equity high-water mark and trip halt on daily loss or drawdown breach."""
        with self._lock:
            if not math.isfinite(equity):
                self.halted = True
                self.halt_reason = "non_finite_equity"
                logger.error("Emergency trading halt: %s", self.halt_reason)
                return True
            if equity > self.peak_equity:
                self.peak_equity = equity
            daily_loss = self.start_equity - equity
            drawdown = self.peak_equity - equity
            if daily_loss >= self.cfg.max_daily_loss:
                if not self.halted:
                    self.halted = True
                    self.halt_reason = f"max_daily_loss ({daily_loss:.2f} >= {self.cfg.max_daily_loss:.2f})"
                    logger.error("Emergency trading halt: %s", self.halt_reason)
            elif drawdown >= self.cfg.max_drawdown:
                if not self.halted:
                    self.halted = True
                    self.halt_reason = f"max_drawdown ({drawdown:.2f} >= {self.cfg.max_drawdown:.2f})"
                    logger.error("Emergency trading halt: %s", self.halt_reason)
            return self.halted

    def cancellation_instructions(
        self,
        active_order_ids: Iterable[str],
        *,
        now_ms: int | None = None,
        last_book_ts: int | None = None,
    ) -> list[str]:
        """Return order IDs that must be cancelled due to halt or stale market data."""
        with self._lock:
            stale = (
                now_ms is not None
                and (last_book_ts is None or (now_ms - last_book_ts) > self.cfg.stale_ms)
            )
            if self.halted or stale:
                return list(active_order_ids)
            return []

    def check_order(
        self,
        *,
        order_id: str,
        side: int,
        price: float,
        qty: float,
        now_ms: int,
        last_book_ts: int | None,
        last_mid: float | None,
        position: float,
        open_buy_qty: float,
        open_sell_qty: float,
        existing_order_ids: Iterable[str] = (),
        replacing_qty: float = 0.0,
        reduce_only: bool = False,
        is_modify: bool = False,
    ) -> tuple[bool, str]:
        """Atomically validate order against all risk invariants."""
        with self._lock:
            if not order_id:
                return False, "empty_order_id"
            if not is_modify and order_id in existing_order_ids:
                return False, "duplicate_order_id"
            if side not in (1, -1):
                return False, "bad_side"
            if not (math.isfinite(price) and math.isfinite(qty)):
                return False, "non_finite"
            if price <= 0.0 or qty <= 0.0:
                return False, "non_positive"
            if qty > self.cfg.max_order_size + 1e-12:
                return False, "max_order_size"

            if last_book_ts is None or (now_ms - last_book_ts) > self.cfg.stale_ms:
                return False, "stale_data"

            if last_mid is not None and last_mid > 0.0:
                bps_diff = abs(price - last_mid) / last_mid * 10_000.0
                if bps_diff > self.cfg.price_band_bps + 1e-9:
                    return False, "price_band"

            if reduce_only:
                if abs(position) < 1e-12:
                    return False, "reduce_only_flat"
                if (position > 0.0 and side == 1) or (position < 0.0 and side == -1):
                    return False, "reduce_only_wrong_side"
                same_open = open_buy_qty if side == 1 else open_sell_qty
                adj_reduce_open = max(0.0, same_open - replacing_qty)
                if adj_reduce_open + qty > abs(position) + 1e-12:
                    return False, "reduce_only_exceeds_pos"

            if self.halted and not reduce_only:
                return False, "halted"

            # Worst-case exposure check (excluding replacing_qty on modify)
            if side == 1:
                adj_open = max(0.0, open_buy_qty - replacing_qty)
                worst_pos = position + adj_open + qty
                if not reduce_only and worst_pos > self.cfg.max_long + 1e-12:
                    return False, "max_long"
                if not reduce_only and abs(worst_pos) * price > self.cfg.max_notional + 1e-9:
                    return False, "max_notional"
            else:
                adj_open = max(0.0, open_sell_qty - replacing_qty)
                worst_pos = position - adj_open - qty
                if not reduce_only and -worst_pos > self.cfg.max_short + 1e-12:
                    return False, "max_short"
                if not reduce_only and abs(worst_pos) * price > self.cfg.max_notional + 1e-9:
                    return False, "max_notional"

            return True, "ok"
