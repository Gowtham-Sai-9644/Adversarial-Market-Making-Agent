"""Shared test builders."""

from __future__ import annotations

from src.market_data.events import BookUpdate, TradeEvent


def make_book(
    ts: int,
    best_bid: float = 100.00,
    best_ask: float = 100.02,
    qty: float = 10.0,
    seq: int = 1,
    tick: float = 0.01,
) -> BookUpdate:
    bids = tuple((round(best_bid - i * tick, 6), qty * (1.0 + 0.4 * i)) for i in range(5))
    asks = tuple((round(best_ask + i * tick, 6), qty * (1.0 + 0.4 * i)) for i in range(5))
    return BookUpdate(ts=ts, bids=bids, asks=asks, seq=seq)


def make_trade(ts: int, price: float, qty: float, aggressor: int, seq: int = 2) -> TradeEvent:
    return TradeEvent(ts=ts, price=price, qty=qty, aggressor=aggressor, seq=seq)
