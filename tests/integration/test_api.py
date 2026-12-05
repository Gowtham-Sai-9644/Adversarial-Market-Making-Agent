"""API, SQLite persistence, JSON sanitization, and WebSocket replay tests."""

from __future__ import annotations

import json
import math
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import create_app, sanitize_json


def test_sanitize_json_replaces_nan_and_inf() -> None:
    raw = {"a": 1.5, "b": math.nan, "c": [math.inf, -math.inf, 2.0]}
    cleaned = sanitize_json(raw)
    assert cleaned == {"a": 1.5, "b": None, "c": [None, None, 2.0]}
    # Ensure strict RFC JSON serialization raises no errors
    json.dumps(cleaned, allow_nan=False)


def test_api_health_run_history_benchmarks_and_websocket(tmp_path: Path) -> None:
    db_path = tmp_path / "runs.sqlite"
    bench_path = tmp_path / "results.json"
    bench_path.write_text(json.dumps({"regimes": {"results": {}}}), encoding="utf-8")

    app = create_app(db_path=db_path, benchmarks_path=bench_path)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/console").status_code == 200
    assert client.get("/api/benchmarks").json()["available"] is True

    # Invalid payload validation (steps > 8000 rejected by Pydantic)
    bad = client.post("/api/run", json={"scenario": "adversarial", "strategy": "E", "seed": 100, "steps": 9000})
    assert bad.status_code == 422

    bad_sc = client.post("/api/run", json={"scenario": "nonexistent", "strategy": "E", "seed": 100, "steps": 100})
    assert bad_sc.status_code == 400

    # Valid run
    resp = client.post("/api/run", json={"scenario": "adversarial", "strategy": "E", "seed": 100, "steps": 120, "latency": 20})
    assert resp.status_code == 200
    data = resp.json()
    run_id = data["run_id"]
    assert len(data["mids"]) >= 120
    assert len(data["frames"]) > 0

    # Persistence in SQLite
    runs_list = client.get("/api/runs").json()["runs"]
    assert len(runs_list) == 1 and runs_list[0]["run_id"] == run_id
    fetched = client.get(f"/api/runs/{run_id}").json()
    assert fetched["run_id"] == run_id

    # WebSocket replay
    with client.websocket_connect(f"/ws/replay/{run_id}") as ws:
        msgs = []
        while True:
            msg = ws.receive_json()
            msgs.append(msg)
            if msg["type"] == "done":
                break
        assert any(m["type"] == "frame" for m in msgs)
        assert msgs[-1]["run_id"] == run_id


def test_api_404_on_unknown_run_and_ws_unknown_run(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "runs.sqlite", benchmarks_path=tmp_path / "missing.json")
    client = TestClient(app)
    assert client.get("/api/benchmarks").json()["available"] is False
    assert client.get("/api/runs/does-not-exist").status_code == 404
    with client.websocket_connect("/ws/replay/does-not-exist") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error"


def test_api_invalid_strategy_returns_400(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "runs.sqlite")
    client = TestClient(app)
    resp = client.post("/api/run", json={"scenario": "stable", "strategy": "Z", "seed": 100, "steps": 50})
    assert resp.status_code == 400


