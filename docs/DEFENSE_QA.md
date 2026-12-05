# Technical Defense Q&A (30 Questions)

1. **What is market making?**  
   Continuously quoting resting buy (bid) and sell (ask) limit orders around estimated fair value to provide immediacy to incoming takers while managing inventory and adverse-selection risk.

2. **How does the bid-ask spread generate revenue?**  
   Buyers lift our ask above mid-price and sellers hit our bid below mid-price; each round-trip earns $q \cdot (\text{ask} - \text{bid}) - \text{fees}$ if mid-price does not move adversely faster than the spread earned.

3. **What is adverse selection?**  
   Systematic post-fill loss incurred when better-informed or directional counterparties sweep our resting quotes right before price moves away against our resulting inventory.

4. **Why does inventory change reservation price?**  
   Holding non-zero inventory $q$ exposes the market maker to price-variance risk ($O(\gamma \sigma^2 H)$). Shifting the indifference/reservation midpoint skews fill probabilities to attract inventory-reducing flow and deter further accumulation.

5. **Explain the inventory sign convention.**  
   $q > 0$ denotes long base exposure; `InventoryManager.reservation_price` computes $r = \text{fair} - q \cdot \max(\gamma_{\text{inv}} \sigma^2 H, \text{floor})$, shifting quotes **down** when long (making asks cheaper to attract buyers, bids lower to avoid buying more) and **up** when short ($q < 0$).

6. **What is microprice?**  
   Top-of-book volume-weighted fair anchor: $\text{microprice} = \frac{P_b Q_a + P_a Q_b}{Q_a + Q_b}$, which leans toward the thinner side where queue depletion is more imminent (`src/orderbook/analyzer.py`).

7. **What is OBI?**  
   Order Book Imbalance over top 5 levels: $\text{OBI}_5 = \frac{BV_5 - AV_5}{BV_5 + AV_5} \in [-1, 1]$, measuring displayed resting depth asymmetry (`src/orderbook/analyzer.py`).

8. **What is OFI?**  
   Cont-Kukanov-Stoikov Order Flow Imbalance (`ofi`), summing net best-level quote additions, cancellations, and aggressive depletions between consecutive L2 book snapshots: $e_b - e_a$.

9. **Why can a single large trade be harmless?**  
   A single uninformed block print (e.g., an isolated noise sweep in balanced flow) lacks sustained follow-through (`run_len <= 2`, near-zero 5-step impact and markouts). `AdverseSelectionDetector` sets `size_spike = 0` unless `z_s > 1.0` and combines 6 signals with intercept `-3.0` so isolated prints do not trigger false quote withdrawals.

10. **How is toxicity detected?**  
    Separately per side (`risk_ask` for informed buyers, `risk_bid` for informed sellers) using a deterministic logistic score over signed flow z-score, consecutive trade run length, 5-step price impact, 10-step own-fill markouts, fast/slow volatility ratio, and gated size spikes (`src/adverse_selection/detector.py`).

11. **How does spoofing affect the order book?**  
    Spoofers flash large passive depth away from execution intention to bias `microprice` and `OBI`. `AdverseSelectionDetector` tracks level 2–5 `depth_churn` fast/slow EWMA ratios gated by `|OBI5| > 0.5`; rising `spoof_score` attenuates microprice and OBI trust via $\text{trust} = \text{clip}(1 - s_{\text{spoof}}, 0, 1)$.

12. **How does the risk engine prevent bypass?**  
    `MarketMakerStrategy` holds no handle to `RiskEngine`. All orders route through `ExecutionEngine` (`RLock`), which calls `RiskEngine.check_order()` before accepting any `submit()` or `modify()`.

13. **How does reduce-only work?**  
    At submission, `RiskEngine.check_order()` verifies non-flat position, opposite side to position, and cumulative same-side open quantity `adj_reduce_open + qty <= |position|`. At fill execution, `ExecutionEngine.apply_fill()` enforces opposite-sign position and caps fill size at `|position|` so concurrent fills can never flip position.

14. **How are partial fills handled?**  
    `apply_fill()` caps `exec_qty = min(qty, order.remaining)`, increments `filled_qty`, sets `OrderStatus.PARTIAL` while `remaining > 1e-12`, updates cash/fees/avg-cost position incrementally, and decrements remaining exposure tracked by `_active_order_ids`.

15. **How are duplicate fills prevented?**  
    `ExecutionEngine` stores processed IDs in `_seen_fill_ids`; any replayed `fill_id` returns `(False, "duplicate_fill")` under `_lock` without altering cash, position, fees, or PnL.

16. **How does PnL accounting work?**  
    Average-cost inventory updates track `realized_pnl` on position reductions/flips, `unrealized_pnl(M) = pos * (M - avg_cost)`, and cumulative `fees`. Both definitions match identically: $\text{equity}(M) = \text{cash} + \text{pos}\cdot M = \text{initial\_cash} + \text{realized\_pnl} + \text{unrealized\_pnl}(M) - \text{fees}$.

