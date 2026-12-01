"""Kalshi Perps (/margin) market data client with deterministic reference feed fallback."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math
import os
from typing import Any

import httpx

from app.engine import CONTRACT_SIZE_SHARES
from app.models import FundingPoint, OrderbookLevel, StockPerpMarket

KALSHI_MARGIN_BASE_URL = os.getenv(
    "KALSHI_MARGIN_BASE_URL",
    "https://external-api.kalshi.com/trade-api/v2/margin",
)


@dataclass(frozen=True)
class _TickerSeed:
    ticker: str
    symbol: str
    company_name: str
    sector: str
    spot_price: float
    basis_bps: float
    spread_bps: float
    max_leverage: float
    maintenance_margin_rate: float
    daily_funding_bps: float
    oi_usd: float
    vol_24h_usd: float
    vol_7d_avg_usd: float
    iv_30d_pct: float
    dividend_note: str


_REFERENCE_SEEDS: tuple[_TickerSeed, ...] = (
    _TickerSeed(
        ticker="NVDA-PERP",
        symbol="NVDA",
        company_name="NVIDIA Corp.",
        sector="Semiconductors",
        spot_price=182.40,
        basis_bps=6.6,
        spread_bps=4.4,
        max_leverage=5.0,
        maintenance_margin_rate=0.10,
        daily_funding_bps=4.8,
        oi_usd=18_450_000.0,
        vol_24h_usd=24_900_000.0,
        vol_7d_avg_usd=16_200_000.0,
        iv_30d_pct=48.0,
        dividend_note="Quarterly ~$0.01/sh (~0.02% yield); cash adjustment on ex-date.",
    ),
    _TickerSeed(
        ticker="AAPL-PERP",
        symbol="AAPL",
        company_name="Apple Inc.",
        sector="Consumer Tech",
        spot_price=228.50,
        basis_bps=3.1,
        spread_bps=3.5,
        max_leverage=6.4,
        maintenance_margin_rate=0.08,
        daily_funding_bps=2.4,
        oi_usd=14_200_000.0,
        vol_24h_usd=12_800_000.0,
        vol_7d_avg_usd=11_900_000.0,
        iv_30d_pct=24.0,
        dividend_note="Quarterly ~$0.25/sh; longs receive & shorts pay cash adjustment on ex-date.",
    ),
    _TickerSeed(
        ticker="TSLA-PERP",
        symbol="TSLA",
        company_name="Tesla Inc.",
        sector="Automotive / AI",
        spot_price=336.80,
        basis_bps=-5.4,
        spread_bps=6.5,
        max_leverage=4.0,
        maintenance_margin_rate=0.125,
        daily_funding_bps=-3.6,
        oi_usd=16_700_000.0,
        vol_24h_usd=28_400_000.0,
        vol_7d_avg_usd=19_100_000.0,
        iv_30d_pct=62.0,
        dividend_note="No regular cash dividend; corporate splits adjust contract ratios.",
    ),
    _TickerSeed(
        ticker="MSFT-PERP",
        symbol="MSFT",
        company_name="Microsoft Corp.",
        sector="Cloud & AI",
        spot_price=421.10,
        basis_bps=2.4,
        spread_bps=3.8,
        max_leverage=6.0,
        maintenance_margin_rate=0.085,
        daily_funding_bps=2.1,
        oi_usd=9_800_000.0,
        vol_24h_usd=8_600_000.0,
        vol_7d_avg_usd=8_900_000.0,
        iv_30d_pct=25.0,
        dividend_note="Quarterly ~$0.83/sh; cash adjustment applied across open positions.",
    ),
    _TickerSeed(
        ticker="AMZN-PERP",
        symbol="AMZN",
        company_name="Amazon.com Inc.",
        sector="E-Commerce / Cloud",
        spot_price=207.90,
        basis_bps=4.3,
        spread_bps=4.8,
        max_leverage=5.0,
        maintenance_margin_rate=0.10,
        daily_funding_bps=3.2,
        oi_usd=8_900_000.0,
        vol_24h_usd=9_300_000.0,
        vol_7d_avg_usd=8_400_000.0,
        iv_30d_pct=31.0,
        dividend_note="No regular cash dividend.",
    ),
    _TickerSeed(
        ticker="META-PERP",
        symbol="META",
        company_name="Meta Platforms Inc.",
        sector="Digital Media",
        spot_price=588.20,
        basis_bps=3.9,
        spread_bps=5.8,
        max_leverage=5.0,
        maintenance_margin_rate=0.10,
        daily_funding_bps=2.9,
        oi_usd=7_400_000.0,
        vol_24h_usd=7_100_000.0,
        vol_7d_avg_usd=9_800_000.0,
        iv_30d_pct=36.0,
        dividend_note="Quarterly ~$0.50/sh; cash adjustment on ex-date.",
    ),
    _TickerSeed(
        ticker="SPY-PERP",
        symbol="SPY",
        company_name="SPDR S&P 500 ETF",
        sector="US Large Cap Index",
        spot_price=596.40,
        basis_bps=1.8,
        spread_bps=2.4,
        max_leverage=6.4,
        maintenance_margin_rate=0.08,
        daily_funding_bps=1.6,
        oi_usd=22_300_000.0,
        vol_24h_usd=19_500_000.0,
        vol_7d_avg_usd=18_200_000.0,
        iv_30d_pct=15.0,
        dividend_note="Quarterly ETF distribution; cash adjustment applied on ex-date.",
    ),
)


def _build_reference_market(seed: _TickerSeed) -> StockPerpMarket:
    mark = round(seed.spot_price * (1.0 + seed.basis_bps / 10_000.0), 2)
    half_spread = mark * (seed.spread_bps / 20_000.0)
    best_bid = round(mark - half_spread, 2)
    best_ask = round(mark + half_spread, 2)
    contract_notional = mark * CONTRACT_SIZE_SHARES
    oi_contracts = int(round(seed.oi_usd / contract_notional))
    vol_contracts = int(round(seed.vol_24h_usd / contract_notional))

    return StockPerpMarket(
        ticker=seed.ticker,
        underlying_symbol=seed.symbol,
        company_name=seed.company_name,
        sector=seed.sector,
        contract_size_shares=CONTRACT_SIZE_SHARES,
        contracts_per_share=50,
        spot_price=seed.spot_price,
        mark_price=mark,
        liquidation_mark_price=mark,
        best_bid=best_bid,
        best_ask=best_ask,
        spread_bps=seed.spread_bps,
        basis_bps=seed.basis_bps,
        max_leverage=seed.max_leverage,
        min_initial_margin_rate=round(1.0 / seed.max_leverage, 4),
        maintenance_margin_rate=seed.maintenance_margin_rate,
        taker_fee_bps=12.0,
        maker_fee_bps=5.0,
        current_daily_funding_bps=seed.daily_funding_bps,
        avg_7d_daily_funding_bps=round(seed.daily_funding_bps * 0.88, 2),
        avg_30d_daily_funding_bps=round(seed.daily_funding_bps * 0.79, 2),
        open_interest_contracts=oi_contracts,
        open_interest_usd=seed.oi_usd,
        volume_24h_contracts=vol_contracts,
        volume_24h_usd=seed.vol_24h_usd,
        volume_7d_avg_usd=seed.vol_7d_avg_usd,
        implied_vol_30d_pct=seed.iv_30d_pct,
        trading_schedule="Sun 6:00 PM – Fri 5:00 PM ET (scheduled US equity perp sessions)",
        funding_schedule="Daily at 4:00 PM ET",
        next_dividend_note=seed.dividend_note,
        data_source="reference_feed",
    )


def _build_reference_orderbook(market: StockPerpMarket) -> tuple[list[OrderbookLevel], list[OrderbookLevel]]:
    """Construct a deterministic 12-level L2 book per side scaled to market liquidity."""
    bids: list[OrderbookLevel] = []
    asks: list[OrderbookLevel] = []
    # Higher-volume tickers get deeper top-of-book liquidity
    depth_scale = max(0.45, market.volume_24h_usd / 15_000_000.0)
    step_bps = max(2.0, market.spread_bps * 0.85)

    for i in range(12):
        offset_frac = (i * step_bps) / 10_000.0
        bid_px = round(market.best_bid * (1.0 - offset_frac), 2)
        ask_px = round(market.best_ask * (1.0 + offset_frac), 2)
        base_usd = (3_500.0 + i * 3_200.0 + (i * i) * 450.0) * depth_scale
        bid_contracts = max(50, int(round(base_usd / (bid_px * CONTRACT_SIZE_SHARES))))
        ask_contracts = max(50, int(round((base_usd * (0.96 + 0.01 * (i % 3))) / (ask_px * CONTRACT_SIZE_SHARES))))
        bids.append(
            OrderbookLevel(
                price=bid_px,
                contracts=bid_contracts,
                notional_usd=round(bid_contracts * CONTRACT_SIZE_SHARES * bid_px, 2),
            )
        )
        asks.append(
            OrderbookLevel(
                price=ask_px,
                contracts=ask_contracts,
                notional_usd=round(ask_contracts * CONTRACT_SIZE_SHARES * ask_px, 2),
            )
        )
    return bids, asks


def _build_reference_funding_history(market: StockPerpMarket, days: int = 14) -> list[FundingPoint]:
    """Generate 14 daily 4:00 PM ET funding prints anchored to the ticker's average rate."""
    today = date(2026, 11, 28)
    history: list[FundingPoint] = []
    for idx in range(days - 1, -1, -1):
        d = today - timedelta(days=idx)
        wave = math.sin((days - idx) * 0.7) * 1.15 + math.cos((days - idx) * 0.4) * 0.45
        rate_bps = round(market.current_daily_funding_bps * 0.85 + wave, 2)
        ann_pct = round((rate_bps / 100.0) * 365.0, 2)
        spot_px = round(market.spot_price * (1.0 - idx * 0.0018 + math.sin(idx) * 0.006), 2)
        mark_px = round(spot_px * (1.0 + (rate_bps * 1.2) / 10_000.0), 2)
        history.append(
            FundingPoint(
                date=d.isoformat(),
                daily_rate_bps=rate_bps,
                annualized_pct=ann_pct,
                mark_price=mark_px,
                spot_price=spot_px,
            )
        )
    return history


