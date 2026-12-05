"""Adversarial protection and ablation validation tests (seeds 100-109 only)."""

from __future__ import annotations

import numpy as np

from src.adverse_selection.detector import AdverseSelectionDetector
from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.market_data.events import BookUpdate, TradeEvent
from src.strategy.market_maker import MarketMakerStrategy, StrategyConfig


def test_balanced_random_flow_rarely_flagged() -> None:
    tape = generate_tape("opp_random", seed=100, steps=400)
    det = AdverseSelectionDetector()
    flags = 0
    books = 0
    for ev in tape.events:
        if isinstance(ev, TradeEvent):
            det.on_trade(ev)
        else:
            m = det.on_book(ev)
            books += 1
            if m.risk_bid > 0.7 or m.risk_ask > 0.7:
                flags += 1
    assert flags / max(books, 1) < 0.12


def test_widen_and_withdraw_only_exposed_side() -> None:
    strat = MarketMakerStrategy(StrategyConfig.for_variant("D"))
    b0 = BookUpdate(
        ts=0,
        bids=((100.00, 10.0), (99.99, 10.0), (99.98, 10.0), (99.97, 10.0), (99.96, 10.0)),
        asks=((100.02, 10.0), (100.03, 10.0), (100.04, 10.0), (100.05, 10.0), (100.06, 10.0)),
        seq=1,
    )
    strat.decide(b0, position=0.0)
    # Sustained informed BUY burst -> risk_ask exceeds 0.85, risk_bid stays low
    dec = None
    for i in range(1, 14):
        strat.on_trade(TradeEvent(ts=i * 100, price=100.02 + 0.02 * i, qty=12.0 + i, aggressor=1, seq=2 * i))
        b = BookUpdate(
            ts=i * 100 + 1,
            bids=((100.00 + 0.02 * i, 10.0), (99.99 + 0.02 * i, 10.0), (99.98 + 0.02 * i, 10.0), (99.97 + 0.02 * i, 10.0), (99.96 + 0.02 * i, 10.0)),
            asks=((100.02 + 0.02 * i, 10.0), (100.03 + 0.02 * i, 10.0), (100.04 + 0.02 * i, 10.0), (100.05 + 0.02 * i, 10.0), (100.06 + 0.02 * i, 10.0)),
            seq=2 * i + 1,
        )
        dec = strat.decide(b, position=0.0)
    assert dec is not None
    assert dec.info["withdraw_ask"] is True
    assert dec.info["withdraw_bid"] is False
    assert dec.ask_price is None and dec.bid_price is not None


def test_spoof_scores_higher_inside_spoof_window_than_outside() -> None:
    tape = generate_tape("opp_spoof", seed=103, steps=240)
    det = AdverseSelectionDetector()
    in_scores: list[float] = []
    out_scores: list[float] = []
    step_idx = 0
    for ev in tape.events:
        if isinstance(ev, TradeEvent):
            det.on_trade(ev)
        else:
            m = det.on_book(ev)
            if step_idx >= 10:
                phase = step_idx % 80
                if 20 <= phase < 60:
                    in_scores.append(m.spoof_score)
                else:
                    out_scores.append(m.spoof_score)
            step_idx += 1
    assert np.mean(in_scores) > np.mean(out_scores) * 2.0


def test_strategy_e_lower_mean_drawdown_than_c_on_validation_seeds() -> None:
    val_seeds = list(range(100, 110))
    dd_c: list[float] = []
    dd_e: list[float] = []
    for seed in val_seeds:
        tape = generate_tape("adversarial", seed=seed, steps=600)
        rc = BacktestSimulator(StrategyConfig.for_variant("C"), latency_ms=20).run(tape.events)
        re = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20).run(tape.events)
        dd_c.append(rc.metrics.max_drawdown)
        dd_e.append(re.metrics.max_drawdown)
    assert float(np.mean(dd_e)) < float(np.mean(dd_c))
