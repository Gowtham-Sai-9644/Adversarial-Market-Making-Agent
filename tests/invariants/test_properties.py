"""Property-based & concurrency invariant tests using Hypothesis."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import threading

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, initialize, invariant, precondition, rule

from src.execution.engine import ExecutionEngine, OrderStatus
from src.market_data.events import BookUpdate, MarketState, TradeEvent
from src.orderbook.book import OrderBook
from src.risk.engine import RiskConfig, RiskEngine
from src.strategy.market_maker import MarketMakerStrategy, StrategyConfig


class ExecutionEngineStateMachine(RuleBasedStateMachine):
    """Stateful Hypothesis machine verifying invariants A-I over randomized lifecycles."""

    orders = Bundle("orders")

    def __init__(self) -> None:
        super().__init__()
        self.cfg = RiskConfig(
            max_long=30.0,
            max_short=30.0,
            max_order_size=10.0,
            max_notional=4000.0,
            max_daily_loss=150.0,
            max_drawdown=200.0,
            stale_ms=1000,
            price_band_bps=300.0,
        )
        self.initial_cash = 10_000.0
        self.risk = RiskEngine(self.cfg, initial_equity=self.initial_cash)
        self.exe = ExecutionEngine(
            self.risk,
            maker_fee_per_unit=0.0,
            taker_fee_per_unit=0.002,
            initial_cash=self.initial_cash,
        )
        self.ms = MarketState()
        self.book = OrderBook()
        self.now_ms = 1_000
        self.last_book_ts = 1_000
        self.mark = 100.0
        self.seq = 1
        self.order_counter = 0
        self.fill_counter = 0
        self.active_ids: list[str] = []
        self.pending_cancels: set[str] = set()
        self.confirmed_cancels: set[str] = set()
        self.seen_fills: list[tuple[str, str, float, float]] = []

    @initialize()
    def seed_market(self) -> None:
        b = BookUpdate(
            ts=self.last_book_ts,
            bids=((99.99, 25.0), (99.98, 25.0)),
            asks=((100.01, 25.0), (100.02, 25.0)),
            seq=self.seq,
        )
        self.seq += 1
        assert self.ms.on_book(b)[0]
        assert self.book.apply_update(b)[0]

    @rule(
        side=st.sampled_from([1, -1]),
        offset_ticks=st.integers(min_value=-20, max_value=20),
        qty=st.floats(min_value=0.5, max_value=14.0, allow_nan=False, allow_infinity=False),
        reduce_only=st.booleans(),
        is_taker=st.booleans(),
    )
    def submit_order(
        self, side: int, offset_ticks: int, qty: float, reduce_only: bool, is_taker: bool
    ) -> None:
        self.order_counter += 1
        oid = f"P-{self.order_counter}"
        px = round(max(1.0, self.mark + offset_ticks * 0.01), 2)
        q_clean = round(qty, 2)
        if q_clean <= 0.0:
            q_clean = 1.0

        pos_before = self.exe.position
        order = self.exe.submit(
            order_id=oid,
            side=side,
            price=px,
            qty=q_clean,
            ts=self.now_ms,
            now_ms=self.now_ms,
            last_book_ts=self.last_book_ts,
            last_mid=self.mark,
            reduce_only=reduce_only,
            is_taker=is_taker,
        )
        if order.status is OrderStatus.NEW:
            assert self.exe.activate(oid) is True
            self.active_ids.append(oid)
            if self.risk.halted:
                assert reduce_only is True  # Invariant G
            if reduce_only:
                assert abs(pos_before) >= 1e-12  # Invariant H
                assert (pos_before > 0.0 and side == -1) or (pos_before < 0.0 and side == 1)

    @rule(
        idx_seed=st.integers(min_value=0, max_value=1000),
        new_ticks=st.integers(min_value=-15, max_value=15),
        delta_qty=st.floats(min_value=-3.0, max_value=5.0, allow_nan=False, allow_infinity=False),
    )
    def modify_order(self, idx_seed: int, new_ticks: int, delta_qty: float) -> None:
        live = [oid for oid in self.active_ids if (o := self.exe.get_order(oid)) and o.is_active]
        if not live:
            return
        oid = live[idx_seed % len(live)]
        order = self.exe.get_order(oid)
        assert order is not None
        new_px = round(max(1.0, self.mark + new_ticks * 0.01), 2)
        new_qty = round(max(0.1, order.qty + delta_qty), 2)
        self.exe.modify(
            order_id=oid,
            new_price=new_px,
            new_qty=new_qty,
            now_ms=self.now_ms,
            last_book_ts=self.last_book_ts,
            last_mid=self.mark,
        )

    @rule(idx_seed=st.integers(min_value=0, max_value=1000))
    def request_cancel(self, idx_seed: int) -> None:
        live = [oid for oid in self.active_ids if (o := self.exe.get_order(oid)) and o.is_active]
        if not live:
            return
        oid = live[idx_seed % len(live)]
        self.pending_cancels.add(oid)

    @rule(idx_seed=st.integers(min_value=0, max_value=1000))
    def confirm_cancellation(self, idx_seed: int) -> None:
        if not self.pending_cancels:
            return
        pending_sorted = sorted(self.pending_cancels)
        oid = pending_sorted[idx_seed % len(pending_sorted)]
        self.pending_cancels.discard(oid)
        order = self.exe.get_order(oid)
        if order is not None and order.is_active:
            assert self.exe.cancel(oid) is True
            self.confirmed_cancels.add(oid)
            # Invariant E: post-ack fill MUST be rejected
            ok, reason = self.exe.apply_fill(
                fill_id=f"post-cancel-{oid}",
                order_id=oid,
                qty=1.0,
                price=order.price,
                ts=self.now_ms,
            )
            assert ok is False and reason == "unknown_or_terminal"

    @rule(
        idx_seed=st.integers(min_value=0, max_value=1000),
        frac=st.floats(min_value=0.1, max_value=0.8, allow_nan=False, allow_infinity=False),
    )
    def execute_partial_fill(self, idx_seed: int, frac: float) -> None:
        live = [oid for oid in self.active_ids if (o := self.exe.get_order(oid)) and o.is_active]
        if not live:
            return
        oid = live[idx_seed % len(live)]
        order = self.exe.get_order(oid)
        assert order is not None
        # Legitimate pre-cancel execution (including while cancel is pending, before confirm)
        qty = max(0.01, round(order.remaining * frac, 4))
        self.fill_counter += 1
        fid = f"PF-{self.fill_counter}"
        pos_before = self.exe.position
        ok, _ = self.exe.apply_fill(fill_id=fid, order_id=oid, qty=qty, price=order.price, ts=self.now_ms)
        if ok:
            self.seen_fills.append((fid, oid, qty, order.price))
            if order.reduce_only:
                # Invariant H: reduce-only never increases |pos| or flips sign
                assert abs(self.exe.position) <= abs(pos_before) + 1e-9
                if abs(self.exe.position) > 1e-12:
                    assert self.exe.position * pos_before >= -1e-12

    @rule(idx_seed=st.integers(min_value=0, max_value=1000))
    def execute_complete_fill(self, idx_seed: int) -> None:
        live = [oid for oid in self.active_ids if (o := self.exe.get_order(oid)) and o.is_active]
        if not live:
            return
        oid = live[idx_seed % len(live)]
        order = self.exe.get_order(oid)
        assert order is not None
        qty = order.remaining
        if qty <= 1e-12:
            return
        self.fill_counter += 1
        fid = f"FF-{self.fill_counter}"
        pos_before = self.exe.position
        ok, _ = self.exe.apply_fill(fill_id=fid, order_id=oid, qty=qty, price=order.price, ts=self.now_ms)
        if ok:
            self.seen_fills.append((fid, oid, qty, order.price))
            assert order.status is OrderStatus.FILLED
            assert oid not in self.exe._active_order_ids
            if order.reduce_only:
                assert abs(self.exe.position) <= abs(pos_before) + 1e-9

    @rule(idx_seed=st.integers(min_value=0, max_value=1000))
    def receive_duplicate_fill(self, idx_seed: int) -> None:
        if not self.seen_fills:
            return
        fid, oid, qty, px = self.seen_fills[idx_seed % len(self.seen_fills)]
        pos_b, cash_b, fees_b, rpnl_b = self.exe.position, self.exe.cash, self.exe.fees, self.exe.realized_pnl
        ok, reason = self.exe.apply_fill(fill_id=fid, order_id=oid, qty=qty, price=px, ts=self.now_ms)
        assert ok is False and reason == "duplicate_fill"
        # Invariant D: idempotent zero state change
        assert self.exe.position == pos_b
        assert self.exe.cash == cash_b
        assert self.exe.fees == fees_b
        assert self.exe.realized_pnl == rpnl_b

    @rule(delta_ticks=st.integers(min_value=-30, max_value=30))
    def market_data_update(self, delta_ticks: int) -> None:
        self.now_ms += 100
        self.mark = round(max(20.0, self.mark + delta_ticks * 0.01), 2)
        bb = round(self.mark - 0.01, 2)
        ba = round(self.mark + 0.01, 2)
        b = BookUpdate(ts=self.now_ms, bids=((bb, 20.0), (bb - 0.01, 20.0)), asks=((ba, 20.0), (ba + 0.01, 20.0)), seq=self.seq)
        self.seq += 1
        assert self.ms.on_book(b)[0]
        assert self.book.apply_update(b)[0]
        self.last_book_ts = self.now_ms

    @rule()
    def trigger_halt_and_emergency_flatten(self) -> None:
        # Force equity threshold breach via synthetic drop or direct equity check
        self.risk.on_equity(self.risk.start_equity - self.cfg.max_daily_loss - 1.0)
        assert self.risk.halted is True
        for oid in self.risk.cancellation_instructions(
            [o.order_id for o in self.exe.active_orders()],
            now_ms=self.now_ms,
            last_book_ts=self.last_book_ts,
        ):
            self.exe.cancel(oid)
            self.confirmed_cancels.add(oid)
        while abs(self.exe.position) > 1e-9:
            side = -1 if self.exe.position > 0.0 else 1
            chunk = min(abs(self.exe.position), self.cfg.max_order_size)
            self.order_counter += 1
            oid = f"FLAT-{self.order_counter}"
            o = self.exe.submit(
                order_id=oid,
                side=side,
                price=self.mark,
                qty=chunk,
                ts=self.now_ms,
                now_ms=self.now_ms,
                last_book_ts=self.last_book_ts,
                last_mid=self.mark,
                reduce_only=True,
                is_taker=True,
            )
            assert o.status is OrderStatus.NEW
            assert self.exe.activate(oid)
            ok, _ = self.exe.apply_fill(fill_id=f"FLF-{oid}", order_id=oid, qty=chunk, price=self.mark, ts=self.now_ms)
            assert ok is True

    @invariant()
    def check_all_invariants(self) -> None:
        # A. Position safety
        assert -self.cfg.max_short - 1e-9 <= self.exe.position <= self.cfg.max_long + 1e-9

        # B. Worst-case open exposure across non-reduce-only and active orders
        # Total remaining on each side must stay <= limit when not exceeded by existing opposite-side unwind
        buy_open = sum(o.remaining for o in self.exe.active_orders() if o.side == 1 and not o.reduce_only)
        sell_open = sum(o.remaining for o in self.exe.active_orders() if o.side == -1 and not o.reduce_only)
        assert self.exe.position + buy_open <= self.cfg.max_long + 1e-9
        assert -(self.exe.position - sell_open) <= self.cfg.max_short + 1e-9

        # C. Non-negative remaining qty & consistent active index
        for o in self.exe.active_orders():
            assert o.remaining >= -1e-12
            assert o.filled_qty <= o.qty + 1e-12
            assert o.order_id not in self.confirmed_cancels

        # F. Exact accounting identities
        eq_cash_pos = self.exe.cash + self.exe.position * self.mark
        assert math.isclose(self.exe.equity(self.mark), eq_cash_pos, abs_tol=1e-8)
        eq_decomp = self.initial_cash + self.exe.realized_pnl + self.exe.unrealized_pnl(self.mark) - self.exe.fees
        assert math.isclose(self.exe.equity(self.mark), eq_decomp, abs_tol=1e-6)


TestExecutionStateMachine = ExecutionEngineStateMachine.TestCase
TestExecutionStateMachine.settings = settings(
    max_examples=100,
    stateful_step_count=45,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


def test_property_counterexample_reduce_only_vs_regular_same_side_fill_order() -> None:
    """Minimal counterexample discovered during Task 1 audit:
    pos=+10 -> submit reduce_only SELL 10, then regular SELL 10 -> fill regular SELL first (pos=0)
    -> filling the resting reduce_only SELL must NOT flip position negative (-10).
    """
    risk = RiskEngine(RiskConfig(max_long=30.0, max_short=30.0, max_order_size=10.0))
    exe = ExecutionEngine(risk)
    b = exe.submit(order_id="b", side=1, price=100.0, qty=10.0, ts=1, now_ms=1, last_book_ts=1, last_mid=100.0)
    assert b.status is OrderStatus.NEW and exe.activate("b")
    assert exe.apply_fill(fill_id="f0", order_id="b", qty=10.0, price=100.0, ts=2) == (True, "ok")

    ro = exe.submit(order_id="ro", side=-1, price=100.0, qty=10.0, ts=3, now_ms=3, last_book_ts=3, last_mid=100.0, reduce_only=True)
    reg = exe.submit(order_id="reg", side=-1, price=100.0, qty=10.0, ts=3, now_ms=3, last_book_ts=3, last_mid=100.0, reduce_only=False)
    assert ro.status is OrderStatus.NEW and reg.status is OrderStatus.NEW
    exe.activate("ro")
    exe.activate("reg")

    # Regular fill flattens position to 0.0
    assert exe.apply_fill(fill_id="f1", order_id="reg", qty=10.0, price=100.0, ts=4) == (True, "ok")
    assert exe.position == 0.0

    # Reduce-only fill MUST now be rejected rather than opening a -10 short position
    ok_ro, reason_ro = exe.apply_fill(fill_id="f2", order_id="ro", qty=10.0, price=100.0, ts=5)
    assert ok_ro is False and reason_ro == "reduce_only_violation"
    assert exe.position == 0.0


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    bad_val=st.sampled_from([math.nan, math.inf, -math.inf, 0.0, -1.0, -100.5]),
    stale_gap=st.integers(min_value=1001, max_value=100_000),
)
def test_property_invalid_and_stale_inputs_safely_rejected(bad_val: float, stale_gap: int) -> None:
    risk = RiskEngine(RiskConfig(stale_ms=1000))
    exe = ExecutionEngine(risk)
    ms = MarketState()
    strat = MarketMakerStrategy(StrategyConfig.for_variant("E"))

    # Stale / invalid books safely rejected by strategy & MarketState
    bad_book = BookUpdate(ts=100, bids=((bad_val, 5.0),), asks=((100.02, 5.0),), seq=1)
    assert ms.on_book(bad_book)[0] is False
    dec_bad = strat.decide(bad_book, position=0.0, now_ms=100)
    assert dec_bad.bid_price is None and dec_bad.ask_price is None and dec_bad.info["no_quote"] is True

    valid_book = BookUpdate(ts=100, bids=((99.99, 5.0),), asks=((100.01, 5.0),), seq=2)
    dec_stale = strat.decide(valid_book, position=0.0, now_ms=100 + stale_gap)
    assert dec_stale.info["reason"] == "stale_book"

    # RiskEngine / ExecutionEngine reject bad_val prices, qtys, and stale timestamps
    o1 = exe.submit(order_id="bad_px", side=1, price=bad_val, qty=2.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert o1.status is OrderStatus.REJECTED
    o2 = exe.submit(order_id="bad_q", side=1, price=100.0, qty=bad_val, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert o2.status is OrderStatus.REJECTED
    o3 = exe.submit(order_id="stale", side=1, price=100.0, qty=2.0, ts=100, now_ms=100 + stale_gap, last_book_ts=100, last_mid=100.0)
    assert o3.status is OrderStatus.REJECTED and o3.reject_reason == "stale_data"

    # ExecutionEngine rejects bad apply_fill & modify
    good = exe.submit(order_id="good", side=1, price=100.0, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert good.status is OrderStatus.NEW and exe.activate("good")
    assert exe.apply_fill(fill_id="bf1", order_id="good", qty=bad_val, price=100.0, ts=101)[0] is False
    assert exe.apply_fill(fill_id="bf2", order_id="good", qty=1.0, price=bad_val, ts=101)[0] is False
    assert exe.modify(order_id="good", new_price=bad_val, new_qty=5.0, now_ms=101, last_book_ts=101, last_mid=100.0)[0] is False
    if bad_val != 0.0:
        assert exe.modify(order_id="good", new_price=100.0, new_qty=bad_val, now_ms=101, last_book_ts=101, last_mid=100.0)[0] is False
    assert math.isfinite(exe.cash) and math.isfinite(exe.position)


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    n_threads=st.integers(min_value=4, max_value=8),
    ops_per_thread=st.integers(min_value=8, max_value=16),
    qty_choice=st.floats(min_value=1.0, max_value=8.0, allow_nan=False, allow_infinity=False),
)
def test_property_shared_engine_concurrent_operations(
    n_threads: int, ops_per_thread: int, qty_choice: float
) -> None:
    """Hammer ONE shared RiskEngine + ExecutionEngine across concurrent threads."""
    cfg = RiskConfig(max_long=30.0, max_short=30.0, max_order_size=10.0)
    risk = RiskEngine(cfg, initial_equity=10_000.0)
    exe = ExecutionEngine(risk, maker_fee_per_unit=0.0, taker_fee_per_unit=0.002, initial_cash=10_000.0)
    qty = round(qty_choice, 2)
    barrier = threading.Barrier(n_threads)
    accepted_lock = threading.Lock()
    fill_count = 0

    def _worker(tid: int) -> None:
        nonlocal fill_count
        barrier.wait()
        for step in range(ops_per_thread):
            oid = f"W{tid}-{step}"
            side = 1 if (tid + step) % 2 == 0 else -1
            o = exe.submit(
                order_id=oid,
                side=side,
                price=100.0,
                qty=qty,
                ts=100 + step,
                now_ms=100 + step,
                last_book_ts=100 + step,
                last_mid=100.0,
            )
            if o.status is OrderStatus.NEW:
                exe.activate(oid)
                if step % 3 == 0:
                    ok_f, _ = exe.apply_fill(
                        fill_id=f"shared-dup-{step // 3}",
                        order_id=oid,
                        qty=min(qty, 2.0),
                        price=100.0,
                        ts=101 + step,
                    )
                    if ok_f:
                        with accepted_lock:
                            fill_count += 1
                elif step % 3 == 1:
                    exe.modify(
                        order_id=oid,
                        new_price=100.01,
                        new_qty=max(1.0, round(qty - 0.5, 2)),
                        now_ms=101 + step,
                        last_book_ts=101 + step,
                        last_mid=100.0,
                    )
                else:
                    exe.cancel(oid)

    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        futures = [pool.submit(_worker, t) for t in range(n_threads)]
        for f in futures:
            f.result()

    # Invariants verified on shared instance
    assert -cfg.max_short - 1e-9 <= exe.position <= cfg.max_long + 1e-9
    buy_open = sum(o.remaining for o in exe.active_orders() if o.side == 1)
    sell_open = sum(o.remaining for o in exe.active_orders() if o.side == -1)
    assert exe.position + buy_open <= cfg.max_long + 1e-9
    assert -(exe.position - sell_open) <= cfg.max_short + 1e-9
    assert len(exe.fills) == fill_count
    mark = 100.25
    assert math.isclose(exe.equity(mark), exe.cash + exe.position * mark, abs_tol=1e-8)
    assert math.isclose(
        exe.equity(mark) - exe.initial_cash,
        exe.realized_pnl + exe.unrealized_pnl(mark) - exe.fees,
        abs_tol=1e-6,
    )
