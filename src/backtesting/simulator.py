"""Event-driven market-making backtesting simulator."""

from __future__ import annotations

from dataclasses import dataclass, field
import heapq
import time
from typing import Any, Iterable

from src.adverse_selection.detector import AdverseSelectionDetector
from src.analytics.metrics import BacktestMetrics, FillAttributionInput, compute_metrics
from src.execution.engine import ExecutionEngine, Order, OrderStatus
from src.inventory.manager import InventoryConfig
from src.market_data.events import BookUpdate, MarketEvent, MarketState, TradeEvent, replay
from src.orderbook.analyzer import mid, spread
from src.risk.engine import RiskConfig, RiskEngine
from src.strategy.market_maker import MarketMakerStrategy, QuoteDecision, StrategyConfig


@dataclass(slots=True)
class _SimRestingOrder:
    order_id: str
    side: int
    price: float
    queue_ahead: float
    mid_index: int


@dataclass(order=True, slots=True)
class _WireAction:
    live_ts: int
    seq: int
    kind: str = field(compare=False)  # "SUBMIT" | "CANCEL"
    side: int = field(compare=False)
    order_id: str = field(compare=False)
    price: float = field(compare=False, default=0.0)
    qty: float = field(compare=False, default=0.0)


@dataclass(slots=True)
class BacktestResult:
    """Complete simulation output including metrics, series, fills, and optional UI frames."""

    strategy_variant: str
    latency_ms: int
    metrics: BacktestMetrics
    timestamps: list[int]
    mids: list[float]
    equities: list[float]
    positions: list[float]
    fills: list[dict[str, Any]]
    alerts: list[dict[str, Any]]
    rejected_events: dict[str, int]
    frames: list[dict[str, Any]]


def _displayed_qty_at_price(book: BookUpdate, side: int, price: float) -> float:
    levels = book.bids if side == 1 else book.asks
    for p, q in levels:
        if abs(p - price) < 1e-9:
            return q
    return 0.0


