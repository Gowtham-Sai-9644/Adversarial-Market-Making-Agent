"""Backtesting package."""

from src.backtesting.generator import GeneratedTape, generate_regime_transition_tape, generate_tape
from src.backtesting.simulator import BacktestResult, BacktestSimulator

__all__ = ["BacktestResult", "BacktestSimulator", "GeneratedTape", "generate_regime_transition_tape", "generate_tape"]
