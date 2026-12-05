"""Independent benchmark, paired-bootstrap, and UI/documentation consistency tests."""

from __future__ import annotations

import json
from pathlib import Path
import statistics

import numpy as np

from benchmarks.run_benchmarks import paired_bootstrap_comparison

ROOT = Path(__file__).resolve().parents[2]


def test_paired_bootstrap_preserves_regime_seed_pairing_and_matches_results() -> None:
    data = json.loads((ROOT / "benchmarks" / "results.json").read_text(encoding="utf-8"))
    reg = data["regimes"]["results"]
    assert len(reg) == 8

    # Verify all 5 strategies share identical (regime, seed) ordering across 80 held-out runs
    keys_a = [
        (sc, p["seed"])
        for sc, sc_data in reg.items()
        for p in sc_data["A"]["per_seed_pnl"]
    ]
    assert len(keys_a) == 80
    for var in ("B", "C", "D", "E"):
        keys_v = [
            (sc, p["seed"])
            for sc, sc_data in reg.items()
            for p in sc_data[var]["per_seed_pnl"]
        ]
        assert keys_v == keys_a

    # Verify paired bootstrap preserves exact pair alignment and produces deterministic CIs
    boot_ec = paired_bootstrap_comparison(reg, base_var="E", other_var="C", n_resamples=5000, seed=42)
    assert boot_ec["n_pairs"] == 80
    assert round(boot_ec["mean_diff"], 2) == 4.69
    assert boot_ec["ci_95_low"] > 0.0
    assert round(boot_ec["win_rate"] * 100.0, 1) == 76.2

    boot_ea = paired_bootstrap_comparison(reg, base_var="E", other_var="A", n_resamples=5000, seed=42)
    assert round(boot_ea["mean_diff"], 2) == 48.95
    assert boot_ea["ci_95_low"] > 0.0
    assert round(boot_ea["win_rate"] * 100.0, 1) == 63.7


def test_displayed_benchmark_values_and_sharpe_labels_match_results_json() -> None:
    data = json.loads((ROOT / "benchmarks" / "results.json").read_text(encoding="utf-8"))
    reg = data["regimes"]["results"]

    landing_html = (ROOT / "src" / "api" / "static" / "landing.html").read_text(encoding="utf-8")
    console_html = (ROOT / "src" / "api" / "static" / "console.html").read_text(encoding="utf-8")
    submission_md = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
    comparison_md = (ROOT / "benchmarks" / "STRATEGY_COMPARISON.md").read_text(encoding="utf-8")

    # Cross-check exact summary stats computed directly from results.json
    for var in ("A", "B", "C", "D", "E"):
        pnls = [float(p["net_pnl"]) for sc in reg.values() for p in sc[var]["per_seed_pnl"]]
        dds = [float(sc[var]["max_drawdown_mean"]) for sc in reg.values()]
        halts = [float(sc[var]["halt_rate"]) for sc in reg.values()]

        mean_pnl = f"{statistics.mean(pnls):.2f}"
        med_pnl = f"{statistics.median(pnls):.2f}"
        mean_dd = f"{statistics.mean(dds):.2f}"
        halt_pct = f"{statistics.mean(halts) * 100:.1f}%"

        for fig in (mean_pnl, med_pnl, mean_dd, halt_pct):
            assert fig in landing_html, f"Missing {var} figure {fig} in landing.html"
            assert fig in submission_md, f"Missing {var} figure {fig} in SUBMISSION.md"
            assert fig in comparison_md, f"Missing {var} figure {fig} in STRATEGY_COMPARISON.md"

    # Sharpe must be clearly labeled as non-annualized on both / and /console
    assert "non-annualized" in landing_html.lower()
    assert "non-ann" in console_html.lower()

    # Console background cadence must be 5500 ms with ~1.0-1.2 s crossfade
    assert "5500" in console_html
    assert "1.1s" in console_html

    # Landing page animations must inspect prefers-reduced-motion
    assert "prefers-reduced-motion" in landing_html
    assert "motionQuery.matches" in landing_html