17. **Why is Strategy E's profitability not guaranteed?**  
    On 80 held-out 8-regime runs, Strategy E's mean Net PnL is `+3.01` (`95%` bootstrap CI `[+0.73, +5.43]` unstratified, `[+2.06, +4.00]` seed-clustered), but its per-run **median is `-0.10`**, it trails `C`/`A` in calm regimes (`low_liq`, `mean_reverting`, `low_vol`) due to conservative widening, and loses `-0.48` to `-2.43` against the adaptive `ProbingAdversary`.

18. **Why is its Sharpe non-annualized?**  
    `sharpe_100` is computed over non-overlapping 100-update (`10 s`) synthetic equity buckets without market-hours or overnight scaling, making annualization statistically invalid.

19. **Why does latency below 100 ms have no effect in the current tape?**  
    `generate_tape()` advances book snapshots every `100 ms` (`ts = step*100`) and clusters participant trades at step end (`step*100 + 99 ms`). Therefore any configured wire delay `< 100 ms` (`0 ms`, `50 ms`) activates at or before `ts + 99 ms` and hits identical trade batches (`E = -2.12` on `mixed_adversarial`), while `>= 100 ms` skips step batches (`-5.38` at `100 ms`, `-11.30` at `250 ms`).

20. **How is look-ahead bias prevented?**  
    `MarketMakerStrategy` receives strictly causal `BookUpdate` / `TradeEvent` streams validated in monotonic `(ts, seq)` order via `MarketState`. Future arrays (`efficient_prices`) exist only inside `generate_tape()` / `InformedTrader` and are never passed to strategy, detector, or risk code (`test_backtest_determinism_and_no_lookahead`).

21. **How are informed traders simulated?**  
    `InformedTrader` inside `src/adversarial/participants.py` observes `efficient_prices[step + 3]` with a `2.5`-tick edge threshold during synthetic tape generation to fire `8`-lot sweeps before public book updates reflect that move.

22. **What are the limitations of synthetic market data?**  
    Fixed `100 ms` discrete clocks, simplified 5-level exponential book depth, linear permanent price impact (`0.0004/lot`), Poisson participant arrivals, and synthetic spoofing lack real exchange queue contention, hidden/iceberg orders, and cross-venue arbitrage.

23. **Why are no trained ML models claimed?**  
    All signals (EWMA volatility, Cont-Kukanov OFI, logistic adverse-selection score, spoof trust) are fixed-weight deterministic equations. They avoid data-leakage/overfitting, preserve interpretable thresholds, and execute in `~29–32 us` p50/p95 without ML training pipelines.

24. **How does the API handle concurrent requests?**  
    `POST /api/run` is a synchronous FastAPI handler offloaded automatically to AnyIO's threadpool (keeping the asyncio event loop free for `/api/health` and WS), while `RunStore` serializes SQLite WAL access (`timeout=30.0`, `threading.RLock()`).

25. **What happens when market data becomes stale?**  
    `MarketState.is_stale()` detects gaps `> stale_ms (1000 ms)`, `BacktestSimulator` cancels all resting and in-flight wire orders and emits a `STALE_FEED` alert, `MarketMakerStrategy.decide()` returns `_no_quote("stale_book")`, and `RiskEngine.check_order()` rejects new submissions with `"stale_data"`.

26. **How does emergency flattening work?**  
    When daily loss (`>= 150`) or max drawdown (`>= 200`) trips `RiskEngine.on_equity()`, all resting and pending wire orders are cancelled immediately, and remaining inventory (`|q| > 1e-9`) is flattened in chunks bounded by `max_order_size (10)` using `reduce_only=True` IOC sweeps at touch.

27. **What is the difference between simulated and real execution?**  
    Simulated execution uses a deterministic heap for latency and matches passively against synthetic step-end `TradeEvent`s with explicit FIFO `queue_ahead`. Real exchanges introduce jittery round-trip ACKs, partial cancel-replace race windows, queue jumps, exchange throttling, and variable fee tiers.

28. **What would be needed to integrate with an actual exchange?**  
    Implement concrete subclasses of `MarketFeedAdapter` and `VenueExecutionAdapter` wired to the official Yubi tournament WebSocket/FIX/REST endpoints, authentication credentials, sequence gap recovery, exact exchange tick/lot precision rules, and persistent async order state recovery.

29. **What would break first in production?**  
    First: in-memory append-only `_orders`, `_seen_fill_ids`, and `fills` retention (`~0.77 KB/step`) over multi-day continuous sessions without periodic terminal-order pruning/archival. Second: `ExecutionEngine`'s synchronous global `RLock` under high multi-symbol concurrency.

30. **How would the system scale?**  
    Partition execution/risk state per instrument shard, add bounded ring-buffer/LRU eviction for settled orders and old `fill_id`s backed by async archival, move hot LOB/EWMA updates into Cython/Rust or vectorized workers, and keep live feed IO decoupled via asyncio queues.
