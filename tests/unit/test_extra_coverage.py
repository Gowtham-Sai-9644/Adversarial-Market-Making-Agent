"""Additional fine-grained unit and invariant tests across all core modules."""

from __future__ import annotations

import math

from src.adverse_selection.detector import AdverseSelectionDetector
from src.analytics.metrics import FillAttributionInput, compute_metrics
from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.execution.engine import ExecutionEngine, OrderStatus
from src.inventory.manager import InventoryConfig, InventoryManager
from src.market_data.events import BookUpdate, MarketState, TradeEvent, replay
from src.orderbook.analyzer import depth, depth_churn, microprice, mid, obi, ofi, spread
from src.pricing.fair_value import FairValueModel
from src.risk.engine import RiskConfig, RiskEngine
from src.strategy.market_maker import MarketMakerStrategy, StrategyConfig, ceil_tick, floor_tick
from tests.helpers import make_book, make_trade


def test_tick_rounding_helpers() -> None:
    assert math.isclose(floor_tick(100.019, 0.01), 100.01)
    assert math.isclose(ceil_tick(100.011, 0.01), 100.02)
    assert math.isclose(floor_tick(100.02, 0.01), 100.02)
    assert math.isclose(ceil_tick(100.02, 0.01), 100.02)


def test_obi_zero_on_symmetric_book_and_bounded() -> None:
    b_sym = make_book(100, 100.00, 100.02, qty=10.0)
    assert math.isclose(obi(b_sym, 5), 0.0)
    b_bid_heavy = BookUpdate(
        ts=100,
        bids=((100.00, 50.0), (99.99, 50.0)),
        asks=((100.02, 5.0), (100.03, 5.0)),
        seq=1,
    )
    val = obi(b_bid_heavy, 5)
    assert 0.0 < val <= 1.0


def test_microprice_shifts_toward_thin_side() -> None:
    # Thick bid (20), thin ask (5) -> microprice closer to ask
    b = make_book(100, 100.00, 100.10, qty=10.0)
    b2 = BookUpdate(ts=100, bids=((100.00, 20.0),), asks=((100.10, 5.0),), seq=1)
    assert microprice(b2) > mid(b2)
    assert math.isclose(microprice(b), mid(b))


def test_ofi_zero_on_first_book_and_unchanged_bbo() -> None:
    b0 = make_book(100, 100.00, 100.02, qty=10.0, seq=1)
    b1 = make_book(200, 100.00, 100.02, qty=10.0, seq=2)
    assert ofi(None, b0) == 0.0
    assert ofi(b0, b1) == 0.0


def test_depth_churn_handles_none_and_identical_books() -> None:
    b0 = make_book(100, 100.00, 100.02, qty=10.0, seq=1)
    assert depth_churn(None, b0) == 0.0
    assert depth_churn(b0, b0) == 0.0
    assert depth(b0, 1, 0) == 0.0


def test_fair_value_spoof_trust_attenuates_microprice_and_obi() -> None:
    b_imb = BookUpdate(
        ts=100,
        bids=((100.00, 50.0), (99.99, 50.0), (99.98, 50.0), (99.97, 50.0), (99.96, 50.0)),
        asks=((100.04, 5.0), (100.05, 5.0), (100.06, 5.0), (100.07, 5.0), (100.08, 5.0)),
        seq=1,
    )
    fv_clean = FairValueModel().on_book(b_imb, spoof_score=0.0)
    fv_spoof = FairValueModel().on_book(b_imb, spoof_score=0.95)
    assert abs(fv_spoof.fair - fv_spoof.mid) < abs(fv_clean.fair - fv_clean.mid)


def test_inventory_manager_short_liquidation_and_invalid_side() -> None:
    mgr = InventoryManager(InventoryConfig())
    take = mgr.hard_liquidation_take(-27.0, 100.00, 100.02, 0.01)
    assert take is not None and take.side == 1 and math.isclose(take.limit_price, 100.04)
    try:
        mgr.size_scale(0.0, 0)
        assert False, "Expected ValueError"
    except ValueError:
        pass


