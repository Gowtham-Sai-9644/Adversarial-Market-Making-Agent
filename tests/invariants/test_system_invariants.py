"""Invariant tests across all strategies and regimes."""

from __future__ import annotations

import math

from src.adversarial.participants import SCENARIO_SPECS
from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.risk.engine import RiskConfig
from src.strategy.market_maker import StrategyConfig


def test_inventory_limits_hold_for_every_strategy_and_regime() -> None:
    risk_cfg = RiskConfig(max_long=30.0, max_short=30.0)
    regimes = ("stable", "high_vol", "low_liq", "buy_pressure", "sell_pressure", "adversarial")
    for regime in regimes:
        tape = generate_tape(regime, seed=100, steps=300)
        for var in ("A", "B", "C", "D", "E"):
            sim = BacktestSimulator(StrategyConfig.for_variant(var), risk_cfg, latency_ms=20)
            res = sim.run(tape.events)
            assert all(math.isfinite(eq) for eq in res.equities)
            assert all(-30.0 - 1e-9 <= p <= 30.0 + 1e-9 for p in res.positions), (
                f"Inventory breached in regime={regime}, strategy={var}"
            )