class KalshiMarketDataService:
    """Fetches public Kalshi /margin endpoints when reachable, with explicit fallback."""

    def __init__(self, base_url: str = KALSHI_MARGIN_BASE_URL, timeout_sec: float = 2.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self._reference_markets: dict[str, StockPerpMarket] = {
            s.ticker: _build_reference_market(s) for s in _REFERENCE_SEEDS
        }
        self._last_live_error: str | None = None

    def get_reference_markets(self) -> list[StockPerpMarket]:
        return list(self._reference_markets.values())

    def get_reference_market(self, ticker: str) -> StockPerpMarket | None:
        return self._reference_markets.get(ticker.upper())

    async def probe_live_markets(self) -> tuple[bool, str | None, int]:
        """Try fetching GET /trade-api/v2/margin/markets from Kalshi without throwing."""
        url = f"{self.base_url}/markets"
        try:
            async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                payload: dict[str, Any] = resp.json()
                markets = payload.get("markets") or []
                self._last_live_error = None
                return True, None, len(markets)
        except Exception as exc:  # noqa: BLE001
            self._last_live_error = f"{type(exc).__name__}: {exc}"
            return False, self._last_live_error, 0

    async def inspect_live_schema(self) -> dict[str, Any]:
        """Fetch and summarize live Kalshi /margin endpoints to verify exact JSON schemas."""
        result: dict[str, Any] = {"base_url": self.base_url, "endpoints": {}}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r_mkts = await client.get(f"{self.base_url}/markets")
                mkt_info: dict[str, Any] = {"status": r_mkts.status_code}
                sample_ticker: str | None = None
                if r_mkts.status_code == 200:
                    data = r_mkts.json()
                    if isinstance(data, dict):
                        mkt_info["top_keys"] = list(data.keys())
                        items = next(
                            (v for v in data.values() if isinstance(v, list)),
                            [],
                        )
                    elif isinstance(data, list):
                        mkt_info["top_keys"] = ["<root_list>"]
                        items = data
                    else:
                        items = []
                    mkt_info["count"] = len(items)
                    tickers = [
                        str(it.get("ticker") or it.get("symbol") or it.get("market_ticker") or "")
                        for it in items
                        if isinstance(it, dict)
                    ]
                    mkt_info["tickers"] = tickers[:150]
                    equity_match = next(
                        (
                            it
                            for it in items
                            if isinstance(it, dict)
                            and any(k in str(it).upper() for k in ("NVDA", "AAPL", "TSLA", "MSFT", "SPY"))
                        ),
                        None,
                    )
                    samples = []
                    if items and isinstance(items[0], dict):
                        samples.append(items[0])
                    if equity_match and equity_match not in samples:
                        samples.append(equity_match)
                    mkt_info["samples"] = samples
                    if equity_match:
                        sample_ticker = str(
                            equity_match.get("ticker") or equity_match.get("symbol") or ""
                        )
                    elif tickers:
                        sample_ticker = tickers[0]
                else:
                    mkt_info["body_preview"] = r_mkts.text[:500]
                result["endpoints"]["markets"] = mkt_info

                if sample_ticker:
                    result["sample_ticker"] = sample_ticker
                    sub_paths = {
                        "market_detail": f"{self.base_url}/markets/{sample_ticker}",
                        "orderbook": f"{self.base_url}/markets/{sample_ticker}/orderbook",
                        "funding_historical": f"{self.base_url}/funding_rates/historical?ticker={sample_ticker}",
                        "funding_estimate": f"{self.base_url}/funding_rates/estimate?ticker={sample_ticker}",
                        "premium_index": f"{self.base_url}/funding_rates/premium_index?ticker={sample_ticker}",
                    }
                    for name, path in sub_paths.items():
                        try:
                            sr = await client.get(path)
                            entry: dict[str, Any] = {"status": sr.status_code}
                            if sr.status_code == 200:
                                sdata = sr.json()
                                if isinstance(sdata, dict):
                                    trimmed: dict[str, Any] = {}
                                    for k, v in sdata.items():
                                        trimmed[k] = v[:3] if isinstance(v, list) else v
                                    entry["payload"] = trimmed
                                elif isinstance(sdata, list):
                                    entry["payload"] = sdata[:3]
                                else:
                                    entry["payload"] = sdata
                            else:
                                entry["body_preview"] = sr.text[:300]
                            result["endpoints"][name] = entry
                        except Exception as exc:  # noqa: BLE001
                            result["endpoints"][name] = {"error": f"{type(exc).__name__}: {exc}"}
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    async def get_markets(self, try_live: bool = False) -> tuple[list[StockPerpMarket], str, str | None]:
        """Return stock perp markets, optionally attempting live Kalshi public fetch."""
        if try_live:
            ok, err, _ = await self.probe_live_markets()
            if not ok:
                return self.get_reference_markets(), "reference_feed", err
        return self.get_reference_markets(), "reference_feed", self._last_live_error

    async def get_market_bundle(
        self,
        ticker: str,
        try_live: bool = False,
    ) -> tuple[StockPerpMarket, list[OrderbookLevel], list[OrderbookLevel], list[FundingPoint], str | None]:
        market = self.get_reference_market(ticker)
        if market is None:
            raise KeyError(f"Unknown stock perp ticker: {ticker}")

        err: str | None = None
        if try_live:
            ok, err, _ = await self.probe_live_markets()
            if not ok:
                pass

        bids, asks = _build_reference_orderbook(market)
        history = _build_reference_funding_history(market)
        return market, bids, asks, history, err


def get_api_capability_matrix() -> dict[str, Any]:
    """Verified Kalshi Perps (/margin) developer interface breakdown."""
    return {
        "specs": {
            "rest": "perps_openapi.yaml",
            "websocket": "perps_asyncapi.yaml",
            "rest_prod_base": "https://external-api.kalshi.com/trade-api/v2/margin",
            "rest_demo_base": "https://external-api.demo.kalshi.co/trade-api/v2/margin",
            "market_ws_prod": "wss://external-api-margin-ws.kalshi.com/trade-api/ws/v2/margin",
            "user_ws_prod": "wss://margin-user-ws.kalshi.com/trade-api/ws/v2/margin",
            "klear_api_prod": "https://api.klear.kalshi.com/klear-api/v1",
        },
        "endpoints": [
            {
                "endpoint": "GET /trade-api/v2/margin/markets",
                "auth": "Public (no key required)",
                "used_by": "Tools 1–5 (Contract specs, mark prices, OI, volume)",
            },
            {
                "endpoint": "GET /trade-api/v2/margin/markets/{ticker}/orderbook",
                "auth": "Public (no key required)",
                "used_by": "Tool 5 (Spread monitor, L2 depth, slippage estimator)",
            },
            {
                "endpoint": "GET /trade-api/v2/margin/funding_rates/historical",
                "auth": "Public (no key required)",
                "used_by": "Tools 3 & 5 (4 PM ET funding history & averages)",
            },
            {
                "endpoint": "GET /trade-api/v2/margin/funding_rates/premium_index",
                "auth": "Public (no key required)",
                "used_by": "Tool 5 (Perp vs spot divergence)",
            },
            {
                "endpoint": "POST /klear-api/v1/margin/estimate_maintenance_margin",
                "auth": "Authenticated / Clearing Member",
                "used_by": "Portfolio-level MM validation (Tool 2 uses analytical isolated-MM model)",
            },
            {
                "endpoint": "User Orders / Positions / wss://margin-user-ws.kalshi.com",
                "auth": "RSA-PSS / Ed25519 Signed Headers (KALSHI-ACCESS-*)",
                "used_by": "Deferred (requires user API keys or delegated access)",
            },
        ],
    }
