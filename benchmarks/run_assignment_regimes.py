"""Held-out evaluation across the exact 6 assignment regime definitions in SCENARIO_SPECS."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np

from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.strategy.market_maker import StrategyConfig

ASSIGNMENT_REGIMES = (
    "stable",
    "high_vol",
    "low_liq",
    "buy_pressure",
    "sell_pressure",
    "adversarial",
)
STRATEGIES = ("A", "B", "C", "D", "E")
TEST_SEEDS = list(range(1000, 1010))
STEPS = 3000


def main() -> None:
    results: dict[str, dict[str, dict[str, float]]] = {}
    for sc in ASSIGNMENT_REGIMES:
        results[sc] = {}
        tapes = {s: generate_tape(sc, seed=s, steps=STEPS) for s in TEST_SEEDS}
        for var in STRATEGIES:
            cfg = StrategyConfig.for_variant(var)
            pnls, dds, fills, vols, halts = [], [], [], [], []
            for s in TEST_SEEDS:
                res = BacktestSimulator(cfg, latency_ms=20).run(tapes[s].events)
                m = res.metrics
                pnls.append(m.net_pnl)
                dds.append(m.max_drawdown)
                fills.append(m.fill_count)
                vols.append(sum(float(f["qty"]) for f in res.fills))
                halts.append(1.0 if m.halted else 0.0)
            results[sc][var] = {
                "n_seeds": len(TEST_SEEDS),
                "net_pnl_mean": float(np.mean(pnls)),
                "net_pnl_median": float(np.median(pnls)),
                "net_pnl_std": float(np.std(pnls, ddof=1)),
                "max_drawdown_mean": float(np.mean(dds)),
                "fill_count_mean": float(np.mean(fills)),
                "executed_volume_mean": float(np.mean(vols)),
                "halt_rate": float(np.mean(halts)),
            }

    out_json = Path("benchmarks/assignment_regimes.json")
    out_csv = Path("benchmarks/assignment_regimes.csv")
    out_json.write_text(
        json.dumps(
            {"group": "assignment_6_regimes", "split": "test", "seeds": TEST_SEEDS, "steps": STEPS, "results": results},
            indent=2,
        ),
        encoding="utf-8",
    )
    fields = [
        "regime", "strategy", "net_pnl_mean", "net_pnl_median", "net_pnl_std",
        "max_drawdown_mean", "fill_count_mean", "executed_volume_mean", "halt_rate",
    ]
    with out_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for sc in ASSIGNMENT_REGIMES:
            for var in STRATEGIES:
                row = {"regime": sc, "strategy": var}
                for fn in fields[2:]:
                    row[fn] = round(float(results[sc][var][fn]), 4)
                w.writerow(row)
    print(f"Wrote {out_json} and {out_csv}")


if __name__ == "__main__":
    main()
