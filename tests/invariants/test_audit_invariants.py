"""Independent quantitative audit: edge cases, adversarial stress, and property-based invariants."""

from __future__ import annotations

import math
import numpy as np
import pytest

from src.adverse_selection.detector import AdverseSelectionDetector
from src.backtesting.simulator import BacktestSimulator
from src.execution.engine import ExecutionEngine, OrderStatus
from src.market_data.events import BookUpdate, MarketState, TradeEvent
from src.orderbook.analyzer import depth_churn, microprice, mid, obi, ofi, spread
from src.pricing.fair_value import FairValueModel
from src.risk.engine import RiskConfig, RiskEngine
from src.strategy.market_maker import MarketMakerStrategy, StrategyConfig
from tests.helpers import make_book, make_trade


def test_audit_cumulative_reduce_only_cannot_flip_position() -> None:
    risk = RiskEngine(RiskConfig(max_long=30.0, max_short=30.0, max_order_size=10.0))
    exe = ExecutionEngine(risk)
    # Build position = +12
    o1 = exe.submit(order_id="b1", side=1, price=100.0, qty=10.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    o2 = exe.submit(order_id="b2", side=1, price=100.0, qty=2.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    exe.activate("b1")
    exe.activate("b2")
    exe.apply_fill(fill_id="f1", order_id="b1", qty=10.0, price=100.0, ts=101)
    exe.apply_fill(fill_id="f2", order_id="b2", qty=2.0, price=100.0, ts=101)
    assert exe.position == 12.0

    # Trip halt and submit reduce-only SELL for 8, then attempt another reduce-only SELL for 5 (8+5=13 > 12)
    risk.on_equity(-200.0)
    assert risk.halted is True
    r1 = exe.submit(order_id="r1", side=-1, price=100.0, qty=8.0, ts=102, now_ms=102, last_book_ts=102, last_mid=100.0, reduce_only=True)
    assert r1.status is OrderStatus.NEW
    exe.activate("r1")
    r2 = exe.submit(order_id="r2", side=-1, price=100.0, qty=5.0, ts=102, now_ms=102, last_book_ts=102, last_mid=100.0, reduce_only=True)
    assert r2.status is OrderStatus.REJECTED and r2.reject_reason == "reduce_only_exceeds_pos"
    r3 = exe.submit(order_id="r3", side=-1, price=100.0, qty=4.0, ts=102, now_ms=102, last_book_ts=102, last_mid=100.0, reduce_only=True)
    assert r3.status is OrderStatus.NEW


def test_audit_simultaneous_buy_sell_near_limits_and_strategy_cannot_bypass_risk() -> None:
    risk = RiskEngine(RiskConfig(max_long=30.0, max_short=30.0, max_order_size=10.0))
    exe = ExecutionEngine(risk)
    # Build position = +28 using Strategy A (which ignores inventory)
    for idx, q in enumerate((10.0, 10.0, 8.0)):
        o = exe.submit(order_id=f"init{idx}", side=1, price=100.0, qty=q, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
        exe.activate(o.order_id)
        exe.apply_fill(fill_id=f"fin{idx}", order_id=o.order_id, qty=q, price=100.0, ts=101)
    assert exe.position == 28.0

    strat_a = MarketMakerStrategy(StrategyConfig.for_variant("A"))
    book = make_book(200, 100.00, 100.04, qty=10.0, seq=1)
    dec = strat_a.decide(book, position=exe.position, now_ms=200)
    # Strategy A still wants to buy 5 lots! Risk engine must block BUY (28+5=33>30) while allowing SELL (5 lots)!
    assert dec.bid_qty == 5.0 and dec.ask_qty == 5.0
    o_buy = exe.submit(order_id="ab", side=1, price=dec.bid_price, qty=dec.bid_qty, ts=200, now_ms=200, last_book_ts=200, last_mid=100.02)
    o_sell = exe.submit(order_id="as", side=-1, price=dec.ask_price, qty=dec.ask_qty, ts=200, now_ms=200, last_book_ts=200, last_mid=100.02)
    assert o_buy.status is OrderStatus.REJECTED and o_buy.reject_reason == "max_long"
    assert o_sell.status is OrderStatus.NEW


def test_audit_nan_inf_non_positive_fills_and_modify_guards() -> None:
    risk = RiskEngine(RiskConfig())
    exe = ExecutionEngine(risk)
    o = exe.submit(order_id="o1", side=1, price=100.0, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    exe.activate("o1")

    for bad_qty, bad_px in [(math.nan, 100.0), (math.inf, 100.0), (-1.0, 100.0), (0.0, 100.0), (2.0, math.nan), (2.0, -5.0)]:
        ok, reason = exe.apply_fill(fill_id=f"bad-{bad_qty}-{bad_px}", order_id="o1", qty=bad_qty, price=bad_px, ts=101)
        assert ok is False and reason == "invalid_fill_params"

    assert exe.modify(order_id="o1", new_price=100.0, new_qty=math.nan, now_ms=102, last_book_ts=102, last_mid=100.0) == (False, "invalid_modify_params")
    assert exe.get_order("o1").status is OrderStatus.OPEN
    assert math.isfinite(exe.cash) and math.isfinite(exe.position) and exe.position == 0.0

    # FairValue & detector tolerate NaN spoof_score / spread_at_fill / bad trade
    fv = FairValueModel()
    est = fv.on_book(make_book(100, 100.0, 100.02), spoof_score=math.nan)
    assert math.isfinite(est.fair) and math.isfinite(est.trust)
    det = AdverseSelectionDetector()
    det.on_own_fill(1, 100.0, math.nan)
    det.on_trade(TradeEvent(ts=100, price=100.0, qty=math.nan, aggressor=1, seq=1))
    m = det.on_book(make_book(100, 100.0, 100.02))
    assert math.isfinite(m.risk_bid) and math.isfinite(m.risk_ask)


def test_audit_extremely_low_depth_and_large_prices_quantities() -> None:
    # Extremely low depth (1e-9)
    b_low = BookUpdate(
        ts=100,
        bids=((100.00, 1e-9), (99.99, 1e-9)),
        asks=((100.02, 1e-9), (100.03, 1e-9)),
        seq=1,
    )
    assert math.isfinite(microprice(b_low))
    assert math.isfinite(obi(b_low, 5))
    assert math.isfinite(depth_churn(b_low, b_low))

    # Extremely large prices (1e6) and quantities (1e5)
    b_big = BookUpdate(
        ts=200,
        bids=((1_000_000.00, 100_000.0), (999_999.99, 100_000.0)),
        asks=((1_000_000.10, 100_000.0), (1_000_000.11, 100_000.0)),
        seq=2,
    )
    strat = MarketMakerStrategy(StrategyConfig.for_variant("E"))
    dec = strat.decide(b_big, position=0.0, now_ms=200)
    assert dec.bid_price is not None and dec.ask_price is not None
    assert dec.ask_price > dec.bid_price
    assert math.isfinite(dec.bid_price) and math.isfinite(dec.ask_price)


def test_audit_sudden_price_jumps_and_rapid_obi_flips() -> None:
    strat = MarketMakerStrategy(StrategyConfig.for_variant("E"))
    # Calm warmup
    for i in range(10):
        strat.decide(make_book(i * 100, 100.00, 100.02, qty=10.0, seq=i + 1), position=0.0, now_ms=i * 100)

    # Rapid OBI flips + sudden +15% price jump
    b_obi_buy = BookUpdate(ts=1000, bids=((100.00, 200.0), (99.99, 200.0)), asks=((100.02, 1.0), (100.03, 1.0)), seq=20)
    b_obi_sell = BookUpdate(ts=1100, bids=((100.00, 1.0), (99.99, 1.0)), asks=((100.02, 200.0), (100.03, 200.0)), seq=21)
    d1 = strat.decide(b_obi_buy, position=0.0, now_ms=1000)
    d2 = strat.decide(b_obi_sell, position=0.0, now_ms=1100)
    assert d1.bid_price is None or d1.ask_price is None or d1.ask_price > d1.bid_price
    assert d2.bid_price is None or d2.ask_price is None or d2.ask_price > d2.bid_price

    # +15% jump -> triggers extreme vol_ratio > 6 -> withdraw_both
    d_jump = strat.decide(make_book(1200, 115.00, 115.04, qty=10.0, seq=22), position=0.0, now_ms=1200)
    assert d_jump.info["withdraw_both"] is True
    assert d_jump.bid_price is None and d_jump.ask_price is None


def test_audit_sub_tick_book_cannot_emit_crossed_post_only_bid() -> None:
    strat = MarketMakerStrategy(StrategyConfig.for_variant("E"))
    b_tiny = BookUpdate(ts=100, bids=((0.005, 10.0),), asks=((0.006, 10.0),), seq=1)
    dec = strat.decide(b_tiny, position=0.0, now_ms=100)
    assert dec.bid_price is None


def test_audit_chunked_emergency_flatten_above_max_order_size() -> None:
    # Build position = +25 (> max_order_size=10), then trip halt and verify full flatten!
    events = [
        make_book(0, 100.00, 100.04, qty=1.0, seq=1),
        make_book(100, 100.00, 100.04, qty=1.0, seq=2),
        make_trade(150, 99.98, 5.0, aggressor=-1, seq=3),
        make_book(200, 100.00, 100.04, qty=1.0, seq=4),
        make_trade(250, 99.98, 5.0, aggressor=-1, seq=5),
        make_book(300, 100.00, 100.04, qty=1.0, seq=6),
        make_trade(350, 99.98, 5.0, aggressor=-1, seq=7),
        make_book(400, 100.00, 100.04, qty=1.0, seq=8),
        make_trade(450, 99.98, 5.0, aggressor=-1, seq=9),
        make_book(500, 92.00, 92.04, qty=50.0, seq=10),  # huge drop -> halt with pos=20 > max_order_size=10
    ]
    sim = BacktestSimulator(
        StrategyConfig.for_variant("A"),
        RiskConfig(max_long=30.0, max_order_size=10.0, max_daily_loss=50.0, max_drawdown=50.0),
        latency_ms=20,
    )
    res = sim.run(events)
    assert res.metrics.halted is True
    assert abs(res.metrics.final_inventory) < 1e-9


@pytest.mark.parametrize("variant", ["A", "B", "C", "D", "E"])
def test_audit_property_invariants_across_random_walk_and_random_fills(variant: str) -> None:
    rng = np.random.default_rng(777)
    strat = MarketMakerStrategy(StrategyConfig.for_variant(variant))
    risk = RiskEngine(RiskConfig(max_long=30.0, max_short=30.0, max_order_size=10.0), initial_equity=10_000.0)
    exe = ExecutionEngine(risk, maker_fee_per_unit=0.0, taker_fee_per_unit=0.002, initial_cash=10_000.0)
    ms = MarketState()

    mid_p = 100.0
    seq = 1
    for step in range(200):
        ts = step * 100
        mid_p = max(98.0, min(102.0, mid_p + float(rng.normal(0.0, 0.03))))
        bb = round(mid_p - 0.01 * rng.integers(1, 4), 2)
        ba = round(bb + 0.01 * rng.integers(1, 5), 2)
        b = make_book(ts, bb, ba, qty=float(rng.uniform(2.0, 20.0)), seq=seq)
        seq += 1
        ok_b, _ = ms.on_book(b)
        assert ok_b is True
        assert b.bids[0][0] < b.asks[0][0]

        dec = strat.decide(b, exe.position, now_ms=ts)
        if dec.bid_price is not None and dec.ask_price is not None:
            assert dec.bid_price < dec.ask_price
        if dec.bid_price is not None:
            assert math.isfinite(dec.bid_price) and dec.bid_price > 0.0
            assert dec.bid_price <= ba - 0.01 + 1e-9
        if dec.ask_price is not None:
            assert math.isfinite(dec.ask_price) and dec.ask_price > 0.0
            assert dec.ask_price >= bb + 0.01 - 1e-9

        exe.cancel_all()
        for side, px, qty in ((1, dec.bid_price, dec.bid_qty), (-1, dec.ask_price, dec.ask_qty)):
            if px is None or qty <= 0.0:
                continue
            oid = f"{variant}-{step}-{side}"
            ord_obj = exe.submit(
                order_id=oid, side=side, price=px, qty=qty, ts=ts,
                now_ms=ts, last_book_ts=ts, last_mid=mid(b),
            )
            if ord_obj.status is OrderStatus.NEW:
                exe.activate(oid)
                if rng.random() < 0.35:
                    fill_qty = float(rng.uniform(0.5, qty * 1.5))  # also tests overfill capping!
                    fid = f"fill-{oid}"
                    ok_f, _ = exe.apply_fill(fill_id=fid, order_id=oid, qty=fill_qty, price=px, ts=ts + 1)
                    assert ok_f is True
                    # Idempotent duplicate fill check
                    assert exe.apply_fill(fill_id=fid, order_id=oid, qty=fill_qty, price=px, ts=ts + 1) == (False, "duplicate_fill")

        # Hard invariants after every step
        assert -30.0 - 1e-9 <= exe.position <= 30.0 + 1e-9
        mark = mid(b)
        lhs = exe.equity(mark) - exe.initial_cash
        rhs = exe.realized_pnl + exe.unrealized_pnl(mark) - exe.fees
        assert math.isclose(lhs, rhs, abs_tol=1e-7)
        assert math.isclose(exe.equity(mark), exe.cash + exe.position * mark, abs_tol=1e-9)
