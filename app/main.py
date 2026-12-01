"""FastAPI entry point for PerpPilot (Kalshi Stock Perps Tools 1–5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.engine import (
    build_market_intelligence,
    calculate_funding,
    calculate_position,
    compare_instruments,
    simulate_liquidation,
)
from app.kalshi_client import KalshiMarketDataService, get_api_capability_matrix
from app.models import (
    ComparatorRequest,
    ComparatorResponse,
    FundingCalcRequest,
    FundingCalcResponse,
    LiquidationSimRequest,
    LiquidationSimResponse,
    MarketIntelligenceResponse,
    PositionCalcRequest,
    PositionCalcResponse,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="PerpPilot — Kalshi Stock Perps Toolkit",
    version="0.1.0",
    description="Intelligence and safety layer for Kalshi Single Stock Perpetual Futures (Tools 1–5).",
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

market_service = KalshiMarketDataService()


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/v1/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "app": "PerpPilot",
        "tools_enabled": [
            "position_calculator",
            "liquidation_simulator",
            "funding_calculator",
            "instrument_comparator",
            "market_intelligence",
        ],
    }


@app.get("/api/v1/api-capabilities")
async def api_capabilities() -> dict[str, Any]:
    return get_api_capability_matrix()


@app.get("/api/v1/live-inspect")
async def live_inspect() -> dict[str, Any]:
    return await market_service.inspect_live_schema()


@app.get("/api/v1/markets")
async def list_markets(
    live: bool = Query(default=True),
    refresh: bool = Query(default=False),
    relay: bool = Query(default=True),
) -> dict[str, Any]:
    markets, source, live_error = await market_service.get_markets(
        try_live=live,
        force_refresh=refresh,
        allow_relay=relay,
    )
    return {
        "data_source": source,
        "live_probe_attempted": live,
        "live_probe_error": live_error,
        "count": len(markets),
        "markets": [m.model_dump() for m in markets],
    }


@app.post("/api/v1/calculate/position", response_model=PositionCalcResponse)
async def api_calculate_position(req: PositionCalcRequest) -> PositionCalcResponse:
    market = market_service.get_cached_or_reference_market(req.ticker)
    return calculate_position(req, market=market)


@app.post("/api/v1/calculate/liquidation", response_model=LiquidationSimResponse)
async def api_simulate_liquidation(req: LiquidationSimRequest) -> LiquidationSimResponse:
    return simulate_liquidation(req)


@app.post("/api/v1/calculate/funding", response_model=FundingCalcResponse)
async def api_calculate_funding(req: FundingCalcRequest) -> FundingCalcResponse:
    market = market_service.get_cached_or_reference_market(req.ticker)
    return calculate_funding(req, market=market)


@app.post("/api/v1/compare", response_model=ComparatorResponse)
async def api_compare_instruments(req: ComparatorRequest) -> ComparatorResponse:
    market = market_service.get_cached_or_reference_market(req.ticker)
    if market is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {req.ticker}")
    return compare_instruments(req, market=market)


@app.get("/api/v1/intelligence/{ticker}", response_model=MarketIntelligenceResponse)
async def api_market_intelligence(
    ticker: str,
    live: bool = Query(default=True),
    relay: bool = Query(default=True),
) -> MarketIntelligenceResponse:
    try:
        market, bids, asks, history, _ = await market_service.get_market_bundle(
            ticker,
            try_live=live,
            allow_relay=relay,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return build_market_intelligence(market, bids, asks, history)
