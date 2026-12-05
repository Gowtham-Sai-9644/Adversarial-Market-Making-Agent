# Strategy Comparison Report (Generated from `results.json`)

- **Split / Seeds**: `test` (1000..1009, n=10)
- **Steps per run**: 3000 (100 ms/step)
- **Identical Environment**: Initial equity `0.0`, maker fee `0.0`, taker fee `0.002/unit`, configured latency `20 ms`, risk limits `max_long=30`, `max_short=30`, `max_order_size=10`, `max_daily_loss=150`, `max_drawdown=200`.

## Strategy Definitions (Verified Against `StrategyConfig.for_variant`)
- **A**: Fixed-spread baseline (2 ticks around mid, no inventory skew/scaling).
- **B**: Inventory-aware (A + reservation skew & inventory size scaling).
- **C**: Volatility-aware (B + microprice + Avellaneda-Stoikov volatility spread).
- **D**: Adverse-selection-aware (C + per-side logistic toxicity widen/withdraw).
- **E**: Integrated final strategy (D + full causal fair value, spoof-trust, soft/hard liquidation).

## Cross-Regime Summary (Mean Across All 8 Regimes x 10 Seeds = 80 Runs/Strategy)

| Strategy | Mean Net PnL | Median Net PnL | Std Dev | Best Run | Worst Run | Mean Sharpe (100-upd) | Mean Max DD | Mean Fees | Halt Rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **A** | -45.94 | -25.62 | 67.95 | 88.15 | -151.21 | -0.244 | 61.49 | 0.01 | 22.5% |
| **B** | -24.14 | -23.48 | 27.47 | 17.38 | -92.44 | -1.130 | 26.42 | 0.00 | 0.0% |
| **C** | -1.68 | -8.56 | 18.28 | 51.60 | -21.36 | -0.168 | 7.91 | 0.00 | 0.0% |
| **D** | 1.19 | -0.38 | 10.00 | 27.90 | -18.12 | 0.066 | 3.96 | 0.00 | 0.0% |
| **E** | 3.01 | -0.10 | 10.74 | 31.44 | -14.95 | 0.102 | 3.61 | 0.00 | 0.0% |

## Latency Sweep on `mixed_adversarial` (Mean Net PnL)

| Latency | A | B | C | D | E |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0ms | -44.32 | -36.55 | -10.45 | -3.64 | -2.12 |
| 50ms | -44.32 | -36.55 | -10.45 | -3.64 | -2.12 |
| 100ms | -83.96 | -64.76 | -22.68 | -6.90 | -5.38 |
| 150ms | -79.08 | -65.82 | -33.27 | -11.99 | -8.35 |
| 250ms | -90.02 | -67.35 | -39.51 | -11.52 | -11.30 |
