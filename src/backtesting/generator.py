"""Deterministic market tape generator supporting individual regimes and regime transitions."""

from __future__ import annotations

from dataclasses import dataclass, replace
import numpy as np

from src.adversarial.participants import (
    SCENARIO_SPECS,
    ScenarioSpec,
    SpoofingStressParticipant,
    compute_participant_orders,
)
from src.market_data.events import BookUpdate, MarketEvent, TradeEvent


@dataclass(frozen=True, slots=True)
class GeneratedTape:
    """Generated deterministic event tape and ground-truth efficient path (hidden from agent)."""

    scenario: ScenarioSpec
    seed: int
    events: list[MarketEvent]
    efficient_prices: np.ndarray
    regime_labels: tuple[str, ...] = ()


def _round_tick(price: float, tick: float) -> float:
    return round(round(price / tick) * tick, 6)


def _build_book(
    *,
    ts: int,
    seq: int,
    center: float,
    tick: float,
    half_spread_ticks: int,
    depth: float,
    rng: np.random.Generator,
    spoof_bid_mult: float = 1.0,
) -> BookUpdate:
    half_sp = max(1, half_spread_ticks) * tick
    bb = max(tick, _round_tick(center - half_sp, tick))
    ba = max(bb + tick, _round_tick(center + half_sp, tick))

    bids = []
    asks = []
    for lvl in range(5):
        b_px = max(tick, round(bb - lvl * tick, 6))
        a_px = round(ba + lvl * tick, 6)
        b_qty = round(depth * float(np.exp(rng.normal(0.0, 0.3))) * (1.0 + 0.4 * lvl), 2)
        a_qty = round(depth * float(np.exp(rng.normal(0.0, 0.3))) * (1.0 + 0.4 * lvl), 2)
        if spoof_bid_mult > 1.0 and lvl >= 1:
            b_qty = round(b_qty * spoof_bid_mult, 2)
        elif spoof_bid_mult > 1.0 and lvl == 0:
            b_qty = round(b_qty * (spoof_bid_mult * 0.5), 2)
        bids.append((b_px, max(1.0, b_qty)))
        asks.append((a_px, max(1.0, a_qty)))

    return BookUpdate(ts=ts, bids=tuple(bids), asks=tuple(asks), seq=seq)


def _scale_spec_intensity(spec: ScenarioSpec, intensity: float) -> ScenarioSpec:
    if abs(intensity - 1.0) < 1e-9:
        return spec
    return replace(
        spec,
        sigma=spec.sigma * intensity,
        drift_per_step=spec.drift_per_step * intensity,
        jump_std=spec.jump_std * intensity,
        normal_rate=spec.normal_rate * intensity,
        random_liq_intensity=spec.random_liq_intensity * intensity,
    )


