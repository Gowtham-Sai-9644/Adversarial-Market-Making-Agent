"""Step 5 regression tests: active-order index invariant, fractional flatten, and determinism."""

from __future__ import annotations

import math

from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.execution.engine import ExecutionEngine, OrderStatus
from src.risk.engine import RiskConfig, RiskEngine
from src.strategy.market_maker import StrategyConfig
from tests.helpers import make_book, make_trade


def test_step5_active_order_index_consistency() -> None:
    risk = RiskEngine(RiskConfig())
    exe = ExecutionEngine(risk)

    o1 = exe.submit(order_id="a1", side=1, price=100.0, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    o2 = exe.submit(order_id="a2", side=-1, price=100.02, qty=4.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert len(exe.active_orders()) == 2
    exe.activate("a1")
    exe.apply_fill(fill_id="f1", order_id="a1", qty=2.0, price=100.0, ts=101)
    assert len(exe.active_orders()) == 2  # PARTIAL remains active
    # Modify a1 down to filled_qty -> transitions to FILLED and leaves active set
    ok, reason = exe.modify(order_id="a1", new_price=100.0, new_qty=2.0, now_ms=102, last_book_ts=102, last_mid=100.0)
    assert ok is True and reason == "filled"
    assert exe.get_order("a1").status is OrderStatus.FILLED
    assert [o.order_id for o in exe.active_orders()] == ["a2"]

    assert exe.cancel_all() == 1
    assert exe.active_orders() == []


def test_step5_fractional_position_flattened_on_halt() -> None:
    events = [
        make_book(0, 100.00, 100.04, qty=10.0, seq=1),
        make_book(100, 100.00, 100.04, qty=10.0, seq=2),
        # Partial fill of 0.5 lots via trade-through
        make_trade(150, 99.98, 0.5, aggressor=-1, seq=3),
        make_book(200, 80.00, 80.04, qty=10.0, seq=4),  # -10 loss triggers halt with 0.5 pos
    ]
    sim = BacktestSimulator(
        StrategyConfig.for_variant("A"),
        RiskConfig(max_daily_loss=5.0, max_drawdown=5.0),
        latency_ms=20,
    )
    res = sim.run(events)
    assert res.metrics.halted is True
    assert abs(res.metrics.final_inventory) < 1e-9


def test_step5_generator_and_simulator_bitwise_determinism() -> None:
    from dataclasses import asdict

    t1 = generate_tape("mixed_adversarial", seed=1000, steps=300)
    t2 = generate_tape("mixed_adversarial", seed=1000, steps=300)
    assert t1.events == t2.events

    sim = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20)
    r1 = sim.run(t1.events)
    r2 = sim.run(t2.events)
    d1 = asdict(r1.metrics)
    d2 = asdict(r2.metrics)
    wall_fields = {
        "decision_latency_mean_us",
        "decision_latency_p50_us",
        "decision_latency_p95_us",
        "decision_latency_p99_us",
        "throughput_events_per_sec",
    }
    for k in wall_fields:
        d1.pop(k, None)
        d2.pop(k, None)
    assert d1 == d2
    assert r1.fills == r2.fills
    assert r1.equities == r2.equities
    assert r1.positions == r2.positions
