# System Architecture & Privilege Boundary

## 1. End-to-End Dataflow & Control Plane

```mermaid
flowchart TD
    MD["Market Data (BookUpdate / TradeEvent / MarketFeedAdapter)"] --> VAL["Validation (MarketState & Pydantic Schemas)"]
    VAL --> OB["Order Book Analytics (mid, spread, OBI5, microprice, OFI, depth_churn)"]
    OB --> FV["Fair Value & Detector (FairValueModel + AdverseSelectionDetector)"]
    FV --> ST["Strategy (MarketMakerStrategy A-E + InventoryManager)"]

    ST -- "Pure QuoteDecision (bid, ask, optional IOC take)" --> BOUNDARY

    subgraph BOUNDARY["Privilege Boundary (Zero Strategy Bypass)"]
        direction LR
        RE["Independent Risk Engine (RLock: position, notional, band, stale, reduce_only, halt)"]
        EE["Execution Engine (RLock: atomic submit/modify, fill deduplication, avg-cost PnL)"]
        EE <-- "check_order() / cancellation_instructions()" --> RE
    end

    BOUNDARY -- "Authorized Orders Only" --> SIM["Simulator / Venue (BacktestSimulator wire heap & matching / VenueExecutionAdapter)"]
    SIM -- "Idempotent Fills & Mark Series" --> ANA["Performance Analytics (compute_metrics: spread capture, adv sel, non-ann. Sharpe/100)"]
    ANA --> API["FastAPI + SQLite WAL + WebSocket Console (/api/run, /ws/replay)"]
```

## 2. Structural Isolation & Trust Boundaries
- **Strategy Cannot Bypass Risk**: `MarketMakerStrategy` holds **zero reference** to `RiskEngine` or `ExecutionEngine`. It emits desired `(bid_price, bid_qty, ask_price, ask_qty, take)` decisions and receives read-only position/fill notifications (`on_own_fill`).
- **Atomic Gate Inside `ExecutionEngine`**: Every `submit()`, `modify()`, `apply_fill()`, and `cancel()` acquires `ExecutionEngine._lock` (`threading.RLock`), calls `RiskEngine.check_order()` under lock, tracks active exposure incrementally via `_active_order_ids`, deduplicates fills by `fill_id`, and enforces runtime `reduce_only` bounds at both submission and fill application (`exec_qty <= |position|` on reducing side).
- **Protocol-Agnostic Live Boundaries**: Live exchange transport is intentionally abstracted behind [src/market_data/adapter.py](file:///E:/Adversarial%20Market-Making%20Agent/yubi-market-making-agent/src/market_data/adapter.py) (`MarketFeedAdapter`) and [src/execution/adapter.py](file:///E:/Adversarial%20Market-Making%20Agent/yubi-market-making-agent/src/execution/adapter.py) (`VenueExecutionAdapter`).
- **Event-Loop Concurrency**: `POST /api/run` is dispatched as a synchronous FastAPI handler to AnyIO's threadpool while `RunStore` serializes SQLite WAL writes (`timeout=30.0`, `RLock`), keeping `GET /api/health` and parallel replay requests non-blocking.
