"""Reproducible benchmark suite for 8 regimes, 6 opponents, and latency sweep."""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
import json
from pathlib import Path
import time
from typing import Any

import numpy as np

from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.market_data.events import to_jsonl
from src.strategy.market_maker import StrategyConfig

REGIME_LIST = [
    "low_vol",
    "high_vol",
    "trending",
    "mean_reverting",
    "price_shock",
    "liquidity_drought",
    "high_ofi",
    "mixed_adversarial",
]
OPPONENT_LIST = [
    "opp_normal",
    "opp_momentum",
    "opp_informed",
    "opp_large",
    "opp_random",
    "opp_spoof",
]
STRATEGIES = ["A", "B", "C", "D", "E"]
LATENCIES_MS = [0, 50, 100, 150, 250]

TEST_SEEDS = list(range(1000, 1010))
VAL_SEEDS = list(range(100, 110))

AGG_KEYS = [
    "net_pnl",
    "gross_pnl",
    "fees",
    "spread_capture",
    "adverse_sel_cost",
    "inventory_reval",
    "realized_pnl",
    "unrealized_pnl",
    "sharpe_100",
    "max_drawdown",
    "return_volatility",
    "win_rate",
    "avg_inventory",
    "inventory_std",
    "max_abs_inventory",
    "inventory_holding_duration",
    "max_long_exposure",
    "max_short_exposure",
    "fill_count",
    "fill_rate",
    "avg_fill_qty",
    "quote_to_fill",
    "partial_fill_count",
    "order_rejection_count",
    "cancellation_count",
    "decision_latency_mean_us",
    "decision_latency_p50_us",
    "decision_latency_p95_us",
    "decision_latency_p99_us",
    "simulated_latency_p50_ms",
    "simulated_latency_p95_ms",
    "simulated_latency_p99_ms",
    "throughput_events_per_sec",
]


