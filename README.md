# Adversarial Market-Making Agent

**Deterministic Quantitative Quoting & Adversarial Microstructure Defense Platform (`SIMULATION ONLY`)**

> Yubi Engineering Campus Challenge — Problem 3: Adversarial Market-Making Agent  
> Built by **Nagalingam Gowtham Sai** (VIT-AP University | `23BCE9644`)

---

## Product Overview

The **Adversarial Market-Making Agent** is a deterministic, low-latency continuous double-auction limit order book (LOB) simulator, quantitative quoting engine, and real-time trading cockpit designed to withstand toxic order flow, order-book spoofing, inventory traps, latency races, and structural liquidity shocks.

By combining **Kalman-smoothed microprice fair-value estimation**, **Avellaneda-Stoikov inventory reservation & spread optimization**, **multi-signal toxicity & spoof detection**, **hard risk circuit breakers**, and an interactive **FastAPI + WebSocket L2 Replay Console**, the platform protects maker inventory while maintaining disciplined two-sided liquidity across adversarial synthetic market regimes.

> **Simulation Notice**: Every benchmark, telemetry readout, order-book stream, and dashboard replay in this repository runs inside a self-contained deterministic Python simulation. It makes **no claim of live Yubi exchange connectivity** and **no unverified claim of live-market profitability**.

---

## Key Features

### Quantitative Quoting & Defense Modules
- **Microprice Fair-Value Estimator (`Kalman + EMA`)**: Combines L1 imbalance-weighted microprice with Kalman smoothing and fast-EMA jump gating to track latent fair value without overreacting to fleeting top-of-book flicker.
- **Inventory Management (`Avellaneda-Stoikov`)**: Computes dynamic reservation price skew and volatility-scaled optimal half-spreads across linear, quadratic, and time-sensitive inventory aversion profiles (`Strategy A–E`).
- **Toxicity & Informed Flow Defense**: Detects signed order-flow imbalance (OFI), rolling fill toxicity (`P_mid` drift post-fill), and trade-sign autocorrelation to widen spreads, bias away from toxic sides, or skew asymmetrically.
- **Spoof & Ghost-Liquidity Filtering**: Monitors abnormal order-to-trade cancel-to-fill surges and rapid deep-book cancel flicker to ignore manipulative walls before quoting.
- **Hard Pre-Trade Risk & Kill Switch**: Enforces per-order sanity checks, hard inventory caps (`±20`), rolling drawdown halts (`drawdown >= 15.0` or `equity <= -25.0`), and reduce-only unwinding with runtime sign-flip protection.
- **Ablated Strategy Suite (`A–E`)**: Evaluates Naive Mid (`A`), Naive + Risk (`B`), Linear Skew (`C`), Volatility/AS (`D`), and Full Adversarial Defense (`E`) side by side under identical seeds and latency.

### Interactive Terminal & Replay Cockpit
- **2-Route Web Application**: High-contrast **Landing Showcase (`/`)** and dedicated **Trading Console (`/console`)** served directly by FastAPI with zero build step.
- **Live L2 Order-Book & Telemetry**: Depth-of-market bars, real-time equity/PnL, inventory exposure, toxicity state, spread decomposition, and strategy comparison strip streamed over WebSockets.
- **Responsive Glassmorphic UI**: Custom dark-mode layout with desktop 3-pane cockpit, mobile responsive drawers (`390px`), and non-blocking concurrent SQLite (`WAL` + `RLock`) replay isolation.

---

## Product Screenshots

### 1. Landing Page Hero & Order-Book Showcase (`/`)
Interactive landing view with dynamic Adversarial Order-Book Engine preview, regime overview, and one-click launch into the replay console.

![Landing Hero & Order-Book Engine](docs/screenshots/landing_hero.png)

### 2. Live Trading Console — `mixed_adversarial` Strategy E Replay (`/console`)
Desktop 3-pane cockpit streaming real-time L2 depth bars, reservation skew, equity & inventory charts, and execution diagnostics.

![Desktop Trading Console Live Replay](docs/screenshots/console_live_replay.png)

### 3. Glassmorphic Cockpit & Telemetry Workspace (`/console`)
Translucent card hierarchy with blurred backdrop aesthetics and synchronized event/telemetry inspection.

