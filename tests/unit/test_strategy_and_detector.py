"""Unit tests for inventory manager, strategies A-E, and adverse selection detector."""

from __future__ import annotations

import math

from src.adverse_selection.detector import AdverseSelectionDetector
from src.inventory.manager import InventoryConfig, InventoryManager
from src.market_data.events import BookUpdate, TradeEvent
from src.strategy.market_maker import MarketMakerStrategy, StrategyConfig


def _book(ts: int, bp: float = 100.00, ap: float = 100.04, bq: float = 10.0, aq: float = 10.0, seq: int = 1) -> BookUpdate:
    return BookUpdate(
        ts=ts,
        bids=((bp, bq), (bp - 0.01, 10.0), (bp - 0.02, 10.0), (bp - 0.03, 10.0), (bp - 0.04, 10.0)),
        asks=((ap, aq), (ap + 0.01, 10.0), (ap + 0.02, 10.0), (ap + 0.03, 10.0), (ap + 0.04, 10.0)),
        seq=seq,
    )


def test_inventory_skew_scaling_and_liquidation_modes() -> None:
    mgr = InventoryManager(InventoryConfig())
    # Long position shifts reservation DOWN
    assert mgr.shift(10.0, 0.02) > 0.0
    assert mgr.reservation_price(100.0, 10.0, 0.02) < 100.0
    assert mgr.reservation_price(100.0, -10.0, 0.02) > 100.0

    # Size scaling: reducing gets 1.0, adding tapers to 0 at limit 30
    assert mgr.size_scale(15.0, -1) == 1.0
    assert math.isclose(mgr.size_scale(15.0, 1), 0.5)
    assert mgr.size_scale(30.0, 1) == 0.0
    assert mgr.size_scale(-30.0, -1) == 0.0

    assert mgr.liquidation_mode(10.0) == 0
    assert mgr.liquidation_mode(18.0) == 1
    assert mgr.liquidation_mode(26.0) == 2

    take = mgr.hard_liquidation_take(26.0, 100.00, 100.02, 0.01)
    assert take is not None
    assert take.side == -1
    assert take.qty == 5.0
    assert math.isclose(take.limit_price, 99.98)


def test_strategy_variants_tick_aligned_post_only_and_vol_adaptive() -> None:
    b_calm = _book(100, 100.00, 100.02, seq=1)
    for var in ("A", "B", "C", "D", "E"):
        strat = MarketMakerStrategy(StrategyConfig.for_variant(var))
        dec = strat.decide(b_calm, position=0.0)
        assert dec.bid_price is not None and dec.ask_price is not None
        assert dec.ask_price > dec.bid_price
        assert dec.bid_price <= b_calm.asks[0][0] - 0.01 + 1e-9
        assert dec.ask_price >= b_calm.bids[0][0] + 0.01 - 1e-9
        assert abs(dec.bid_price * 100 - round(dec.bid_price * 100)) < 1e-6
        assert abs(dec.ask_price * 100 - round(dec.ask_price * 100)) < 1e-6

    # Volatility-adaptive spread widens in C after mid jumps
    strat_c = MarketMakerStrategy(StrategyConfig.for_variant("C"))
    d0 = strat_c.decide(_book(100, 100.00, 100.02, seq=1), position=0.0)
    for i in range(1, 12):
        shift = 0.25 if i % 2 == 0 else -0.25
        d_vol = strat_c.decide(_book(100 + i * 100, 100.00 + shift, 100.02 + shift, seq=i + 1), position=0.0)
    assert d_vol.info["half_spread"] > d0.info["half_spread"]

    # Hard liquidation in E generates take and reduces inventory
    strat_e = MarketMakerStrategy(StrategyConfig.for_variant("E"))
    d_liq = strat_e.decide(_book(100, 100.00, 100.02, seq=1), position=27.0)
    assert d_liq.take is not None
    assert d_liq.take.side == -1


def test_adverse_selection_single_print_vs_informed_flow_and_spoof() -> None:
    # 1) Single big print alone must NOT flag toxic risk > 0.5
    det1 = AdverseSelectionDetector()
    det1.on_book(_book(100, 100.00, 100.02, seq=1))
    det1.on_trade(TradeEvent(ts=150, price=100.02, qty=50.0, aggressor=1, seq=2))
    m1 = det1.on_book(_book(200, 100.00, 100.02, seq=3))
    assert m1.risk_ask < 0.5

    # 2) Informed buy streak + upward impact flags risk_ask > 0.65 (and risk_bid stays low)
    det2 = AdverseSelectionDetector()
    det2.on_book(_book(100, 100.00, 100.02, seq=1))
    for i in range(1, 12):
        det2.on_trade(TradeEvent(ts=100 + i * 100, price=100.02 + 0.02 * i, qty=10.0 + i, aggressor=1, seq=2 * i))
        m2 = det2.on_book(_book(100 + i * 100, 100.00 + 0.02 * i, 100.02 + 0.02 * i, seq=2 * i + 1))
    assert m2.risk_ask > 0.65
    assert m2.risk_bid < 0.25

    # 3) Own-fill adverse markout raises exposed side risk
    det3 = AdverseSelectionDetector()
    det3.on_book(_book(100, 100.00, 100.02, seq=1))
    det3.on_own_fill(side=-1, mid_at_fill=100.01, spread_at_fill=0.02)  # our ask filled
    for i in range(1, 11):
        m3 = det3.on_book(_book(100 + i * 100, 100.00 + 0.02 * i, 100.02 + 0.02 * i, seq=i + 1))
    assert det3.adverse_markout_ask > 1.0
    assert m3.risk_ask > m3.risk_bid

    # 4) Spoof detection: high churn + |OBI5| > 0.5 triggers spoof_score > 0.5
    det4 = AdverseSelectionDetector()
    for i in range(10):
        det4.on_book(_book(100 + i * 100, 100.00, 100.02, seq=i + 1))
    # Now flicker bid depth levels 2..5 x8 while OBI5 > 0.5
    scores = []
    for k in range(10, 20):
        mult = 80.0 if k % 2 == 0 else 10.0
        b_sp = BookUpdate(
            ts=100 + k * 100,
            bids=((100.00, 10.0), (99.99, mult), (99.98, mult), (99.97, mult), (99.96, mult)),
            asks=((100.02, 10.0), (100.03, 10.0), (100.04, 10.0), (100.05, 10.0), (100.06, 10.0)),
            seq=k + 1,
        )
        scores.append(det4.on_book(b_sp).spoof_score)
    assert max(scores) > 0.6
