# Independent Statistical Validation (`benchmarks/results.json`)

## 1. Independent Verification of Held-Out Strategy E Statistics
Evaluated across **8 synthetic market regimes × 10 held-out seeds (`1000..1009`) = 80 paired runs/strategy** (`3,000` steps at `100 ms`/step, `20 ms` wire latency, `0.0` maker fee, `0.002`/unit taker fee, no parameter tuning on held-out seeds):

| Metric | Value Verified in `results.json` | Prior Reported Value | Match |
| --- | ---: | ---: | --- |
| Mean Net PnL (`n = 80`) | **`+3.0105`** | `+3.01` | Exact |
| Median Net PnL (`n = 80`) | **`-0.1000`** | `-0.10` | Exact |
| Sample Std Dev (`ddof = 1`, `n = 80`) | **`10.7413`** | `10.74` | Exact |
| Mean Maximum Drawdown (`n = 80`) | **`3.6076`** | `3.61` | Exact |
| Trading Halt Rate | **`0.00%`** (`0/80`) | `0%` | Exact |
| Mean Fill Rate (`n = 8` regime means) | **`3.8292%`** | `~3.83%` | Exact |
| **Non-Annualized** Sharpe (`sharpe_100`) | **`+0.1022`** | `~0.10` | Exact |

> **Explicit Metric Definition**: `sharpe_100` is the mean divided by sample standard deviation of PnL over non-overlapping **100-update equity buckets** (`10` seconds of simulated time per bucket). It is **intentionally NON-ANNUALIZED** because synthetic 100 ms steps lack market calendar/overnight trading session assumptions.

---

## 2. Strategy E versus Zero — 95% Bootstrap Confidence Intervals
Because `n = 80` `(regime, seed)` cells share regime structure across the 8 fixed regimes and 10 independent RNG seeds, we compute **three** complementary `95%` bootstrap intervals (`seed=42`, `10,000` resamples):

| Bootstrap Methodology | Experimental Units Resampled | Sample Mean | 95% Bootstrap CI | Interpretation |
| --- | --- | ---: | --- | --- |
| **1. Seed-Cluster Block Bootstrap** *(primary independent-unit view)* | `n = 10` independent RNG seeds (`1000..1009`), each averaged over all 8 regimes | `+3.01` | **`[+2.06, +4.00]`** | `10/10` held-out seeds are positive (range `+1.02` to `+5.56`) |
| **2. Regime-Stratified Bootstrap** | `10` seeds resampled with replacement *within* each of the 8 fixed regimes | `+3.01` | **`[+2.14, +3.93]`** | Preserves exact `8`-regime experimental design weights |
| **3. Unstratified Run-Level Bootstrap** | `n = 80` individual `(regime, seed)` runs resampled IID | `+3.01` | **`[+0.73, +5.43]`** | Treats regime+seed cells as IID (`10.74` std dev widens CI) |

---

## 3. Paired Bootstrap Intervals: Strategy E vs. Variants A–D
Using `paired_bootstrap_comparison()` (`benchmarks/run_benchmarks.py`, `n = 80` exact matching `(regime, seed)` pairs, `5,000` resamples, `seed = 42`):

| Comparison | Mean Net PnL Diff | 95% Paired Bootstrap CI | Paired Win Rate (`E > X`) |
| --- | ---: | --- | ---: |
| **E vs A** (Fixed Mid Baseline) | `+48.95` | `[+33.91, +63.92]` | `63.7%` |
| **E vs B** (Inventory-Aware) | `+27.15` | `[+22.32, +32.52]` | `90.0%` |
| **E vs C** (Avellaneda-Stoikov) | **`+4.69`** | **`[+1.94, +7.34]`** | **`76.2%`** |
| **E vs D** (Per-Side Toxicity Defense) | `+1.82` | `[+0.98, +2.70]` | `62.5%` |

*(Distinction: Section 2 intervals test whether Strategy E's cross-regime mean Net PnL differs from zero under this synthetic benchmark weights; Section 3 paired intervals isolate Strategy E's incremental algorithmic margin over simpler baselines `A–D` on identical market paths.)*

---

## 4. Honest Conclusion & Distributional Caveats
1. **Risk-Adjusted Improvement Is Strongly Supported**: Strategy E significantly improves mean Net PnL over baselines `A–D` (`95%` paired CIs strictly above `0`) while reducing mean Max Drawdown by **54%** vs `C` (`3.61` vs `7.91`) and achieving **0.0%** risk halts (`22.5%` for `A`).
2. **Do Not Describe Strategy E as "Consistently Profitable"**:
   - The per-run **median** Net PnL across the 80 held-out runs is slightly negative (**`-0.10`**). Positive cross-regime mean PnL (`+3.01`) relies on wide-spread capture in `liquidity_drought` (`+25.16`), `high_ofi` (`+11.10`), and `trending` (`+2.64`), while `price_shock` (`-8.06`), `high_vol` (`-4.34`), `mixed_adversarial` (`-2.12`), `mean_reverting` (`-0.22`), and `low_vol` (`-0.08`) are negative on average.
   - Under closed-loop `ProbingAdversary` stress (`benchmarks/red_team.json`), all five strategies (`A–E`) incur negative mean PnL (`E = -0.48` to `-2.43`).
   - Defensive widening cuts adverse-selection cost (`0.55` vs `3.98` for `C` and `20.12` for `A`), at the explicit cost of reduced fill rate (`3.83%` vs `6.49%` for `C`), causing `E` to underperform `C` in calm/wide liquidity capture (`25.16` vs `43.80` in `liquidity_drought`).
3. **External Generalization**: All statistical evidence strictly characterizes these discrete synthetic `100 ms` regimes and opponents; live exchange performance depends on real queue dynamics, tick structure, fee rebates, and counterparty toxicity.