class BacktestSimulator:
    """Deterministic event-driven simulator with latency, queue priority, and risk enforcement."""

    def __init__(
        self,
        strategy_cfg: StrategyConfig | None = None,
        risk_cfg: RiskConfig | None = None,
        latency_ms: int = 20,
        maker_fee_per_unit: float = 0.0,
        taker_fee_per_unit: float = 0.002,
        inventory_cfg: InventoryConfig | None = None,
        detector_withdraw_threshold: float | None = None,
    ) -> None:
        self.strategy_cfg = strategy_cfg or StrategyConfig.for_variant("E")
        self.risk_cfg = risk_cfg or RiskConfig()
        self.latency_ms = max(0, latency_ms)
        self.maker_fee_per_unit = maker_fee_per_unit
        self.taker_fee_per_unit = taker_fee_per_unit
        self.inventory_cfg = inventory_cfg
        self.detector_withdraw_threshold = detector_withdraw_threshold

    def run(
        self,
        events: Iterable[MarketEvent],
        *,
        record_frames: bool = False,
        frame_stride: int = 1,
    ) -> BacktestResult:
        """Run deterministic event-driven backtest over sorted market events."""
        ordered = replay(events)
        t_wall_start = time.perf_counter()

        market_state = MarketState()
        risk = RiskEngine(self.risk_cfg, initial_equity=0.0)
        exe = ExecutionEngine(
            risk,
            maker_fee_per_unit=self.maker_fee_per_unit,
            taker_fee_per_unit=self.taker_fee_per_unit,
            initial_cash=0.0,
        )
        strategy = MarketMakerStrategy(self.strategy_cfg, inventory_config=self.inventory_cfg)
        if self.detector_withdraw_threshold is not None:
            strategy.detector = AdverseSelectionDetector(withdraw_threshold=self.detector_withdraw_threshold)

        wire_heap: list[_WireAction] = []
        wire_seq = 0
        order_seq = 0
        fill_seq = 0

        # Active local resting orders by side (1 or -1)
        live_by_side: dict[int, _SimRestingOrder | None] = {1: None, -1: None}
        # In-flight action flag per side (quote throttle: one in-flight action per side)
        inflight_by_side: dict[int, bool] = {1: False, -1: False}

        timestamps: list[int] = []
        mids: list[float] = []
        equities: list[float] = []
        positions: list[float] = []
        fill_attr: list[FillAttributionInput] = []
        fill_rows: list[dict[str, Any]] = []
        alerts: list[dict[str, Any]] = []
        frames: list[dict[str, Any]] = []
        decision_lat_us: list[float] = []
        simulated_lat_ms: list[float] = []
        quotes_submitted = 0
        partial_fill_count = 0
        prev_good_ts: int | None = None
        last_halted = False
        stale_cancelled = False

        def _next_oid(prefix: str) -> str:
            nonlocal order_seq
            order_seq += 1
            return f"{prefix}-{order_seq}"

        def _next_fid() -> str:
            nonlocal fill_seq
            fill_seq += 1
            return f"F-{fill_seq}"

        def _schedule(live_ts: int, kind: str, side: int, order_id: str, price: float = 0.0, qty: float = 0.0) -> None:
            nonlocal wire_seq
            wire_seq += 1
            heapq.heappush(wire_heap, _WireAction(live_ts, wire_seq, kind, side, order_id, price, qty))

        def _apply_fill_both(order: Order, qty: float, price: float, ts: int, mid_idx: int, is_taker: bool) -> None:
            nonlocal partial_fill_count
            fid = _next_fid()
            ok, _ = exe.apply_fill(
                fill_id=fid,
                order_id=order.order_id,
                qty=qty,
                price=price,
                ts=ts,
                is_taker=is_taker,
            )
            if not ok:
                return
            if order.status is OrderStatus.PARTIAL:
                partial_fill_count += 1
            rec = exe.fills[-1]
            cur_book = market_state.last_good_book
            cur_mid = mids[mid_idx] if mids else price
            cur_sp = spread(cur_book) if cur_book is not None else 0.02
            strategy.on_own_fill(order.side, cur_mid, cur_sp)
            fill_attr.append(
                FillAttributionInput(
                    side=order.side,
                    price=rec.price,
                    qty=rec.qty,
                    fee=rec.fee,
                    mid_index=mid_idx,
                )
            )
            fill_rows.append(
                {
                    "fill_id": rec.fill_id,
                    "ts": ts,
                    "side": "BUY" if rec.side == 1 else "SELL",
                    "price": rec.price,
                    "qty": rec.qty,
                    "fee": rec.fee,
                    "mid_at_fill": cur_mid,
                    "mid_index": mid_idx,
                    "is_taker": is_taker,
                }
            )

        def _execute_ioc_take(side: int, limit_price: float, qty: float, ts: int, book: BookUpdate, reduce_only: bool) -> None:
            nonlocal quotes_submitted
            oid = _next_oid("IOC")
            cur_mid = mid(book)
            order = exe.submit(
                order_id=oid,
                side=side,
                price=limit_price,
                qty=qty,
                ts=ts,
                now_ms=ts,
                last_book_ts=book.ts,
                last_mid=cur_mid,
                reduce_only=reduce_only,
                is_taker=True,
            )
            if order.status is OrderStatus.REJECTED:
                return
            quotes_submitted += 1
            exe.activate(oid)
            levels = book.asks if side == 1 else book.bids
            rem = order.remaining
            mid_idx = max(0, len(mids) - 1)
            for lvl_px, lvl_qty in levels:
                if rem <= 1e-12:
                    break
                if side == 1 and lvl_px > limit_price + 1e-9:
                    break
                if side == -1 and lvl_px < limit_price - 1e-9:
                    break
                take_q = min(rem, lvl_qty)
                if take_q > 1e-12:
                    _apply_fill_both(order, take_q, lvl_px, ts, mid_idx, is_taker=True)
                    rem -= take_q
            if order.is_active:
                exe.cancel(oid)

        def _process_wire_until(until_ts: int, book: BookUpdate | None) -> None:
            while wire_heap and wire_heap[0].live_ts <= until_ts:
                act = heapq.heappop(wire_heap)
                inflight_by_side[act.side] = False
                if act.kind == "CANCEL":
                    exe.cancel(act.order_id)
                    cur_live = live_by_side[act.side]
                    if cur_live is not None and cur_live.order_id == act.order_id:
                        live_by_side[act.side] = None
                elif act.kind == "SUBMIT":
                    order = exe.get_order(act.order_id)
                    if order is None or not order.is_active:
                        continue
                    exe.activate(act.order_id)
                    simulated_lat_ms.append(float(act.live_ts - order.created_ts))
                    if book is None:
                        continue
                    # Queue priority: 0 if we improve touch, else displayed qty at our price
                    bb = book.bids[0][0]
                    ba = book.asks[0][0]
                    if act.side == 1:
                        q_ahead = 0.0 if act.price > bb + 1e-9 else _displayed_qty_at_price(book, 1, act.price)
                    else:
                        q_ahead = 0.0 if act.price < ba - 1e-9 else _displayed_qty_at_price(book, -1, act.price)
                    live_by_side[act.side] = _SimRestingOrder(
                        order_id=act.order_id,
                        side=act.side,
                        price=act.price,
                        queue_ahead=q_ahead,
                        mid_index=max(0, len(mids) - 1),
                    )
                    # Check if already crossed against current book when going live
                    if (act.side == 1 and act.price >= ba - 1e-9) or (act.side == -1 and act.price <= bb + 1e-9):
                        _apply_fill_both(order, order.remaining, act.price, act.live_ts, max(0, len(mids) - 1), is_taker=False)
                        live_by_side[act.side] = None

        def _cancel_all_local_and_wire() -> None:
            wire_heap.clear()
            inflight_by_side[1] = False
            inflight_by_side[-1] = False
            live_by_side[1] = None
            live_by_side[-1] = None
            exe.cancel_all()

        for ev in ordered:
            # Process wire actions maturing up to ev.ts
            _process_wire_until(ev.ts, market_state.last_good_book)

            # Check data gap > stale_ms before validating next event
            if prev_good_ts is not None and (ev.ts - prev_good_ts) > self.risk_cfg.stale_ms:
                _cancel_all_local_and_wire()
                if not stale_cancelled:
                    alerts.append({"ts": ev.ts, "type": "STALE_FEED", "detail": f"Gap {ev.ts - prev_good_ts}ms"})
                    stale_cancelled = True

            if isinstance(ev, TradeEvent):
                ok, _ = market_state.on_trade(ev)
                if not ok:
                    continue
                prev_good_ts = ev.ts
                stale_cancelled = False
                strategy.on_trade(ev)

                # Match resting quotes against TradeEvent (total fill <= ev.qty)
                rem_trade = ev.qty
                # Sell aggressor hits our BUY quote; Buy aggressor hits our SELL quote
                target_side = -ev.aggressor
                resting = live_by_side.get(target_side)
                if resting is not None and rem_trade > 1e-12:
                    order = exe.get_order(resting.order_id)
                    if order is not None and order.is_active:
                        trade_through = (
                            (target_side == 1 and ev.price < resting.price - 1e-9)
                            or (target_side == -1 and ev.price > resting.price + 1e-9)
                        )
                        at_price = abs(ev.price - resting.price) <= 1e-9
                        if trade_through:
                            fill_q = min(rem_trade, order.remaining)
                            if fill_q > 1e-12:
                                _apply_fill_both(order, fill_q, resting.price, ev.ts, max(0, len(mids) - 1), is_taker=False)
                                rem_trade -= fill_q
                        elif at_price:
                            if resting.queue_ahead > 0.0:
                                consume_q = min(rem_trade, resting.queue_ahead)
                                resting.queue_ahead -= consume_q
                                rem_trade -= consume_q
                            if rem_trade > 1e-12:
                                fill_q = min(rem_trade, order.remaining)
                                if fill_q > 1e-12:
                                    _apply_fill_both(order, fill_q, resting.price, ev.ts, max(0, len(mids) - 1), is_taker=False)
                                    rem_trade -= fill_q
                        if not order.is_active:
                            live_by_side[target_side] = None
                    else:
                        live_by_side[target_side] = None
                continue

            # BookUpdate
            ok, _ = market_state.on_book(ev)
            if not ok:
                continue
            prev_good_ts = ev.ts
            stale_cancelled = False

            cur_mid = mid(ev)
            timestamps.append(ev.ts)
            mids.append(cur_mid)
            mid_idx = len(mids) - 1

            # Check if new book crosses any live resting quote -> fills at OUR price
            bb = ev.bids[0][0]
            ba = ev.asks[0][0]
            for side in (1, -1):
                resting = live_by_side[side]
                if resting is None:
                    continue
                order = exe.get_order(resting.order_id)
                if order is None or not order.is_active:
                    live_by_side[side] = None
                    continue
                crossed = (side == 1 and resting.price >= ba - 1e-9) or (side == -1 and resting.price <= bb + 1e-9)
                if crossed:
                    _apply_fill_both(order, order.remaining, resting.price, ev.ts, mid_idx, is_taker=False)
                    live_by_side[side] = None

            eq = exe.equity(cur_mid)
            equities.append(eq)
            positions.append(exe.position)

            halted = risk.on_equity(eq)
            if halted:
                if not last_halted:
                    alerts.append({"ts": ev.ts, "type": "RISK_HALT", "detail": risk.halt_reason})
                    last_halted = True
                _cancel_all_local_and_wire()
                # Reduce-only flatten in chunks <= max_order_size
                while abs(exe.position) > 1e-9:
                    flat_side = -1 if exe.position > 0.0 else 1
                    flat_px = bb if flat_side == -1 else ba
                    chunk_qty = min(abs(exe.position), self.risk_cfg.max_order_size)
                    before_pos = exe.position
                    _execute_ioc_take(flat_side, flat_px, chunk_qty, ev.ts, ev, reduce_only=True)
                    if abs(exe.position) >= abs(before_pos) - 1e-12:
                        break
                equities[-1] = exe.equity(cur_mid)
                positions[-1] = exe.position
                if record_frames and (mid_idx % max(1, frame_stride) == 0):
                    fv_last = strategy.fv.last_estimate
                    frames.append(
                        {
                            "ts": ev.ts,
                            "best_bid": bb,
                            "best_ask": ba,
                            "mid": cur_mid,
                            "spread": round(ba - bb, 6),
                            "fair": fv_last.fair if fv_last else cur_mid,
                            "reservation": fv_last.fair if fv_last else cur_mid,
                            "sigma": fv_last.sigma if fv_last else 0.0,
                            "obi5": fv_last.obi5 if fv_last else 0.0,
                            "ofi_ewma": fv_last.ofi_ewma if fv_last else 0.0,
                            "flow_ewma": fv_last.flow_ewma if fv_last else 0.0,
                            "bids": [list(x) for x in ev.bids[:5]],
                            "asks": [list(x) for x in ev.asks[:5]],
                            "bid_price": None,
                            "bid_qty": 0.0,
                            "ask_price": None,
                            "ask_qty": 0.0,
                            "equity": exe.equity(cur_mid),
                            "realized_pnl": exe.realized_pnl,
                            "unrealized_pnl": exe.unrealized_pnl(cur_mid),
                            "drawdown": max(0.0, risk.peak_equity - exe.equity(cur_mid)),
                            "position": exe.position,
                            "halted": True,
                            "halt_reason": risk.halt_reason,
                            "risk_bid": 0.0,
                            "risk_ask": 0.0,
                            "spoof_score": 0.0,
                            "withdraw_bid": True,
                            "withdraw_ask": True,
                        }
                    )
                continue

            # Strategy decision (measured wall-time in microseconds)
            t0 = time.perf_counter_ns()
            dec: QuoteDecision = strategy.decide(ev, exe.position)
            t1 = time.perf_counter_ns()
            decision_lat_us.append((t1 - t0) / 1_000.0)

            info = dec.info
            if info.get("withdraw_both"):
                alerts.append({"ts": ev.ts, "type": "VOL_WITHDRAW", "detail": f"vol_ratio={info['vol_ratio']:.2f}"})
            elif info.get("withdraw_bid") or info.get("withdraw_ask"):
                side_str = "BID" if info.get("withdraw_bid") else "ASK"
                alerts.append({"ts": ev.ts, "type": "TOXIC_WITHDRAW", "detail": f"Withdrew {side_str}"})
            if info.get("spoof_score", 0.0) > 0.65:
                alerts.append({"ts": ev.ts, "type": "SPOOF_ALERT", "detail": f"spoof={info['spoof_score']:.2f}"})

            # Execute optional reduce-only IOC take
            if dec.take is not None:
                _execute_ioc_take(dec.take.side, dec.take.limit_price, dec.take.qty, ev.ts, ev, reduce_only=True)
                equities[-1] = exe.equity(cur_mid)
                positions[-1] = exe.position

            # Quote management with throttle (one in-flight action per side; replace only if price changes or size shrinks)
            for side, want_px, want_qty in ((1, dec.bid_price, dec.bid_qty), (-1, dec.ask_price, dec.ask_qty)):
                if inflight_by_side[side]:
                    continue
                cur_rest = live_by_side[side]
                if want_px is None or want_qty <= 0.0:
                    if cur_rest is not None:
                        _schedule(ev.ts + self.latency_ms, "CANCEL", side, cur_rest.order_id)
                        inflight_by_side[side] = True
                    continue

                if cur_rest is not None:
                    cur_ord = exe.get_order(cur_rest.order_id)
                    same_px = abs(cur_rest.price - want_px) < 1e-9
                    same_or_larger_sz = cur_ord is not None and want_qty >= cur_ord.remaining - 1e-9
                    if same_px and same_or_larger_sz:
                        continue  # keep queue priority!
                    # Cancel existing then re-quote on next opportunity (or schedule cancel + submit)
                    _schedule(ev.ts + self.latency_ms, "CANCEL", side, cur_rest.order_id)
                    inflight_by_side[side] = True
                    continue

                oid = _next_oid("Q")
                order = exe.submit(
                    order_id=oid,
                    side=side,
                    price=want_px,
                    qty=want_qty,
                    ts=ev.ts,
                    now_ms=ev.ts,
                    last_book_ts=ev.ts,
                    last_mid=cur_mid,
                    reduce_only=False,
                    is_taker=False,
                )
                if order.status is not OrderStatus.REJECTED:
                    quotes_submitted += 1
                    _schedule(ev.ts + self.latency_ms, "SUBMIT", side, oid, price=want_px, qty=want_qty)
                    inflight_by_side[side] = True

            if record_frames and (mid_idx % max(1, frame_stride) == 0):
                fv_last = strategy.fv.last_estimate
                cur_eq = exe.equity(cur_mid)
                frames.append(
                    {
                        "ts": ev.ts,
                        "best_bid": bb,
                        "best_ask": ba,
                        "mid": cur_mid,
                        "spread": round(ba - bb, 6),
                        "fair": float(info.get("fair", cur_mid)),
                        "reservation": float(info.get("reservation", cur_mid)),
                        "sigma": float(info.get("sigma", 0.0)),
                        "obi5": fv_last.obi5 if fv_last else 0.0,
                        "ofi_ewma": fv_last.ofi_ewma if fv_last else 0.0,
                        "flow_ewma": fv_last.flow_ewma if fv_last else 0.0,
                        "bids": [list(x) for x in ev.bids[:5]],
                        "asks": [list(x) for x in ev.asks[:5]],
                        "bid_price": dec.bid_price,
                        "bid_qty": dec.bid_qty,
                        "ask_price": dec.ask_price,
                        "ask_qty": dec.ask_qty,
                        "equity": cur_eq,
                        "realized_pnl": exe.realized_pnl,
                        "unrealized_pnl": exe.unrealized_pnl(cur_mid),
                        "drawdown": max(0.0, risk.peak_equity - cur_eq),
                        "position": exe.position,
                        "halted": False,
                        "halt_reason": "",
                        "risk_bid": float(info.get("risk_bid", 0.0)),
                        "risk_ask": float(info.get("risk_ask", 0.0)),
                        "spoof_score": float(info.get("spoof_score", 0.0)),
                        "withdraw_bid": bool(info.get("withdraw_bid", False)),
                        "withdraw_ask": bool(info.get("withdraw_ask", False)),
                    }
                )

        wall_elapsed = time.perf_counter() - t_wall_start
        counts = exe.status_counts()
        last_mark = mids[-1] if mids else 0.0
        metrics = compute_metrics(
            mids=mids,
            equities=equities,
            positions=positions,
            fills=fill_attr,
            quotes_submitted=quotes_submitted,
            decision_latencies_us=decision_lat_us,
            configured_latency_ms=self.latency_ms,
            wall_elapsed_sec=wall_elapsed,
            total_events=len(ordered),
            halted=risk.halted,
            initial_equity=0.0,
            realized_pnl=exe.realized_pnl,
            unrealized_pnl=exe.unrealized_pnl(last_mark),
            partial_fill_count=partial_fill_count,
            order_rejection_count=counts.get(OrderStatus.REJECTED.value, 0),
            cancellation_count=counts.get(OrderStatus.CANCELLED.value, 0),
            simulated_latencies_ms=simulated_lat_ms,
        )

        return BacktestResult(
            strategy_variant=self.strategy_cfg.variant,
            latency_ms=self.latency_ms,
            metrics=metrics,
            timestamps=timestamps,
            mids=mids,
            equities=equities,
            positions=positions,
            fills=fill_rows,
            alerts=alerts[:200],
            rejected_events=dict(market_state.rejected_counts),
            frames=frames,
        )
