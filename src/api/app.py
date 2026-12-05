"""FastAPI backend, SQLite run store, WebSocket replay, and dashboard server."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any
import uuid

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.adversarial.participants import SCENARIO_SPECS
from src.backtesting.generator import generate_tape
from src.backtesting.simulator import BacktestSimulator
from src.risk.engine import RiskConfig
from src.strategy.market_maker import StrategyConfig

BASE_DIR = Path(__file__).resolve().parents[2]
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_LANDING = STATIC_DIR / "landing.html"
STATIC_CONSOLE = STATIC_DIR / "console.html"
DEFAULT_DB_PATH = Path(os.environ.get("AMM_DB_PATH", str(BASE_DIR / "data" / "runs.sqlite")))
DEFAULT_BENCH_PATH = Path(os.environ.get("AMM_BENCHMARKS_PATH", str(BASE_DIR / "benchmarks" / "results.json")))


def sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf floats with None for RFC-compliant JSON."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return obj


class RunRequest(BaseModel):
    scenario: str = Field(default="adversarial")
    strategy: str = Field(default="E")
    seed: int = Field(default=100, ge=0, le=1_000_000)
    steps: int = Field(default=600, ge=10, le=8000)
    latency: int = Field(default=20, ge=0, le=5000)


class RunStore:
    """SQLite persistence for simulation run summaries and replay payloads."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    scenario TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    seed INTEGER NOT NULL,
                    steps INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    net_pnl REAL,
                    max_drawdown REAL,
                    sharpe_100 REAL,
                    fill_count INTEGER,
                    halted INTEGER,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def save_run(self, run_id: str, req: RunRequest, payload: dict[str, Any]) -> None:
        m = payload["metrics"]
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, scenario, strategy, seed, steps, latency_ms,
                    net_pnl, max_drawdown, sharpe_100, fill_count, halted, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    req.scenario,
                    req.strategy.upper(),
                    req.seed,
                    req.steps,
                    req.latency,
                    m.get("net_pnl"),
                    m.get("max_drawdown"),
                    m.get("sharpe_100"),
                    m.get("fill_count"),
                    1 if m.get("halted") else 0,
                    json.dumps(sanitize_json(payload)),
                ),
            )
            conn.commit()

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, created_at, scenario, strategy, seed, steps, latency_ms,
                       net_pnl, max_drawdown, sharpe_100, fill_count, halted
                FROM runs
                ORDER BY rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            sanitize_json(
                {
                    "run_id": r["run_id"],
                    "created_at": r["created_at"],
                    "scenario": r["scenario"],
                    "strategy": r["strategy"],
                    "seed": r["seed"],
                    "steps": r["steps"],
                    "latency_ms": r["latency_ms"],
                    "net_pnl": r["net_pnl"],
                    "max_drawdown": r["max_drawdown"],
                    "sharpe_100": r["sharpe_100"],
                    "fill_count": r["fill_count"],
                    "halted": bool(r["halted"]),
                }
            )
            for r in rows
        ]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload_json"])


