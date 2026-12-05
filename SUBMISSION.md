**Submission Header:** Problem 3 — Adversarial Market-Making Agent  
**Candidate Name:** Nagalingam Gowtham Sai  
**Institution & Roll Identifier:** VIT-AP University | 23BCE9644  
**GitHub Repository Link:** https://github.com/Gowtham-Sai-9644/Adversarial-Market-Making-Agent  
**Target Commit Hash:** `f070d9abd8c4bbe83adf2746cb120d5385900879`

## 1. Problem Definition
Automated market makers provide two-sided limit liquidity to capture bid-ask spreads while managing inventory exposure and **adverse selection** from informed sweepers, volatility jumps, thin books, and spoofing. The objective is a causal, deterministic quoting engine maintaining controlled risk under adversarial flow.

## 2. Solution Approach with Use Case
**Workflow**: (1) Load JSONL replay (`python -m src.cli`) or FastAPI `/console`; (2) select strategy (`A–E`), scenario, seed, steps, and latency; (3) ingest validated `BookUpdate`/`TradeEvent` ticks and estimate causal fair value; (4) apply inventory skew and per-side toxicity/spoof controls; (5) authorize every order atomically through `ExecutionEngine -> RiskEngine`; (6) simulate wire latency, FIFO queues, and adversarial flow; (7) review PnL, inventory, drawdown, fills, and alerts.  
**Strategies**: **A** Fixed 2-tick mid; **B** + inventory skew/sizing; **C** + microprice & Avellaneda-Stoikov EWMA spread; **D** + per-side logistic toxicity widening/withdrawal; **E** + causal `FairValueModel`, spoof attenuation, and soft/hard liquidation.  
**Trade-Off**: Deterministic online math (`~30 us`) avoids ML overfitting/look-ahead risk, sacrificing calm-regime fill rate for tail protection.

## 3. User Interface Design
FastAPI serves a landing page (`/`) and **SIMULATION ONLY** console (`/console`, no live exchange connection) displaying top-5 L2 book bars, mid/fair/quote and equity/inventory canvas charts, reservation price, `AdvRisk`/`Spoof` indicators, halt badges, alerts, fills, benchmarks, and WebSocket replay (`/ws/replay/{run_id}`).

## 4. System Architecture & Technical Approach
Python 3.11.5, FastAPI, Pydantic, NumPy, Pandas, WebSockets, SQLite (`WAL`), and HTML/CSS/JS Canvas API.  
**Pipeline**: `market_data -> orderbook -> pricing -> strategy -> backtesting -> execution -> risk.check_order`.  
- **Analytics & Fair Value**: `MarketState` rejects crossed, non-finite, or out-of-order events; `analyzer` computes BBO, spread, `OBI5`, microprice, CKS `OFI`, and L2–5 `depth_churn`. Causal `FairValueModel` tracks EWMA $\sigma$, $\text{trust}=\text{clip}(1-s_{\text{spoof}},0,1)$, and $\text{fair}=\text{mid}+\text{trust}(\text{micro}-\text{mid})+\frac{\text{sp}}{2}(0.30\tanh\frac{\text{flow}}{10\overline{|q|}}+0.20\tanh\frac{\text{OFI}_e}{3\overline{|\text{OFI}|}}+0.20\cdot\text{trust}\cdot\text{OBI}_5)$.  
- **Quoting & Toxicity**: Reservation $r=\text{fair}-q\max(\gamma_{\text{inv}}\sigma^2 H,\text{floor})$, AS half-spread $\frac{1}{2}(\gamma\sigma^2\tau+\frac{2}{\gamma}\ln(1+\gamma/\kappa))$, and 6-feature per-side logistic toxicity scoring (**zero ML models**).  
- **Data Structures**: `threading.RLock`, `dict[str, Order]`, `_active_order_ids` (`set`, $O(1)$ active exposure), `_seen_fill_ids`, and heapq latency scheduling.

## 5. Invariants, Concurrency & Edge Conditions
`MarketMakerStrategy` holds zero handle to `RiskEngine`. Atomic gates enforce `max_long=max_short=30`, `max_order_size=10`, `max_notional=4000`, `300 bps` band, `stale_ms=1000`, daily loss `150`, drawdown `200`, worst-case exposure, cumulative `reduce_only` bounds, `fill_id` idempotency, post-only `0.01` clamping, NaN/stale rejection, and chunked halt flattening. Pre-ack fills succeed while post-confirmed-cancel fills fail (`unknown_or_terminal`). Verified across `81` tests including Hypothesis stateful properties (`test_properties.py`), 8-thread shared-engine `Barrier` tests, and adversarial suites.

