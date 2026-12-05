"""Compatibility re-export of adversarial participants under src.backtesting.participants."""

from src.adversarial.participants import (
    SCENARIO_SPECS,
    InformedTrader,
    LargeAggressiveTrader,
    MomentumTrader,
    NormalLiquidityTaker,
    ProbingAdversary,
    ProbingAdversaryConfig,
    RandomLiquidityParticipant,
    ScenarioSpec,
    SpoofingStressParticipant,
    compute_participant_orders,
)

__all__ = [
    "InformedTrader",
    "LargeAggressiveTrader",
    "MomentumTrader",
    "NormalLiquidityTaker",
    "ProbingAdversary",
    "ProbingAdversaryConfig",
    "RandomLiquidityParticipant",
    "SCENARIO_SPECS",
    "ScenarioSpec",
    "SpoofingStressParticipant",
    "compute_participant_orders",
]