def test_risk_reduce_only_and_notional_checks() -> None:
    risk = RiskEngine(RiskConfig(max_long=30.0, max_notional=1500.0))
    # Reduce only invalid when flat or wrong side or qty > |pos|
    assert risk.check_order(
        order_id="r1", side=-1, price=100.0, qty=2.0, now_ms=100,
        last_book_ts=100, last_mid=100.0, position=0.0, open_buy_qty=0.0,
        open_sell_qty=0.0, reduce_only=True,
    ) == (False, "reduce_only_flat")
    assert risk.check_order(
        order_id="r2", side=1, price=100.0, qty=2.0, now_ms=100,
        last_book_ts=100, last_mid=100.0, position=5.0, open_buy_qty=0.0,
        open_sell_qty=0.0, reduce_only=True,
    ) == (False, "reduce_only_wrong_side")
    assert risk.check_order(
        order_id="r3", side=-1, price=100.0, qty=6.0, now_ms=100,
        last_book_ts=100, last_mid=100.0, position=5.0, open_buy_qty=0.0,
        open_sell_qty=0.0, reduce_only=True,
    ) == (False, "reduce_only_exceeds_pos")
    # Notional breach: pos=10 + qty=6 = 16 lots * 100 = 1600 > 1500
    assert risk.check_order(
        order_id="n1", side=1, price=100.0, qty=6.0, now_ms=100,
        last_book_ts=100, last_mid=100.0, position=10.0, open_buy_qty=0.0,
        open_sell_qty=0.0, reduce_only=False,
    ) == (False, "max_notional")


def test_risk_drawdown_halt_distinct_from_daily_loss() -> None:
    risk = RiskEngine(RiskConfig(max_daily_loss=500.0, max_drawdown=100.0), initial_equity=0.0)
    assert risk.on_equity(150.0) is False
    # Peak is 150; equity 40 => drawdown 110 >= 100 (daily loss is -40)
    assert risk.on_equity(40.0) is True
    assert "max_drawdown" in risk.halt_reason