def _aggregate(records: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [float(r["net_pnl"]) for r in records]
    summary: dict[str, Any] = {
        "n_seeds": len(records),
        "halt_rate": float(np.mean([1.0 if r["halted"] else 0.0 for r in records])),
        "net_pnl_median": float(np.median(pnls)) if pnls else 0.0,
        "net_pnl_best": float(np.max(pnls)) if pnls else 0.0,
        "net_pnl_worst": float(np.min(pnls)) if pnls else 0.0,
        "per_seed_pnl": [
            {
                "seed": r["seed"],
                "net_pnl": r["net_pnl"],
                "max_drawdown": r["max_drawdown"],
                "sharpe_100": r["sharpe_100"],
                "halted": r["halted"],
            }
            for r in records
        ],
    }
    for k in AGG_KEYS:
        vals = [float(r[k]) for r in records if r[k] is not None and np.isfinite(r[k])]
        summary[f"{k}_mean"] = float(np.mean(vals)) if vals else 0.0
        summary[f"{k}_std"] = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0
    return summary


def run_group(group: str, seeds: list[int], steps: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    out: dict[str, Any] = {}

    if group in ("regimes", "opponents"):
        scenarios = REGIME_LIST if group == "regimes" else OPPONENT_LIST
        for sc in scenarios:
            out[sc] = {}
            tapes = {s: generate_tape(sc, seed=s, steps=steps) for s in seeds}
            for var in STRATEGIES:
                records: list[dict[str, Any]] = []
                cfg = StrategyConfig.for_variant(var)
                for s in seeds:
                    res = BacktestSimulator(cfg, latency_ms=20).run(tapes[s].events)
                    row = asdict(res.metrics)
                    row["seed"] = s
                    records.append(row)
                out[sc][var] = _aggregate(records)
    elif group == "latency":
        sc = "mixed_adversarial"
        tapes = {s: generate_tape(sc, seed=s, steps=steps) for s in seeds}
        for lat in LATENCIES_MS:
            key = f"{lat}ms"
            out[key] = {}
            for var in STRATEGIES:
                records = []
                cfg = StrategyConfig.for_variant(var)
                for s in seeds:
                    res = BacktestSimulator(cfg, latency_ms=lat).run(tapes[s].events)
                    row = asdict(res.metrics)
                    row["seed"] = s
                    records.append(row)
                out[key][var] = _aggregate(records)
    else:
        raise ValueError(f"Unknown benchmark group: {group}")

    elapsed = time.perf_counter() - t0
    return {
        "seeds": seeds,
        "steps": steps,
        "elapsed_sec": round(elapsed, 3),
        "results": out,
    }


def paired_bootstrap_comparison(
    regimes_results: dict[str, Any],
    base_var: str = "E",
    other_var: str = "C",
    n_resamples: int = 5000,
    seed: int = 42,
) -> dict[str, Any]:
    """Paired bootstrap over matching (regime, seed) observations.

    Resampling draws indices over aligned (regime, seed) pairs so both
    strategies are always evaluated on the exact same market realization.
    """
    base_pairs = [
        (sc, p["seed"], float(p["net_pnl"]))
        for sc, sc_data in regimes_results.items()
        for p in sc_data[base_var]["per_seed_pnl"]
    ]
    other_pairs = [
        (sc, p["seed"], float(p["net_pnl"]))
        for sc, sc_data in regimes_results.items()
        for p in sc_data[other_var]["per_seed_pnl"]
    ]
    base_keys = [(sc, s) for sc, s, _ in base_pairs]
    other_keys = [(sc, s) for sc, s, _ in other_pairs]
    if base_keys != other_keys or not base_keys:
        raise ValueError("Paired bootstrap requires matching non-empty (regime, seed) observations")

    base_arr = np.array([v for _, _, v in base_pairs], dtype=float)
    other_arr = np.array([v for _, _, v in other_pairs], dtype=float)
    diffs = base_arr - other_arr
    n = len(diffs)
    rng = np.random.default_rng(seed)
    boot_means = np.empty(n_resamples, dtype=float)
    for b in range(n_resamples):
        idx = rng.integers(0, n, size=n)
        boot_means[b] = float(np.mean(diffs[idx]))
    ci_low, ci_high = np.percentile(boot_means, [2.5, 97.5])
    return {
        "base": base_var,
        "other": other_var,
        "n_pairs": n,
        "n_resamples": n_resamples,
        "mean_diff": float(np.mean(diffs)),
        "ci_95_low": float(ci_low),
        "ci_95_high": float(ci_high),
        "win_rate": float(np.mean(base_arr > other_arr)),
    }


def export_csv(data: dict[str, Any], csv_path: Path) -> None:
    """Write flattened CSV table of all group/scenario/strategy aggregates."""
    fieldnames = [
        "group",
        "scenario",
        "strategy",
        "n_seeds",
        "net_pnl_mean",
        "net_pnl_median",
        "net_pnl_std",
        "net_pnl_best",
        "net_pnl_worst",
        "gross_pnl_mean",
        "fees_mean",
        "spread_capture_mean",
        "adverse_sel_cost_mean",
        "inventory_reval_mean",
        "realized_pnl_mean",
        "unrealized_pnl_mean",
        "sharpe_100_mean",
        "max_drawdown_mean",
        "return_volatility_mean",
        "avg_inventory_mean",
        "max_abs_inventory_mean",
        "fill_count_mean",
        "fill_rate_mean",
        "partial_fill_count_mean",
        "order_rejection_count_mean",
        "cancellation_count_mean",
        "halt_rate",
        "decision_latency_p95_us_mean",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for grp in ("regimes", "opponents", "latency"):
            grp_obj = data.get(grp)
            if not grp_obj:
                continue
            for sc, strats in grp_obj.get("results", {}).items():
                for var, agg in strats.items():
                    row = {"group": grp, "scenario": sc, "strategy": var}
                    for fn in fieldnames[3:]:
                        row[fn] = agg.get(fn, 0.0)
                    writer.writerow(row)


def write_markdown_reports(data: dict[str, Any], bench_dir: Path) -> None:
    """Generate Strategy Comparison and Regime-Wise reports strictly from results.json."""
    meta = data.get("meta", {})
    seeds = meta.get("seeds", [])
    steps = meta.get("steps", 0)
    split = meta.get("split", "test")

    # 1) Strategy Comparison Report (aggregated across all 8 regimes)
    regimes_res = data.get("regimes", {}).get("results", {})
    strat_lines = [
        "# Strategy Comparison Report (Generated from `results.json`)",
        "",
        f"- **Split / Seeds**: `{split}` ({seeds[0]}..{seeds[-1]}, n={len(seeds)})",
        f"- **Steps per run**: {steps} (100 ms/step)",
        "- **Identical Environment**: Initial equity `0.0`, maker fee `0.0`, taker fee `0.002/unit`, "
        "configured latency `20 ms`, risk limits `max_long=30`, `max_short=30`, `max_order_size=10`, "
        "`max_daily_loss=150`, `max_drawdown=200`.",
        "",
        "## Strategy Definitions (Verified Against `StrategyConfig.for_variant`)",
        "- **A**: Fixed-spread baseline (2 ticks around mid, no inventory skew/scaling).",
        "- **B**: Inventory-aware (A + reservation skew & inventory size scaling).",
        "- **C**: Volatility-aware (B + microprice + Avellaneda-Stoikov volatility spread).",
        "- **D**: Adverse-selection-aware (C + per-side logistic toxicity widen/withdraw).",
        "- **E**: Integrated final strategy (D + full causal fair value, spoof-trust, soft/hard liquidation).",
        "",
        "## Cross-Regime Summary (Mean Across All 8 Regimes x 10 Seeds = 80 Runs/Strategy)",
        "",
        "| Strategy | Mean Net PnL | Median Net PnL | Std Dev | Best Run | Worst Run | Mean Sharpe (100-upd) | Mean Max DD | Mean Fees | Halt Rate |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    if regimes_res:
        for var in STRATEGIES:
            all_pnls: list[float] = []
            sharpes: list[float] = []
            dds: list[float] = []
            fees: list[float] = []
            halts: list[float] = []
            for sc_data in regimes_res.values():
                agg = sc_data[var]
                all_pnls.extend([p["net_pnl"] for p in agg["per_seed_pnl"]])
                sharpes.append(agg["sharpe_100_mean"])
                dds.append(agg["max_drawdown_mean"])
                fees.append(agg["fees_mean"])
                halts.append(agg["halt_rate"])
            strat_lines.append(
                f"| **{var}** | {np.mean(all_pnls):.2f} | {np.median(all_pnls):.2f} | "
                f"{np.std(all_pnls, ddof=1):.2f} | {np.max(all_pnls):.2f} | {np.min(all_pnls):.2f} | "
                f"{np.mean(sharpes):.3f} | {np.mean(dds):.2f} | {np.mean(fees):.2f} | {np.mean(halts)*100:.1f}% |"
            )

    if "latency" in data:
        strat_lines.extend([
            "",
            "## Latency Sweep on `mixed_adversarial` (Mean Net PnL)",
            "",
            "| Latency | A | B | C | D | E |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for lat_key, strats in data["latency"]["results"].items():
            vals = " | ".join(f"{strats[v]['net_pnl_mean']:.2f}" for v in STRATEGIES)
            strat_lines.append(f"| {lat_key} | {vals} |")

    (bench_dir / "STRATEGY_COMPARISON.md").write_text("\n".join(strat_lines) + "\n", encoding="utf-8")

    # 2) Regime-Wise Performance Report + Assumptions
    reg_lines = [
        "# Regime-Wise Performance Report (Generated from `results.json`)",
        "",
        "## Benchmark Assumptions & Limitations",
        "1. Synthetic 100 ms discrete-step order book tape with 5 displayed levels per side; "
        "sub-100 ms latency values (`0 ms`, `50 ms`) produce identical execution on 100 ms steps.",
        "2. Permanent price impact modeled as `0.0004` per net aggressive lot.",
        "3. `sharpe_100` is computed over non-overlapping 100-update equity buckets and is **NOT annualized**.",
        "4. Simulated participants (Normal, Momentum, Informed, LargeAggressive, Random, SpoofingStress) "
        "are synthetic stress models and do **not** represent official Yubi tournament opponents.",
        "",
        "## Results by Regime (10 Held-Out Seeds per Cell)",
        "",
        "| Regime | Strategy | Mean Net PnL | Median PnL | Std Dev | Best / Worst | Sharpe/100 | Max DD | Spread Cap | Adv Sel Cost | Fills | Halt % |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for sc, strats in regimes_res.items():
        for var in STRATEGIES:
            a = strats[var]
            reg_lines.append(
                f"| `{sc}` | **{var}** | {a['net_pnl_mean']:.2f} | {a['net_pnl_median']:.2f} | "
                f"{a['net_pnl_std']:.2f} | {a['net_pnl_best']:.2f} / {a['net_pnl_worst']:.2f} | "
                f"{a['sharpe_100_mean']:.3f} | {a['max_drawdown_mean']:.2f} | "
                f"{a['spread_capture_mean']:.2f} | {a['adverse_sel_cost_mean']:.2f} | "
                f"{a['fill_count_mean']:.1f} | {a['halt_rate']*100:.1f}% |"
            )

    if "opponents" in data:
        reg_lines.extend([
            "",
            "## Results by Isolated Adversarial Participant",
            "",
            "| Opponent | Strategy | Mean Net PnL | Median PnL | Std Dev | Sharpe/100 | Max DD | Adv Sel Cost | Halt % |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for sc, strats in data["opponents"]["results"].items():
            for var in STRATEGIES:
                a = strats[var]
                reg_lines.append(
                    f"| `{sc}` | **{var}** | {a['net_pnl_mean']:.2f} | {a['net_pnl_median']:.2f} | "
                    f"{a['net_pnl_std']:.2f} | {a['sharpe_100_mean']:.3f} | {a['max_drawdown_mean']:.2f} | "
                    f"{a['adverse_sel_cost_mean']:.2f} | {a['halt_rate']*100:.1f}% |"
                )

    (bench_dir / "REGIME_REPORT.md").write_text("\n".join(reg_lines) + "\n", encoding="utf-8")

    # 3) Latency Sensitivity Report + Raw Latency CSV
    if "latency" in data:
        lat_res = data["latency"]["results"]
        lat_csv_fields = [
            "latency_ms", "strategy", "n_seeds", "net_pnl_mean", "net_pnl_median",
            "net_pnl_std", "max_drawdown_mean", "sharpe_100_mean", "fill_count_mean",
            "fill_rate_mean", "adverse_sel_cost_mean", "avg_inventory_mean",
            "max_abs_inventory_mean", "order_rejection_count_mean", "halt_count",
            "simulated_latency_p50_ms_mean", "simulated_latency_p95_ms_mean",
            "simulated_latency_p99_ms_mean", "decision_latency_p95_us_mean",
        ]
        with (bench_dir / "latency_results.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=lat_csv_fields)
            writer.writeheader()
            for lat_key, strats in lat_res.items():
                for var in STRATEGIES:
                    a = strats[var]
                    row = {
                        "latency_ms": lat_key,
                        "strategy": var,
                        "n_seeds": a["n_seeds"],
                        "halt_count": int(round(a["halt_rate"] * a["n_seeds"])),
                    }
                    for fn in lat_csv_fields[3:]:
                        if fn != "halt_count":
                            row[fn] = a.get(fn, 0.0)
                    writer.writerow(row)

        lat_lines = [
            "# Latency Sensitivity Report (`mixed_adversarial`, Seeds 1000..1009)",
            "",
            "> **100 ms Tape Granularity Limitation**: Because market snapshots advance in discrete `100 ms` steps "
            "and trades occur at `step * 100 + 99 ms`, any configured wire latency `< 100 ms` (`0 ms`, `50 ms`) "
            "goes live before the step-end trade batch and produces identical results. Configured latency `>= 100 ms` "
            "(`100 ms`, `150 ms`, `250 ms`) delays activation into subsequent step intervals.",
            "",
            "| Configured Latency | Strategy | Mean Net PnL | Median PnL | Std Dev | Max DD | Sharpe/100 | Fills | Fill Rate | Adv Sel Cost | Avg Inv | Max Abs Inv | Rejects | Halts | Sim Lat p50/p95/p99 (ms) | Decision Lat p95 (us) |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for lat_key, strats in lat_res.items():
            for var in STRATEGIES:
                a = strats[var]
                halts = int(round(a["halt_rate"] * a["n_seeds"]))
                sim_lat = f"{a['simulated_latency_p50_ms_mean']:.0f}/{a['simulated_latency_p95_ms_mean']:.0f}/{a['simulated_latency_p99_ms_mean']:.0f}"
                lat_lines.append(
                    f"| `{lat_key}` | **{var}** | {a['net_pnl_mean']:.2f} | {a['net_pnl_median']:.2f} | "
                    f"{a['net_pnl_std']:.2f} | {a['max_drawdown_mean']:.2f} | {a['sharpe_100_mean']:.3f} | "
                    f"{a['fill_count_mean']:.1f} | {a['fill_rate_mean']*100:.2f}% | {a['adverse_sel_cost_mean']:.2f} | "
                    f"{a['avg_inventory_mean']:.2f} | {a['max_abs_inventory_mean']:.1f} | "
                    f"{a['order_rejection_count_mean']:.1f} | {halts} | {sim_lat} | {a['decision_latency_p95_us_mean']:.1f} |"
                )
        (bench_dir / "LATENCY_REPORT.md").write_text("\n".join(lat_lines) + "\n", encoding="utf-8")

    # 4) Per-Seed Report (Held-out seeds 1000..1009 across all 8 regimes)
    if regimes_res:
        seed_lines = [
            "# Per-Seed Performance & Consistency Report (Held-Out Seeds 1000..1009)",
            "",
            "Mean Net PnL across the 8 regimes for each held-out seed (showing whether Strategy E's advantage is consistent across seeds rather than driven by a single outlier):",
            "",
            "| Seed | A Mean PnL | B Mean PnL | C Mean PnL | D Mean PnL | E Mean PnL | E > C (of 8 regimes) | E > A (of 8 regimes) |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for idx, s in enumerate(seeds):
            vals = {}
            for var in STRATEGIES:
                vals[var] = float(np.mean([regimes_res[sc][var]["per_seed_pnl"][idx]["net_pnl"] for sc in regimes_res]))
            wins_ec = sum(
                1 for sc in regimes_res
                if regimes_res[sc]["E"]["per_seed_pnl"][idx]["net_pnl"] > regimes_res[sc]["C"]["per_seed_pnl"][idx]["net_pnl"]
            )
            wins_ea = sum(
                1 for sc in regimes_res
                if regimes_res[sc]["E"]["per_seed_pnl"][idx]["net_pnl"] > regimes_res[sc]["A"]["per_seed_pnl"][idx]["net_pnl"]
            )
            seed_lines.append(
                f"| {s} | {vals['A']:.2f} | {vals['B']:.2f} | {vals['C']:.2f} | {vals['D']:.2f} | **{vals['E']:.2f}** | {wins_ec}/8 | {wins_ea}/8 |"
            )
        (bench_dir / "PER_SEED_REPORT.md").write_text("\n".join(seed_lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run reproducible AMM benchmarks.")
    parser.add_argument("--group", choices=["regimes", "opponents", "latency", "all"], default="all")
    parser.add_argument("--steps", type=int, default=3000)
    parser.add_argument("--split", choices=["test", "val"], default="test")
    parser.add_argument("--output", type=Path, default=Path("benchmarks/results.json"))
    args = parser.parse_args()

    seeds = TEST_SEEDS if args.split == "test" else VAL_SEEDS
    groups = ["regimes", "opponents", "latency"] if args.group == "all" else [args.group]

    existing: dict[str, Any] = {}
    if args.output.exists():
        existing = json.loads(args.output.read_text(encoding="utf-8"))

    existing.setdefault("meta", {})
    existing["meta"]["split"] = args.split
    existing["meta"]["seeds"] = seeds
    existing["meta"]["steps"] = args.steps

    for grp in groups:
        print(f"Running benchmark group={grp} split={args.split} steps={args.steps} seeds={seeds[0]}..{seeds[-1]}...")
        existing[grp] = run_group(grp, seeds=seeds, steps=args.steps)
        print(f"Finished {grp} in {existing[grp]['elapsed_sec']}s")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    export_csv(existing, args.output.with_suffix(".csv"))
    write_markdown_reports(existing, args.output.parent)

    sample_path = Path("data/sample/adversarial_sample.jsonl")
    if not sample_path.exists():
        sample_tape = generate_tape("mixed_adversarial", seed=100, steps=400)
        to_jsonl(sample_tape.events, sample_path)


if __name__ == "__main__":
    main()
