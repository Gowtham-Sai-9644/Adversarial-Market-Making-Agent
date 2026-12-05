"""Pydantic validation schemas for external market data payloads."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from src.market_data.events import BookUpdate, TradeEvent


class LevelSchema(BaseModel):
    price: float = Field(gt=0.0)
    qty: float = Field(gt=0.0)

    @field_validator("price", "qty")
    @classmethod
    def check_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("must be finite")
        return v


class BookUpdateSchema(BaseModel):
    ts: int = Field(ge=0)
    seq: int = Field(default=0, ge=0)
    bids: list[LevelSchema] = Field(min_length=1)
    asks: list[LevelSchema] = Field(min_length=1)

    def to_event(self) -> BookUpdate:
        return BookUpdate(
            ts=self.ts,
            bids=tuple((l.price, l.qty) for l in self.bids),
            asks=tuple((l.price, l.qty) for l in self.asks),
            seq=self.seq,
        )


class TradeEventSchema(BaseModel):
    ts: int = Field(ge=0)
    seq: int = Field(default=0, ge=0)
    price: float = Field(gt=0.0)
    qty: float = Field(gt=0.0)
    aggressor: Literal[1, -1]

    @field_validator("price", "qty")
    @classmethod
    def check_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("must be finite")
        return v

    def to_event(self) -> TradeEvent:
        return TradeEvent(
            ts=self.ts,
            price=self.price,
            qty=self.qty,
            aggressor=self.aggressor,
            seq=self.seq,
        )
