"""Deterministic logistic adverse-selection and spoof detector (no ML)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math

from src.market_data.events import BookUpdate, TradeEvent
from src.orderbook.analyzer import depth_churn, mid, obi, spread


def _sigmoid(x: float) -> float:
    if x >= 35.0:
        return 1.0
    if x <= -35.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


@dataclass(frozen=True, slots=True)
class DetectionMetrics:
    """Snapshot of per-side adverse selection risk and spoof score."""

    risk_bid: float       # informed SELLERS threatening our resting bid
    risk_ask: float       # informed BUYERS threatening our resting ask
    spoof_score: float    # in [0, 1]
    vol_ratio: float      # fast / slow EWMA of |dmid|
    z_flow: float         # signed flow z-statistic over last 30 trades
    run_len: int          # consecutive same-side trades
    run_side: int         # +1 buy, -1 sell, 0 none
    withdraw_bid: bool    # exposed bid withdrawn
    withdraw_ask: bool    # exposed ask withdrawn
    withdraw_both: bool   # vol_ratio > 6


@dataclass(slots=True)
class _PendingFillMarkout:
    updates_left: int
    fill_side: int      # +1 our buy filled (bid), -1 our sell filled (ask)
    mid_at_fill: float
    spread_at_fill: float


class AdverseSelectionDetector:
    """Deterministic multi-signal adverse selection and spoofing detector."""

    def __init__(
        self,
        trade_window: int = 30,
        withdraw_threshold: float = 0.85,
        withdraw_duration: int = 20,
        vol_withdraw_ratio: float = 6.0,
    ) -> None:
        self.trade_window = trade_window
        self.withdraw_threshold = withdraw_threshold
        self.withdraw_duration = withdraw_duration
        self.vol_withdraw_ratio = vol_withdraw_ratio

        self._trades: deque[tuple[int, float]] = deque(maxlen=trade_window)
        self._run_side: int = 0
        self._run_len: int = 0
        self._qty_ewma: float = 0.0
        self._last_trade_side: int = 0
        self._last_trade_qty: float = 0.0

        self._prev_book: BookUpdate | None = None
        self._mid_history: deque[float] = deque(maxlen=6)
        self._prev_mid: float | None = None
        self._last_spread: float = 0.02

        self._vol_fast: float = 0.0
        self._vol_slow: float = 0.0
        self._vol_initialized: bool = False

        self._churn_fast: float = 0.10
        self._churn_slow: float = 0.10
        self._churn_samples: int = 0

        self._pending_markouts: deque[_PendingFillMarkout] = deque()
        self.adverse_markout_bid: float = 0.0  # from our BUY fills (side +1)
        self.adverse_markout_ask: float = 0.0  # from our SELL fills (side -1)

        self._withdraw_bid_rem: int = 0
        self._withdraw_ask_rem: int = 0
        self.last_metrics: DetectionMetrics | None = None

    def on_trade(self, trade: TradeEvent) -> None:
        """Ingest a market trade print."""
        if trade.aggressor not in (1, -1) or not (math.isfinite(trade.qty) and trade.qty > 0.0):
            return
        s = trade.aggressor
        q = trade.qty
        self._trades.append((s, q))

        if s == self._run_side:
            self._run_len += 1
        else:
            self._run_side = s
            self._run_len = 1

        if self._qty_ewma <= 0.0:
            self._qty_ewma = q
        else:
            self._qty_ewma = 0.9 * self._qty_ewma + 0.1 * q

        self._last_trade_side = s
        self._last_trade_qty = q

    def on_own_fill(self, side: int, mid_at_fill: float, spread_at_fill: float) -> None:
        """Schedule adverse-selection markout tracking 10 book updates after our fill."""
        if side not in (1, -1) or not math.isfinite(mid_at_fill):
            return
        safe_spread = spread_at_fill if (math.isfinite(spread_at_fill) and spread_at_fill > 1e-6) else 1e-6
        self._pending_markouts.append(
            _PendingFillMarkout(
                updates_left=10,
                fill_side=side,
                mid_at_fill=mid_at_fill,
                spread_at_fill=safe_spread,
            )
        )

    def _compute_z_flow(self) -> float:
        if not self._trades:
            return 0.0
        num = sum(s * q for s, q in self._trades)
        den = math.sqrt(sum(q * q for _, q in self._trades))
        if den <= 1e-12:
            return 0.0
        return num / den

    def on_book(self, book: BookUpdate) -> DetectionMetrics:
        """Update volatility ratio, markouts, spoof score, and per-side toxicity."""
        m = mid(book)
        sp = max(spread(book), 1e-6)
        self._last_spread = sp
        self._mid_history.append(m)

        # Decay own-fill adverse markouts every book update
        self.adverse_markout_bid *= 0.995
        self.adverse_markout_ask *= 0.995

        # Advance pending markout timers
        if self._pending_markouts:
            still_pending: deque[_PendingFillMarkout] = deque()
            while self._pending_markouts:
                pm = self._pending_markouts.popleft()
                pm.updates_left -= 1
                if pm.updates_left <= 0:
                    adv = max(-pm.fill_side * (m - pm.mid_at_fill) / pm.spread_at_fill, 0.0)
                    if pm.fill_side == 1:
                        self.adverse_markout_bid = 0.7 * self.adverse_markout_bid + 0.3 * adv
                    else:
                        self.adverse_markout_ask = 0.7 * self.adverse_markout_ask + 0.3 * adv
                else:
                    still_pending.append(pm)
            self._pending_markouts = still_pending

        # Fast/slow volatility ratio of |dmid|
        if self._prev_mid is not None:
            dmid_abs = abs(m - self._prev_mid)
            if not self._vol_initialized:
                seed_v = max(dmid_abs, 0.25 * sp)
                self._vol_fast = seed_v
                self._vol_slow = seed_v
                self._vol_initialized = True
            else:
                self._vol_fast = 0.9 * self._vol_fast + 0.1 * dmid_abs
                self._vol_slow = 0.995 * self._vol_slow + 0.005 * dmid_abs
        self._prev_mid = m

        vol_ratio = (
            self._vol_fast / max(self._vol_slow, 1e-9)
            if self._vol_initialized
            else 1.0
        )

        # Spoof score from depth_churn fast/slow EWMA and OBI5
        raw_churn = depth_churn(self._prev_book, book)
        if self._prev_book is not None:
            if self._churn_samples < 5:
                seed_c = max(raw_churn, 0.05)
                self._churn_fast = 0.7 * self._churn_fast + 0.3 * seed_c
                self._churn_slow = 0.7 * self._churn_slow + 0.3 * seed_c
            else:
                self._churn_fast = 0.85 * self._churn_fast + 0.15 * raw_churn
                self._churn_slow = 0.997 * self._churn_slow + 0.003 * raw_churn
            self._churn_samples += 1

        obi5 = obi(book, levels=5)
        churn_ratio = self._churn_fast / max(self._churn_slow, 1e-6)
        spoof_gate = 1.0 if abs(obi5) > 0.5 else 0.2
        spoof_score = _sigmoid(4.0 * (churn_ratio - 1.3)) * spoof_gate

        self._prev_book = book

        # Directional adverse selection score per side
        z_raw = self._compute_z_flow()
        mid_5_ago = self._mid_history[0]
        raw_impact = (m - mid_5_ago) / sp

        def _side_risk(side: int, adv_markout: float) -> float:
            # side = +1 => informed BUYERS threatening ASK
            # side = -1 => informed SELLERS threatening BID
            z_s = side * z_raw
            run_s = self._run_len if self._run_side == side else 0
            impact_s = side * raw_impact
            if (
                self._last_trade_side == side
                and z_s > 1.0
                and self._qty_ewma > 1e-12
                and self._last_trade_qty > self._qty_ewma
            ):
                size_spike = math.log(self._last_trade_qty / self._qty_ewma)
            else:
                size_spike = 0.0

            logit = (
                0.6 * max(z_s, 0.0)
                + 0.35 * max(run_s - 2, 0)
                + 0.8 * max(impact_s, 0.0)
                + 1.0 * adv_markout
                + 0.4 * max(vol_ratio - 1.0, 0.0)
                + 0.3 * size_spike
                - 3.0
            )
            return _sigmoid(logit)

        risk_ask = _side_risk(1, self.adverse_markout_ask)
        risk_bid = _side_risk(-1, self.adverse_markout_bid)

        if risk_bid > self.withdraw_threshold:
            self._withdraw_bid_rem = self.withdraw_duration
        elif self._withdraw_bid_rem > 0:
            self._withdraw_bid_rem -= 1

        if risk_ask > self.withdraw_threshold:
            self._withdraw_ask_rem = self.withdraw_duration
        elif self._withdraw_ask_rem > 0:
            self._withdraw_ask_rem -= 1

        withdraw_both = vol_ratio > self.vol_withdraw_ratio

        metrics = DetectionMetrics(
            risk_bid=risk_bid,
            risk_ask=risk_ask,
            spoof_score=spoof_score,
            vol_ratio=vol_ratio,
            z_flow=z_raw,
            run_len=self._run_len,
            run_side=self._run_side,
            withdraw_bid=withdraw_both or self._withdraw_bid_rem > 0,
            withdraw_ask=withdraw_both or self._withdraw_ask_rem > 0,
            withdraw_both=withdraw_both,
        )
        self.last_metrics = metrics
        return metrics