## 6. Empirical Benchmarks & Performance Metrics
Synthetic held-out evaluation (`Python 3.11.5`, `seeds 1000..1009`, `3,000` steps at `100 ms`/step, `20 ms` simulated wire latency, `0.0` maker / `0.002` taker fee, `80` runs/strategy across 8 regimes):
- **A**: Mean `-45.94`, Median `-25.62`, Std `67.95`, MaxDD `61.49`, Halt `22.5%`, AdvSel `20.12`
- **B**: Mean `-24.14`, Median `-23.48`, Std `27.47`, MaxDD `26.42`, Halt `0.0%`
- **C**: Mean `-1.68`, Median `-8.56`, Std `18.28`, MaxDD `7.91`, Fill `6.49%`, AdvSel `3.98`
- **D**: Mean `1.19`, Median `-0.38`, Std `10.00`, MaxDD `3.96`, Fill `3.62%`, AdvSel `1.10`
- **E**: Mean **`3.01`**, Median **`-0.10`**, Std `10.74`, MaxDD **`3.61`**, Fill `3.83%`, AdvSel `0.55`, Halt `0.0%`, non-annualized `sharpe_100` `0.102`. Paired `(regime, seed)` bootstrap `E vs C`: `+4.69` (`95% CI [+1.94, +7.34]`, `76.2%` wins); `E vs 0`: `[+0.73, +5.43]` (`n=80`), `[+2.06, +4.00]` (`n=10` seed-clustered).  
Mapping the assignment's 6 named regimes showed `sell_pressure` was missing from `results.json` (`E=+11.86` vs `A=-150.51`, `100%` halts in `assignment_regimes.json`).  
CLI runs in `0.79 s`; simulator achieves `103k–105k ev/s`, `29.2 us` p50 / `31.6–32.4 us` p95 local decision latency, and `9.23 MB` peak RAM (12k steps).  
**Caveat**: Results are synthetic, **not live results**; E is **not consistently profitable** (median `-0.10`; red-team `ProbingAdversary` yields `-0.48` to `-2.43`).

## 7. Trade-Off Analysis & Scalability Limits
`100 ms` tape granularity makes `<100 ms` wire delays (`0/50 ms`) identical (`-2.12` on `mixed_adversarial`), distinct from `~30 us` compute latency. Widening cuts drawdown `54%` vs C at `3.83%` fill rate; `withdraw_threshold=0.85` is fragile (+25% disables withdrawal). Abstract adapters await official Yubi protocols. FastAPI offloads CPU runs to threadpools alongside single-writer SQLite WAL. At **10× scale**, unbounded `_orders`/`_seen_fill_ids` retention (`~0.77 KB/step`) and global `RLock` require proposed future terminal-order archival, Cython/Rust LOB kernels, worker queues, and Postgres storage.

## 8. AI Assistance Audit Log (Mandatory)
Used **Google Antigravity (Gemini)**, **Claude**, and **ChatGPT** for architecture, coding, auditing, docs, and AI backgrounds. Genuine fixed bugs:
1. `RiskEngine.check_order` checked single-order `reduce_only` size and `ExecutionEngine.apply_fill` lacked runtime reduce-only bounds (`test_audit_cumulative_reduce_only_cannot_flip_position`, Hypothesis `test_property_counterexample_reduce_only_vs_regular_same_side_fill_order`); fixed cumulative checks and `apply_fill` capping.
2. `NaN` in `modify()` gave `max(0, NaN)==0.0` (false `FILLED`), plus `FairValueModel`/`detector` `NaN` propagation (`test_audit_nan_inf_non_positive_fills_and_modify_guards`); added finite guards.
3. Sub-tick books crossed post-only bids (`test_audit_sub_tick_book_cannot_emit_crossed_post_only_bid`); added `bid_feasible` clamping.
4. Chunked halt flattening skipped `|pos| < 1` (`test_audit_chunked_emergency_flatten_above_max_order_size`, `test_step5_fractional_position_flattened_on_halt`); fixed `>1e-9` guard.