![Glassmorphic Trading Console UI](docs/screenshots/console_glass_ui.png)

### 4. Mobile Responsive Console (`390x844`)
Adaptive single-column layout preserving live L2 quotes, equity telemetry, and playback controls on mobile viewports.

![Mobile Responsive Console View](docs/screenshots/console_mobile.png)

---

## System Architecture

```mermaid
flowchart LR
    SIM["Synthetic Market & Adversary Engine<br/>(Regimes, Noise, Informed, Spoofer, Latency Arb)"] -->|L2 Snapshots + Latency Delay| STRAT["Strategy Pipeline A–E<br/>(Fair Value, Avellaneda-Stoikov, Toxicity, Spoof Filter)"]
    STRAT -->|Desired Bid / Ask Quotes| RISK["Hard Risk & Kill-Switch Gate<br/>(Cap Checks, Drawdown Halt, Reduce-Only Unwind)"]
    RISK -->|Validated Orders| EXEC["Execution Engine & Price-Time LOB<br/>(Deterministic Matching, Accounting Invariants)"]
    EXEC -->|Fills & Realized/Unrealized PnL| SIM
    EXEC -->|JSONL Replay Stream| API["FastAPI + WebSocket Server<br/>(SQLite WAL + RLock RunStore)"]
    API -->|Live Telemetry & Controls| UI["Web Cockpit<br/>(Landing Showcase / + Console /console)"]
```

For module-level internals, class relationships, and latency pipeline details, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Technology Stack

| Layer | Technologies |
| :--- | :--- |
| **Core Engine** | Python 3.11, NumPy, deterministic `PCG64` seeded simulation, price-time priority LOB |
| **Quantitative Strategy** | Kalman / EMA fair-value filter, Avellaneda-Stoikov inventory skew, OFI & post-fill toxicity, cancel-to-fill spoof detector |
| **API & Streaming** | FastAPI, Uvicorn, Pydantic, WebSockets, SQLite (`WAL` mode + `threading.RLock`) |
| **Frontend Cockpit** | Vanilla HTML5 / CSS3 / ES6 Modules, Canvas charts, interactive L2 depth visualizer |
| **Verification & CI** | Pytest (81 tests), Hypothesis stateful property fuzzing, thread-barrier concurrency tests, GitHub Actions CI, Docker |

---

## Synthetic Regimes & Benchmark Coverage

### Eight Internal Held-Out Evaluation Regimes
The held-out suite (`seeds 1000–1009`, `3,000` steps, `20 ms` simulated latency, `80` runs per strategy) stress-tests strategies **A–E** across:

| Regime / Adversary Focus | Primary Microstructure Stress |
| :--- | :--- |
| `calm_balanced` | Symmetric mean-reverting order flow; baseline spread capture vs inventory drift |
| `volatile_trending` | High volatility + persistent directional fair-value drift |
| `informed_flow` | Persistent toxic takers exploiting stale resting quotes |
| `spoofing` | High-cancel fake top/near-book depth distorting naive imbalance signals |
| `liquidity_crunch` | Abrupt spread widening, thin book depth, and execution slippage |
| `inventory_trap` | Sustained one-sided flow designed to push maker inventory into forced unwinds |
| `latency_race` | Stale-quote sniping on rapid fair-value jumps under communication delay |
| `mixed_adversarial` | Combined informed flow, spoofing, latency snipers, and jump shocks |

### Cross-Regime Summary (Held-Out Seeds `1000–1009`, 80 Runs/Strategy)

| Strategy | Mean PnL | Median PnL | Std Dev | Max Drawdown | Halt Rate | Fill Rate | AdvSel Proxy | Non-Annualized Sharpe/100 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **A** (Naive Mid) | `-45.94` | `-25.62` | `67.95` | `61.49` | `22.5%` | — | `20.12` | — |
| **B** (Naive + Risk) | `-24.14` | `-23.48` | `27.47` | `26.42` | `0.0%` | — | `10.74` | — |
| **C** (Linear Skew) | `-1.68` | `-8.56` | `18.28` | `7.91` | `0.0%` | `6.49%` | `3.98` | — |
| **D** (Volatility / AS) | `+1.19` | `-0.38` | `10.00` | `3.96` | `0.0%` | `3.62%` | `1.10` | — |
| **E** (Full Adversarial) | **`+3.01`** | **`-0.10`** | `10.74` | **`3.61`** | **`0.0%`** | `3.83%` | **`0.55`** | **`+0.102`** |

