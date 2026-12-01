"""API integration tests for PerpPilot FastAPI routes."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_static_and_health_routes() -> None:
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "PerpPilot" in r_home.text

    r_health = client.get("/api/v1/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_caps = client.get("/api/v1/api-capabilities")
    assert r_caps.status_code == 200
    assert r_caps.json()["specs"]["rest"] == "perps_openapi.yaml"


def test_markets_and_all_five_tools_endpoints() -> None:
    r_mkts = client.get("/api/v1/markets?live=false")
    assert r_mkts.status_code == 200
    mkts = r_mkts.json()["markets"]
    assert len(mkts) >= 7
    nvda = next(m for m in mkts if m["underlying_symbol"] == "NVDA")
    ticker = nvda["ticker"]

    r_pos = client.post(
        "/api/v1/calculate/position",
        json={
            "ticker": ticker,
            "side": "long",
            "margin_usd": 100.0,
            "leverage": 4.0,
            "entry_price": nvda["mark_price"],
            "price_move_pct": 3.0,
            "order_type": "taker",
        },
    )
    assert r_pos.status_code == 200
    assert r_pos.json()["contracts"] > 0

    r_liq = client.post(
        "/api/v1/calculate/liquidation",
        json={
            "ticker": ticker,
            "side": "long",
            "margin_usd": 100.0,
            "extra_margin_usd": 25.0,
            "leverage": 4.0,
            "entry_price": nvda["mark_price"],
            "shock_pct": -10.0,
            "maintenance_margin_rate": 0.10,
        },
    )
    assert r_liq.status_code == 200
    assert "liquidation_price" in r_liq.json()

    r_fund = client.post(
        "/api/v1/calculate/funding",
        json={
            "ticker": ticker,
            "side": "long",
            "margin_usd": 100.0,
            "leverage": 4.0,
            "entry_price": nvda["mark_price"],
            "daily_funding_bps": 4.8,
            "holding_days": 7,
        },
    )
    assert r_fund.status_code == 200
    assert len(r_fund.json()["standard_horizons"]) == 4

    r_cmp = client.post(
        "/api/v1/compare",
        json={
            "ticker": ticker,
            "capital_usd": 1000.0,
            "perp_leverage": 4.0,
            "expected_move_pct": 5.0,
            "holding_days": 14,
            "side": "long",
        },
    )
    assert r_cmp.status_code == 200
    assert len(r_cmp.json()["instruments"]) == 4

    r_intel = client.get(f"/api/v1/intelligence/{ticker}?live=false")
    assert r_intel.status_code == 200
    assert r_intel.json()["market"]["ticker"] == ticker

    r_missing = client.get("/api/v1/intelligence/UNKNOWN-PERP?live=false")
    assert r_missing.status_code == 404

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert ":g}" not in r_js.text
    assert ":.2f}" not in r_js.text
