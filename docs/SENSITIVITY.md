# Strategy E Parameter Sensitivity & Robustness Report (`benchmarks/sensitivity.csv`)

- **Evaluation Split**: Validation seeds **`100..109`** only (held-out seeds `1000..1009` strictly untouched).
- **Horizons & Regimes**: 6 assignment market conditions (`stable`, `high_vol`, `low_liq`, `buy_pressure`, `sell_pressure`, `adversarial`), `3,000` steps (`100 ms`/step), `20 ms` wire latency, `0.0` maker / `0.002` taker fee.
- **Methodology**: One-at-a-time `-25%` / `+25%` perturbation around Strategy E defaults without retuning any strategy parameters.

---

## 1. Exact Mapping to Code Configuration Fields
| Requested Parameter | Actual Code Location & Field | Default Value | Status |
| --- | --- | ---: | --- |
| `gamma` | `StrategyConfig.gamma` (`src/strategy/market_maker.py`) | `30.0` | Evaluated `-25% / +25%` |
| `kappa` | `StrategyConfig.kappa` (`src/strategy/market_maker.py`) | `100.0` | Evaluated `-25% / +25%` |
| `tau` | `StrategyConfig.tau` (`src/strategy/market_maker.py`) | `5.0` | Evaluated `-25% / +25%` |
| `adv_widen_ticks` | `StrategyConfig.adv_widen_ticks` (`src/strategy/market_maker.py`) | `4.0` | Evaluated `-25% / +25%` |
| `inv_gamma` | `InventoryConfig.inv_gamma` (`src/inventory/manager.py`) | `0.8` | Evaluated `-25% / +25%` |
| Withdrawal threshold | `AdverseSelectionDetector.withdraw_threshold` (`src/adverse_selection/detector.py`) | `0.85` | Evaluated `-25% / +25%` |
| Spoof churn threshold | Hardcoded literal `1.3` inside `AdverseSelectionDetector.on_book()` (`L194`) | `1.3` | **Not configurable** (reported, not invented) |

---

## 2. Overall Sensitivity Summary Across All 6 Assignment Regimes (`seeds 100..109`)
Baseline `E` (`0%` perturbation): **Mean Net PnL = `+8.109`**, **Mean Max DD = `3.267`**, **Halt Rate = `0.0%`**, **Mean Fills = `148.77`**, **Fill Rate = `5.63%`**, **Mean Exec Vol = `351.14`**.

| Parameter | Perturbation | Default → Perturbed | Mean PnL | Δ Mean PnL | Mean Max DD | Δ Max DD | Halt Rate | Mean Fills | Fill Rate | Mean Exec Vol |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `gamma` | `-25%` | `30.0 → 22.5` | `+9.354` | `+1.245` | `4.046` | `+0.778` | `0.0%` | `215.58` | `8.23%` | `515.61` |
| `gamma` | `+25%` | `30.0 → 37.5` | `+6.128` | `-1.980` | `2.904` | `-0.363` | `0.0%` | `94.32` | `3.58%` | `223.02` |
| `kappa` | `-25%` | `100.0 → 75.0` | `+7.344` | `-0.765` | `2.753` | `-0.515` | `0.0%` | `119.87` | `4.53%` | `279.81` |
| `kappa` | `+25%` | `100.0 → 125.0` | `+9.517` | `+1.408` | `2.931` | `-0.336` | `0.0%` | `165.23` | `6.27%` | `392.09` |
| `tau` | `-25%` | `5.0 → 3.75` | `+9.486` | `+1.377` | `4.109` | `+0.842` | `0.0%` | `218.78` | `8.35%` | `524.89` |
| `tau` | `+25%` | `5.0 → 6.25` | `+5.700` | `-2.408` | `2.690` | `-0.578` | `0.0%` | `90.52` | `3.44%` | `214.57` |
| `adv_widen_ticks` | `-25%` | `4.0 → 3.0` | `+8.730` | `+0.621` | `3.067` | `-0.201` | `0.0%` | `163.22` | `6.20%` | `383.98` |
| `adv_widen_ticks` | `+25%` | `4.0 → 5.0` | `+8.057` | `-0.052` | `2.947` | `-0.320` | `0.0%` | `135.65` | `5.15%` | `320.46` |
| `inv_gamma` | `-25%` | `0.8 → 0.6` | `+9.652` | `+1.543` | `3.336` | `+0.069` | `0.0%` | `138.00` | `5.19%` | `323.09` |
| `inv_gamma` | `+25%` | `0.8 → 1.0` | `+6.540` | `-1.568` | `3.258` | `-0.009` | `0.0%` | `154.92` | `5.92%` | `369.99` |
| `withdraw_threshold` | `-25%` | `0.85 → 0.6375` | `+11.405` | `+3.296` | `2.922` | `-0.345` | `0.0%` | `136.00` | `5.62%` | `316.75` |
| `withdraw_threshold` | `+25%` | `0.85 → 1.0625` | `+5.801` | `-2.308` | `3.418` | `+0.151` | `0.0%` | `151.78` | `5.38%` | `366.93` |

