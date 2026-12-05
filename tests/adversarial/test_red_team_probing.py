"""Unit & boundary verification tests for adaptive ProbingAdversary."""

from __future__ import annotations

import inspect

import numpy as np

from benchmarks.run_red_team import run_red_team_episode
from src.adversarial.participants import ProbingAdversary, ProbingAdversaryConfig
from src.market_data.events import BookUpdate, TradeEvent
from src.strategy.market_maker import StrategyConfig


def test_probing_adversary_strict_public_information_boundary() -> None:
    sig = inspect.signature(ProbingAdversary.observe_and_step)
    param_names = set(sig.parameters.keys())
    forbidden = {"strategy", "risk", "execution", "exe", "efficient_prices", "future_events", "inventory"}
    assert param_names.isdisjoint(forbidden)
    assert {"step", "public_book", "public_trades", "rng", "tick"}.issubset(param_names)

    adv = ProbingAdversary(ProbingAdversaryConfig(mode="combined"))
    # Ensure instance holds zero references to private engine objects
    assert not hasattr(adv, "strategy")
    assert not hasattr(adv, "risk")
    assert not hasattr(adv, "efficient_prices")


def test_probing_adversary_three_behaviors_function() -> None:
    rng = np.random.default_rng(100)

    # A. Sub-threshold toxic flow (2 active clips, 3 pause steps)
    adv_sub = ProbingAdversary(ProbingAdversaryConfig(mode="sub_threshold"))
    book = BookUpdate(ts=0, bids=((99.99, 15.0), (99.98, 20.0)), asks=((100.01, 15.0), (100.02, 20.0)), seq=1)
    active_counts = [len(adv_sub.observe_and_step(step=s, public_book=book, public_trades=[], rng=rng)) for s in range(10)]
    assert active_counts == [1, 1, 0, 0, 0, 1, 1, 0, 0, 0]

    # B. Withdrawal exploitation triggers on thinned bid / spread widening
    adv_wd = ProbingAdversary(ProbingAdversaryConfig(mode="withdrawal_exploit"))
    adv_wd.observe_and_step(step=0, public_book=book, public_trades=[], rng=rng)
    thinned_bid_book = BookUpdate(
        ts=100,
        bids=((99.94, 4.0), (99.93, 15.0)),
        asks=((100.01, 15.0), (100.02, 20.0)),
        seq=2,
    )
    wd_orders = adv_wd.observe_and_step(step=1, public_book=thinned_bid_book, public_trades=[], rng=rng)
    assert adv_wd.withdrawal_detections >= 1
    assert wd_orders and wd_orders[0][0] == -1

    # C. Ask-side alternative spoofing uses ask multiplier 5.5 and period 53
    adv_sp = ProbingAdversary(ProbingAdversaryConfig(mode="alt_spoof"))
    assert adv_sp.ask_spoof_multiplier(12) == 5.5
    assert adv_sp.ask_spoof_multiplier(13) == 1.0
    assert adv_sp.ask_spoof_multiplier(12 + 53) == 1.0  # shifted parity: step 65 odd
    assert adv_sp.ask_spoof_multiplier(14 + 53 - 1) == 5.5  # phase 13 -> check period 53 wrap
    assert adv_sp.is_spoof_active(12 + 53) is True


def test_red_team_episode_deterministic_and_runs_cleanly() -> None:
    cfg = StrategyConfig.for_variant("E")
    adv_cfg = ProbingAdversaryConfig(mode="combined")
    r1 = run_red_team_episode(strategy_cfg=cfg, adversary_cfg=adv_cfg, seed=100, steps=300)
    r2 = run_red_team_episode(strategy_cfg=cfg, adversary_cfg=adv_cfg, seed=100, steps=300)
    assert r1["net_pnl"] == r2["net_pnl"]
    assert r1["fill_count"] == r2["fill_count"]
    assert r1["executed_volume"] >= 0.0
