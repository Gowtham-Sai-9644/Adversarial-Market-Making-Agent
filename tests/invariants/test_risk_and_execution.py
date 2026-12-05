"""Unit, invariant, and concurrency tests for RiskEngine and ExecutionEngine."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math

from src.execution.engine import ExecutionEngine, OrderStatus
from src.risk.engine import RiskConfig, RiskEngine


def _mk_exec(initial_cash: float = 0.0) -> tuple[RiskEngine, ExecutionEngine]:
    risk = RiskEngine(RiskConfig(), initial_equity=initial_cash)
    exe = ExecutionEngine(risk, maker_fee_per_unit=0.0, taker_fee_per_unit=0.002, initial_cash=initial_cash)
    return risk, exe


def test_risk_checks_all_rejections() -> None:
    risk, exe = _mk_exec()
    # Size, bad side, NaN, stale, price band
    o_sz = exe.submit(order_id="o1", side=1, price=100.0, qty=11.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert o_sz.status is OrderStatus.REJECTED and o_sz.reject_reason == "max_order_size"

    o_side = exe.submit(order_id="o2", side=2, price=100.0, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert o_side.status is OrderStatus.REJECTED and o_side.reject_reason == "bad_side"

    o_nan = exe.submit(order_id="o3", side=1, price=math.nan, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert o_nan.status is OrderStatus.REJECTED and o_nan.reject_reason == "non_finite"

    o_stale = exe.submit(order_id="o4", side=1, price=100.0, qty=5.0, ts=100, now_ms=2001, last_book_ts=100, last_mid=100.0)
    assert o_stale.status is OrderStatus.REJECTED and o_stale.reject_reason == "stale_data"

    o_band = exe.submit(order_id="o5", side=1, price=105.0, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert o_band.status is OrderStatus.REJECTED and o_band.reject_reason == "price_band"


def test_worst_case_exposure_duplicate_id_and_halted_reduce_only() -> None:
    risk, exe = _mk_exec()
    for i in range(3):
        o = exe.submit(order_id=f"b{i}", side=1, price=100.0, qty=10.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
        assert o.status is OrderStatus.NEW
        exe.activate(o.order_id)

    # Duplicate ID rejected without overwriting original
    dup = exe.submit(order_id="b0", side=1, price=100.0, qty=1.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert dup.status is OrderStatus.REJECTED and dup.reject_reason == "duplicate_order_id"
    assert exe.get_order("b0").qty == 10.0

    # 30 open buy lots already -> 1 more exceeds max_long=30
    over = exe.submit(order_id="b_over", side=1, price=100.0, qty=1.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert over.status is OrderStatus.REJECTED and over.reject_reason == "max_long"

    # Fill b0 (pos becomes +10), trip daily loss halt, check only reduce_only allowed
    assert exe.apply_fill(fill_id="f1", order_id="b0", qty=10.0, price=100.0, ts=110) == (True, "ok")
    assert risk.on_equity(-160.0) is True
    assert risk.halted is True

    blocked = exe.submit(order_id="s_new", side=-1, price=100.0, qty=5.0, ts=120, now_ms=120, last_book_ts=120, last_mid=100.0, reduce_only=False)
    assert blocked.status is OrderStatus.REJECTED and blocked.reject_reason == "halted"

    allowed = exe.submit(order_id="s_red", side=-1, price=100.0, qty=5.0, ts=120, now_ms=120, last_book_ts=120, last_mid=100.0, reduce_only=True)
    assert allowed.status is OrderStatus.NEW


def test_execution_lifecycle_idempotency_modify_and_pnl_flip_identity() -> None:
    risk, exe = _mk_exec(initial_cash=10_000.0)
    risk.reset(initial_equity=10_000.0)

    o1 = exe.submit(order_id="o1", side=1, price=100.0, qty=10.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    exe.activate(o1.order_id)
    assert exe.apply_fill(fill_id="f1", order_id="o1", qty=4.0, price=100.0, ts=101) == (True, "ok")
    assert exe.get_order("o1").status is OrderStatus.PARTIAL
    # Duplicate fill_id ignored
    assert exe.apply_fill(fill_id="f1", order_id="o1", qty=4.0, price=100.0, ts=101) == (False, "duplicate_fill")
    # Modify checks risk excluding replacing_qty
    ok_mod, _ = exe.modify(order_id="o1", new_price=100.01, new_qty=8.0, now_ms=102, last_book_ts=102, last_mid=100.0)
    assert ok_mod is True
    # Fill capped at remaining (4.0)
    assert exe.apply_fill(fill_id="f2", order_id="o1", qty=10.0, price=100.01, ts=103) == (True, "ok")
    assert exe.get_order("o1").status is OrderStatus.FILLED
    assert exe.position == 8.0
    # No fill after cancel
    o2 = exe.submit(order_id="o2", side=-1, price=101.0, qty=10.0, ts=104, now_ms=104, last_book_ts=104, last_mid=100.5)
    exe.activate("o2")
    assert exe.cancel("o2") is True
    assert exe.apply_fill(fill_id="f3", order_id="o2", qty=5.0, price=101.0, ts=105) == (False, "unknown_or_terminal")

    # Flip position from +8 to -2 with a 10-lot taker sell
    o3 = exe.submit(order_id="o3", side=-1, price=101.0, qty=10.0, ts=106, now_ms=106, last_book_ts=106, last_mid=100.5, is_taker=True)
    exe.activate("o3")
    assert exe.apply_fill(fill_id="f4", order_id="o3", qty=10.0, price=101.0, ts=107) == (True, "ok")
    assert exe.position == -2.0
    mark = 100.25
    lhs = exe.equity(mark) - exe.initial_cash
    rhs = exe.realized_pnl + exe.unrealized_pnl(mark) - exe.fees
    assert math.isclose(lhs, rhs, abs_tol=1e-9)


def test_concurrency_8_threads_submit_and_idempotent_fills() -> None:
    risk = RiskEngine(RiskConfig(max_long=30.0, max_order_size=5.0))
    exe = ExecutionEngine(risk)

    def _submit_worker(tid: int) -> bool:
        o = exe.submit(
            order_id=f"t{tid}",
            side=1,
            price=100.0,
            qty=5.0,
            ts=100,
            now_ms=100,
            last_book_ts=100,
            last_mid=100.0,
        )
        if o.status is OrderStatus.NEW:
            exe.activate(o.order_id)
            return True
        return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_submit_worker, range(16)))

    # max_long=30, qty=5 -> at most 6 accepted!
    assert sum(1 for r in results if r) == 6

    # 8 threads applying the exact same fill_id simultaneously -> exactly 1 succeeds
    def _fill_worker(_: int) -> bool:
        ok, _ = exe.apply_fill(fill_id="shared-fill-1", order_id="t0", qty=3.0, price=100.0, ts=105)
        return ok

    with ThreadPoolExecutor(max_workers=8) as pool:
        fill_results = list(pool.map(_fill_worker, range(8)))

    assert sum(1 for r in fill_results if r) == 1
    assert exe.position == 3.0
