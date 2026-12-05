"""Stateful OrderBook representation with update validation and metric extraction."""

from __future__ import annotations

import logging

from src.market_data.events import BookUpdate, validate_book
from src.orderbook.analyzer import best_ask, best_bid, depth, microprice, mid, obi, ofi, spread

logger = logging.getLogger(__name__)


class OrderBook:
    """Validated L2 order book state tracker."""

    def __init__(self) -> None:
        self.current: BookUpdate | None = None
        self.previous: BookUpdate | None = None

    def apply_update(self, update: BookUpdate) -> tuple[bool, str]:
        """Validate and apply an L2 book update; rejects crossed/invalid snapshots."""
        ok, reason = validate_book(update)
        if not ok:
            logger.warning("Rejected invalid BookUpdate ts=%s seq=%s reason=%s", update.ts, update.seq, reason)
            return False, reason
        self.previous = self.current
        self.current = update
        return True, "ok"

    def best_bid(self) -> tuple[float, float] | None:
        return best_bid(self.current) if self.current is not None else None

    def best_ask(self) -> tuple[float, float] | None:
        return best_ask(self.current) if self.current is not None else None

    def mid_price(self) -> float | None:
        return mid(self.current) if self.current is not None else None

    def spread(self) -> float | None:
        return spread(self.current) if self.current is not None else None

    def obi(self, levels: int = 5) -> float:
        return obi(self.current, levels=levels) if self.current is not None else 0.0

    def microprice(self) -> float | None:
        return microprice(self.current) if self.current is not None else None

    def ofi(self) -> float:
        if self.current is None:
            return 0.0
        return ofi(self.previous, self.current)

    def depth(self, side: int | str, levels: int = 5) -> float:
        return depth(self.current, side, levels=levels) if self.current is not None else 0.0
