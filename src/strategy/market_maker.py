"""Unified MarketMakerStrategy supporting configurations A through E via feature flags."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math
from typing import Any

from src.adverse_selection.detector import AdverseSelectionDetector, DetectionMetrics
from src.inventory.manager import InventoryConfig, InventoryManager, TakeInstruction
from src.market_data.events import BookUpdate, TradeEvent, validate_book
from src.orderbook.analyzer import microprice, mid
from src.pricing.fair_value import FairValueModel

logger = logging.getLogger(__name__)


def floor_tick(price: float, tick: float) -> float:
    return round(math.floor(price / tick + 1e-9) * tick, 6)


def ceil_tick(price: float, tick: float) -> float:
    return round(math.ceil(price / tick - 1e-9) * tick, 6)


@dataclass(frozen=True, slots=True)
class StrategyConfig:
    """Feature-flagged strategy configuration (variants A through E)."""

    variant: str = "E"
    tick: float = 0.01
    base_size: int = 5
    fixed_half_ticks: int = 2
    min_half_ticks: int = 1
    max_half_ticks: int = 50
    gamma: float = 30.0
    kappa: float = 100.0
    tau: float = 5.0
    maker_fee: float = 0.0
    adv_widen_ticks: float = 4.0
    stale_ms: int = 1000
    use_inventory: bool = True
    use_microprice: bool = True
    use_as_spread: bool = True
    use_adv_selection: bool = True
    use_full_fair_value: bool = True
    use_spoof_trust: bool = True
    use_liquidation: bool = True

    @classmethod
    def for_variant(cls, variant: str) -> StrategyConfig:
        v = variant.upper()
        if v == "A":
            return cls(
                variant="A",
                use_inventory=False,
                use_microprice=False,
                use_as_spread=False,
                use_adv_selection=False,
                use_full_fair_value=False,
                use_spoof_trust=False,
                use_liquidation=False,
            )
        if v == "B":
            return cls(
                variant="B",
                use_inventory=True,
                use_microprice=False,
                use_as_spread=False,
                use_adv_selection=False,
                use_full_fair_value=False,
                use_spoof_trust=False,
                use_liquidation=False,
            )
        if v == "C":
            return cls(
                variant="C",
                use_inventory=True,
                use_microprice=True,
                use_as_spread=True,
                use_adv_selection=False,
                use_full_fair_value=False,
                use_spoof_trust=False,
                use_liquidation=False,
            )
        if v == "D":
            return cls(
                variant="D",
                use_inventory=True,
                use_microprice=True,
                use_as_spread=True,
                use_adv_selection=True,
                use_full_fair_value=False,
                use_spoof_trust=False,
                use_liquidation=False,
            )
        if v == "E":
            return cls(
                variant="E",
                use_inventory=True,
                use_microprice=True,
                use_as_spread=True,
                use_adv_selection=True,
                use_full_fair_value=True,
                use_spoof_trust=True,
                use_liquidation=True,
            )
        raise ValueError(f"Unknown strategy variant: {variant!r} (expected A-E)")


@dataclass(frozen=True, slots=True)
class QuoteDecision:
    """Desired quotes and optional reduce-only IOC take instruction."""

    bid_price: float | None
    bid_qty: float
    ask_price: float | None
    ask_qty: float
    take: TakeInstruction | None
    info: dict[str, Any]


class MarketMakerStrategy:
    """Adaptive market-making strategy (has NO handle to RiskEngine)."""

    def __init__(
        self,
        config: StrategyConfig | None = None,
        inventory_config: InventoryConfig | None = None,
    ) -> None:
        self.cfg = config or StrategyConfig.for_variant("E")
        self.fv = FairValueModel()
        self.inv = InventoryManager(inventory_config)
        self.detector = AdverseSelectionDetector()

    def on_trade(self, trade: TradeEvent) -> None:
        self.fv.on_trade(trade)
        self.detector.on_trade(trade)

    def on_own_fill(self, side: int, mid_at_fill: float, spread_at_fill: float) -> None:
        self.detector.on_own_fill(side, mid_at_fill, spread_at_fill)

    def _no_quote(self, reason: str) -> QuoteDecision:
        return QuoteDecision(
            bid_price=None,
            bid_qty=0.0,
            ask_price=None,
            ask_qty=0.0,
            take=None,
            info={"variant": self.cfg.variant, "reason": reason, "no_quote": True},
        )

    def decide(
        self,
        book: BookUpdate | None,
        position: float,
        *,
        now_ms: int | None = None,
    ) -> QuoteDecision:
        """Compute desired quotes and optional hard-liquidation take from market data and position."""
        if book is None:
            logger.warning("No-quote decision: missing book")
            return self._no_quote("missing_book")

        ok, reason = validate_book(book)
        if not ok:
            logger.warning("No-quote decision: invalid book (%s)", reason)
            return self._no_quote(f"invalid_book:{reason}")

        if now_ms is not None and (now_ms - book.ts) > self.cfg.stale_ms:
            logger.warning("No-quote decision: stale book age=%dms > %dms", now_ms - book.ts, self.cfg.stale_ms)
            return self._no_quote("stale_book")

        if not math.isfinite(position):
            logger.warning("No-quote decision: non-finite position")
            return self._no_quote("non_finite_position")

        tick = self.cfg.tick
        m = mid(book)
        best_bid = book.bids[0][0]
        best_ask = book.asks[0][0]

        det: DetectionMetrics = self.detector.on_book(book)
        spoof_score = det.spoof_score if self.cfg.use_spoof_trust else 0.0
        fv_est = self.fv.on_book(book, spoof_score=spoof_score)

        # Reference fair price according to variant flags
        if self.cfg.use_full_fair_value:
            fair = fv_est.fair
        elif self.cfg.use_microprice:
            fair = microprice(book)
        else:
            fair = m

        sigma = max(fv_est.sigma, 0.2 * tick)

        # Reservation price
        if self.cfg.use_inventory:
            r = self.inv.reservation_price(fair, position, sigma)
        else:
            r = fair

        # Half-spread bounded by configurable [min_half_ticks, max_half_ticks]
        min_half = max(1, self.cfg.min_half_ticks) * tick
        max_half = max(self.cfg.min_half_ticks, self.cfg.max_half_ticks) * tick
        if self.cfg.use_as_spread:
            g = self.cfg.gamma
            k = self.cfg.kappa
            tau = self.cfg.tau
            half_as = 0.5 * (g * (sigma * sigma) * tau + (2.0 / g) * math.log1p(g / k))
            half = min(max_half, max(min_half, half_as)) + self.cfg.maker_fee
        else:
            half = min(max_half, max(min_half, self.cfg.fixed_half_ticks * tick))

        # Adverse-selection widen / withdraw
        adv_bid = 0.0
        adv_ask = 0.0
        withdraw_bid = False
        withdraw_ask = False
        if self.cfg.use_adv_selection:
            vol_extra = 0.25 * self.cfg.adv_widen_ticks * tick * max(det.vol_ratio - 1.0, 0.0)
            adv_bid = self.cfg.adv_widen_ticks * tick * det.risk_bid + vol_extra
            adv_ask = self.cfg.adv_widen_ticks * tick * det.risk_ask + vol_extra
            withdraw_bid = det.withdraw_bid
            withdraw_ask = det.withdraw_ask

        raw_bid = r - half - adv_bid
        raw_ask = r + half + adv_ask

        # Liquidation modes (variant E)
        liq_mode = self.inv.liquidation_mode(position) if self.cfg.use_liquidation else 0
        take_instr: TakeInstruction | None = None
        if liq_mode >= 1:
            if position > 0.0:
                raw_ask = min(raw_ask, fair)
            elif position < 0.0:
                raw_bid = max(raw_bid, fair)
        if liq_mode == 2:
            take_instr = self.inv.hard_liquidation_take(position, best_bid, best_ask, tick)

        bid_px = max(tick, floor_tick(raw_bid, tick))
        ask_px = max(2.0 * tick, ceil_tick(raw_ask, tick))

        # POST-ONLY clamp against current book BBO
        max_passive_bid = round(best_ask - tick, 6)
        bid_feasible = max_passive_bid >= tick
        if bid_feasible:
            bid_px = min(bid_px, max_passive_bid)
        ask_px = max(ask_px, round(best_bid + tick, 6))

        # Ensure strict ask > bid
        if bid_feasible and ask_px <= bid_px:
            if position > 0.0:
                bid_px = max(tick, round(ask_px - tick, 6))
                if ask_px <= bid_px:
                    ask_px = round(bid_px + tick, 6)
            else:
                ask_px = round(bid_px + tick, 6)

        # Size scaling (integer lots)
        if self.cfg.use_inventory:
            bid_scale = self.inv.size_scale(position, 1)
            ask_scale = self.inv.size_scale(position, -1)
            bid_qty = float(math.floor(self.cfg.base_size * bid_scale))
            ask_qty = float(math.floor(self.cfg.base_size * ask_scale))
            if bid_scale > 0.0 and bid_qty == 0.0 and abs(position) < self.inv.cfg.max_long:
                bid_qty = 1.0 if bid_scale >= 0.1 else 0.0
            if ask_scale > 0.0 and ask_qty == 0.0 and abs(position) < self.inv.cfg.max_short:
                ask_qty = 1.0 if ask_scale >= 0.1 else 0.0
        else:
            bid_qty = float(self.cfg.base_size)
            ask_qty = float(self.cfg.base_size)

        out_bid_px: float | None = bid_px if (bid_feasible and not withdraw_bid and bid_qty >= 1.0) else None
        out_ask_px: float | None = ask_px if (not withdraw_ask and ask_qty >= 1.0) else None
        out_bid_qty = bid_qty if out_bid_px is not None else 0.0
        out_ask_qty = ask_qty if out_ask_px is not None else 0.0

        info = {
            "variant": self.cfg.variant,
            "mid": m,
            "fair": fair,
            "reservation": r,
            "sigma": sigma,
            "half_spread": half,
            "risk_bid": det.risk_bid,
            "risk_ask": det.risk_ask,
            "spoof_score": det.spoof_score,
            "vol_ratio": det.vol_ratio,
            "withdraw_bid": withdraw_bid,
            "withdraw_ask": withdraw_ask,
            "withdraw_both": det.withdraw_both,
            "liq_mode": liq_mode,
        }
        return QuoteDecision(
            bid_price=out_bid_px,
            bid_qty=out_bid_qty,
            ask_price=out_ask_px,
            ask_qty=out_ask_qty,
            take=take_instr,
            info=info,
        )