def generate_tape(
    scenario: str | ScenarioSpec = "adversarial",
    seed: int = 100,
    steps: int = 1000,
    initial_price: float = 100.0,
    tick: float = 0.01,
    step_ms: int = 100,
) -> GeneratedTape:
    """Generate deterministic causal market tape with seeded RNG."""
    spec = SCENARIO_SPECS[scenario] if isinstance(scenario, str) else scenario
    rng = np.random.default_rng(seed)

    # 1) Precompute efficient price path
    eff = np.empty(steps + 1, dtype=np.float64)
    eff[0] = initial_price
    spoof_actor = SpoofingStressParticipant(
        period=spec.spoof_period,
        start_step=spec.spoof_start,
        end_step=spec.spoof_end,
        depth_mult=spec.spoof_depth_mult,
        drift=spec.spoof_drift,
    )
    for i in range(1, steps + 1):
        drift = spec.drift_per_step
        if spec.mean_reversion > 0.0:
            drift += spec.mean_reversion * (initial_price - eff[i - 1])
        if spec.spoof_enabled and spoof_actor.is_active(i):
            drift += spec.spoof_drift
        jump = float(rng.normal(0.0, spec.jump_std)) if (spec.jump_prob > 0.0 and rng.random() < spec.jump_prob) else 0.0
        shock = spec.shock_size if (spec.shock_step is not None and i == spec.shock_step) else 0.0
        step_ret = drift + float(rng.normal(0.0, spec.sigma)) + jump + shock
        eff[i] = max(10.0, eff[i - 1] + step_ret)

    events: list[MarketEvent] = []
    seq = 1
    impact_offset = 0.0

    cur_book = _build_book(
        ts=0,
        seq=seq,
        center=float(eff[0]),
        tick=tick,
        half_spread_ticks=spec.half_spread_ticks,
        depth=spec.base_depth,
        rng=rng,
    )
    events.append(cur_book)
    seq += 1

    mid_history: list[float] = [0.5 * (cur_book.bids[0][0] + cur_book.asks[0][0])]
    large_burst_rem = 0
    large_burst_dir = 1

    for step in range(steps):
        ts_step = step * step_ms
        bb = cur_book.bids[0][0]
        ba = cur_book.asks[0][0]

        orders, large_burst_rem, large_burst_dir = compute_participant_orders(
            step=step,
            spec=spec,
            rng=rng,
            efficient_prices=eff,
            best_bid=bb,
            best_ask=ba,
            mid_history=mid_history,
            tick=tick,
            large_burst_rem=large_burst_rem,
            large_burst_dir=large_burst_dir,
        )

        bid_rem = [[p, q] for p, q in cur_book.bids]
        ask_rem = [[p, q] for p, q in cur_book.asks]
        net_aggressive_lots = 0.0

        for side, qty in orders:
            net_aggressive_lots += side * qty
            rem = qty
            levels = ask_rem if side == 1 else bid_rem
            for lvl in levels:
                if rem <= 1e-12:
                    break
                if lvl[1] <= 1e-12:
                    continue
                take_qty = min(rem, lvl[1])
                lvl[1] -= take_qty
                rem -= take_qty
                events.append(
                    TradeEvent(
                        ts=ts_step + step_ms - 1,
                        price=lvl[0],
                        qty=round(take_qty, 4),
                        aggressor=side,
                        seq=seq,
                    )
                )
                seq += 1

        impact_offset += 0.0004 * net_aggressive_lots
        next_center = max(10.0, float(eff[step + 1]) + impact_offset)

        spoof_mult = spoof_actor.book_multiplier(step + 1) if spec.spoof_enabled else 1.0

        next_ts = (step + 1) * step_ms
        cur_book = _build_book(
            ts=next_ts,
            seq=seq,
            center=next_center,
            tick=tick,
            half_spread_ticks=spec.half_spread_ticks,
            depth=spec.base_depth,
            rng=rng,
            spoof_bid_mult=spoof_mult,
        )
        events.append(cur_book)
        seq += 1
        mid_history.append(0.5 * (cur_book.bids[0][0] + cur_book.asks[0][0]))

    return GeneratedTape(
        scenario=spec,
        seed=seed,
        events=events,
        efficient_prices=eff,
        regime_labels=(spec.name,) * steps,
    )


