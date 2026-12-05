"""Market data schema, validation, state tracking, replay, and JSONL serialization."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Iterable, Sequence

Level = tuple[float, float]


@dataclass(frozen=True, slots=True)
class BookUpdate:
    """L2 order book snapshot update with integer millisecond timestamp."""

    ts: int
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]
    seq: int = 0


@dataclass(frozen=True, slots=True)
class TradeEvent:
    """Executed market trade print with aggressor sign (+1 buy, -1 sell)."""

    ts: int
    price: float
    qty: float
    aggressor: int
    seq: int = 0


MarketEvent = BookUpdate | TradeEvent


def validate_book(book: BookUpdate) -> tuple[bool, str]:
    """Validate L2 book snapshot invariants: non-empty, finite >0, sorted, uncrossed."""
    if isinstance(book.ts, bool) or not isinstance(book.ts, int) or book.ts < 0:
        return False, "invalid_ts"
    if isinstance(book.seq, bool) or not isinstance(book.seq, int) or book.seq < 0:
        return False, "invalid_seq"
    if not book.bids or not book.asks:
        return False, "empty_side"

    prev_bid: float | None = None
    for price, qty in book.bids:
        if not (math.isfinite(price) and math.isfinite(qty)):
            return False, "non_finite_level"
        if price <= 0.0 or qty <= 0.0:
            return False, "non_positive_level"
        if prev_bid is not None and price >= prev_bid:
            return False, "unsorted_bids"
        prev_bid = price

    prev_ask: float | None = None
    for price, qty in book.asks:
        if not (math.isfinite(price) and math.isfinite(qty)):
            return False, "non_finite_level"
        if price <= 0.0 or qty <= 0.0:
            return False, "non_positive_level"
        if prev_ask is not None and price <= prev_ask:
            return False, "unsorted_asks"
        prev_ask = price

    if book.bids[0][0] >= book.asks[0][0]:
        return False, "crossed_book"

    return True, "ok"


def validate_trade(trade: TradeEvent) -> tuple[bool, str]:
    """Validate trade event invariants: finite >0 price/qty, aggressor in (+1, -1)."""
    if isinstance(trade.ts, bool) or not isinstance(trade.ts, int) or trade.ts < 0:
        return False, "invalid_ts"
    if isinstance(trade.seq, bool) or not isinstance(trade.seq, int) or trade.seq < 0:
        return False, "invalid_seq"
    if not (math.isfinite(trade.price) and math.isfinite(trade.qty)):
        return False, "non_finite_trade"
    if trade.price <= 0.0 or trade.qty <= 0.0:
        return False, "non_positive_trade"
    if trade.aggressor not in (1, -1):
        return False, "invalid_aggressor"
    return True, "ok"


class MarketState:
    """Maintains last-good order book while rejecting invalid/out-of-order events."""

    def __init__(self) -> None:
        self.last_good_book: BookUpdate | None = None
        self.last_ts: int | None = None
        self.last_seq: int | None = None
        self.rejected_counts: Counter[str] = Counter()
        self.accepted_books: int = 0
        self.accepted_trades: int = 0

    def _check_order(self, ts: int, seq: int) -> tuple[bool, str]:
        if self.last_ts is not None:
            if ts < self.last_ts:
                return False, "out_of_order_ts"
            if ts == self.last_ts and self.last_seq is not None and seq <= self.last_seq:
                return False, "out_of_order_seq"
        return True, "ok"

    def on_book(self, book: BookUpdate) -> tuple[bool, str]:
        ok, reason = validate_book(book)
        if not ok:
            self.rejected_counts[reason] += 1
            return False, reason
        ok_ord, ord_reason = self._check_order(book.ts, book.seq)
        if not ok_ord:
            self.rejected_counts[ord_reason] += 1
            return False, ord_reason
        self.last_good_book = book
        self.last_ts = book.ts
        self.last_seq = book.seq
        self.accepted_books += 1
        return True, "ok"

    def on_trade(self, trade: TradeEvent) -> tuple[bool, str]:
        ok, reason = validate_trade(trade)
        if not ok:
            self.rejected_counts[reason] += 1
            return False, reason
        ok_ord, ord_reason = self._check_order(trade.ts, trade.seq)
        if not ok_ord:
            self.rejected_counts[ord_reason] += 1
            return False, ord_reason
        self.last_ts = trade.ts
        self.last_seq = trade.seq
        self.accepted_trades += 1
        return True, "ok"

    def is_stale(self, now_ms: int, stale_ms: int) -> bool:
        if self.last_ts is None:
            return True
        return (now_ms - self.last_ts) > stale_ms

    @property
    def total_rejected(self) -> int:
        return sum(self.rejected_counts.values())


def replay(events: Iterable[MarketEvent]) -> list[MarketEvent]:
    """Deterministically order market events by (ts, seq, original_index)."""
    indexed = list(enumerate(events))
    indexed.sort(key=lambda item: (item[1].ts, item[1].seq, item[0]))
    return [ev for _, ev in indexed]


def event_to_dict(ev: MarketEvent) -> dict:
    if isinstance(ev, BookUpdate):
        return {
            "type": "book",
            "ts": ev.ts,
            "seq": ev.seq,
            "bids": [[p, q] for p, q in ev.bids],
            "asks": [[p, q] for p, q in ev.asks],
        }
    return {
        "type": "trade",
        "ts": ev.ts,
        "seq": ev.seq,
        "price": ev.price,
        "qty": ev.qty,
        "aggressor": ev.aggressor,
    }


def dict_to_event(raw: dict) -> MarketEvent:
    kind = raw["type"]
    if kind == "book":
        return BookUpdate(
            ts=int(raw["ts"]),
            bids=tuple((float(p), float(q)) for p, q in raw["bids"]),
            asks=tuple((float(p), float(q)) for p, q in raw["asks"]),
            seq=int(raw.get("seq", 0)),
        )
    if kind == "trade":
        return TradeEvent(
            ts=int(raw["ts"]),
            price=float(raw["price"]),
            qty=float(raw["qty"]),
            aggressor=int(raw["aggressor"]),
            seq=int(raw.get("seq", 0)),
        )
    raise ValueError(f"Unknown market event type: {kind}")


def to_jsonl(events: Sequence[MarketEvent], path: str | Path) -> None:
    """Serialize market events to JSONL."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(event_to_dict(ev)) + "\n")


def from_jsonl(path: str | Path) -> list[MarketEvent]:
    """Deserialize market events from JSONL."""
    target = Path(path)
    out: list[MarketEvent] = []
    with target.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            out.append(dict_to_event(json.loads(line)))
    return out
