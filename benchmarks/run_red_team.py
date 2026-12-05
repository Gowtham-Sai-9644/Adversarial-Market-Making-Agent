"""Closed-loop public-information-only Red-Team evaluation harness for ProbingAdversary."""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
import heapq
import json
from pathlib import Path
import time
from typing import Any

import numpy as np

from src.adversarial.participants import (
    NormalLiquidityTaker,
    ProbingAdversary,
    ProbingAdversaryConfig,
)
from src.analytics.metrics import BacktestMetrics, FillAttributionInput, compute_metrics
from src.execution.engine import ExecutionEngine, OrderStatus
from src.market_data.events import BookUpdate, MarketState, TradeEvent
from src.orderbook.analyzer import mid, spread
from src.risk.engine import RiskConfig, RiskEngine
from src.strategy.market_maker import MarketMakerStrategy, StrategyConfig

RED_TEAM_MODES = (
    "sub_threshold",
    "withdrawal_exploit",
    "alt_spoof",
    "combined",
)
STRATEGIES = ("A", "B", "C", "D", "E")
VAL_SEEDS = list(range(100, 110))
TEST_SEEDS = list(range(1000, 1010))


def _round_tick(price: float, tick: float = 0.01) -> float:
    return round(round(price / tick) * tick, 6)


def _merge_public_book(
    bg_book: BookUpdate,
    resting_bid: tuple[float, float] | None,
    resting_ask: tuple[float, float] | None,
) -> BookUpdate:
    """Expose ONLY public background book merged with observable maker resting quotes."""
    bids_map: dict[float, float] = {p: q for p, q in bg_book.bids}
    asks_map: dict[float, float] = {p: q for p, q in bg_book.asks}
    if resting_bid is not None and resting_bid[1] > 0.0:
        px, q = resting_bid
        if px < min(asks_map):
            bids_map[px] = round(bids_map.get(px, 0.0) + q, 4)
    if resting_ask is not None and resting_ask[1] > 0.0:
        px, q = resting_ask
        if px > max(bids_map):
            asks_map[px] = round(asks_map.get(px, 0.0) + q, 4)
    bids_sorted = tuple(sorted(bids_map.items(), key=lambda x: -x[0])[:5])
    asks_sorted = tuple(sorted(asks_map.items(), key=lambda x: x[0])[:5])
    return BookUpdate(ts=bg_book.ts, bids=bids_sorted, asks=asks_sorted, seq=bg_book.seq)


