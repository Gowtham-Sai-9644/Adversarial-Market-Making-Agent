"""Replaceable adapter interface for external tournament feeds."""

from __future__ import annotations

from typing import Protocol

from src.market_data.events import MarketEvent


class MarketFeedAdapter(Protocol):
    """Protocol decoupling external wire messages from internal MarketEvent schema."""

    def parse_message(self, raw_payload: dict) -> list[MarketEvent]: ...