def test_execution_modify_rejects_and_cancel_all() -> None:
    risk = RiskEngine(RiskConfig())
    exe = ExecutionEngine(risk)
    o = exe.submit(order_id="m1", side=1, price=100.0, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    exe.activate(o.order_id)
    ok, reason = exe.modify(order_id="m1", new_price=120.0, new_qty=5.0, now_ms=101, last_book_ts=101, last_mid=100.0)
    assert ok is False and reason == "price_band"
    assert math.isclose(exe.get_order("m1").price, 100.0)
    assert exe.cancel_all() == 1
    assert exe.get_order("m1").status is OrderStatus.CANCELLED


def test_detector_extreme_vol_ratio_withdraws_both_sides() -> None:
    det = AdverseSelectionDetector()
    for i in range(15):
        det.on_book(make_book(i * 100, 100.00, 100.02, seq=i + 1))
    # Huge repeated volatility spike drives fast/slow vol_ratio > 6
    m = None
    for k in range(15, 30):
        px = 100.00 + (0.80 if k % 2 == 0 else -0.80)
        m = det.on_book(make_book(k * 100, px, px + 0.02, seq=k + 1))
    assert m is not None and m.vol_ratio > 6.0 and m.withdraw_both is True


def test_replay_stable_tiebreaking_and_market_state_counters() -> None:
    b1 = make_book(100, seq=1)
    b2 = make_book(100, seq=1)
    assert replay([b1, b2]) == [b1, b2]
    ms = MarketState()
    ms.on_book(b1)
    assert ms.on_book(b2) == (False, "out_of_order_seq")
    assert ms.total_rejected == 1


def test_metrics_empty_and_non_empty() -> None:
    empty = compute_metrics(
        mids=[], equities=[], positions=[], fills=[], quotes_submitted=0,
        decision_latencies_us=[], configured_latency_ms=20,
        wall_elapsed_sec=0.1, total_events=0, halted=False,
    )
    assert empty.net_pnl == 0.0
    m = compute_metrics(
        mids=[100.0] * 15,
        equities=[0.5] * 15,
        positions=[0.0] * 15,
        fills=[FillAttributionInput(side=1, price=99.95, qty=10.0, fee=0.0, mid_index=0)],
        quotes_submitted=4,
        decision_latencies_us=[12.0, 20.0],
        configured_latency_ms=20,
        wall_elapsed_sec=0.1,
        total_events=30,
        halted=False,
    )
    assert math.isclose(m.spread_capture, 0.5)
    assert math.isclose(m.net_pnl, 0.5)


def test_generator_all_12_scenarios_valid_books_and_trades() -> None:
    from src.adversarial.participants import SCENARIO_SPECS
    from src.market_data.events import validate_book, validate_trade

    for name in SCENARIO_SPECS:
        tape = generate_tape(name, seed=100, steps=60)
        for ev in tape.events:
            if isinstance(ev, BookUpdate):
                assert validate_book(ev)[0] is True
            else:
                assert validate_trade(ev)[0] is True


def test_strategy_variant_a_ignores_inventory_skew() -> None:
    strat = MarketMakerStrategy(StrategyConfig.for_variant("A"))
    b = make_book(100, 100.00, 100.04, qty=10.0)
    d0 = strat.decide(b, position=0.0)
    d20 = strat.decide(b, position=20.0)
    assert d0.bid_price == d20.bid_price and d0.ask_price == d20.ask_price
    assert d0.bid_qty == d20.bid_qty == 5.0


def test_simulator_crossed_resting_order_fills_at_our_price() -> None:
    # Our bid at 100.00 goes live at ts=20; at ts=100 new book has ask=99.98 -> crosses us -> fill at 100.00!
    events = [
        make_book(0, 100.00, 100.04, qty=10.0, seq=1),
        make_book(100, 99.94, 99.98, qty=10.0, seq=2),
        make_book(200, 99.94, 99.98, qty=10.0, seq=3),
    ]
    sim = BacktestSimulator(StrategyConfig.for_variant("A"), latency_ms=20)
    res = sim.run(events)
    assert any(f["price"] == 100.00 and f["side"] == "BUY" for f in res.fills)


def test_market_data_jsonl_invalid_type_and_empty_lines(tmp_path) -> None:
    from src.market_data.events import dict_to_event, from_jsonl
    p = tmp_path / "test.jsonl"
    p.write_text('\n{"type":"book","ts":1,"seq":1,"bids":[[100,5]],"asks":[[100.02,5]]}\n\n', encoding="utf-8")
    evs = from_jsonl(p)
    assert len(evs) == 1
    try:
        dict_to_event({"type": "unknown"})
        assert False, "Expected ValueError"
    except ValueError:
        pass


def test_execution_double_activate_and_cancel_idempotency() -> None:
    risk = RiskEngine(RiskConfig())
    exe = ExecutionEngine(risk)
    o = exe.submit(order_id="x1", side=1, price=100.0, qty=5.0, ts=100, now_ms=100, last_book_ts=100, last_mid=100.0)
    assert exe.activate(o.order_id) is True
    assert exe.activate(o.order_id) is False
    assert exe.cancel(o.order_id) is True
    assert exe.cancel(o.order_id) is False


def test_risk_non_positive_price_and_qty_rejected() -> None:
    risk = RiskEngine(RiskConfig())
    assert risk.check_order(
        order_id="z1", side=1, price=0.0, qty=5.0, now_ms=100,
        last_book_ts=100, last_mid=100.0, position=0.0, open_buy_qty=0.0, open_sell_qty=0.0,
    ) == (False, "non_positive")
    assert risk.check_order(
        order_id="z2", side=1, price=100.0, qty=-1.0, now_ms=100,
        last_book_ts=100, last_mid=100.0, position=0.0, open_buy_qty=0.0, open_sell_qty=0.0,
    ) == (False, "non_positive")


def test_simulator_sub_100ms_latency_identical_on_100ms_tape() -> None:
    # Documented limitation (Pitfall 1): tape steps are 100ms, so 0ms and 50ms go live before next 100ms tick.
    tape = generate_tape("stable", seed=100, steps=100)
    r0 = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=0).run(tape.events)
    r50 = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=50).run(tape.events)
    assert r0.metrics.net_pnl == r50.metrics.net_pnl
    assert r0.fills == r50.fills