def run_red_team_episode(
    *,
    strategy_cfg: StrategyConfig,
    adversary_cfg: ProbingAdversaryConfig,
    seed: int,
    steps: int = 3000,
    latency_ms: int = 20,
    tick: float = 0.01,
    step_ms: int = 100,
) -> dict[str, Any]:
    """Run closed-loop simulation where ProbingAdversary sees ONLY public books & trades."""
    t_start = time.perf_counter()
    rng = np.random.default_rng(seed)
    adv_rng = np.random.default_rng(seed + 7919)

    risk_cfg = RiskConfig()
    risk = RiskEngine(risk_cfg, initial_equity=0.0)
    exe = ExecutionEngine(risk, maker_fee_per_unit=0.0, taker_fee_per_unit=0.002, initial_cash=0.0)
    strategy = MarketMakerStrategy(strategy_cfg)
    ms = MarketState()
    adversary = ProbingAdversary(adversary_cfg)
    normal_taker = NormalLiquidityTaker(rate=1.2, mean_size=2.5, buy_prob=0.5)

    eff = 100.0
    impact_offset = 0.0
    seq = 1
    order_seq = 0
    fill_seq = 0
    wire_seq = 0
    wire_heap: list[tuple[int, int, str, int, str, float, float]] = []
    live_by_side: dict[int, tuple[str, float, float, int] | None] = {1: None, -1: None}
    inflight_by_side: dict[int, bool] = {1: False, -1: False}

    mids: list[float] = []
    equities: list[float] = []
    positions: list[float] = []
    fill_attr: list[FillAttributionInput] = []
    executed_volume = 0.0
    quotes_submitted = 0
    partial_fill_count = 0
    decision_lat_us: list[float] = []
    sim_lat_ms: list[float] = []
    withdraw_bid_count = 0
    withdraw_ask_count = 0
    spoof_alert_count = 0
    public_trades_window: list[TradeEvent] = []

    def _build_bg_book(ts: int, center: float, ask_mult: float) -> BookUpdate:
        nonlocal seq
        half_sp = tick
        bb = max(tick, _round_tick(center - half_sp, tick))
        ba = max(bb + tick, _round_tick(center + half_sp, tick))
        bids = []
        asks = []
        for lvl in range(5):
            bp = max(tick, round(bb - lvl * tick, 6))
            ap = round(ba + lvl * tick, 6)
            bq = round(14.0 * float(np.exp(rng.normal(0.0, 0.28))) * (1.0 + 0.35 * lvl), 2)
            aq = round(14.0 * float(np.exp(rng.normal(0.0, 0.28))) * (1.0 + 0.35 * lvl), 2)
            if ask_mult > 1.0 and lvl >= 1:
                aq = round(aq * ask_mult, 2)
            elif ask_mult > 1.0 and lvl == 0:
                aq = round(aq * (ask_mult * 0.5), 2)
            bids.append((bp, max(1.0, bq)))
            asks.append((ap, max(1.0, aq)))
        seq += 1
        return BookUpdate(ts=ts, bids=tuple(bids), asks=tuple(asks), seq=seq)

    cur_bg = _build_bg_book(0, eff, 1.0)

    for step in range(steps):
        ts = step * step_ms
        # Advance wire actions <= ts
        while wire_heap and wire_heap[0][0] <= ts:
            live_ts, _, kind, side, oid, px, _ = heapq.heappop(wire_heap)
            inflight_by_side[side] = False
            if kind == "CANCEL":
                exe.cancel(oid)
                if live_by_side[side] and live_by_side[side][0] == oid:
                    live_by_side[side] = None
            elif kind == "SUBMIT":
                order = exe.get_order(oid)
                if order is None or not order.is_active:
                    continue
                exe.activate(oid)
                sim_lat_ms.append(float(live_ts - order.created_ts))
                bb_p = cur_bg.bids[0][0]
                ba_p = cur_bg.asks[0][0]
                q_ahead = 0.0
                if side == 1 and px <= bb_p + 1e-9:
                    q_ahead = next((q for p, q in cur_bg.bids if abs(p - px) < 1e-9), 0.0)
                elif side == -1 and px >= ba_p - 1e-9:
                    q_ahead = next((q for p, q in cur_bg.asks if abs(p - px) < 1e-9), 0.0)
                live_by_side[side] = (oid, px, q_ahead, max(0, len(mids) - 1))

        ms.on_book(cur_bg)
        cur_mid = mid(cur_bg)
        bb, ba = cur_bg.bids[0][0], cur_bg.asks[0][0]
        mids.append(cur_mid)
        mid_idx = len(mids) - 1

        # Crossed fills
        for side in (1, -1):
            rest = live_by_side[side]
            if rest is None:
                continue
            oid, rpx, _, _ = rest
            ord_o = exe.get_order(oid)
            if ord_o is None or not ord_o.is_active:
                live_by_side[side] = None
                continue
            if (side == 1 and rpx >= ba - 1e-9) or (side == -1 and rpx <= bb + 1e-9):
                fill_seq += 1
                ok_f, _ = exe.apply_fill(fill_id=f"RT-{fill_seq}", order_id=oid, qty=ord_o.remaining, price=rpx, ts=ts)
                if ok_f:
                    rec = exe.fills[-1]
                    executed_volume += rec.qty
                    strategy.on_own_fill(side, cur_mid, spread(cur_bg))
                    fill_attr.append(FillAttributionInput(side, rec.price, rec.qty, rec.fee, mid_idx))
                live_by_side[side] = None

        eq = exe.equity(cur_mid)
        equities.append(eq)
        positions.append(exe.position)

        if risk.on_equity(eq):
            wire_heap.clear()
            inflight_by_side[1] = False
            inflight_by_side[-1] = False
            live_by_side[1] = None
            live_by_side[-1] = None
            exe.cancel_all()
            while abs(exe.position) > 1e-9:
                f_side = -1 if exe.position > 0.0 else 1
                f_px = bb if f_side == -1 else ba
                chunk = min(abs(exe.position), risk_cfg.max_order_size)
                order_seq += 1
                oid = f"RT-IOC-{order_seq}"
                o_ioc = exe.submit(
                    order_id=oid, side=f_side, price=f_px, qty=chunk, ts=ts,
                    now_ms=ts, last_book_ts=ts, last_mid=cur_mid, reduce_only=True, is_taker=True,
                )
                if o_ioc.status is OrderStatus.REJECTED:
                    break
                exe.activate(oid)
                fill_seq += 1
                ok_f, _ = exe.apply_fill(fill_id=f"RT-{fill_seq}", order_id=oid, qty=chunk, price=f_px, ts=ts)
                if ok_f:
                    rec = exe.fills[-1]
                    executed_volume += rec.qty
                    fill_attr.append(FillAttributionInput(f_side, rec.price, rec.qty, rec.fee, mid_idx))
                else:
                    break
            equities[-1] = exe.equity(cur_mid)
            positions[-1] = exe.position
        else:
            t0 = time.perf_counter_ns()
            dec = strategy.decide(cur_bg, exe.position, now_ms=ts)
            decision_lat_us.append((time.perf_counter_ns() - t0) / 1_000.0)
            if dec.info.get("withdraw_bid"):
                withdraw_bid_count += 1
            if dec.info.get("withdraw_ask"):
                withdraw_ask_count += 1
            if dec.info.get("spoof_score", 0.0) > 0.65:
                spoof_alert_count += 1

            for side, want_px, want_qty in ((1, dec.bid_price, dec.bid_qty), (-1, dec.ask_price, dec.ask_qty)):
                if inflight_by_side[side]:
                    continue
                cur_r = live_by_side[side]
                if want_px is None or want_qty <= 0.0:
                    if cur_r is not None:
                        wire_seq += 1
                        heapq.heappush(wire_heap, (ts + latency_ms, wire_seq, "CANCEL", side, cur_r[0], 0.0, 0.0))
                        inflight_by_side[side] = True
                    continue
                if cur_r is not None:
                    cur_o = exe.get_order(cur_r[0])
                    if abs(cur_r[1] - want_px) < 1e-9 and cur_o and want_qty >= cur_o.remaining - 1e-9:
                        continue
                    wire_seq += 1
                    heapq.heappush(wire_heap, (ts + latency_ms, wire_seq, "CANCEL", side, cur_r[0], 0.0, 0.0))
                    inflight_by_side[side] = True
                    continue
                order_seq += 1
                oid = f"RT-Q-{order_seq}"
                ord_s = exe.submit(
                    order_id=oid, side=side, price=want_px, qty=want_qty, ts=ts,
                    now_ms=ts, last_book_ts=ts, last_mid=cur_mid, reduce_only=False, is_taker=False,
                )
                if ord_s.status is not OrderStatus.REJECTED:
                    quotes_submitted += 1
                    wire_seq += 1
                    heapq.heappush(wire_heap, (ts + latency_ms, wire_seq, "SUBMIT", side, oid, want_px, want_qty))
                    inflight_by_side[side] = True

        # Advance wire actions landing before step-end trades
        trade_ts = ts + step_ms - 1
        while wire_heap and wire_heap[0][0] <= trade_ts:
            live_ts, _, kind, side, oid, px, _ = heapq.heappop(wire_heap)
            inflight_by_side[side] = False
            if kind == "CANCEL":
                exe.cancel(oid)
                if live_by_side[side] and live_by_side[side][0] == oid:
                    live_by_side[side] = None
            elif kind == "SUBMIT":
                order = exe.get_order(oid)
                if order is None or not order.is_active:
                    continue
                exe.activate(oid)
                sim_lat_ms.append(float(live_ts - order.created_ts))
                live_by_side[side] = (oid, px, next((q for p, q in (cur_bg.bids if side == 1 else cur_bg.asks) if abs(p - px) < 1e-9), 0.0), mid_idx)

        # Public view ONLY passed to ProbingAdversary (observable quotes + public book)
        obs_bid = (live_by_side[1][1], exe.get_order(live_by_side[1][0]).remaining) if live_by_side[1] and exe.get_order(live_by_side[1][0]) else None
        obs_ask = (live_by_side[-1][1], exe.get_order(live_by_side[-1][0]).remaining) if live_by_side[-1] and exe.get_order(live_by_side[-1][0]) else None
        public_view = _merge_public_book(cur_bg, obs_bid, obs_ask)

        adv_orders = adversary.observe_and_step(
            step=step,
            public_book=public_view,
            public_trades=public_trades_window[-30:],
            rng=adv_rng,
            tick=tick,
        )
        bg_orders = normal_taker.step(rng)
        all_orders = bg_orders + adv_orders

        net_aggr = 0.0
        for a_side, a_qty in all_orders:
            net_aggr += a_side * a_qty
            seq += 1
            tr_px = ba if a_side == 1 else bb
            t_ev = TradeEvent(ts=trade_ts, price=tr_px, qty=a_qty, aggressor=a_side, seq=seq)
            ms.on_trade(t_ev)
            strategy.on_trade(t_ev)
            public_trades_window.append(t_ev)
            if len(public_trades_window) > 60:
                public_trades_window = public_trades_window[-60:]

            # Match against resting strategy order on opposite side (-a_side)
            tgt = -a_side
            rest = live_by_side[tgt]
            if rest is not None:
                oid, rpx, q_ahead, _ = rest
                ord_o = exe.get_order(oid)
                if ord_o is not None and ord_o.is_active:
                    rem_tr = a_qty
                    through = (tgt == 1 and rpx > bb - 1e-9) or (tgt == -1 and rpx < ba + 1e-9)
                    if through or abs(tr_px - rpx) < 1e-9:
                        if not through and q_ahead > 0.0:
                            c = min(rem_tr, q_ahead)
                            q_ahead -= c
                            rem_tr -= c
                        if rem_tr > 1e-12:
                            fq = min(rem_tr, ord_o.remaining)
                            if fq > 1e-12:
                                fill_seq += 1
                                ok_f, _ = exe.apply_fill(fill_id=f"RT-{fill_seq}", order_id=oid, qty=fq, price=rpx, ts=trade_ts)
                                if ok_f:
                                    rec = exe.fills[-1]
                                    if ord_o.status is OrderStatus.PARTIAL:
                                        partial_fill_count += 1
                                    executed_volume += rec.qty
                                    strategy.on_own_fill(tgt, cur_mid, spread(cur_bg))
                                    fill_attr.append(FillAttributionInput(tgt, rec.price, rec.qty, rec.fee, mid_idx))
                        if ord_o.is_active:
                            live_by_side[tgt] = (oid, rpx, q_ahead, mid_idx)
                        else:
                            live_by_side[tgt] = None
                else:
                    live_by_side[tgt] = None

        drift = 0.002 if adversary.is_spoof_active(step + 1) else 0.0
        eff = max(10.0, eff + drift + float(rng.normal(0.0, 0.016)))
        impact_offset += 0.0004 * net_aggr
        ask_mult = adversary.ask_spoof_multiplier(step + 1)
        cur_bg = _build_bg_book((step + 1) * step_ms, eff + impact_offset, ask_mult)

    last_mark = mids[-1] if mids else 100.0
    counts = exe.status_counts()
    metrics: BacktestMetrics = compute_metrics(
        mids=mids,
        equities=equities,
        positions=positions,
        fills=fill_attr,
        quotes_submitted=quotes_submitted,
        decision_latencies_us=decision_lat_us,
        configured_latency_ms=latency_ms,
        wall_elapsed_sec=time.perf_counter() - t_start,
        total_events=steps * 2,
        halted=risk.halted,
        initial_equity=0.0,
        realized_pnl=exe.realized_pnl,
        unrealized_pnl=exe.unrealized_pnl(last_mark),
        partial_fill_count=partial_fill_count,
        order_rejection_count=counts.get(OrderStatus.REJECTED.value, 0),
        cancellation_count=counts.get(OrderStatus.CANCELLED.value, 0),
        simulated_latencies_ms=sim_lat_ms,
    )
    row = asdict(metrics)
    row["executed_volume"] = round(executed_volume, 4)
    row["withdraw_bid_count"] = withdraw_bid_count
    row["withdraw_ask_count"] = withdraw_ask_count
    row["spoof_alert_count"] = spoof_alert_count
    row["adversary_telemetry"] = adversary.telemetry()
    return row