---

## 3. Fragile Parameters & Regime-Specific Behavior

1. **`withdraw_threshold` (`0.85`) — Highest Structural & Directional Fragility**:
   - Because logistic risk lies strictly in `(0, 1)`, perturbing `0.85` by `+25%` (`1.0625 > 1.0`) silently **disables exposed-side quote withdrawal altogether**. Overall mean Net PnL drops `-2.308`, driven by severe degradation in directional `buy_pressure` (`-6.425`, PnL `9.859 → 3.434`) and `sell_pressure` (`-8.115`, PnL `12.722 → 4.607`), with drawdown rising `+0.62` to `+0.89` in those regimes.
   - At `-25%` (`0.6375`), earlier withdrawal boosts directional regimes (`buy_pressure +8.539`, `sell_pressure +11.236`, `adversarial +1.699`) while reducing `low_liq` capture (`-2.917`).
   - *Conclusion*: Strategy E is **mathematically sensitive to `withdraw_threshold` approaching `1.0`**. *(Default `0.85` preserved pending candidate approval.)*

2. **`tau` (`5.0`) and `gamma` (`30.0`) — Coupled Volatility-Spread Sensitivity**:
   - Both enter linearly into `0.5 * gamma * sigma^2 * tau`. Decreasing either by `25%` amplifies fill volume by ~`+45%` (`low_liq` `+8.21 / +8.25`), but nearly doubles `high_vol` losses (`-7.489 → -12.722 / -12.284`) and elevates `high_vol` Max DD from `8.60` to `13.62 / 13.28` (`+58%` drawdown spike).
   - Increasing either by `+25%` cuts `adversarial` drawdown (`7.03 → 4.21 / 4.66`), yet starves benign liquidity capture in `low_liq` (`-13.02 / -11.90`).

3. **`inv_gamma` (`0.8`) — Directional Regime Sensitivity**:
   - Increasing `inv_gamma` by `+25%` (`1.0`) forces faster passive unwinding on inventory accumulated during `sell_pressure` (`-5.862`) and `buy_pressure` (`-2.302`). Lowering to `0.6` improves overall validation PnL (`+1.543`) at slightly higher directional drawdown (`1.24 → 2.01` in `buy_pressure`).

4. **Non-Fragile / Well-Behaved Controls**:
   - **`adv_widen_ticks` (`4.0`)**: Smooth, low sensitivity (`ΔPnL = +0.621 / -0.052`, zero halts across all regimes, monotonic DD reduction `3.067 → 2.947`).
   - **`kappa` (`100.0`)**: Bounded logarithmic impact on baseline spread (`ΔPnL = -0.765 / +1.408`, both perturbations yield lower drawdown than default).
   - Across **all 780 validation simulations**, Halt Rate remained **`0.0%`**, demonstrating invariant risk stability even under aggressive `-25% / +25%` spread tightening.
