"""Configurable adversarial market participants and regime/opponent scenario specifications."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence
import numpy as np

if TYPE_CHECKING:
    from src.market_data.events import BookUpdate, TradeEvent


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    """Complete scenario definition covering price process and participant mix."""

    name: str
    description: str
    sigma: float = 0.015
    drift_per_step: float = 0.0
    mean_reversion: float = 0.0
    jump_prob: float = 0.0
    jump_std: float = 0.12
    shock_step: int | None = None
    shock_size: float = 0.0
    base_depth: float = 15.0
    half_spread_ticks: int = 1
    # Participant toggles & intensities
    normal_rate: float = 1.6
    normal_size: float = 3.0
    random_liq_prob: float = 0.0
    random_liq_intensity: float = 1.0
    momentum_enabled: bool = False
    momentum_lookback: int = 5
    momentum_threshold_ticks: float = 1.5
    momentum_qty: float = 5.0
    informed_enabled: bool = False
    informed_horizon: int = 3
    informed_edge_ticks: float = 2.5
    informed_qty: float = 8.0
    large_enabled: bool = False
    large_burst_prob: float = 0.03
    large_min_qty: int = 15
    large_max_qty: int = 30
    spoof_enabled: bool = False
    spoof_period: int = 80
    spoof_start: int = 20
    spoof_end: int = 60
    spoof_depth_mult: float = 8.0
    spoof_drift: float = -0.003
    biased_buy_prob: float = 0.5


class NormalLiquidityTaker:
    """Participant A: seeded Poisson market-order taker with exponential lot sizes."""

    def __init__(self, rate: float = 1.6, mean_size: float = 3.0, buy_prob: float = 0.5) -> None:
        self.rate = max(0.0, rate)
        self.mean_size = max(0.5, mean_size)
        self.buy_prob = min(1.0, max(0.0, buy_prob))

    def step(self, rng: np.random.Generator) -> list[tuple[int, float]]:
        orders: list[tuple[int, float]] = []
        n = int(rng.poisson(self.rate))
        for _ in range(n):
            side = 1 if rng.random() < self.buy_prob else -1
            qty = float(max(1, int(round(rng.exponential(self.mean_size)))))
            orders.append((side, qty))
        return orders


class MomentumTrader:
    """Participant B: detects short-term price trends and trades in momentum direction."""

    def __init__(self, lookback: int = 5, threshold_ticks: float = 1.5, qty: float = 5.0) -> None:
        self.lookback = max(1, lookback)
        self.threshold_ticks = threshold_ticks
        self.qty = qty

    def step(self, mid_history: list[float], tick: float) -> list[tuple[int, float]]:
        if len(mid_history) <= self.lookback:
            return []
        diff = mid_history[-1] - mid_history[-1 - self.lookback]
        thr = self.threshold_ticks * tick
        if diff >= thr:
            return [(1, self.qty)]
        if diff <= -thr:
            return [(-1, self.qty)]
        return []


class InformedTrader:
    """Participant C: trades on simulated private fair-value signal creating adverse selection."""

    def __init__(self, horizon: int = 3, edge_ticks: float = 2.5, qty: float = 8.0) -> None:
        self.horizon = max(0, horizon)
        self.edge_ticks = edge_ticks
        self.qty = qty

    def step(
        self,
        step_idx: int,
        efficient_prices: np.ndarray,
        best_bid: float,
        best_ask: float,
        tick: float,
    ) -> list[tuple[int, float]]:
        future_idx = min(step_idx + self.horizon, len(efficient_prices) - 1)
        future_v = float(efficient_prices[future_idx])
        edge = self.edge_ticks * tick
        if future_v - best_ask > edge:
            return [(1, self.qty)]
        if best_bid - future_v > edge:
            return [(-1, self.qty)]
        return []


class LargeAggressiveTrader:
    """Participant D: sends bursts of larger market orders consuming available liquidity."""

    def __init__(
        self,
        burst_prob: float = 0.03,
        min_qty: int = 15,
        max_qty: int = 30,
        min_burst_len: int = 6,
        max_burst_len: int = 12,
    ) -> None:
        self.burst_prob = burst_prob
        self.min_qty = min_qty
        self.max_qty = max_qty
        self.min_burst_len = min_burst_len
        self.max_burst_len = max_burst_len
        self.burst_rem: int = 0
        self.burst_dir: int = 1

    def step(self, rng: np.random.Generator) -> list[tuple[int, float]]:
        if self.burst_rem <= 0 and rng.random() < self.burst_prob:
            self.burst_rem = int(rng.integers(self.min_burst_len, self.max_burst_len + 1))
            self.burst_dir = 1 if rng.random() < 0.5 else -1
        if self.burst_rem > 0:
            qty = float(rng.integers(self.min_qty, self.max_qty + 1))
            self.burst_rem -= 1
            return [(self.burst_dir, qty)]
        return []


class RandomLiquidityParticipant:
    """Participant E: generates varied order-flow behavior with configurable intensity."""

    def __init__(self, prob: float = 0.35, intensity: float = 1.0) -> None:
        self.prob = prob
        self.intensity = max(0.25, intensity)

    def step(self, rng: np.random.Generator) -> list[tuple[int, float]]:
        if self.prob <= 0.0 or rng.random() >= min(1.0, self.prob * self.intensity):
            return []
        n_orders = 1 if self.intensity <= 1.2 else int(rng.integers(1, max(2, int(round(self.intensity)) + 1)))
        orders: list[tuple[int, float]] = []
        for _ in range(n_orders):
            side = 1 if rng.random() < 0.5 else -1
            max_sz = max(4, int(round(4 * self.intensity)))
            orders.append((side, float(rng.integers(1, max_sz + 1))))
        return orders


class SpoofingStressParticipant:
    """Participant F: places temporary flickering depth and cancels before execution."""

    def __init__(
        self,
        period: int = 80,
        start_step: int = 20,
        end_step: int = 60,
        depth_mult: float = 8.0,
        drift: float = -0.003,
    ) -> None:
        self.period = max(2, period)
        self.start_step = start_step
        self.end_step = end_step
        self.depth_mult = depth_mult
        self.drift = drift

    def is_active(self, step: int) -> bool:
        phase = step % self.period
        return self.start_step <= phase < self.end_step

    def book_multiplier(self, step: int) -> float:
        """Flicker displayed depth on alternating steps inside active spoof window."""
        if self.is_active(step) and (step % 2 == 0):
            return self.depth_mult
        return 1.0


SCENARIO_SPECS: dict[str, ScenarioSpec] = {
    # Original 6 core regimes (preserved for backwards compatibility)
    "stable": ScenarioSpec(
        name="stable",
        description="Low volatility mean-reverting flow (sigma=0.01) with balanced normal takers.",
        sigma=0.01,
        mean_reversion=0.04,
        base_depth=16.0,
        half_spread_ticks=1,
        normal_rate=1.8,
        random_liq_prob=0.35,
    ),
    "high_vol": ScenarioSpec(
        name="high_vol",
        description="High volatility (sigma=0.03) with stochastic mid-price jumps.",
        sigma=0.03,
        jump_prob=0.018,
        jump_std=0.14,
        base_depth=14.0,
        half_spread_ticks=2,
        normal_rate=2.0,
        random_liq_prob=0.30,
    ),
    "low_liq": ScenarioSpec(
        name="low_liq",
        description="Liquidity drought: thin order book (depth=6) and wide 8-tick market spread.",
        sigma=0.018,
        base_depth=6.0,
        half_spread_ticks=4,
        normal_rate=1.4,
        normal_size=2.5,
    ),
    "buy_pressure": ScenarioSpec(
        name="buy_pressure",
        description="Trending upward drift (+0.002/step) and buy-biased aggressive flow.",
        sigma=0.014,
        drift_per_step=0.002,
        biased_buy_prob=0.74,
        normal_rate=1.9,
    ),
    "sell_pressure": ScenarioSpec(
        name="sell_pressure",
        description="Trending downward drift (-0.002/step) and sell-biased aggressive flow.",
        sigma=0.014,
        drift_per_step=-0.002,
        biased_buy_prob=0.26,
        normal_rate=1.9,
    ),
    "adversarial": ScenarioSpec(
        name="adversarial",
        description="Mixed adversarial regime: Informed + LargeAggressive + Momentum + SpoofingStress.",
        sigma=0.02,
        jump_prob=0.008,
        jump_std=0.10,
        base_depth=14.0,
        half_spread_ticks=1,
        normal_rate=1.4,
        momentum_enabled=True,
        informed_enabled=True,
        large_enabled=True,
        spoof_enabled=True,
    ),
    # Additional explicit 8-regime taxonomy aliases & specialized regimes
    "low_vol": ScenarioSpec(
        name="low_vol",
        description="Low volatility regime (sigma=0.008) with calm balanced flow.",
        sigma=0.008,
        mean_reversion=0.03,
        base_depth=18.0,
        half_spread_ticks=1,
        normal_rate=1.6,
        random_liq_prob=0.25,
    ),
    "trending": ScenarioSpec(
        name="trending",
        description="Trending market with directional drift (+0.003/step) and momentum traders.",
        sigma=0.015,
        drift_per_step=0.003,
        biased_buy_prob=0.62,
        normal_rate=1.6,
        momentum_enabled=True,
    ),
    "mean_reverting": ScenarioSpec(
        name="mean_reverting",
        description="Strong Ornstein-Uhlenbeck mean-reverting regime around initial anchor.",
        sigma=0.016,
        mean_reversion=0.18,
        base_depth=15.0,
        half_spread_ticks=1,
        normal_rate=1.8,
        random_liq_prob=0.4,
    ),
    "price_shock": ScenarioSpec(
        name="price_shock",
        description="Sudden -1.50 mid-price shock at step 150 plus jump bursts.",
        sigma=0.018,
        jump_prob=0.012,
        jump_std=0.15,
        shock_step=150,
        shock_size=-1.50,
        base_depth=12.0,
        half_spread_ticks=2,
        normal_rate=1.8,
        informed_enabled=True,
    ),
    "liquidity_drought": ScenarioSpec(
        name="liquidity_drought",
        description="Liquidity drought: thin depth (5.0), 8-tick spread, large aggressive sweeps.",
        sigma=0.02,
        base_depth=5.0,
        half_spread_ticks=4,
        normal_rate=1.3,
        large_enabled=True,
        large_burst_prob=0.03,
    ),
    "high_ofi": ScenarioSpec(
        name="high_ofi",
        description="High order-flow imbalance (80% buy-skewed flow + large aggressive bursts).",
        sigma=0.016,
        drift_per_step=0.0015,
        biased_buy_prob=0.80,
        normal_rate=2.2,
        large_enabled=True,
        large_burst_prob=0.035,
    ),
    "mixed_adversarial": ScenarioSpec(
        name="mixed_adversarial",
        description="Full mixed adversarial market with all 6 participants active.",
        sigma=0.02,
        jump_prob=0.01,
        jump_std=0.11,
        base_depth=13.0,
        half_spread_ticks=1,
        normal_rate=1.5,
        random_liq_prob=0.35,
        momentum_enabled=True,
        informed_enabled=True,
        large_enabled=True,
        spoof_enabled=True,
    ),
    # Per-opponent isolation scenarios
    "opp_normal": ScenarioSpec(
        name="opp_normal",
        description="Isolated opponent: NormalLiquidityTaker only.",
        sigma=0.012,
        normal_rate=2.0,
    ),
    "opp_momentum": ScenarioSpec(
        name="opp_momentum",
        description="Isolated opponent: MomentumTrader (5-step lookback, 1.5-tick threshold).",
        sigma=0.018,
        normal_rate=0.9,
        momentum_enabled=True,
    ),
    "opp_informed": ScenarioSpec(
        name="opp_informed",
        description="Isolated opponent: InformedTrader (3-step lookahead, 2.5-tick edge).",
        sigma=0.022,
        jump_prob=0.01,
        jump_std=0.10,
        normal_rate=0.9,
        informed_enabled=True,
    ),
    "opp_large": ScenarioSpec(
        name="opp_large",
        description="Isolated opponent: LargeAggressiveTrader bursts (6-12 steps, 15-30 lots).",
        sigma=0.016,
        normal_rate=0.9,
        large_enabled=True,
        large_burst_prob=0.04,
    ),
    "opp_random": ScenarioSpec(
        name="opp_random",
        description="Isolated opponent: RandomLiquidityParticipant + balanced noise flow.",
        sigma=0.014,
        normal_rate=1.2,
        random_liq_prob=0.75,
    ),
    "opp_spoof": ScenarioSpec(
        name="opp_spoof",
        description="Isolated opponent: SpoofingStressParticipant (period 80, steps 20-60 x8 bid flicker, -0.003 drift).",
        sigma=0.012,
        normal_rate=1.1,
        spoof_enabled=True,
    ),
}


def compute_participant_orders(
    *,
    step: int,
    spec: ScenarioSpec,
    rng: np.random.Generator,
    efficient_prices: np.ndarray,
    best_bid: float,
    best_ask: float,
    mid_history: list[float],
    tick: float,
    large_burst_rem: int,
    large_burst_dir: int,
) -> tuple[list[tuple[int, float]], int, int]:
    """Generate list of (aggressor_side, qty) market sweeps for current step."""
    orders: list[tuple[int, float]] = []

    orders.extend(NormalLiquidityTaker(spec.normal_rate, spec.normal_size, spec.biased_buy_prob).step(rng))
    orders.extend(RandomLiquidityParticipant(spec.random_liq_prob, spec.random_liq_intensity).step(rng))

    if spec.momentum_enabled:
        orders.extend(
            MomentumTrader(spec.momentum_lookback, spec.momentum_threshold_ticks, spec.momentum_qty).step(
                mid_history, tick
            )
        )

    if spec.informed_enabled:
        orders.extend(
            InformedTrader(spec.informed_horizon, spec.informed_edge_ticks, spec.informed_qty).step(
                step, efficient_prices, best_bid, best_ask, tick
            )
        )

    if spec.large_enabled:
        large_actor = LargeAggressiveTrader(
            burst_prob=spec.large_burst_prob,
            min_qty=spec.large_min_qty,
            max_qty=spec.large_max_qty,
        )
        large_actor.burst_rem = large_burst_rem
        large_actor.burst_dir = large_burst_dir
        orders.extend(large_actor.step(rng))
        large_burst_rem = large_actor.burst_rem
        large_burst_dir = large_actor.burst_dir

    return orders, large_burst_rem, large_burst_dir


@dataclass(frozen=True, slots=True)
class ProbingAdversaryConfig:
    """Frozen public-information-only configuration for ProbingAdversary."""

    mode: str = "combined"  # sub_threshold | withdrawal_exploit | alt_spoof | combined
    sub_clip_qty: float = 2.0
    sub_active_steps: int = 2
    sub_pause_steps: int = 3
    sub_campaign_len: int = 40
    withdraw_spread_jump_ticks: float = 2.0
    withdraw_depth_drop_ratio: float = 0.50
    withdraw_exploit_qty: float = 6.0
    spoof_period: int = 53
    spoof_start: int = 12
    spoof_end: int = 38
    spoof_ask_mult: float = 5.5


class ProbingAdversary:
    """Adaptive red-team participant observing ONLY public market book and trade tape.

    Strict Information Boundary:
        - Inputs to observe_and_step() are strictly (step, public_book, public_trades, rng, tick).
        - Holds NO reference to MarketMakerStrategy, RiskEngine, ExecutionEngine,
          private simulator internals, hidden efficient_prices, or future events.
    """

    def __init__(self, cfg: ProbingAdversaryConfig | None = None) -> None:
        self.cfg = cfg or ProbingAdversaryConfig()
        self._prev_book: BookUpdate | None = None
        self._ema_bid_touch: float | None = None
        self._ema_ask_touch: float | None = None
        self._ema_spread: float | None = None
        self._campaign_dir: int = 1
        self._exploit_cooldown: int = 0
        self._pending_impacts: deque[tuple[int, int, float]] = deque()

        # Telemetry counters (publicly observable execution & impact measurements)
        self.withdrawal_detections: int = 0
        self.withdrawal_exploits: int = 0
        self.exploit_volume: float = 0.0
        self.sub_threshold_orders: int = 0
        self.spoof_active_steps: int = 0
        self.impact_samples: list[float] = []

    def is_spoof_active(self, step: int) -> bool:
        if self.cfg.mode not in ("alt_spoof", "combined"):
            return False
        phase = step % max(2, self.cfg.spoof_period)
        return self.cfg.spoof_start <= phase < self.cfg.spoof_end

    def ask_spoof_multiplier(self, step: int) -> float:
        """Alternative ask-side layered spoofing multiplier (period=53, mult=5.5)."""
        if self.is_spoof_active(step):
            self.spoof_active_steps += 1
            if step % 2 == 0:
                return self.cfg.spoof_ask_mult
        return 1.0

    def observe_and_step(
        self,
        *,
        step: int,
        public_book: BookUpdate,
        public_trades: Sequence[TradeEvent],
        rng: np.random.Generator,
        tick: float = 0.01,
    ) -> list[tuple[int, float]]:
        """Decide aggressive orders purely from current/past public book & public trades."""
        orders: list[tuple[int, float]] = []
        bb, bq = public_book.bids[0]
        ba, aq = public_book.asks[0]
        cur_mid = 0.5 * (bb + ba)
        cur_spread = ba - bb

        # Update matured public post-exploit price impacts (5-step horizon)
        while self._pending_impacts and (step - self._pending_impacts[0][0]) >= 5:
            _, ex_side, ex_mid = self._pending_impacts.popleft()
            self.impact_samples.append(ex_side * (cur_mid - ex_mid))

        # Infer public microprice imbalance without private info
        micro_pb = (bb * aq + ba * bq) / max(1e-12, bq + aq)
        public_tilt = 1 if micro_pb >= cur_mid else -1

        # Update rolling public EMA baselines
        if self._ema_bid_touch is None:
            self._ema_bid_touch = bq
            self._ema_ask_touch = aq
            self._ema_spread = cur_spread
        else:
            self._ema_bid_touch = 0.9 * self._ema_bid_touch + 0.1 * bq
            self._ema_ask_touch = 0.9 * self._ema_ask_touch + 0.1 * aq
            self._ema_spread = 0.9 * self._ema_spread + 0.1 * cur_spread

        # Slow public campaign update aligned to public trade pressure
        if step % max(10, self.cfg.sub_campaign_len) == 0:
            net_pub_flow = sum(t.aggressor * t.qty for t in public_trades[-10:])
            if abs(net_pub_flow) > 1e-6:
                self._campaign_dir = 1 if net_pub_flow > 0 else -1
            else:
                self._campaign_dir = public_tilt if rng.random() < 0.7 else -public_tilt

        # A. Sub-threshold toxic flow: small 2-lot clips for 2 steps, pause 3 steps
        if self.cfg.mode in ("sub_threshold", "combined"):
            cycle = self.cfg.sub_active_steps + self.cfg.sub_pause_steps
            if (step % cycle) < self.cfg.sub_active_steps:
                orders.append((self._campaign_dir, self.cfg.sub_clip_qty))
                self.sub_threshold_orders += 1

        # B. Withdrawal exploitation: detect quote withdrawal/thinning on public L2 book
        if self._exploit_cooldown > 0:
            self._exploit_cooldown -= 1
        if (
            self.cfg.mode in ("withdrawal_exploit", "combined")
            and self._prev_book is not None
            and self._exploit_cooldown == 0
        ):
            prev_bb, _ = self._prev_book.bids[0]
            prev_ba, _ = self._prev_book.asks[0]
            prev_sp = prev_ba - prev_bb
            spread_jumped = (cur_spread - prev_sp) >= (self.cfg.withdraw_spread_jump_ticks * tick - 1e-9)
            bid_thinned = (bb < prev_bb - 0.5 * tick) or (
                bq < self.cfg.withdraw_depth_drop_ratio * max(1.0, self._ema_bid_touch)
            )
            ask_thinned = (ba > prev_ba + 0.5 * tick) or (
                aq < self.cfg.withdraw_depth_drop_ratio * max(1.0, self._ema_ask_touch)
            )

            exploit_side: int | None = None
            if bid_thinned and not ask_thinned:
                exploit_side = -1  # Bid weakened/withdrawn -> sell into thinned bid
            elif ask_thinned and not bid_thinned:
                exploit_side = 1   # Ask weakened/withdrawn -> buy into thinned ask
            elif spread_jumped:
                exploit_side = public_tilt

            if exploit_side is not None:
                self.withdrawal_detections += 1
                self.withdrawal_exploits += 1
                self.exploit_volume += self.cfg.withdraw_exploit_qty
                self._pending_impacts.append((step, exploit_side, cur_mid))
                orders.append((exploit_side, self.cfg.withdraw_exploit_qty))
                self._exploit_cooldown = 4

        self._prev_book = public_book
        return orders

    def telemetry(self) -> dict[str, float | int]:
        mean_imp = float(np.mean(self.impact_samples)) if self.impact_samples else 0.0
        return {
            "withdrawal_detections": self.withdrawal_detections,
            "withdrawal_exploits": self.withdrawal_exploits,
            "exploit_volume": round(self.exploit_volume, 2),
            "mean_exploit_impact": round(mean_imp, 6),
            "sub_threshold_orders": self.sub_threshold_orders,
            "spoof_active_steps": self.spoof_active_steps,
        }