def create_app(
    db_path: Path | None = None,
    benchmarks_path: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="Yubi Adversarial Market-Making Agent", version="0.1.0")
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    store = RunStore(db_path or DEFAULT_DB_PATH)
    bench_file = benchmarks_path or DEFAULT_BENCH_PATH

    def _require_run(run_id: str) -> dict[str, Any]:
        run_data = store.get_run(run_id)
        if run_data is None:
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
        return run_data

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "mode": "simulation",
            "connected_to_live_exchange": False,
            "scenarios": list(SCENARIO_SPECS.keys()),
            "strategies": ["A", "B", "C", "D", "E"],
        }

    @app.get("/api/strategies")
    def get_strategies() -> JSONResponse:
        strategies = {
            v: asdict(StrategyConfig.for_variant(v))
            for v in ("A", "B", "C", "D", "E")
        }
        scenarios = {
            k: {"name": s.name, "description": s.description, "sigma": s.sigma}
            for k, s in SCENARIO_SPECS.items()
        }
        return JSONResponse(
            content=sanitize_json(
                {
                    "strategies": strategies,
                    "risk_defaults": asdict(RiskConfig()),
                    "scenarios": scenarios,
                }
            )
        )

    @app.get("/")
    def landing() -> FileResponse:
        if not STATIC_LANDING.exists():
            raise HTTPException(status_code=404, detail="Landing page static HTML not found")
        return FileResponse(STATIC_LANDING)

    @app.get("/console")
    def console() -> FileResponse:
        if not STATIC_CONSOLE.exists():
            raise HTTPException(status_code=404, detail="Trading console static HTML not found")
        return FileResponse(STATIC_CONSOLE)

    @app.post("/api/run")
    def run_simulation(req: RunRequest) -> JSONResponse:
        if req.scenario not in SCENARIO_SPECS:
            raise HTTPException(status_code=400, detail=f"Unknown scenario: {req.scenario}")
        try:
            strat_cfg = StrategyConfig.for_variant(req.strategy)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        risk_cfg = RiskConfig()
        tape = generate_tape(scenario=req.scenario, seed=req.seed, steps=req.steps)
        sim = BacktestSimulator(strategy_cfg=strat_cfg, risk_cfg=risk_cfg, latency_ms=req.latency)
        stride = max(1, req.steps // 300)
        res = sim.run(tape.events, record_frames=True, frame_stride=stride)

        run_id = uuid.uuid4().hex[:12]
        sc_spec = SCENARIO_SPECS[req.scenario]
        payload = sanitize_json(
            {
                "run_id": run_id,
                "mode": "simulation",
                "connected_to_live_exchange": False,
                "scenario": req.scenario,
                "scenario_description": sc_spec.description,
                "strategy": strat_cfg.variant,
                "strategy_config": asdict(strat_cfg),
                "risk_config": asdict(risk_cfg),
                "seed": req.seed,
                "steps": req.steps,
                "latency_ms": req.latency,
                "metrics": asdict(res.metrics),
                "fills": res.fills,
                "alerts": res.alerts,
                "rejected_events": res.rejected_events,
                "timestamps": res.timestamps,
                "mids": res.mids,
                "equities": res.equities,
                "positions": res.positions,
                "frames": res.frames,
            }
        )
        store.save_run(run_id, req, payload)
        return JSONResponse(content=payload)

    @app.get("/api/runs")
    def list_runs() -> JSONResponse:
        return JSONResponse(content=sanitize_json({"runs": store.list_runs()}))

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> JSONResponse:
        return JSONResponse(content=sanitize_json(_require_run(run_id)))

    @app.get("/api/runs/{run_id}/market-state")
    def get_run_market_state(run_id: str) -> JSONResponse:
        run_data = _require_run(run_id)
        frames = run_data.get("frames", [])
        if not frames:
            return JSONResponse(content={"run_id": run_id, "available": False, "detail": "No frames recorded"})
        last = frames[-1]
        return JSONResponse(
            content=sanitize_json(
                {
                    "run_id": run_id,
                    "available": True,
                    "mode": "simulation",
                    "scenario": run_data.get("scenario"),
                    "ts": last.get("ts"),
                    "best_bid": last.get("best_bid"),
                    "best_ask": last.get("best_ask"),
                    "mid": last.get("mid"),
                    "spread": last.get("spread"),
                    "fair": last.get("fair"),
                    "reservation": last.get("reservation"),
                    "sigma": last.get("sigma"),
                    "obi5": last.get("obi5"),
                    "ofi_ewma": last.get("ofi_ewma"),
                    "flow_ewma": last.get("flow_ewma"),
                    "risk_bid": last.get("risk_bid"),
                    "risk_ask": last.get("risk_ask"),
                    "spoof_score": last.get("spoof_score"),
                    "rejected_events": run_data.get("rejected_events", {}),
                }
            )
        )

    @app.get("/api/runs/{run_id}/quotes")
    def get_run_quotes(run_id: str) -> JSONResponse:
        run_data = _require_run(run_id)
        frames = run_data.get("frames", [])
        last = frames[-1] if frames else {}
        m = run_data.get("metrics", {})
        return JSONResponse(
            content=sanitize_json(
                {
                    "run_id": run_id,
                    "strategy": run_data.get("strategy"),
                    "bid_price": last.get("bid_price"),
                    "bid_qty": last.get("bid_qty"),
                    "ask_price": last.get("ask_price"),
                    "ask_qty": last.get("ask_qty"),
                    "withdraw_bid": last.get("withdraw_bid"),
                    "withdraw_ask": last.get("withdraw_ask"),
                    "quotes_submitted": m.get("quotes_submitted"),
                    "fill_count": m.get("fill_count"),
                    "partial_fill_count": m.get("partial_fill_count"),
                    "order_rejection_count": m.get("order_rejection_count"),
                    "cancellation_count": m.get("cancellation_count"),
                    "recent_fills": run_data.get("fills", [])[-25:],
                }
            )
        )

    @app.get("/api/runs/{run_id}/risk")
    def get_run_risk(run_id: str) -> JSONResponse:
        run_data = _require_run(run_id)
        frames = run_data.get("frames", [])
        last = frames[-1] if frames else {}
        m = run_data.get("metrics", {})
        return JSONResponse(
            content=sanitize_json(
                {
                    "run_id": run_id,
                    "risk_config": run_data.get("risk_config", asdict(RiskConfig())),
                    "inventory": last.get("position", m.get("final_inventory", 0.0)),
                    "max_abs_inventory": m.get("max_abs_inventory"),
                    "max_long_exposure": m.get("max_long_exposure"),
                    "max_short_exposure": m.get("max_short_exposure"),
                    "realized_pnl": m.get("realized_pnl"),
                    "unrealized_pnl": m.get("unrealized_pnl"),
                    "max_drawdown": m.get("max_drawdown"),
                    "halted": m.get("halted", False),
                    "halt_reason": last.get("halt_reason", ""),
                    "alerts": run_data.get("alerts", []),
                }
            )
        )

    @app.get("/api/runs/{run_id}/metrics")
    def get_run_metrics(run_id: str) -> JSONResponse:
        run_data = _require_run(run_id)
        return JSONResponse(
            content=sanitize_json(
                {
                    "run_id": run_id,
                    "scenario": run_data.get("scenario"),
                    "strategy": run_data.get("strategy"),
                    "seed": run_data.get("seed"),
                    "steps": run_data.get("steps"),
                    "latency_ms": run_data.get("latency_ms"),
                    "metrics": run_data.get("metrics", {}),
                }
            )
        )

    @app.get("/api/benchmarks")
    def get_benchmarks() -> JSONResponse:
        if not bench_file.exists():
            return JSONResponse(content={"available": False, "data": None})
        raw = json.loads(bench_file.read_text(encoding="utf-8"))
        return JSONResponse(content=sanitize_json({"available": True, "data": raw}))

    @app.websocket("/ws/replay/{run_id}")
    async def ws_replay(websocket: WebSocket, run_id: str) -> None:
        await websocket.accept()
        run_data = store.get_run(run_id)
        if run_data is None:
            await websocket.send_json({"type": "error", "detail": "Run not found"})
            await websocket.close(code=1008)
            return

        frames = run_data.get("frames", [])
        try:
            for idx, frame in enumerate(frames):
                await websocket.send_json(
                    sanitize_json(
                        {
                            "type": "frame",
                            "index": idx,
                            "total": len(frames),
                            "frame": frame,
                        }
                    )
                )
                await asyncio.sleep(0.015)
            await websocket.send_json(
                sanitize_json(
                    {
                        "type": "done",
                        "run_id": run_id,
                        "metrics": run_data.get("metrics"),
                    }
                )
            )
            await websocket.close()
        except WebSocketDisconnect:
            return

    return app


app = create_app()
