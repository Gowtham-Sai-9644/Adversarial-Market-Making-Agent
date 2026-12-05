"""Unit tests for orderbook analyzer and causal fair value pricing."""

from __future__ import annotations

import math

from src.market_data.events import BookUpdate, TradeEvent
from src.orderbook.analyzer import depth, depth_churn, microprice, mid, obi, ofi, spread
from src.pricing.fair_value import FairValueModel


def _mk_book(ts: int, bp: float, bq: float, ap: float, aq: float, seq: int = 1) -> BookUpdate:
    return BookUpdate(
        ts=ts,
        bids=((bp, bq), (bp - 0.01, 10.0), (bp - 0.02, 10.0), (bp - 0.03, 10.0), (bp - 0.04, 10.0)),
        asks=((ap, aq), (ap + 0.01, 10.0), (ap + 0.02, 10.0), (ap + 0.03, 10.0), (ap + 0.04, 10.0)),
        seq=seq,
    )


def test_orderbook_basic_metrics() -> None:
    b = _mk_book(100, 100.00, 12.0, 100.04, 4.0)
    assert math.isclose(mid(b), 100.02)
    assert math.isclose(spread(b), 0.04)
    assert math.isclose(depth(b, 1, 2), 22.0)
    assert math.isclose(depth(b, -1, 2), 14.0)
    # OBI over 5 levels: BV=52, AV=44 -> (52-44)/96 = 8/96
    assert math.isclose(obi(b, 5), 8.0 / 96.0)
    # microprice: (100.00*4 + 100.04*12)/16 = 100.03
    assert math.isclose(microprice(b), 100.03)


def test_ofi_sign_and_depth_churn() -> None:
    b0 = _mk_book(100, 100.00, 10.0, 100.02, 10.0, seq=1)
    # Bid improves and ask shrinks -> positive OFI
    b1 = _mk_book(200, 100.01, 15.0, 100.02, 4.0, seq=2)
    assert ofi(b0, b1) > 0.0
    # Bid drops -> negative OFI
    b2 = _mk_book(300, 99.99, 8.0, 100.01, 12.0, seq=3)
    assert ofi(b1, b2) < 0.0

    # Churn across levels 2..5
    b_churn = BookUpdate(
        ts=400,
        bids=((100.00, 10.0), (99.99, 50.0), (99.98, 50.0), (99.97, 50.0), (99.96, 50.0)),
        asks=((100.02, 10.0), (100.03, 10.0), (100.04, 10.0), (100.05, 10.0), (100.06, 10.0)),
        seq=4,
    )
    # 4 bid levels changed by +40 each = 160; prev levels 2..5 total = 80 -> churn = 2.0
    assert math.isclose(depth_churn(b0, b_churn), 2.0)


def test_fair_value_symmetric_equals_mid_and_causal_prefix() -> None:
    fv = FairValueModel()
    sym = _mk_book(100, 100.00, 10.0, 100.04, 10.0, seq=1)
    est = fv.on_book(sym)
    assert math.isclose(est.fair, est.mid, abs_tol=1e-12)

    # Buy flow tilts fair > mid
    fv.on_trade(TradeEvent(ts=150, price=100.04, qty=8.0, aggressor=1, seq=2))
    est2 = fv.on_book(_mk_book(200, 100.00, 10.0, 100.04, 10.0, seq=3))
    assert est2.fair > est2.mid

    # Causal prefix test: running on prefix must match running on longer sequence at prefix end
    events = [
        _mk_book(100, 100.00, 10.0, 100.04, 10.0, seq=1),
        TradeEvent(ts=150, price=100.04, qty=5.0, aggressor=1, seq=2),
        _mk_book(200, 100.01, 14.0, 100.05, 8.0, seq=3),
        _mk_book(300, 99.80, 5.0, 99.84, 25.0, seq=4),  # future crash
    ]
    fv_pref = FairValueModel()
    fv_full = FairValueModel()
    res_pref = None
    for ev in events[:3]:
        if isinstance(ev, TradeEvent):
            fv_pref.on_trade(ev)
        else:
            res_pref = fv_pref.on_book(ev)

    res_at_3 = None
    for idx, ev in enumerate(events):
        if isinstance(ev, TradeEvent):
            fv_full.on_trade(ev)
        else:
            out = fv_full.on_book(ev)
            if idx == 2:
                res_at_3 = out
    assert res_pref == res_at_3
