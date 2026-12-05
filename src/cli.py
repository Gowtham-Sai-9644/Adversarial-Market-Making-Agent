"""One-command CLI runner for offline sample evaluation and benchmark execution."""

from __future__ import annotations

import argparse
from pathlib import Path

from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.market_data.events import from_jsonl
from src.strategy.market_maker import StrategyConfig


def main() -> None:
    parser = argparse.ArgumentParser(description="Yubi Challenge P3 Adversarial Market-Making Agent CLI")
    parser.add_argument("--sample", type=Path, default=Path("data/sample/adversarial_sample.jsonl"))
    parser.add_argument("--scenario", type=str, default=None)
    parser.add_argument("--seed", type=int, default=100)
    parser.add_argument("--steps", type=int, default=1000)
    parser.add_argument("--latency", type=int, default=20)
    args = parser.parse_args()

    if args.scenario is None and args.sample.exists():
        events = from_jsonl(args.sample)
        label = f"sample:{args.sample.name}"
    else:
        sc = args.scenario or "mixed_adversarial"
        events = generate_tape(sc, seed=args.seed, steps=args.steps).events
        label = f"scenario:{sc} seed={args.seed} steps={args.steps}"

    print(f"Running Strategies A-E on {label} (latency={args.latency}ms)...")
    print(f"{'Var':>3} | {'Net PnL':>9} | {'SpreadCap':>9} | {'AdvSel':>8} | {'MaxDD':>7} | {'Fills':>5} | {'Halted':>6} | {'p95(us)':>7}")
    print("-" * 76)
    for var in ("A", "B", "C", "D", "E"):
        res = BacktestSimulator(StrategyConfig.for_variant(var), latency_ms=args.latency).run(events)
        m = res.metrics
        print(
            f"{var:>3} | {m.net_pnl:9.2f} | {m.spread_capture:9.2f} | {m.adverse_sel_cost:8.2f} | "
            f"{m.max_drawdown:7.2f} | {m.fill_count:5d} | {str(m.halted):>6} | {m.decision_latency_p95_us:7.1f}"
        )


if __name__ == "__main__":
    main()