def generate_regime_transition_tape(
    *,
    regimes: list[str] | None = None,
    steps: int = 800,
    min_regime_duration: int = 120,
    transition_prob: float = 0.02,
    intensity: float = 1.0,
    seed: int = 100,
    initial_price: float = 100.0,
    tick: float = 0.01,
    step_ms: int = 100,
) -> GeneratedTape:
    """Generate a multi-regime market tape with configurable duration, transition prob, and intensity."""
    pool = regimes or ["low_vol", "high_vol", "trending", "mean_reverting", "liquidity_drought", "mixed_adversarial"]
    rng = np.random.default_rng(seed)

    # Choose active regime per step
    step_specs: list[ScenarioSpec] = []
    labels: list[str] = []
    cur_idx = 0
    steps_in_cur = 0
    for _ in range(steps):
        if steps_in_cur >= min_regime_duration and rng.random() < transition_prob:
            cur_idx = (cur_idx + int(rng.integers(1, max(2, len(pool))))) % len(pool)
            steps_in_cur = 0
        name = pool[cur_idx]
        step_specs.append(_scale_spec_intensity(SCENARIO_SPECS[name], intensity))
        labels.append(name)
        steps_in_cur += 1

    eff = np.empty(steps + 1, dtype=np.float64)
    eff[0] = initial_price
    for i in range(1, steps + 1):
        sp = step_specs[i - 1]
        drift = sp.drift_per_step
        if sp.mean_reversion > 0.0:
            drift += sp.mean_reversion * (initial_price - eff[i - 1])
        if sp.spoof_enabled and SpoofingStressParticipant(sp.spoof_period, sp.spoof_start, sp.spoof_end).is_active(i):
            drift += sp.spoof_drift
        jump = float(rng.normal(0.0, sp.jump_std)) if (sp.jump_prob > 0.0 and rng.random() < sp.jump_prob) else 0.0
        eff[i] = max(10.0, eff[i - 1] + drift + float(rng.normal(0.0, sp.sigma)) + jump)

    events: list[MarketEvent] = []
    seq = 1
    impact_offset = 0.0
    first_sp = step_specs[0]
    cur_book = _build_book(
        ts=0,
        seq=seq,
        center=float(eff[0]),
        tick=tick,
        half_spread_ticks=first_sp.half_spread_ticks,
        depth=first_sp.base_depth,
        rng=rng,
    )
    events.append(cur_book)
    seq += 1

    mid_history: list[float] = [0.5 * (cur_book.bids[0][0] + cur_book.asks[0][0])]
    large_burst_rem = 0
    large_burst_dir = 1

    for step in range(steps):
        sp = step_specs[step]
        ts_step = step * step_ms
        orders, large_burst_rem, large_burst_dir = compute_participant_orders(
            step=step,
            spec=sp,
            rng=rng,
            efficient_prices=eff,
            best_bid=cur_book.bids[0][0],
            best_ask=cur_book.asks[0][0],
            mid_history=mid_history,
            tick=tick,
            large_burst_rem=large_burst_rem,
            large_burst_dir=large_burst_dir,
        )

        bid_rem = [[p, q] for p, q in cur_book.bids]
        ask_rem = [[p, q] for p, q in cur_book.asks]
        net_aggressive_lots = 0.0
        for side, qty in orders:
            net_aggressive_lots += side * qty
            rem = qty
            levels = ask_rem if side == 1 else bid_rem
            for lvl in levels:
                if rem <= 1e-12:
                    break
                if lvl[1] <= 1e-12:
                    continue
                take_qty = min(rem, lvl[1])
                lvl[1] -= take_qty
                rem -= take_qty
                events.append(
                    TradeEvent(
                        ts=ts_step + step_ms - 1,
                        price=lvl[0],
                        qty=round(take_qty, 4),
                        aggressor=side,
                        seq=seq,
                    )
                )
                seq += 1

        impact_offset += 0.0004 * net_aggressive_lots
        next_center = max(10.0, float(eff[step + 1]) + impact_offset)
        next_sp = step_specs[min(step + 1, steps - 1)]
        spoof_mult = (
            SpoofingStressParticipant(next_sp.spoof_period, next_sp.spoof_start, next_sp.spoof_end, next_sp.spoof_depth_mult).book_multiplier(step + 1)
            if next_sp.spoof_enabled
            else 1.0
        )
        cur_book = _build_book(
            ts=(step + 1) * step_ms,
            seq=seq,
            center=next_center,
            tick=tick,
            half_spread_ticks=next_sp.half_spread_ticks,
            depth=next_sp.base_depth,
            rng=rng,
            spoof_bid_mult=spoof_mult,
        )
        events.append(cur_book)
        seq += 1
        mid_history.append(0.5 * (cur_book.bids[0][0] + cur_book.asks[0][0]))

    return GeneratedTape(
        scenario=ScenarioSpec(name="regime_transition", description="Dynamic regime-switching tape"),
        seed=seed,
        events=events,
        efficient_prices=eff,
        regime_labels=tuple(labels),
    )
