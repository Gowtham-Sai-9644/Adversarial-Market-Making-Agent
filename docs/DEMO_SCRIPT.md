# Three-Minute Live Evaluation Demo Script

**Total Runtime**: ~3 minutes | **Endpoints**: `http://127.0.0.1:8000/` (Landing Page) & `http://127.0.0.1:8000/console` (Trading Console)

---

### 0:00 – 0:45 | Landing Page & Problem Framing (`/`)
- **Open** `/` (`Landing Page`) showcasing the `ADVERSARIAL ORDER-BOOK ENGINE` widget.
- **Click** `MIXED` → `SPOOF` → `SWEEP` buttons inside the hero visualizer to illustrate the core trade-off: uninformed spread capture vs. asymmetric flow sweeps and L2 depth spoofing.
- **Scroll briefly** to the `#strategies` (A–E progression) and `#benchmarks` sections, pointing out:
  - Variants `A–E` evaluate identical `seeds 1000..1009` across 8 regimes (80 runs/strategy).
  - Strategy `E` achieves **`+3.01` Mean Net PnL** (paired diff vs `C`: `+4.69`, `95% CI [+1.94, +7.34]`, `76.2%` win rate), **`3.61` Mean Max DD** (`-54%` vs `C`), and **`0.0%` Risk Halts** (`22.5%` on baseline `A`).
- **Click** `"Launch Trading Console →"` to enter `/console`.

---

### 0:45 – 1:45 | Console Controls & Baseline Risk Failure (`Strategy A` on `trending`)
- Point out the **`SIMULATION ONLY — NOT CONNECTED TO LIVE YUBI EXCHANGE`** banner and the non-overlapping left icon rail (`Home` `/` + `Dashboard` drawer toggle).
- Set controls:
  - **Regime / Scenario**: `trending`
  - **Strategy (A–E)**: `A — Fixed Mid Baseline`
  - **Seed**: `1000` | **Steps**: `1000` (or `3000`) | **Latency**: `20 ms`
- Click **Run & replay** (`POST /api/run` + `WS /ws/replay/{run_id}`).
- Point out:
  1. `Strategy A` ignores inventory (`q` drifts rapidly under `+0.003`/step trend + momentum sweeps).
  2. When daily loss hits `>= 150.0`, **`RISK_HALT`** triggers in Adversarial & Risk Alerts, status flips to `HALTED`, quotes withdraw (`WITHDRAWN / WITHDRAWN`), and chunked reduce-only emergency flattening liquidates position (`<= 10` lots per IOC slice) so `|pos|` returns to `0`.

---

### 1:45 – 2:35 | Adaptive Defense & Spoof Attenuation (`Strategy E` on `mixed_adversarial`)
- Open the left Dashboard icon (`#toggleSidebarBtn`) to switch cleanly to **Strategy `E`** (via Quick Strategy pills or dropdown) and select **Regime / Scenario**: `mixed_adversarial` (`seed=1000`, `steps=1000`, `latency=20`).
- Click **Run & replay** and point to:
  1. **Mid Price, Fair Value & Quotes Chart**: Blue mid-price, white causal Fair Value (`FairValueModel`), green bid & red ask Avellaneda-Stoikov quotes adapting dynamically.
  2. **Vol / Flow / Toxicity KPI**: `AdvRisk(B/A)` asymmetry + `Spoof` score triggering `SPOOF_ALERT` (attenuating microprice/OBI trust) and `TOXIC_WITHDRAW` (withdrawing only the threatened side rather than shutting down blindly).
  3. **Execution, Risk & Decomposition Grid**: Show **Non-Annualized `Sharpe (100-upd, non-ann.)`**, `Max Abs Inventory <= 30`, `Decision Lat p95` (~`30–35 us`), and exact accounting reconciliation (`equity == cash + pos * mid == realized + unrealized - fees`).

---

### 2:35 – 3:00 | Honest Limitations & Production Integration Close
Explicitly disclose to evaluators:
1. **Profitability Caveat**: Across 80 held-out runs, `E`'s **median PnL is `-0.10`** (`Mean +3.01`), `E` trades off passive fill rate (`3.83%` vs `6.49%` for `C`) in calm regimes, and adaptive `ProbingAdversary` (`benchmarks/red_team.json`) loses `-0.48` to `-2.43` under `withdrawal_exploit`.
2. **Latency Model Caveat**: Synthetic books step every `100 ms` (`trades` at `+99 ms`), so sub-`100 ms` delays (`0 ms`, `50 ms`) yield identical fills (`-2.12` on `mixed_adversarial`).
3. **Tournament Readiness**: Built behind abstract `MarketFeedAdapter` and `VenueExecutionAdapter` protocols; ready to wire to official Yubi feed endpoints without altering strategy or risk invariants (`81+` pytest checks passing).
