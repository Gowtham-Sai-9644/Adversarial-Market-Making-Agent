"""Thread-safe execution engine with atomic risk check, order lifecycle, and average-cost PnL."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import logging
import math
import threading

from src.risk.engine import RiskEngine

logger = logging.getLogger(__name__)


class OrderStatus(str, Enum):
    NEW = "NEW"
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


TERMINAL_STATUSES = frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED})
ACTIVE_STATUSES = frozenset({OrderStatus.NEW, OrderStatus.OPEN, OrderStatus.PARTIAL})


@dataclass(slots=True)
class Order:
    """Tracked execution order."""

    order_id: str
    side: int
    price: float
    qty: float
    filled_qty: float
    status: OrderStatus
    created_ts: int
    reduce_only: bool = False
    is_taker: bool = False
    reject_reason: str = ""

    @property
    def remaining(self) -> float:
        return max(0.0, self.qty - self.filled_qty)

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES


@dataclass(frozen=True, slots=True)
class FillRecord:
    """Executed fill record stored by ExecutionEngine."""

    fill_id: str
    order_id: str
    side: int
    price: float
    qty: float
    fee: float
    ts: int
    is_taker: bool


class ExecutionEngine:
    """Atomic risk-checked order manager with idempotent fills and average-cost accounting."""

    def __init__(
        self,
        risk_engine: RiskEngine,
        maker_fee_per_unit: float = 0.0,
        taker_fee_per_unit: float = 0.002,
        initial_cash: float = 0.0,
    ) -> None:
        self.risk = risk_engine
        self.maker_fee_per_unit = maker_fee_per_unit
        self.taker_fee_per_unit = taker_fee_per_unit
        self.initial_cash = initial_cash
        self._lock = threading.RLock()

        self._orders: dict[str, Order] = {}
        self._active_order_ids: set[str] = set()
        self._seen_fill_ids: set[str] = set()
        self.fills: list[FillRecord] = []

        self.cash: float = initial_cash
        self.position: float = 0.0
        self.avg_cost: float = 0.0
        self.realized_pnl: float = 0.0
        self.fees: float = 0.0

    def _open_side_qty(self, side: int) -> float:
        total = 0.0
        for oid in self._active_order_ids:
            o = self._orders[oid]
            if o.side == side:
                total += o.remaining
        return total

    def submit(
        self,
        *,
        order_id: str,
        side: int,
        price: float,
        qty: float,
        ts: int,
        now_ms: int,
        last_book_ts: int | None,
        last_mid: float | None,
        reduce_only: bool = False,
        is_taker: bool = False,
    ) -> Order:
        """Atomically check risk invariants and register order."""
        with self._lock:
            open_buy = self._open_side_qty(1)
            open_sell = self._open_side_qty(-1)
            ok, reason = self.risk.check_order(
                order_id=order_id,
                side=side,
                price=price,
                qty=qty,
                now_ms=now_ms,
                last_book_ts=last_book_ts,
                last_mid=last_mid,
                position=self.position,
                open_buy_qty=open_buy,
                open_sell_qty=open_sell,
                existing_order_ids=self._orders,
                replacing_qty=0.0,
                reduce_only=reduce_only,
                is_modify=False,
            )
            if not ok:
                rejected = Order(
                    order_id=order_id,
                    side=side,
                    price=price,
                    qty=qty,
                    filled_qty=0.0,
                    status=OrderStatus.REJECTED,
                    created_ts=ts,
                    reduce_only=reduce_only,
                    is_taker=is_taker,
                    reject_reason=reason,
                )
                # Keep original order untouched if duplicate_order_id!
                if reason != "duplicate_order_id" and order_id:
                    self._orders[order_id] = rejected
                return rejected

            order = Order(
                order_id=order_id,
                side=side,
                price=price,
                qty=qty,
                filled_qty=0.0,
                status=OrderStatus.NEW,
                created_ts=ts,
                reduce_only=reduce_only,
                is_taker=is_taker,
            )
            self._orders[order_id] = order
            self._active_order_ids.add(order_id)
            return order

    def activate(self, order_id: str) -> bool:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None or order.status is not OrderStatus.NEW:
                return False
            order.status = OrderStatus.OPEN
            return True

    def cancel(self, order_id: str) -> bool:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None or not order.is_active:
                return False
            order.status = OrderStatus.CANCELLED
            self._active_order_ids.discard(order_id)
            return True

    def cancel_all(self) -> int:
        with self._lock:
            count = 0
            for oid in list(self._active_order_ids):
                order = self._orders[oid]
                if order.is_active:
                    order.status = OrderStatus.CANCELLED
                    count += 1
            self._active_order_ids.clear()
            return count

    def modify(
        self,
        *,
        order_id: str,
        new_price: float,
        new_qty: float,
        now_ms: int,
        last_book_ts: int | None,
        last_mid: float | None,
    ) -> tuple[bool, str]:
        """Modify an active order after re-checking risk on exposure delta."""
        if not (math.isfinite(new_price) and new_price > 0.0 and math.isfinite(new_qty) and new_qty >= 0.0):
            return False, "invalid_modify_params"
        with self._lock:
            order = self._orders.get(order_id)
            if order is None or not order.is_active:
                return False, "not_active"
            if new_qty < order.filled_qty - 1e-12:
                return False, "below_filled_qty"
            new_remaining = max(0.0, new_qty - order.filled_qty)
            if new_remaining <= 1e-12:
                order.status = OrderStatus.FILLED
                self._active_order_ids.discard(order_id)
                return True, "filled"

            open_buy = self._open_side_qty(1)
            open_sell = self._open_side_qty(-1)
            ok, reason = self.risk.check_order(
                order_id=order_id,
                side=order.side,
                price=new_price,
                qty=new_remaining,
                now_ms=now_ms,
                last_book_ts=last_book_ts,
                last_mid=last_mid,
                position=self.position,
                open_buy_qty=open_buy,
                open_sell_qty=open_sell,
                existing_order_ids=self._orders,
                replacing_qty=order.remaining,
                reduce_only=order.reduce_only,
                is_modify=True,
            )
            if not ok:
                return False, reason
            order.price = new_price
            order.qty = new_qty
            return True, "ok"

    def apply_fill(
        self,
        *,
        fill_id: str,
        order_id: str,
        qty: float,
        price: float,
        ts: int,
        is_taker: bool | None = None,
    ) -> tuple[bool, str]:
        """Idempotently apply fill capped at order.remaining with average-cost PnL accounting."""
        if not (math.isfinite(qty) and qty > 0.0 and math.isfinite(price) and price > 0.0):
            logger.warning("Rejected invalid fill params order_id=%s qty=%s price=%s", order_id, qty, price)
            return False, "invalid_fill_params"
        with self._lock:
            if fill_id in self._seen_fill_ids:
                return False, "duplicate_fill"

            order = self._orders.get(order_id)
            if order is None or not order.is_active:
                return False, "unknown_or_terminal"

            exec_qty = min(qty, order.remaining)
            if exec_qty <= 1e-12:
                return False, "zero_remaining"

            if order.reduce_only:
                if abs(self.position) <= 1e-12 or (self.position * order.side >= 0.0):
                    return False, "reduce_only_violation"
                exec_qty = min(exec_qty, abs(self.position))
                if exec_qty <= 1e-12:
                    return False, "reduce_only_violation"

            self._seen_fill_ids.add(fill_id)
            taker = order.is_taker if is_taker is None else is_taker
            fee_rate = self.taker_fee_per_unit if taker else self.maker_fee_per_unit
            fee = fee_rate * exec_qty

            order.filled_qty += exec_qty
            if order.remaining <= 1e-12:
                order.status = OrderStatus.FILLED
                self._active_order_ids.discard(order_id)
            else:
                order.status = OrderStatus.PARTIAL

            self.cash -= order.side * price * exec_qty + fee
            self.fees += fee
            self._update_position(order.side, exec_qty, price)

            self.fills.append(
                FillRecord(
                    fill_id=fill_id,
                    order_id=order_id,
                    side=order.side,
                    price=price,
                    qty=exec_qty,
                    fee=fee,
                    ts=ts,
                    is_taker=taker,
                )
            )
            return True, "ok"

    def _update_position(self, side: int, qty: float, price: float) -> None:
        q_old = self.position
        if abs(q_old) < 1e-12:
            self.position = side * qty
            self.avg_cost = price
        elif (q_old > 0.0 and side > 0) or (q_old < 0.0 and side < 0):
            new_abs = abs(q_old) + qty
            self.avg_cost = (abs(q_old) * self.avg_cost + qty * price) / new_abs
            self.position = q_old + side * qty
        else:
            closed = min(abs(q_old), qty)
            pos_sign = 1.0 if q_old > 0.0 else -1.0
            self.realized_pnl += pos_sign * (price - self.avg_cost) * closed
            q_new = q_old + side * qty
            if abs(q_new) < 1e-12:
                self.position = 0.0
                self.avg_cost = 0.0
            elif (q_old > 0.0 and q_new < 0.0) or (q_old < 0.0 and q_new > 0.0):
                self.position = q_new
                self.avg_cost = price
            else:
                self.position = q_new

    def unrealized_pnl(self, mark: float) -> float:
        with self._lock:
            if abs(self.position) < 1e-12:
                return 0.0
            return self.position * (mark - self.avg_cost)

    def equity(self, mark: float) -> float:
        with self._lock:
            return self.cash + self.position * mark

    def net_pnl(self, mark: float) -> float:
        with self._lock:
            return self.equity(mark) - self.initial_cash

    def active_orders(self) -> list[Order]:
        with self._lock:
            return [self._orders[oid] for oid in self._active_order_ids]

    def get_order(self, order_id: str) -> Order | None:
        with self._lock:
            return self._orders.get(order_id)

    def status_counts(self) -> dict[str, int]:
        with self._lock:
            counts: dict[str, int] = {st.value: 0 for st in OrderStatus}
            for o in self._orders.values():
                counts[o.status.value] += 1
            return counts
