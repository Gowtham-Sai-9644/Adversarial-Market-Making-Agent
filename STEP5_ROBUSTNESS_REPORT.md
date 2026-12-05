# STEP 5 — Robustness & Statistical Validation Report

## 1. Held-Out Benchmark Summary (`seeds 1000..1009`, 8 Regimes $\times$ 10 Seeds = 80 Runs/Strategy)
All held-out results were evaluated without tuning any strategy parameters on test seeds `1000..1009`.

| Strategy | Mean PnL | Median PnL | Std Dev | Min / Max PnL | Mean Max DD | Halt Rate | Fill Rate | Mean Fills | Adv Sel Cost | Avg Inv | Max Abs Inv |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **A** | -45.94 | -25.62 | 67.95 | -151.21 / 88.15 | 61.49 | 22.5% | 23.68% | 627.0 | 20.12 | -1.42 | 27.20 |
| **B** | -24.14 | -23.48 | 27.47 | -92.44 / 17.38 | 26.42 | 0.0% | 26.31% | 799.2 | 10.74 | -0.18 | 8.08 |
| **C** | -1.68 | -8.56 | 18.28 | -21.36 / 51.60 | 7.91 | 0.0% | 6.49% | 185.5 | 3.98 | -0.09 | 7.21 |
| **D** | 1.19 | -0.38 | 10.00 | -18.12 / 27.90 | 3.96 | 0.0% | 3.62% | 74.4 | 1.10 | 0.12 | 6.11 |
| **E** | **3.01** | **-0.10** | 10.74 | -14.95 / 31.44 | **3.61** | 0.0% | 3.83% | 78.9 | **0.55** | 0.17 | 6.19 |

## 2. Paired Bootstrap Confidence Intervals ($n = 80$ Paired Runs, 5,000 Resamples)
- **E vs A**: Mean diff `+48.95`, 95% CI `[+33.91, +63.92]`, E wins `63.7%` of paired runs.
- **E vs B**: Mean diff `+27.15`, 95% CI `[+22.32, +32.52]`, E wins `90.0%` of paired runs.
- **E vs C**: Mean diff `+4.69`, 95% CI `[+1.94, +7.34]`, E wins `76.2%` of paired runs.
- **E vs D**: Mean diff `+1.82`, 95% CI `[+0.98, +2.70]`, E wins `62.5%` of paired runs.

## 3. Sensitivity Analysis on Development Seeds (`100..104`, `mixed_adversarial`, 1,500 Steps)
| Configuration | Mean Net PnL | Mean Max DD | Mean Fills |
| --- | ---: | ---: | ---: |
| Baseline `E` (`gamma=30, base_size=5, max_long=30`) | -1.91 | 2.75 | 8.8 |
| Low risk aversion (`gamma=10`) | -4.11 | 5.14 | 47.2 |
| High risk aversion (`gamma=60`) | 0.05 | 4.15 | 3.6 |
| Tight inventory cap (`max_long/short=15`) | -1.91 | 2.75 | 8.8 |
| Wider floor (`min_half_ticks=2`) | -2.03 | 3.01 | 9.6 |
| Larger quote size (`base_size=8`) | -2.48 | 5.36 | 20.8 |

- Tightening `max_long/short` from `30` to `15` leaves `E` unchanged because `E`'s inventory skew and soft/hard liquidation already keep max inventory well below `15` in `mixed_adversarial`.
- Lowering `gamma` to `10` increases fills (`8.8 -> 47.2`) at the cost of nearly doubled drawdown (`2.75 -> 5.14`) and worse adverse selection (`-1.91 -> -4.11`).

## 4. Honest Statistical Interpretation & Inactivity Check
1. **Is Strategy E consistently profitable across all regimes?** **No.** While cross-regime mean Net PnL is `+3.01` and E has positive seed-averaged PnL on `10/10` held-out seeds, the per-run **median** across all 80 runs is `-0.10`. Positive mean PnL is concentrated in `liquidity_drought` (`+25.16`), `high_ofi` (`+11.10`), and `trending` (`+2.64`), while `price_shock` (`-8.06`), `high_vol` (`-4.34`), and `mixed_adversarial` (`-2.12`) remain negative on average.
2. **Does lower drawdown come from complete inactivity?** **Partially selective quoting, not shutdown.** Strategy E averages `78.9` fills per 3,000-step run (slightly *higher* than D's `74.4`, and `466.2` fills in `liquidity_drought`), while cutting adverse-selection cost from `20.12` (A) and `3.98` (C) down to `0.55`. However, in calm `low_vol` (`-0.08` vs A `0.55`), `mean_reverting` (`-0.22` vs A `4.04`), and `liquidity_drought` (`25.16` vs C `43.80`), E's defensive widening sacrifices benign spread volume.
3. **Adversarial & Spoof Resilience**: Against `opp_spoof`, E cuts mean loss to `-3.34` (vs A `-85.26`, C `-8.84`); against `opp_informed`, E/D cut drawdown to `3.51`/`3.25` (vs A `54.50`, B `52.70`).
4. **Statistical Evidence vs Hypotheses**: Paired bootstrap CIs confirm E's risk-adjusted improvement over A–D on this synthetic 8-regime suite; generalization to unseen live exchange order flow remains an open hypothesis until tested against the official tournament feed.
