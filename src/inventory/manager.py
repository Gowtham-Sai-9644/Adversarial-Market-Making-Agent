"""Inventory tracking, skewing, exposure calculation, and soft/hard liquidation manager.

Sign Convention:
    - position > 0: long inventory (holding base asset); reservation price shifts DOWN
      (r = fair - shift(q), shift > 0) to discourage buying and encourage selling.
    - position < 0: short inventory; reservation price shifts UP (shift < 0) to
      encourage buying back and discourage further selling.
    - side = +1: BUY, side = -1: SELL.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class InventoryConfig:
    """Configuration for inventory risk management (q > 0 means long)."""

    inv_gamma: float = 0.8
    horizon_h: float = 20.0
    floor_per_lot: float = 0.0005
    max_long: float = 30.0
    max_short: float = 30.0
    soft_liq: float = 0.6
    hard_liq: float = 0.85
    hard_liq_max_lots: float = 5.0
    hard_liq_slippage_ticks: int = 2


@dataclass(frozen=True, slots=True)
class TakeInstruction:
    """Reduce-only IOC taker order generated under hard liquidation."""

    side: int  # +1 buy, -1 sell
    limit_price: float
    qty: float


class InventoryManager:
    """Tracks position/exposure and computes reservation skew, size scaling, and liquidation."""

    def __init__(self, cfg: InventoryConfig | None = None, initial_position: float = 0.0) -> None:
        self.cfg = cfg or InventoryConfig()
        self.position: float = float(initial_position)
        self.avg_entry_price: float = 0.0

    def update_position(self, side: int, qty: float, price: float) -> float:
        """Update tracked inventory and average entry price after a fill."""
        if side not in (1, -1):
            raise ValueError(f"side must be +1 or -1, got {side}")
        if not (math.isfinite(qty) and qty > 0.0 and math.isfinite(price) and price > 0.0):
            raise ValueError(f"Invalid fill qty={qty} or price={price}")

        q_old = self.position
        q_new = q_old + side * qty
        if abs(q_old) < 1e-12:
            self.avg_entry_price = price
        elif (q_old > 0.0 and side > 0) or (q_old < 0.0 and side < 0):
            self.avg_entry_price = (abs(q_old) * self.avg_entry_price + qty * price) / (abs(q_old) + qty)
        elif abs(q_new) < 1e-12:
            self.avg_entry_price = 0.0
        elif (q_old > 0.0 and q_new < 0.0) or (q_old < 0.0 and q_new > 0.0):
            self.avg_entry_price = price

        self.position = 0.0 if abs(q_new) < 1e-12 else q_new
        if self.is_limit_reached(1) or self.is_limit_reached(-1):
            logger.warning("Inventory limit reached: position=%.2f", self.position)
        return self.position

    def net_exposure(self, mark_price: float, q: float | None = None) -> float:
        """Signed notional exposure (position * mark_price)."""
        pos = self.position if q is None else q
        return pos * mark_price

    def gross_exposure(self, mark_price: float, q: float | None = None) -> float:
        """Unsigned notional exposure (|position| * mark_price)."""
        pos = self.position if q is None else q
        return abs(pos) * mark_price

    def is_limit_reached(self, side: int, q: float | None = None) -> bool:
        """Return True if adding exposure on `side` (+1 buy, -1 sell) is at/beyond limit."""
        pos = self.position if q is None else q
        if side == 1:
            return pos >= self.cfg.max_long - 1e-12
        if side == -1:
            return -pos >= self.cfg.max_short - 1e-12
        raise ValueError(f"side must be +1 or -1, got {side}")

    def shift(self, q: float, sigma: float) -> float:
        """Inventory shift: q * max(inv_gamma * sigma^2 * H, floor_per_lot)."""
        per_lot = max(self.cfg.inv_gamma * (sigma * sigma) * self.cfg.horizon_h, self.cfg.floor_per_lot)
        return q * per_lot

    def reservation_price(self, fair: float, q: float, sigma: float) -> float:
        """Reservation price r = fair - shift(q)."""
        return fair - self.shift(q, sigma)

    def size_scale(self, q: float, side: int) -> float:
        """Return size multiplier in [0, 1]; reducing orders get 1.0, adding orders taper to 0."""
        if side not in (1, -1):
            raise ValueError(f"side must be +1 or -1, got {side}")
        if (q > 0.0 and side == -1) or (q < 0.0 and side == 1):
            return 1.0
        limit = self.cfg.max_long if side == 1 else self.cfg.max_short
        if limit <= 0.0:
            return 0.0
        return max(0.0, 1.0 - abs(q) / limit)

    def liquidation_mode(self, q: float) -> int:
        """0 = normal, 1 = soft (>=soft_liq), 2 = hard (>=hard_liq)."""
        limit = self.cfg.max_long if q >= 0.0 else self.cfg.max_short
        if limit <= 0.0:
            return 2
        ratio = abs(q) / limit
        if ratio >= self.cfg.hard_liq:
            return 2
        if ratio >= self.cfg.soft_liq:
            return 1
        return 0

    def hard_liquidation_take(
        self,
        q: float,
        best_bid: float,
        best_ask: float,
        tick: float,
    ) -> TakeInstruction | None:
        """Return reduce-only IOC taker instruction if in hard liquidation mode (2)."""
        if self.liquidation_mode(q) < 2 or abs(q) < 1.0:
            return None
        qty = float(min(self.cfg.hard_liq_max_lots, math.floor(abs(q))))
        if qty < 1.0:
            return None
        slip = self.cfg.hard_liq_slippage_ticks * tick
        if q > 0.0:
            limit_px = max(tick, round(best_bid - slip, 6))
            return TakeInstruction(side=-1, limit_price=limit_px, qty=qty)
        limit_px = round(best_ask + slip, 6)
        return TakeInstruction(side=1, limit_price=limit_px, qty=qty)