def run_red_team_suite(*, seeds: list[int], steps: int, split_name: str) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for mode in RED_TEAM_MODES:
        results[mode] = {}
        adv_cfg = ProbingAdversaryConfig(mode=mode)
        for var in STRATEGIES:
            cfg = StrategyConfig.for_variant(var)
            rows = [
                run_red_team_episode(strategy_cfg=cfg, adversary_cfg=adv_cfg, seed=s, steps=steps)
                for s in seeds
            ]
            pnls = [float(r["net_pnl"]) for r in rows]
            dds = [float(r["max_drawdown"]) for r in rows]
            fills = [int(r["fill_count"]) for r in rows]
            vols = [float(r["executed_volume"]) for r in rows]
            halts = [1.0 if r["halted"] else 0.0 for r in rows]
            advs = [float(r["adverse_sel_cost"]) for r in rows]
            w_det = [int(r["adversary_telemetry"]["withdrawal_detections"]) for r in rows]
            w_imp = [float(r["adversary_telemetry"]["mean_exploit_impact"]) for r in rows]
            wb_c = [int(r["withdraw_bid_count"]) for r in rows]
            wa_c = [int(r["withdraw_ask_count"]) for r in rows]
            sp_c = [int(r["spoof_alert_count"]) for r in rows]
            results[mode][var] = {
                "n_seeds": len(rows),
                "net_pnl_mean": float(np.mean(pnls)),
                "net_pnl_median": float(np.median(pnls)),
                "net_pnl_std": float(np.std(pnls, ddof=1)) if len(pnls) > 1 else 0.0,
                "max_drawdown_mean": float(np.mean(dds)),
                "fill_count_mean": float(np.mean(fills)),
                "executed_volume_mean": float(np.mean(vols)),
                "halt_rate": float(np.mean(halts)),
                "adverse_sel_cost_mean": float(np.mean(advs)),
                "withdrawal_detections_mean": float(np.mean(w_det)),
                "mean_exploit_impact": float(np.mean(w_imp)),
                "withdraw_bid_steps_mean": float(np.mean(wb_c)),
                "withdraw_ask_steps_mean": float(np.mean(wa_c)),
                "spoof_alerts_mean": float(np.mean(sp_c)),
                "per_seed": [
                    {
                        "seed": s,
                        "net_pnl": rows[i]["net_pnl"],
                        "max_drawdown": rows[i]["max_drawdown"],
                        "fill_count": rows[i]["fill_count"],
                        "executed_volume": rows[i]["executed_volume"],
                        "halted": rows[i]["halted"],
                        "adverse_sel_cost": rows[i]["adverse_sel_cost"],
                    }
                    for i, s in enumerate(seeds)
                ],
            }
    return {
        "group": "red_team",
        "split": split_name,
        "seeds": seeds,
        "steps": steps,
        "adversary_config": asdict(ProbingAdversaryConfig(mode="combined")),
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ProbingAdversary red_team benchmark group.")
    parser.add_argument("--split", choices=["val", "test"], default="test")
    parser.add_argument("--steps", type=int, default=3000)
    parser.add_argument("--output", type=Path, default=Path("benchmarks/red_team.json"))
    args = parser.parse_args()

    seeds = VAL_SEEDS if args.split == "val" else TEST_SEEDS
    payload = run_red_team_suite(seeds=seeds, steps=args.steps, split_name=args.split)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    csv_path = args.output.with_suffix(".csv")
    fields = [
        "mode", "strategy", "net_pnl_mean", "net_pnl_median", "net_pnl_std",
        "max_drawdown_mean", "fill_count_mean", "executed_volume_mean",
        "halt_rate", "adverse_sel_cost_mean", "withdrawal_detections_mean", "mean_exploit_impact",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for mode, strats in payload["results"].items():
            for var in STRATEGIES:
                row = {"mode": mode, "strategy": var}
                for fn in fields[2:]:
                    row[fn] = round(float(strats[var][fn]), 6)
                w.writerow(row)
    print(f"Wrote red_team ({args.split}) results to {args.output} and {csv_path}")


if __name__ == "__main__":
    main()
