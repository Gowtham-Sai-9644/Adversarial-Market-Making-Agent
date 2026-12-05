"""Causal fair value estimator combining microprice, trade flow, OFI, and spoof trust."""

from __future__ import annotations

from dataclasses import dataclass
import math

from src.market_data.events import BookUpdate, TradeEvent
from src.orderbook.analyzer import microprice, mid, obi, ofi, spread


@dataclass(slots=True)
class FairValueEstimate:
    """Output of causal fair value computation."""

    mid: float
    microprice: float
    micro_eff: float
    fair: float
    sigma: float
    spread: float
    obi5: float
    ofi_ewma: float
    flow_ewma: float
    trust: float


class FairValueModel:
    """Strictly causal fair value and volatility tracker."""

    def __init__(
        self,
        sigma_alpha: float = 0.05,
        flow_decay: float = 0.9,
        ofi_alpha: float = 0.2,
    ) -> None:
        self.sigma_alpha = sigma_alpha
        self.flow_decay = flow_decay
        self.ofi_alpha = ofi_alpha

        self._prev_book: BookUpdate | None = None
        self._prev_mid: float | None = None
        self._var_ewma: float = 0.0
        self.sigma: float = 0.0

        self.flow: float = 0.0
        self.flow_abs: float = 0.0

        self.ofi_e: float = 0.0
        self.ofi_abs: float = 0.0

        self.last_estimate: FairValueEstimate | None = None

    def on_trade(self, trade: TradeEvent) -> None:
        """Update signed trade flow EWMA causally."""
        if trade.aggressor not in (1, -1) or not (math.isfinite(trade.qty) and trade.qty > 0.0):
            return
        signed = trade.aggressor * trade.qty
        self.flow = self.flow_decay * self.flow + signed
        if self.flow_abs <= 0.0:
            self.flow_abs = trade.qty
        else:
            self.flow_abs = 0.95 * self.flow_abs + 0.05 * trade.qty

    def on_book(self, book: BookUpdate, spoof_score: float = 0.0) -> FairValueEstimate:
        """Update volatility, OFI, OBI5, and compute causal fair value."""
        m = mid(book)
        sp = spread(book)
        half_sp = 0.5 * sp
        mp = microprice(book)
        obi5 = obi(book, levels=5)

        if self._prev_mid is not None:
            dmid = m - self._prev_mid
            self._var_ewma = (1.0 - self.sigma_alpha) * self._var_ewma + self.sigma_alpha * (dmid * dmid)
            self.sigma = math.sqrt(max(0.0, self._var_ewma))
        self._prev_mid = m

        raw_ofi = ofi(self._prev_book, book)
        if self._prev_book is not None:
            self.ofi_e = (1.0 - self.ofi_alpha) * self.ofi_e + self.ofi_alpha * raw_ofi
            if self.ofi_abs <= 0.0:
                self.ofi_abs = abs(raw_ofi)
            else:
                self.ofi_abs = 0.95 * self.ofi_abs + 0.05 * abs(raw_ofi)
        self._prev_book = book

        clean_spoof = spoof_score if math.isfinite(spoof_score) else 0.0
        trust = max(0.0, min(1.0, 1.0 - clean_spoof))
        micro_eff = m + trust * (mp - m)

        flow_term = (
            0.30 * math.tanh(self.flow / (10.0 * self.flow_abs))
            if self.flow_abs > 1e-12
            else 0.0
        )
        ofi_term = (
            0.20 * math.tanh(self.ofi_e / (3.0 * self.ofi_abs))
            if self.ofi_abs > 1e-12
            else 0.0
        )
        obi_term = 0.20 * trust * obi5

        fair = micro_eff + half_sp * (flow_term + ofi_term + obi_term)

        est = FairValueEstimate(
            mid=m,
            microprice=mp,
            micro_eff=micro_eff,
            fair=fair,
            sigma=self.sigma,
            spread=sp,
            obi5=obi5,
            ofi_ewma=self.ofi_e,
            flow_ewma=self.flow,
            trust=trust,
        )
        self.last_estimate = est
        return est