- **Paired & Bootstrap Evidence**: Strategy **E vs C** delivers `+4.69` paired PnL improvement (`95% CI [+1.94, +7.34]`, `76.2%` win rate). **E vs 0** `95%` bootstrap CIs are `[+0.73, +5.43]` (unstratified `n=80`), `[+2.14, +3.93]` (regime-stratified), and `[+2.06, +4.00]` (seed-clustered `n=10`).
- **Honest Reading**: Median held-out PnL for Strategy **E** is `-0.10` (slightly negative in median and negative in calm low-edge flow where spread width reduces fills). E's engineering edge lies in **drawdown suppression (`61.49 -> 3.61`), zero halts (`22.5% -> 0.0%`), and 97% lower adverse-selection cost (`20.12 -> 0.55`)**, rather than claiming guaranteed positive PnL in every single regime.
- **Exact 6 Assignment Regimes (`benchmarks/assignment_regimes.csv`)**: Also separately benchmarked across `normal`, `high_volatility`, `trend`, `spoofing`, `sell_pressure`, and `liquidity_shock` on seeds `1000–1009`, where Strategy **E** leads on `sell_pressure` (`+11.86` mean PnL vs `100%` halts on Strategy A) and maintains `0.0%` halts across all 6 regimes.

---

## Engineering & Runtime Highlights

- **Deterministic Reproducibility**: Exact bitwise-reproducible runs given seed and configuration across CLI, benchmark harness, and API replay.
- **High Single-Thread Throughput**: `103k–105k events/s`, `29.0–29.2 us` p50 (`31.6–32.4 us` p95) decision latency, `9.23 MB` peak RAM at `12,000` steps (`0.79 s` CLI execution).
- **Property-Based & Concurrency Verified**: `81` automated tests including Hypothesis stateful `ExecutionEngineStateMachine` invariant checks and multi-thread barrier concurrency stress tests (`tests/invariants/test_properties.py`, `tests/integration/test_api.py`).
- **Adversarial & Robustness Audits**: Independent public-info-only `ProbingAdversary` red-team test (`docs/RED_TEAM.md`) and `-25% / +25%` validation-seed sensitivity sweep (`docs/SENSITIVITY.md`).

---

## Quick Start

### 1. Local Python Setup & Verification
```bash
git clone https://github.com/Gowtham-Sai-9644/Adversarial-Market-Making-Agent.git
cd Adversarial-Market-Making-Agent

python -m pip install -r requirements.txt
python -m pytest -q
python -m src.cli
```

### 2. Launch the Interactive Web Cockpit
```bash
python -m uvicorn src.api.app:app --host 127.0.0.1 --port 8000
```
- **Landing Showcase**: `http://127.0.0.1:8000/`
- **Trading Console**: `http://127.0.0.1:8000/console`
- **API Endpoints**: `GET /api/benchmarks`, `GET /api/runs`, `POST /api/runs`, `GET /api/runs/{run_id}`, `WS /ws/runs/{run_id}`

### 3. Docker Container
```bash
docker build -t adversarial-mm-agent .
docker run -p 8000:8000 adversarial-mm-agent
```

---

## Evidence & Documentation Index

- **Challenge Submission**: [SUBMISSION.md](SUBMISSION.md)
- **Architecture Deep Dive**: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Benchmark Reports**: [benchmarks/STRATEGY_COMPARISON.md](benchmarks/STRATEGY_COMPARISON.md) · [benchmarks/REGIME_REPORT.md](benchmarks/REGIME_REPORT.md) · [benchmarks/LATENCY_REPORT.md](benchmarks/LATENCY_REPORT.md)
- **Statistical & Robustness Validation**: [docs/STATISTICAL_VALIDATION.md](docs/STATISTICAL_VALIDATION.md) · [docs/RED_TEAM.md](docs/RED_TEAM.md) · [docs/SENSITIVITY.md](docs/SENSITIVITY.md)
- **Technical Defense & Checklist**: [docs/DEFENSE_QA.md](docs/DEFENSE_QA.md) · [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) · [FINAL_CHECKLIST.md](FINAL_CHECKLIST.md)
