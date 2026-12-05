"""One-at-a-time (-25%, +25%) parameter sensitivity study on validation seeds 100..109."""

from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

import numpy as np

from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.inventory.manager import InventoryConfig
from src.strategy.market_maker import StrategyConfig

ASSIGNMENT_REGIMES = (
    "stable",
    "high_vol",
    "low_liq",
    "buy_pressure",
    "sell_pressure",
    "adversarial",
)
VAL_SEEDS = list(range(100, 110))
STEPS = 3000


def _eval_config(
    tapes_by_regime: dict[str, dict[int, object]],
    *,
    strategy_cfg: StrategyConfig,
    inventory_cfg: InventoryConfig | None = None,
    withdraw_threshold: float | None = None,
) -> dict[str, dict[str, float]]:
    per_regime: dict[str, dict[str, float]] = {}
    for reg, tapes in tapes_by_regime.items():
        pnls, dds, halts, fills, fill_rates, vols = [], [], [], [], [], []
        for s in VAL_SEEDS:
            res = BacktestSimulator(
                strategy_cfg=strategy_cfg,
                latency_ms=20,
                inventory_cfg=inventory_cfg,
                detector_withdraw_threshold=withdraw_threshold,
            ).run(tapes[s].events)
            m = res.metrics
            pnls.append(m.net_pnl)
            dds.append(m.max_drawdown)
            halts.append(1.0 if m.halted else 0.0)
            fills.append(m.fill_count)
            fill_rates.append(m.fill_rate)
            vols.append(sum(f["qty"] for f in res.fills))
        per_regime[reg] = {
            "mean_pnl": float(np.mean(pnls)),
            "median_pnl": float(np.median(pnls)),
            "mean_dd": float(np.mean(dds)),
            "halt_rate": float(np.mean(halts)),
            "mean_fills": float(np.mean(fills)),
            "mean_fill_rate": float(np.mean(fill_rates)),
            "mean_volume": float(np.mean(vols)),
        }
    all_pnl = [v["mean_pnl"] for v in per_regime.values()]
    all_dd = [v["mean_dd"] for v in per_regime.values()]
    all_halt = [v["halt_rate"] for v in per_regime.values()]
    all_fills = [v["mean_fills"] for v in per_regime.values()]
    all_fr = [v["mean_fill_rate"] for v in per_regime.values()]
    all_vol = [v["mean_volume"] for v in per_regime.values()]
    per_regime["__overall__"] = {
        "mean_pnl": float(np.mean(all_pnl)),
        "median_pnl": float(np.median([v["median_pnl"] for v in per_regime.values()])),
        "mean_dd": float(np.mean(all_dd)),
        "halt_rate": float(np.mean(all_halt)),
        "mean_fills": float(np.mean(all_fills)),
        "mean_fill_rate": float(np.mean(all_fr)),
        "mean_volume": float(np.mean(all_vol)),
    }
    return per_regime


def main() -> None:
    tapes_by_regime = {
        reg: {s: generate_tape(reg, seed=s, steps=STEPS) for s in VAL_SEEDS}
        for reg in ASSIGNMENT_REGIMES
    }

    base_sc = StrategyConfig.for_variant("E")
    base_inv = InventoryConfig()
    base_res = _eval_config(tapes_by_regime, strategy_cfg=base_sc)
    base_ov = base_res["__overall__"]

    experiments: list[tuple[str, float, float, str, dict[str, dict[str, float]]]] = []

    specs = [
        ("gamma", "StrategyConfig.gamma", base_sc.gamma),
        ("kappa", "StrategyConfig.kappa", base_sc.kappa),
        ("tau", "StrategyConfig.tau", base_sc.tau),
        ("adv_widen_ticks", "StrategyConfig.adv_widen_ticks", base_sc.adv_widen_ticks),
        ("inv_gamma", "InventoryConfig.inv_gamma", base_inv.inv_gamma),
        ("withdraw_threshold", "AdverseSelectionDetector.withdraw_threshold", 0.85),
    ]

    for name, field_path, default_val in specs:
        for mult_label, mult in (("-25%", 0.75), ("+25%", 1.25)):
            pert_val = round(default_val * mult, 6)
            sc = base_sc
            inv = None
            wt = None
            if name in ("gamma", "kappa", "tau", "adv_widen_ticks"):
                sc = replace(base_sc, **{name: pert_val})
            elif name == "inv_gamma":
                inv = replace(base_inv, inv_gamma=pert_val)
            elif name == "withdraw_threshold":
                wt = pert_val
            res = _eval_config(tapes_by_regime, strategy_cfg=sc, inventory_cfg=inv, withdraw_threshold=wt)
            experiments.append((name, default_val, pert_val, mult_label, res))

    out_csv = Path("benchmarks/sensitivity.csv")
    fields = [
        "parameter",
        "perturbation",
        "regime",
        "default_value",
        "perturbed_value",
        "mean_pnl",
        "delta_mean_pnl",
        "mean_max_dd",
        "delta_max_dd",
        "halt_rate",
        "mean_fills",
        "mean_fill_rate",
        "mean_exec_volume",
    ]
    rows_out: list[dict[str, object]] = []
    # Write baseline + all perturbed rows
    for reg in (*ASSIGNMENT_REGIMES, "__overall__"):
        b = base_res[reg]
        rows_out.append({
            "parameter": "BASELINE_E",
            "perturbation": "0%",
            "regime": reg,
            "default_value": "default",
            "perturbed_value": "default",
            "mean_pnl": round(b["mean_pnl"], 4),
            "delta_mean_pnl": 0.0,
            "mean_max_dd": round(b["mean_dd"], 4),
            "delta_max_dd": 0.0,
            "halt_rate": round(b["halt_rate"], 4),
            "mean_fills": round(b["mean_fills"], 2),
            "mean_fill_rate": round(b["mean_fill_rate"], 4),
            "mean_exec_volume": round(b["mean_volume"], 2),
        })

    for name, dval, pval, p_label, res in experiments:
        for reg in (*ASSIGNMENT_REGIMES, "__overall__"):
            r = res[reg]
            b = base_res[reg]
            rows_out.append({
                "parameter": name,
                "perturbation": p_label,
                "regime": reg,
                "default_value": dval,
                "perturbed_value": pval,
                "mean_pnl": round(r["mean_pnl"], 4),
                "delta_mean_pnl": round(r["mean_pnl"] - b["mean_pnl"], 4),
                "mean_max_dd": round(r["mean_dd"], 4),
                "delta_max_dd": round(r["mean_dd"] - b["mean_dd"], 4),
                "halt_rate": round(r["halt_rate"], 4),
                "mean_fills": round(r["mean_fills"], 2),
                "mean_fill_rate": round(r["mean_fill_rate"], 4),
                "mean_exec_volume": round(r["mean_volume"], 2),
            })

    with out_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows_out)

    print("OVERALL BASELINE E (6 assignment regimes, val seeds 100..109):", base_ov)
    for name, dval, pval, p_label, res in experiments:
        ov = res["__overall__"]
        print(
            f"{name:18s} {p_label:4s} ({dval} -> {pval}): "
            f"PnL={ov['mean_pnl']:+.3f} (d={ov['mean_pnl']-base_ov['mean_pnl']:+.3f}), "
            f"DD={ov['mean_dd']:.3f} (d={ov['mean_dd']-base_ov['mean_dd']:+.3f}), "
            f"Halt={ov['halt_rate']*100:.1f}%, Fills={ov['mean_fills']:.1f}, FR={ov['mean_fill_rate']*100:.2f}%"
        )


if __name__ == "__main__":
    main()