def test_api_step6_subendpoints_risk_invariants_and_isolation(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "runs.sqlite", benchmarks_path=tmp_path / "missing.json")
    client = TestClient(app)

    # Health & strategies metadata
    h = client.get("/api/health").json()
    assert h["connected_to_live_exchange"] is False
    assert h["mode"] == "simulation"

    strats = client.get("/api/strategies").json()
    assert set(strats["strategies"].keys()) == {"A", "B", "C", "D", "E"}
    assert strats["risk_defaults"]["max_long"] == 30.0

    # Landing page & Console HTML verification
    landing_html = client.get("/").text
    assert "Intelligence Behind Every Quote." in landing_html
    assert "Launch Trading Console" in landing_html
    assert "/console" in landing_html
    for bg_name in (
        "bg1_infrastructure.png",
        "bg2_orderbook.png",
        "bg3_neural_quant.png",
        "bg4_liquidity_streams.png",
        "bg5_cybernetic_arch.png",
    ):
        assert bg_name in landing_html
        assert client.get(f"/static/assets/backgrounds/{bg_name}").status_code == 200

    assert "bg1_infrastructure.png" in landing_html
    assert "spaceCanvas" in landing_html

    console_html = client.get("/console").text
    assert "SIMULATION ONLY" in console_html
    assert "Run &amp; replay" in console_html
    assert "bg1_infrastructure.png" in console_html
    assert "bg5_cybernetic_arch.png" in console_html
    assert "railHomeBtn" in console_html
    assert "leftSidebar" in console_html
    assert "toggleSidebarBtn" in console_html
    assert "Platform Overview" not in console_html

    # Run a valid simulation and inspect all structured sub-endpoints
    r = client.post(
        "/api/run",
        json={"scenario": "mixed_adversarial", "strategy": "E", "seed": 100, "steps": 200, "latency": 20},
    )
    assert r.status_code == 200
    data = r.json()
    run_id = data["run_id"]

    ms = client.get(f"/api/runs/{run_id}/market-state").json()
    assert ms["available"] is True
    assert ms["best_bid"] < ms["best_ask"]
    assert ms["spread"] > 0.0

    qt = client.get(f"/api/runs/{run_id}/quotes").json()
    assert qt["strategy"] == "E"
    assert qt["quotes_submitted"] >= 1

    rk = client.get(f"/api/runs/{run_id}/risk").json()
    assert rk["max_abs_inventory"] <= 30.0 + 1e-9

    mt = client.get(f"/api/runs/{run_id}/metrics").json()
    assert mt["metrics"]["net_pnl"] == data["metrics"]["net_pnl"]

    # Every recorded frame satisfies bid < ask when both active
    for fr in data["frames"]:
        if fr["bid_price"] is not None and fr["ask_price"] is not None:
            assert fr["bid_price"] < fr["ask_price"]

    # Invalid API call does not corrupt stored runs
    assert client.post("/api/run", json={"scenario": "bad", "strategy": "E", "seed": 1, "steps": 50}).status_code == 400
    assert len(client.get("/api/runs").json()["runs"]) == 1

    # Missing run returns 404 cleanly across all sub-endpoints
    for suffix in ("market-state", "quotes", "risk", "metrics"):
        assert client.get(f"/api/runs/missing-id/{suffix}").status_code == 404


def test_cli_sample_execution(capsys) -> None:
    import sys
    from src.cli import main as cli_main

    old_argv = sys.argv
    try:
        sys.argv = ["cli", "--scenario", "low_vol", "--seed", "100", "--steps", "120"]
        cli_main()
        captured = capsys.readouterr()
        assert "Running Strategies A-E" in captured.out
        assert "E |" in captured.out
    finally:
        sys.argv = old_argv


def test_api_concurrent_runs_nonblocking_and_isolated(tmp_path) -> None:
    import asyncio
    import httpx

    app = create_app(db_path=tmp_path / "conc_runs.sqlite", benchmarks_path=tmp_path / "missing.json")

    async def _exercise() -> tuple:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_a_coro = client.post(
                "/api/run",
                json={"scenario": "trending", "strategy": "A", "seed": 100, "steps": 600, "latency": 20},
            )
            r_e_coro = client.post(
                "/api/run",
                json={"scenario": "mixed_adversarial", "strategy": "E", "seed": 101, "steps": 600, "latency": 20},
            )
            r_bad_coro = client.post(
                "/api/run",
                json={"scenario": "nonexistent", "strategy": "E", "seed": 1, "steps": 50},
            )
            r_health_coro = client.get("/api/health")
            return await asyncio.gather(r_a_coro, r_e_coro, r_bad_coro, r_health_coro)

    ra, re, rbad, rhealth = asyncio.run(_exercise())
    assert ra.status_code == 200
    assert re.status_code == 200
    assert rbad.status_code == 400
    assert rhealth.status_code == 200 and rhealth.json()["status"] == "ok"

    da = ra.json()
    de = re.json()
    assert da["run_id"] != de["run_id"]
    assert da["strategy"] == "A" and da["scenario"] == "trending" and da["seed"] == 100
    assert de["strategy"] == "E" and de["scenario"] == "mixed_adversarial" and de["seed"] == 101

    # Verify results match deterministic isolated execution and both persist cleanly in SQLite
    client = TestClient(app)
    seq_a = client.post(
        "/api/run",
        json={"scenario": "trending", "strategy": "A", "seed": 100, "steps": 600, "latency": 20},
    ).json()
    assert da["metrics"]["net_pnl"] == seq_a["metrics"]["net_pnl"]
    runs_list = client.get("/api/runs").json()["runs"]
    assert len(runs_list) == 3
    ids = {r["run_id"] for r in runs_list}
    assert da["run_id"] in ids and de["run_id"] in ids
