"""Integration tests for BacktestSimulator mechanics, queue fills, gaps, and decomposition."""

from __future__ import annotations

import math

from src.adversarial.participants import SCENARIO_SPECS
from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.market_data.events import BookUpdate, TradeEvent
from src.risk.engine import RiskConfig
from src.strategy.market_maker import StrategyConfig
from tests.helpers import make_book, make_trade


def test_backtest_determinism_and_no_lookahead() -> None:
    tape = generate_tape("adversarial", seed=101, steps=250)
    sim1 = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20)
    sim2 = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20)

    r1 = sim1.run(tape.events)
    r2 = sim2.run(tape.events)
    assert r1.metrics.net_pnl == r2.metrics.net_pnl
    assert r1.fills == r2.fills
    assert r1.positions == r2.positions

    # Prefix test: first K book updates produce identical decisions/equities regardless of future events
    k_books = 80
    cutoff_ts = [ev.ts for ev in tape.events if isinstance(ev, BookUpdate)][k_books - 1]
    prefix_events = [ev for ev in tape.events if ev.ts <= cutoff_ts]
    r_pref = sim1.run(prefix_events)
    assert r_pref.equities == r1.equities[:k_books]
    assert r_pref.positions == r1.positions[:k_books]


def test_pnl_decomposition_identity_exact() -> None:
    tape = generate_tape("high_vol", seed=102, steps=400)
    sim = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20)
    res = sim.run(tape.events)
    m = res.metrics
    assert math.isclose(m.gross_pnl, m.spread_capture - m.adverse_sel_cost + m.inventory_reval, abs_tol=1e-7)
    assert math.isclose(m.net_pnl, m.gross_pnl - m.fees, abs_tol=1e-7)
    assert math.isclose(m.net_pnl, res.equities[-1], abs_tol=1e-7)


def test_queue_priority_partial_fill_and_cap_at_trade_qty() -> None:
    # Construct deterministic tape where we join bid at 100.00 behind 10 lots,
    # then a 12-lot sell trade hits 100.00 -> consumes 10 ahead, fills 2 of our 5 lots!
    events = [
        make_book(0, 100.00, 100.04, qty=10.0, seq=1),
        make_book(100, 100.00, 100.04, qty=10.0, seq=2),  # by ts=100, latency 20ms order from ts=0 is live!
        make_trade(150, 100.00, 12.0, aggressor=-1, seq=3),
        make_book(200, 100.00, 100.04, qty=10.0, seq=4),
    ]
    sim = BacktestSimulator(StrategyConfig.for_variant("A"), latency_ms=20)
    res = sim.run(events)
    # Variant A at mid=100.02, half=2 ticks -> bid=100.00 (joins queue of 10), ask=100.04
    assert len(res.fills) == 1
    assert res.fills[0]["qty"] == 2.0
    assert res.fills[0]["price"] == 100.00


def test_stale_feed_cancel_invalid_events_and_5pct_gap_survival() -> None:
    events = [
        make_book(0, 100.00, 100.04, qty=10.0, seq=1),
        make_book(100, 100.00, 100.04, qty=10.0, seq=2),
        # Invalid crossed book & bad trade (skipped & counted)
        BookUpdate(ts=150, bids=((100.10, 5.0),), asks=((100.00, 5.0),), seq=3),
        TradeEvent(ts=160, price=-5.0, qty=2.0, aggressor=1, seq=4),
        # Data gap > stale_ms (1000ms) + 5% price gap jump!
        make_book(2000, 105.00, 105.04, qty=10.0, seq=5),
        make_book(2100, 105.00, 105.04, qty=10.0, seq=6),
    ]
    sim = BacktestSimulator(StrategyConfig.for_variant("E"), RiskConfig(stale_ms=1000), latency_ms=20)
    res = sim.run(events)
    assert res.rejected_events.get("crossed_book", 0) == 1
    assert res.rejected_events.get("non_positive_trade", 0) == 1
    assert any(a["type"] == "STALE_FEED" for a in res.alerts)
    assert math.isfinite(res.metrics.net_pnl)


def test_halt_cancels_and_flattens_position() -> None:
    # Force daily loss halt via tight max_daily_loss=5.0 and adverse fills
    events = [
        make_book(0, 100.00, 100.04, qty=1.0, seq=1),
        make_book(100, 100.00, 100.04, qty=1.0, seq=2),
        make_trade(150, 99.98, 5.0, aggressor=-1, seq=3),  # trade-through fills our bid at 100.00
        make_book(200, 98.00, 98.04, qty=10.0, seq=4),     # big drop -> equity -10 -> halt + flatten!
        make_book(300, 98.00, 98.04, qty=10.0, seq=5),
    ]
    sim = BacktestSimulator(
        StrategyConfig.for_variant("A"),
        RiskConfig(max_daily_loss=5.0, max_drawdown=5.0),
        latency_ms=20,
    )
    res = sim.run(events)
    assert res.metrics.halted is True
    assert abs(res.metrics.final_inventory) < 1e-9
