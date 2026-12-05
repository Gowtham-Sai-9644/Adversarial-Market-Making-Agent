"""Step 4 tests: adversarial participants, 8 market regimes, transitions, and isolated A-E comparisons."""

from __future__ import annotations

import math
import numpy as np

from src.analytics.metrics import compute_metrics
from src.backtesting.generator import generate_regime_transition_tape, generate_tape
from src.backtesting.participants import (
    SCENARIO_SPECS,
    InformedTrader,
    LargeAggressiveTrader,
    MomentumTrader,
    NormalLiquidityTaker,
    RandomLiquidityParticipant,
    SpoofingStressParticipant,
)
from src.backtesting.simulator import BacktestSimulator
from src.market_data.events import BookUpdate, TradeEvent
from src.strategy.market_maker import StrategyConfig


def test_step4_all_six_participants_behavior() -> None:
    rng = np.random.default_rng(100)

    # A) NormalLiquidityTaker
    norm = NormalLiquidityTaker(rate=3.0, mean_size=4.0, buy_prob=0.5)
    norm_orders = [o for _ in range(40) for o in norm.step(rng)]
    assert len(norm_orders) > 50
    assert all(side in (1, -1) and qty >= 1.0 for side, qty in norm_orders)

    # B) MomentumTrader
    mom = MomentumTrader(lookback=5, threshold_ticks=1.5, qty=5.0)
    assert mom.step([100.0, 100.0, 100.0, 100.0, 100.0, 100.0], tick=0.01) == []
    assert mom.step([100.0, 100.0, 100.0, 100.0, 100.0, 100.03], tick=0.01) == [(1, 5.0)]
    assert mom.step([100.0, 100.0, 100.0, 100.0, 100.0, 99.97], tick=0.01) == [(-1, 5.0)]

    # C) InformedTrader
    inf = InformedTrader(horizon=3, edge_ticks=2.5, qty=8.0)
    eff = np.array([100.0, 100.01, 100.02, 100.10])
    assert inf.step(0, eff, best_bid=99.99, best_ask=100.01, tick=0.01) == [(1, 8.0)]
    assert inf.step(0, eff, best_bid=100.15, best_ask=100.17, tick=0.01) == [(-1, 8.0)]

    # D) LargeAggressiveTrader
    large = LargeAggressiveTrader(burst_prob=1.0, min_qty=15, max_qty=30, min_burst_len=6, max_burst_len=12)
    burst = [large.step(rng)[0] for _ in range(6)]
    assert all(15.0 <= q <= 30.0 for _, q in burst)
    assert len({s for s, _ in burst}) == 1  # single directional burst

    # E) RandomLiquidityParticipant
    rnd_low = RandomLiquidityParticipant(prob=0.5, intensity=0.5)
    rnd_high = RandomLiquidityParticipant(prob=0.5, intensity=2.0)
    c_low = sum(len(rnd_low.step(rng)) for _ in range(60))
    c_high = sum(len(rnd_high.step(rng)) for _ in range(60))
    assert c_high > c_low

    # F) SpoofingStressParticipant
    sp = SpoofingStressParticipant(period=80, start_step=20, end_step=60, depth_mult=8.0)
    assert sp.is_active(10) is False and sp.book_multiplier(10) == 1.0
    assert sp.is_active(20) is True and sp.book_multiplier(20) == 8.0
    assert sp.book_multiplier(21) == 1.0  # flickering cancel/withdraw


def test_step4_eight_regimes_and_transition_tape() -> None:
    eight = [
        "low_vol",
        "high_vol",
        "trending",
        "mean_reverting",
        "price_shock",
        "liquidity_drought",
        "high_ofi",
        "mixed_adversarial",
    ]
    for name in eight:
        assert name in SCENARIO_SPECS
        tape = generate_tape(name, seed=100, steps=180)
        assert len(tape.regime_labels) == 180
        books = [e for e in tape.events if isinstance(e, BookUpdate)]
        assert len(books) == 181

    # Verify high_vol produces higher realized mid std than low_vol
    b_low = [0.5 * (e.bids[0][0] + e.asks[0][0]) for e in generate_tape("low_vol", seed=101, steps=300).events if isinstance(e, BookUpdate)]
    b_high = [0.5 * (e.bids[0][0] + e.asks[0][0]) for e in generate_tape("high_vol", seed=101, steps=300).events if isinstance(e, BookUpdate)]
    assert float(np.std(np.diff(b_high))) > float(np.std(np.diff(b_low))) * 2.0

    # Verify high_ofi creates strong positive buy-side flow imbalance
    tr_ofi = [e for e in generate_tape("high_ofi", seed=102, steps=300).events if isinstance(e, TradeEvent)]
    net_agg = sum(t.aggressor * t.qty for t in tr_ofi)
    assert net_agg > 0.0

    # Verify regime transitions occur and remain deterministic & causal
    t_trans1 = generate_regime_transition_tape(
        regimes=["low_vol", "high_vol", "liquidity_drought"],
        steps=450,
        min_regime_duration=80,
        transition_prob=0.05,
        intensity=1.2,
        seed=104,
    )
    t_trans2 = generate_regime_transition_tape(
        regimes=["low_vol", "high_vol", "liquidity_drought"],
        steps=450,
        min_regime_duration=80,
        transition_prob=0.05,
        intensity=1.2,
        seed=104,
    )
    assert len(set(t_trans1.regime_labels)) >= 2
    assert t_trans1.events == t_trans2.events

    sim = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20)
    r1 = sim.run(t_trans1.events)
    r2 = sim.run(t_trans1.events)
    assert r1.metrics.net_pnl == r2.metrics.net_pnl
    assert math.isclose(r1.metrics.net_pnl, r1.metrics.realized_pnl + r1.metrics.unrealized_pnl - r1.metrics.fees, abs_tol=1e-7)


def test_step4_five_strategies_isolated_and_analytics_edge_cases() -> None:
    tape = generate_tape("mixed_adversarial", seed=105, steps=250)
    results = {}
    for var in ("A", "B", "C", "D", "E"):
        res = BacktestSimulator(StrategyConfig.for_variant(var), latency_ms=20).run(tape.events)
        results[var] = res
        m = res.metrics
        assert math.isclose(m.gross_pnl, m.spread_capture - m.adverse_sel_cost + m.inventory_reval, abs_tol=1e-7)
        assert math.isclose(m.net_pnl, m.gross_pnl - m.fees, abs_tol=1e-7)
        assert math.isclose(m.net_pnl, m.realized_pnl + m.unrealized_pnl - m.fees, abs_tol=1e-7)
        assert m.max_abs_inventory <= 30.0 + 1e-9

    # Running A before E cannot affect E vs running E alone
    res_e_alone = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20).run(tape.events)
    assert res_e_alone.metrics.net_pnl == results["E"].metrics.net_pnl

    # Analytics zero-variance & insufficient observations safety
    m_flat = compute_metrics(
        mids=[100.0, 100.0, 100.0],
        equities=[0.0, 0.0, 0.0],
        positions=[0.0, 0.0, 0.0],
        fills=[],
        quotes_submitted=0,
        decision_latencies_us=[],
        configured_latency_ms=20,
        wall_elapsed_sec=0.0,
        total_events=3,
        halted=False,
    )
    assert m_flat.sharpe_100 == 0.0
    assert m_flat.return_volatility == 0.0
    assert m_flat.throughput_events_per_sec == 0.0
