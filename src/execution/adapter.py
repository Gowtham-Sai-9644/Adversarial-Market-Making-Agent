"""Replaceable execution adapter protocol for live tournament venues."""

from __future__ import annotations

from typing import Protocol


class VenueExecutionAdapter(Protocol):
    """Protocol decoupling internal ExecutionEngine from an official tournament gateway."""

    def send_order(self, side: int, price: float, qty: float, reduce_only: bool = False) -> str: ...

    def cancel_order(self, order_id: str) -> bool: ...