def test_simulator_quotes_never_cross_every_frame() -> None:
    tape = generate_tape("adversarial", seed=101, steps=200)
    res = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20).run(tape.events, record_frames=True)
    for fr in res.frames:
        if fr["bid_price"] is not None and fr["ask_price"] is not None:
            assert fr["ask_price"] > fr["bid_price"]


def test_strategy_e_lower_drawdown_than_a_on_informed_validation_seeds() -> None:
    dd_a = []
    dd_e = []
    for seed in range(100, 105):
        tape = generate_tape("opp_informed", seed=seed, steps=400)
        ra = BacktestSimulator(StrategyConfig.for_variant("A"), latency_ms=20).run(tape.events)
        re = BacktestSimulator(StrategyConfig.for_variant("E"), latency_ms=20).run(tape.events)
        dd_a.append(ra.metrics.max_drawdown)
        dd_e.append(re.metrics.max_drawdown)
    assert sum(dd_e) < sum(dd_a)


def test_step3_orderbook_class_inventory_tracking_and_safe_no_quote() -> None:
    from pydantic import ValidationError
    from src.market_data.schemas import BookUpdateSchema, TradeEventSchema
    from src.orderbook.book import OrderBook

    # Pydantic validation
    bs = BookUpdateSchema(ts=100, seq=1, bids=[{"price": 100.0, "qty": 5.0}], asks=[{"price": 100.02, "qty": 5.0}])
    ts = TradeEventSchema(ts=150, seq=2, price=100.02, qty=2.0, aggressor=1)
    ob = OrderBook()
    assert ob.apply_update(bs.to_event()) == (True, "ok")
    assert ob.best_bid() == (100.0, 5.0)
    assert ob.best_ask() == (100.02, 5.0)
    assert math.isclose(ob.mid_price(), 100.01)
    assert math.isclose(ob.spread(), 0.02)
    assert ts.to_event().aggressor == 1
    try:
        BookUpdateSchema(ts=100, bids=[], asks=[{"price": 100.02, "qty": 5.0}])
        assert False, "Expected ValidationError"
    except ValidationError:
        pass

    # Crossed book rejected by OrderBook
    crossed = BookUpdate(ts=200, bids=((100.05, 5.0),), asks=((100.02, 5.0),), seq=3)
    assert ob.apply_update(crossed) == (False, "crossed_book")
    assert math.isclose(ob.mid_price(), 100.01)

    # Strategy returns safe no-quote on None, crossed, or stale book
    strat = MarketMakerStrategy(StrategyConfig.for_variant("E"))
    d_none = strat.decide(None, position=0.0)
    assert d_none.bid_price is None and d_none.ask_price is None and d_none.bid_qty == 0.0
    d_cross = strat.decide(crossed, position=0.0)
    assert d_cross.bid_price is None and d_cross.ask_price is None
    d_stale = strat.decide(bs.to_event(), position=0.0, now_ms=2500)
    assert d_stale.bid_price is None and d_stale.ask_price is None

    # Inventory tracking + exposure + risk cancellation instructions
    inv = InventoryManager(InventoryConfig(max_long=10.0, max_short=10.0))
    inv.update_position(1, 10.0, 100.0)
    assert inv.is_limit_reached(1) is True
    assert math.isclose(inv.net_exposure(101.0), 1010.0)
    assert math.isclose(inv.gross_exposure(101.0), 1010.0)

    risk = RiskEngine(RiskConfig(max_daily_loss=50.0))
    assert risk.cancellation_instructions(["o1", "o2"], now_ms=100, last_book_ts=100) == []
    assert risk.cancellation_instructions(["o1", "o2"], now_ms=2000, last_book_ts=100) == ["o1", "o2"]
    risk.on_equity(-60.0)
    assert risk.cancellation_instructions(["o1", "o2"]) == ["o1", "o2"]
