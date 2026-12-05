"""Unit tests for market_data schema, validation, MarketState, replay, and JSONL."""

from __future__ import annotations

import math
from pathlib import Path

from src.market_data.events import (
    BookUpdate,
    MarketState,
    TradeEvent,
    from_jsonl,
    replay,
    to_jsonl,
    validate_book,
    validate_trade,
)


def test_validate_book_valid_and_rejections() -> None:
    good = BookUpdate(ts=1000, bids=((100.0, 5.0), (99.99, 10.0)), asks=((100.02, 4.0), (100.05, 8.0)), seq=1)
    assert validate_book(good) == (True, "ok")

    assert validate_book(BookUpdate(ts=1000, bids=(), asks=((100.02, 4.0),), seq=1)) == (False, "empty_side")
    assert validate_book(BookUpdate(ts=1000, bids=((100.0, 5.0),), asks=(), seq=1)) == (False, "empty_side")
    assert validate_book(BookUpdate(ts=1000, bids=((math.nan, 5.0),), asks=((100.02, 4.0),), seq=1)) == (False, "non_finite_level")
    assert validate_book(BookUpdate(ts=1000, bids=((100.0, 0.0),), asks=((100.02, 4.0),), seq=1)) == (False, "non_positive_level")
    assert validate_book(BookUpdate(ts=1000, bids=((99.9, 5.0), (100.0, 5.0)), asks=((100.02, 4.0),), seq=1)) == (False, "unsorted_bids")
    assert validate_book(BookUpdate(ts=1000, bids=((100.0, 5.0),), asks=((100.05, 4.0), (100.02, 4.0)), seq=1)) == (False, "unsorted_asks")
    assert validate_book(BookUpdate(ts=1000, bids=((100.05, 5.0),), asks=((100.02, 4.0),), seq=1)) == (False, "crossed_book")


def test_validate_trade() -> None:
    assert validate_trade(TradeEvent(ts=1000, price=100.01, qty=3.0, aggressor=1, seq=2)) == (True, "ok")
    assert validate_trade(TradeEvent(ts=1000, price=-1.0, qty=3.0, aggressor=1, seq=2)) == (False, "non_positive_trade")
    assert validate_trade(TradeEvent(ts=1000, price=100.01, qty=math.inf, aggressor=1, seq=2)) == (False, "non_finite_trade")
    assert validate_trade(TradeEvent(ts=1000, price=100.01, qty=3.0, aggressor=0, seq=2)) == (False, "invalid_aggressor")


def test_market_state_staleness_and_rejection_counts() -> None:
    ms = MarketState()
    assert ms.is_stale(1000, 500) is True

    b1 = BookUpdate(ts=1000, bids=((100.0, 5.0),), asks=((100.02, 5.0),), seq=1)
    assert ms.on_book(b1) == (True, "ok")
    assert ms.is_stale(1500, 500) is False
    assert ms.is_stale(2001, 1000) is True

    # Out-of-order and invalid events preserve last_good_book and increment counters.
    assert ms.on_book(BookUpdate(ts=900, bids=((100.0, 5.0),), asks=((100.02, 5.0),), seq=1)) == (False, "out_of_order_ts")
    assert ms.on_trade(TradeEvent(ts=1000, price=100.0, qty=2.0, aggressor=1, seq=1)) == (False, "out_of_order_seq")
    assert ms.on_book(BookUpdate(ts=1100, bids=((100.05, 5.0),), asks=((100.02, 5.0),), seq=2)) == (False, "crossed_book")

    assert ms.last_good_book == b1
    assert ms.rejected_counts["out_of_order_ts"] == 1
    assert ms.rejected_counts["out_of_order_seq"] == 1
    assert ms.rejected_counts["crossed_book"] == 1


def test_replay_determinism_and_jsonl_roundtrip(tmp_path: Path) -> None:
    b1 = BookUpdate(ts=100, bids=((100.0, 5.0),), asks=((100.02, 5.0),), seq=1)
    t1 = TradeEvent(ts=100, price=100.02, qty=2.0, aggressor=1, seq=2)
    b2 = BookUpdate(ts=200, bids=((100.01, 4.0),), asks=((100.03, 6.0),), seq=1)

    ordered = replay([b2, t1, b1])
    assert ordered == [b1, t1, b2]

    out_path = tmp_path / "sample.jsonl"
    to_jsonl(ordered, out_path)
    loaded = from_jsonl(out_path)
    assert loaded == ordered
