# STEP 5 — Performance & Scalability Report

## 1. Measurement Methodology
- **Environment**: Python `3.11.5`, Windows, single-threaded simulation loop on `mixed_adversarial` (`seed=100`, `latency_ms=20`, Strategy `E`).
- **Distinction of Latencies**:
  - **Measured decision latency (`us`)**: Wall-clock `perf_counter_ns()` around `MarketMakerStrategy.decide()`.
  - **Configured wire latency (`ms`)**: Simulated order/cancel activation delay (`20 ms` default, swept over `0, 50, 100, 150, 250 ms`).

## 2. Bare Scaling Benchmark (No `tracemalloc` Overhead)
| Steps | Total Events | Wall Runtime (s) | Throughput (events/s) | Decision p50 (us) | Decision p95 (us) | Decision p99 (us) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 5,127 | 0.051 | 105,742 | 29.1 | 32.1 | 45.0 |
| 3,000 | 15,080 | 0.150 | 104,988 | 29.2 | 31.6 | 43.0 |
| 6,000 | 30,125 | 0.314 | 103,706 | 29.1 | 32.4 | 49.3 |
| 12,000 | 59,609 | 0.625 | 103,094 | 29.0 | 31.7 | 51.3 |

- **Scaling Verdict**: After replacing linear `_orders` scanning with `_active_order_ids` in `ExecutionEngine`, throughput remains nearly constant (`105.7k` to `103.1k events/s`, `< 2.5%` drop across a `12x` horizon increase), confirming `O(1)` per-step decision and risk-check complexity.

## 3. Peak Memory Scaling (`tracemalloc`)
Measured separately under `tracemalloc` (note: `tracemalloc` adds Python instrumentation overhead, reducing instrumented throughput to `13.8k–15.2k events/s`):
- `1,000 steps` (5,127 events): `0.70 MB` peak
- `3,000 steps` (15,080 events): `2.12 MB` peak
- `6,000 steps` (30,125 events): `4.60 MB` peak
- `12,000 steps` (59,609 events): `9.23 MB` peak
- Memory grows linearly at `~0.77 KB/step` due to retained `timestamps`, `mids`, `equities`, `positions`, and `ExecutionEngine._orders`.

## 4. Full Benchmark Suite Runtimes (3,000 Steps, 10 Held-Out Seeds `1000..1009`)
- `regimes` (8 regimes $\times$ 5 strategies $\times$ 10 seeds = 400 runs): `312.52 s` (includes synthetic tape generation).
- `opponents` (6 opponents $\times$ 5 strategies $\times$ 10 seeds = 300 runs): `183.79 s`.
- `latency` (5 latencies $\times$ 5 strategies $\times$ 10 seeds = 250 runs): `110.37 s`.

## 5. Exact Determinism & Reproducibility Check
Re-running `mixed_adversarial`, `low_vol`, `high_vol`, and `price_shock` (`seed=1000`, `3000 steps`, Strategy `E`) after Step 5 code updates reproduced the exact `net_pnl` values stored in `benchmarks/results.json` to 12 decimal places (`exact=True` on all 4 checks).
