"""Exact PnL decomposition and comprehensive profitability, risk, and execution analytics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np


@dataclass(frozen=True, slots=True)
class FillAttributionInput:
    """Minimal fill record for PnL decomposition."""

    side: int
    price: float
    qty: float
    fee: float
    mid_index: int


@dataclass(frozen=True, slots=True)
class BacktestMetrics:
    """Comprehensive performance metrics without fabricated or annualized claims.

    Note: `sharpe_100` is computed over non-overlapping 100-update equity buckets
    and is intentionally NOT annualized because the simulator uses synthetic
    100 ms steps without calendar session assumptions.
    """

    # Profitability
    net_pnl: float
    gross_pnl: float
    fees: float
    spread_capture: float
    adverse_sel_cost: float
    inventory_reval: float
    realized_pnl: float
    unrealized_pnl: float
    # Risk
    sharpe_100: float
    max_drawdown: float
    return_volatility: float
    win_rate: float
    avg_inventory: float
    inventory_std: float
    max_abs_inventory: float
    inventory_holding_duration: float
    max_long_exposure: float
    max_short_exposure: float
    final_inventory: float
    halted: bool
    # Execution & Latency
    fill_count: int
    quotes_submitted: int
    fill_rate: float
    avg_fill_qty: float
    quote_to_fill: float
    partial_fill_count: int
    order_rejection_count: int
    cancellation_count: int
    decision_latency_mean_us: float
    decision_latency_p50_us: float
    decision_latency_p95_us: float
    decision_latency_p99_us: float
    simulated_latency_p50_ms: float
    simulated_latency_p95_ms: float
    simulated_latency_p99_ms: float
    configured_latency_ms: int
    throughput_events_per_sec: float


def compute_metrics(
    *,
    mids: Sequence[float],
    equities: Sequence[float],
    positions: Sequence[float],
    fills: Sequence[FillAttributionInput],
    quotes_submitted: int,
    decision_latencies_us: Sequence[float],
    configured_latency_ms: int,
    wall_elapsed_sec: float,
    total_events: int,
    halted: bool,
    initial_equity: float = 0.0,
    realized_pnl: float = 0.0,
    unrealized_pnl: float = 0.0,
    partial_fill_count: int = 0,
    order_rejection_count: int = 0,
    cancellation_count: int = 0,
    simulated_latencies_ms: Sequence[float] = (),
) -> BacktestMetrics:
    """Compute exact PnL decomposition, risk metrics, execution counts, and latencies."""
    if not mids:
        return BacktestMetrics(
            net_pnl=0.0, gross_pnl=0.0, fees=0.0, spread_capture=0.0,
            adverse_sel_cost=0.0, inventory_reval=0.0,
            realized_pnl=realized_pnl, unrealized_pnl=unrealized_pnl,
            sharpe_100=0.0, max_drawdown=0.0, return_volatility=0.0, win_rate=0.0,
            avg_inventory=0.0, inventory_std=0.0, max_abs_inventory=0.0,
            inventory_holding_duration=0.0, max_long_exposure=0.0, max_short_exposure=0.0,
            final_inventory=0.0, halted=halted,
            fill_count=0, quotes_submitted=quotes_submitted, fill_rate=0.0,
            avg_fill_qty=0.0, quote_to_fill=0.0,
            partial_fill_count=partial_fill_count,
            order_rejection_count=order_rejection_count,
            cancellation_count=cancellation_count,
            decision_latency_mean_us=0.0, decision_latency_p50_us=0.0,
            decision_latency_p95_us=0.0, decision_latency_p99_us=0.0,
            simulated_latency_p50_ms=0.0, simulated_latency_p95_ms=0.0,
            simulated_latency_p99_ms=0.0, configured_latency_ms=configured_latency_ms,
            throughput_events_per_sec=0.0,
        )

    mid_T = float(mids[-1])
    n_mids = len(mids)

    spread_capture = 0.0
    adverse_sel_cost = 0.0
    inventory_reval = 0.0
    fees = 0.0
    total_fill_qty = 0.0

    for f in fills:
        idx = max(0, min(f.mid_index, n_mids - 1))
        mid_fill = float(mids[idx])
        mid_10 = float(mids[min(idx + 10, n_mids - 1)])
        spread_capture += f.side * (mid_fill - f.price) * f.qty
        adverse_sel_cost += -f.side * (mid_10 - mid_fill) * f.qty
        inventory_reval += f.side * (mid_T - mid_10) * f.qty
        fees += f.fee
        total_fill_qty += f.qty

    gross = spread_capture - adverse_sel_cost + inventory_reval
    net = gross - fees

    mid_arr = np.asarray(mids, dtype=np.float64)
    eq_arr = np.asarray(equities, dtype=np.float64)
    pos_arr = np.asarray(positions, dtype=np.float64)

    running_peak = np.maximum.accumulate(np.maximum(eq_arr, initial_equity))
    max_dd = float(np.max(running_peak - eq_arr)) if len(eq_arr) else 0.0

    step_pnl = np.diff(eq_arr, prepend=initial_equity)
    return_volatility = float(np.std(step_pnl, ddof=1)) if len(step_pnl) >= 2 else 0.0

    bucket = 100
    if len(eq_arr) >= bucket:
        sampled = eq_arr[bucket - 1 :: bucket]
        prev = np.concatenate(([initial_equity], sampled[:-1]))
        bucket_pnl = sampled - prev
    else:
        bucket_pnl = step_pnl

    if len(bucket_pnl) >= 2:
        mean_b = float(np.mean(bucket_pnl))
        std_b = float(np.std(bucket_pnl, ddof=1))
        sharpe_100 = mean_b / std_b if std_b > 1e-12 else 0.0
    else:
        sharpe_100 = 0.0

    win_rate = float(np.mean(bucket_pnl > 0.0)) if len(bucket_pnl) > 0 else 0.0

    fill_count = len(fills)
    fill_rate = (fill_count / quotes_submitted) if quotes_submitted > 0 else 0.0
    avg_fill_qty = (total_fill_qty / fill_count) if fill_count > 0 else 0.0
    quote_to_fill = (quotes_submitted / fill_count) if fill_count > 0 else float(quotes_submitted)

    avg_inv = float(np.mean(pos_arr)) if len(pos_arr) else 0.0
    std_inv = float(np.std(pos_arr)) if len(pos_arr) else 0.0
    max_abs_inv = float(np.max(np.abs(pos_arr))) if len(pos_arr) else 0.0
    final_inv = float(pos_arr[-1]) if len(pos_arr) else 0.0

    # Mean consecutive holding spell duration (in updates) when |position| > 0
    spells: list[int] = []
    cur_spell = 0
    for p in pos_arr:
        if abs(p) > 1e-9:
            cur_spell += 1
        elif cur_spell > 0:
            spells.append(cur_spell)
            cur_spell = 0
    if cur_spell > 0:
        spells.append(cur_spell)
    holding_duration = float(np.mean(spells)) if spells else 0.0

    exposures = pos_arr * mid_arr
    max_long_exp = float(np.max(np.maximum(exposures, 0.0))) if len(exposures) else 0.0
    max_short_exp = float(np.max(np.maximum(-exposures, 0.0))) if len(exposures) else 0.0

    if decision_latencies_us:
        lat_arr = np.asarray(decision_latencies_us, dtype=np.float64)
        lat_mean = float(np.mean(lat_arr))
        lat_p50 = float(np.percentile(lat_arr, 50))
        lat_p95 = float(np.percentile(lat_arr, 95))
        lat_p99 = float(np.percentile(lat_arr, 99))
    else:
        lat_mean = lat_p50 = lat_p95 = lat_p99 = 0.0

    if simulated_latencies_ms:
        sim_arr = np.asarray(simulated_latencies_ms, dtype=np.float64)
        sim_p50 = float(np.percentile(sim_arr, 50))
        sim_p95 = float(np.percentile(sim_arr, 95))
        sim_p99 = float(np.percentile(sim_arr, 99))
    else:
        sim_p50 = sim_p95 = sim_p99 = float(configured_latency_ms)

    throughput = (total_events / wall_elapsed_sec) if wall_elapsed_sec > 1e-9 else 0.0

    return BacktestMetrics(
        net_pnl=net,
        gross_pnl=gross,
        fees=fees,
        spread_capture=spread_capture,
        adverse_sel_cost=adverse_sel_cost,
        inventory_reval=inventory_reval,
        realized_pnl=realized_pnl,
        unrealized_pnl=unrealized_pnl,
        sharpe_100=sharpe_100,
        max_drawdown=max_dd,
        return_volatility=return_volatility,
        win_rate=win_rate,
        avg_inventory=avg_inv,
        inventory_std=std_inv,
        max_abs_inventory=max_abs_inv,
        inventory_holding_duration=holding_duration,
        max_long_exposure=max_long_exp,
        max_short_exposure=max_short_exp,
        final_inventory=final_inv,
        halted=halted,
        fill_count=fill_count,
        quotes_submitted=quotes_submitted,
        fill_rate=fill_rate,
        avg_fill_qty=avg_fill_qty,
        quote_to_fill=quote_to_fill,
        partial_fill_count=partial_fill_count,
        order_rejection_count=order_rejection_count,
        cancellation_count=cancellation_count,
        decision_latency_mean_us=lat_mean,
        decision_latency_p50_us=lat_p50,
        decision_latency_p95_us=lat_p95,
        decision_latency_p99_us=lat_p99,
        simulated_latency_p50_ms=sim_p50,
        simulated_latency_p95_ms=sim_p95,
        simulated_latency_p99_ms=sim_p99,
        configured_latency_ms=configured_latency_ms,
        throughput_events_per_sec=throughput,
    )
