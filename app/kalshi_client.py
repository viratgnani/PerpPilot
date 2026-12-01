"""Kalshi Perps (/margin) market data client covering all active Kalshi contracts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, timedelta
import math
import os
import time
from typing import Any

import httpx

from app.engine import CONTRACT_SIZE_SHARES
from app.models import FundingPoint, OrderbookLevel, StockPerpMarket

KALSHI_MARGIN_BASE_URL = os.getenv(
    "KALSHI_MARGIN_BASE_URL",
    "https://external-api.kalshi.com/trade-api/v2/margin",
)
# When running locally where kalshi.com may be ISP-blocked, relay through the deployed Render instance.
# Disabled automatically on Render (RENDER env var is set) or when relay=false.
DEFAULT_RELAY_URL = "" if os.getenv("RENDER") else os.getenv(
    "KALSHI_RELAY_URL",
    "https://perppilot-wpp3.onrender.com",
)

_EQUITY_META: dict[str, tuple[str, str, float, str]] = {
    "NVDA": ("NVIDIA Corp.", "Semiconductors", 48.0, "Quarterly ~$0.01/sh; cash adjustment on ex-date."),
    "AAPL": ("Apple Inc.", "Consumer Tech", 24.0, "Quarterly ~$0.25/sh; longs receive & shorts pay cash adjustment."),
    "TSLA": ("Tesla Inc.", "Automotive / AI", 62.0, "No regular cash dividend; corporate splits adjust contract ratios."),
    "MSFT": ("Microsoft Corp.", "Cloud & AI", 25.0, "Quarterly ~$0.83/sh; cash adjustment applied on ex-date."),
    "AMZN": ("Amazon.com Inc.", "E-Commerce / Cloud", 31.0, "No regular cash dividend."),
    "META": ("Meta Platforms Inc.", "Digital Media", 36.0, "Quarterly ~$0.50/sh; cash adjustment on ex-date."),
    "GOOGL": ("Alphabet Inc.", "Internet & AI", 29.0, "Quarterly ~$0.20/sh; cash adjustment on ex-date."),
    "AMD": ("Advanced Micro Devices", "Semiconductors", 52.0, "No regular cash dividend."),
    "PLTR": ("Palantir Technologies", "Enterprise AI", 64.0, "No regular cash dividend."),
    "SPY": ("SPDR S&P 500 ETF", "US Large Cap Index", 15.0, "Quarterly ETF distribution; cash adjustment on ex-date."),
    "QQQ": ("Invesco QQQ Trust", "Nasdaq-100 ETF", 20.0, "Quarterly ETF distribution; cash adjustment on ex-date."),
}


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
    _TickerSeed("KXNVDAPERP", "NVDA", "NVIDIA Corp.", "Semiconductors", 157.44, 0.6, 4.4, 3.22, 0.155, 0.32, 18_450_000.0, 24_900_000.0, 16_200_000.0, 48.0, _EQUITY_META["NVDA"][3]),
    _TickerSeed("KXAAPLPERP", "AAPL", "Apple Inc.", "Consumer Tech", 352.03, -1.4, 4.4, 4.96, 0.10, -0.19, 485_820.0, 8_450_918.0, 7_900_000.0, 24.0, _EQUITY_META["AAPL"][3]),
    _TickerSeed("KXTSLAPERP", "TSLA", "Tesla Inc.", "Automotive / AI", 336.80, -5.4, 6.5, 4.0, 0.125, -3.6, 16_700_000.0, 28_400_000.0, 19_100_000.0, 62.0, _EQUITY_META["TSLA"][3]),
    _TickerSeed("KXMSFTPERP", "MSFT", "Microsoft Corp.", "Cloud & AI", 421.10, 2.4, 3.8, 6.0, 0.085, 2.1, 9_800_000.0, 8_600_000.0, 8_900_000.0, 25.0, _EQUITY_META["MSFT"][3]),
    _TickerSeed("KXAMZNPERP", "AMZN", "Amazon.com Inc.", "E-Commerce / Cloud", 207.90, 4.3, 4.8, 5.0, 0.10, 3.2, 8_900_000.0, 9_300_000.0, 8_400_000.0, 31.0, _EQUITY_META["AMZN"][3]),
    _TickerSeed("KXMETAPERP", "META", "Meta Platforms Inc.", "Digital Media", 635.00, 6.0, 5.8, 4.58, 0.109, 3.03, 7_400_000.0, 7_100_000.0, 9_800_000.0, 36.0, _EQUITY_META["META"][3]),
    _TickerSeed("KXSPYPERP", "SPY", "SPDR S&P 500 ETF", "US Large Cap Index", 596.40, 1.8, 2.4, 6.4, 0.08, 1.6, 22_300_000.0, 19_500_000.0, 18_200_000.0, 15.0, _EQUITY_META["SPY"][3]),
)

_TICKER_ALIASES: dict[str, str] = {
    "NVDA-PERP": "KXNVDAPERP",
    "AAPL-PERP": "KXAAPLPERP",
    "TSLA-PERP": "KXTSLAPERP",
    "MSFT-PERP": "KXMSFTPERP",
    "AMZN-PERP": "KXAMZNPERP",
    "META-PERP": "KXMETAPERP",
    "SPY-PERP": "KXSPYPERP",
}


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _round_px(px: float) -> float:
    if px == 0:
        return 0.0
    a = abs(px)
    if a < 0.01:
        return round(px, 8)
    if a < 1.0:
        return round(px, 4)
    return round(px, 2)


def _build_reference_market(seed: _TickerSeed) -> StockPerpMarket:
    mark = round(seed.spot_price * (1.0 + seed.basis_bps / 10_000.0), 2)
    half_spread = mark * (seed.spread_bps / 20_000.0)
    best_bid = round(mark - half_spread, 2)
    best_ask = round(mark + half_spread, 2)
    contract_px = round(mark * CONTRACT_SIZE_SHARES, 4)
    oi_contracts = round(seed.oi_usd / contract_px, 2) if contract_px > 0 else 0.0
    vol_contracts = round(seed.vol_24h_usd / contract_px, 2) if contract_px > 0 else 0.0

    return StockPerpMarket(
        ticker=seed.ticker,
        underlying_symbol=seed.symbol,
        company_name=seed.company_name,
        sector=seed.sector,
        asset_class="Equities",
        contract_size_shares=CONTRACT_SIZE_SHARES,
        underlying_multiplier=1.0,
        contracts_per_share=50.0,
        contract_price=contract_px,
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
        fractional_trading_enabled=True,
        minimum_quantity=0.01,
        is_market_open=True,
        trading_schedule="Sun 6:00 PM – Fri 5:00 PM ET (scheduled US equity perp sessions)",
        funding_schedule="Daily at 4:00 PM ET",
        next_dividend_note=seed.dividend_note,
        data_source="reference_feed",
    )


def _build_reference_orderbook(market: StockPerpMarket) -> tuple[list[OrderbookLevel], list[OrderbookLevel]]:
    bids: list[OrderbookLevel] = []
    asks: list[OrderbookLevel] = []
    depth_scale = max(0.45, market.volume_24h_usd / 15_000_000.0)
    step_bps = max(2.0, market.spread_bps * 0.85)
    unit_size = market.contract_size_shares * market.underlying_multiplier

    for i in range(12):
        offset_frac = (i * step_bps) / 10_000.0
        bid_px = _round_px(market.best_bid * (1.0 - offset_frac))
        ask_px = _round_px(market.best_ask * (1.0 + offset_frac))
        base_usd = (3_500.0 + i * 3_200.0 + (i * i) * 450.0) * depth_scale
        bid_contracts = round(base_usd / (bid_px * unit_size), 2)
        ask_contracts = round((base_usd * (0.96 + 0.01 * (i % 3))) / (ask_px * unit_size), 2)
        bids.append(
            OrderbookLevel(
                price=bid_px,
                contracts=bid_contracts,
                notional_usd=round(bid_contracts * unit_size * bid_px, 2),
            )
        )
        asks.append(
            OrderbookLevel(
                price=ask_px,
                contracts=ask_contracts,
                notional_usd=round(ask_contracts * unit_size * ask_px, 2),
            )
        )
    return bids, asks


def _build_reference_funding_history(market: StockPerpMarket, days: int = 14) -> list[FundingPoint]:
    today = date(2026, 12, 1)
    history: list[FundingPoint] = []
    for idx in range(days - 1, -1, -1):
        d = today - timedelta(days=idx)
        wave = math.sin((days - idx) * 0.7) * 1.15 + math.cos((days - idx) * 0.4) * 0.45
        rate_bps = round(market.current_daily_funding_bps * 0.85 + wave, 2)
        ann_pct = round((rate_bps / 100.0) * 365.0, 2)
        spot_px = _round_px(market.spot_price * (1.0 - idx * 0.0018 + math.sin(idx) * 0.006))
        mark_px = _round_px(spot_px * (1.0 + (rate_bps * 1.2) / 10_000.0))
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


def parse_live_market(
    raw: dict[str, Any],
    funding_bps: float | None = None,
    avg_7d_funding_bps: float | None = None,
    equities_only: bool = False,
) -> StockPerpMarket | None:
    """Parse any active perpetual/margin market object from Kalshi GET /margin/markets."""
    if raw.get("status") != "active":
        return None
    asset_class = str(raw.get("asset_class") or "Other").strip()
    if equities_only and asset_class != "Equities":
        return None

    ticker = str(raw.get("ticker") or "").strip()
    if not ticker:
        return None

    symbol = str(raw.get("title") or ticker.replace("KX", "").replace("PERP", "")).upper()
    contract_size = _safe_float(raw.get("contract_size"), CONTRACT_SIZE_SHARES)
    if contract_size <= 0:
        contract_size = CONTRACT_SIZE_SHARES
    underlying_mult = _safe_float(raw.get("underlying_multiplier"), 1.0)
    if underlying_mult <= 0:
        underlying_mult = 1.0
    unit_size = contract_size * underlying_mult
    scale = 1.0 / unit_size

    raw_mark = _safe_float((raw.get("settlement_mark_price") or {}).get("price"), _safe_float(raw.get("price")))
    if raw_mark <= 0:
        return None
    raw_liq_mark = _safe_float((raw.get("liquidation_mark_price") or {}).get("price"), raw_mark)
    raw_spot = _safe_float((raw.get("reference_price") or {}).get("price"), raw_mark)
    raw_bid = _safe_float(raw.get("bid"), raw_mark)
    raw_ask = _safe_float(raw.get("ask"), raw_mark)

    mark_price = _round_px(raw_mark * scale)
    liq_mark_price = _round_px(raw_liq_mark * scale)
    spot_price = _round_px(raw_spot * scale)
    best_bid = _round_px(raw_bid * scale)
    best_ask = _round_px(raw_ask * scale)

    mid = (raw_bid + raw_ask) / 2.0
    spread_bps = round(((raw_ask - raw_bid) / mid) * 10_000.0, 2) if mid > 0 and raw_ask >= raw_bid else 0.0
    basis_bps = round(((raw_mark - raw_spot) / raw_spot) * 10_000.0, 2) if raw_spot > 0 else 0.0

    max_leverage = round(max(1.0, _safe_float(raw.get("leverage_estimate"), 4.0)), 2)
    min_im = round(1.0 / max_leverage, 4)
    mm_rate = round(min_im * 0.5, 4)

    oi_contracts = round(_safe_float(raw.get("open_interest")), 2)
    oi_usd = round(_safe_float(raw.get("open_interest_notional_value_dollars"), oi_contracts * raw_mark), 2)
    vol_24h_contracts = round(_safe_float(raw.get("volume_24h")), 2)
    vol_24h_usd = round(_safe_float(raw.get("volume_24h_notional_value_dollars"), vol_24h_contracts * raw_mark), 2)

    total_vol_usd = _safe_float(raw.get("volume_notional_value_dollars"), vol_24h_usd)
    est_avg_vol = (
        round(max(vol_24h_usd * 0.65, min(vol_24h_usd * 1.4, total_vol_usd / 30.0)), 2)
        if total_vol_usd > 0
        else vol_24h_usd
    )

    daily_fund = round(funding_bps if funding_bps is not None else basis_bps * 0.5, 3)
    avg_7d_fund = round(avg_7d_funding_bps if avg_7d_funding_bps is not None else daily_fund, 3)

    meta = _EQUITY_META.get(symbol)
    company_name = meta[0] if meta else f"{symbol} ({asset_class})"
    sector = meta[1] if meta else asset_class
    iv_30d = meta[2] if meta else (55.0 if asset_class == "Crypto" else 35.0)
    div_note = meta[3] if meta else (
        "Cash adjustment applied on ex-dividend dates."
        if asset_class == "Equities"
        else f"{asset_class} perpetual/margin contract settled in USD."
    )

    schedule = raw.get("schedule") or {}
    is_open = bool(schedule.get("is_open", True))

    return StockPerpMarket(
        ticker=ticker,
        underlying_symbol=symbol,
        company_name=company_name,
        sector=sector,
        asset_class=asset_class,
        contract_size_shares=contract_size,
        underlying_multiplier=underlying_mult,
        contracts_per_share=round(scale, 4),
        contract_price=round(raw_mark, 4),
        spot_price=spot_price,
        mark_price=mark_price,
        liquidation_mark_price=liq_mark_price,
        best_bid=best_bid,
        best_ask=best_ask,
        spread_bps=spread_bps,
        basis_bps=basis_bps,
        max_leverage=max_leverage,
        min_initial_margin_rate=min_im,
        maintenance_margin_rate=mm_rate,
        taker_fee_bps=12.0,
        maker_fee_bps=5.0,
        current_daily_funding_bps=daily_fund,
        avg_7d_daily_funding_bps=avg_7d_fund,
        avg_30d_daily_funding_bps=avg_7d_fund,
        open_interest_contracts=oi_contracts,
        open_interest_usd=oi_usd,
        volume_24h_contracts=vol_24h_contracts,
        volume_24h_usd=vol_24h_usd,
        volume_7d_avg_usd=est_avg_vol,
        implied_vol_30d_pct=iv_30d,
        fractional_trading_enabled=bool(raw.get("fractional_trading_enabled", True)),
        minimum_quantity=_safe_float(raw.get("minimum_quantity"), 0.01),
        is_market_open=is_open,
        trading_schedule="Open now (live Kalshi schedule)" if is_open else "Scheduled Closure / Closed",
        funding_schedule="Daily at 4:00 PM ET (21:00 UTC)" if asset_class == "Equities" else "Kalshi Margin Funding Schedule",
        next_dividend_note=div_note,
        data_source="live_kalshi_api",
    )


def parse_live_equity_market(
    raw: dict[str, Any],
    funding_bps: float | None = None,
    avg_7d_funding_bps: float | None = None,
) -> StockPerpMarket | None:
    """Backward-compatible wrapper filtering to Equities only."""
    return parse_live_market(raw, funding_bps, avg_7d_funding_bps, equities_only=True)


def parse_live_orderbook(
    payload: dict[str, Any],
    unit_size: float = CONTRACT_SIZE_SHARES,
) -> tuple[list[OrderbookLevel], list[OrderbookLevel]]:
    """Parse Kalshi /orderbook response: bids descending (best first), asks ascending (best first)."""
    ob = payload.get("orderbook") or {}
    scale = 1.0 / unit_size if unit_size > 0 else 50.0

    def _convert(levels: list[Any], reverse_sort: bool) -> list[OrderbookLevel]:
        parsed: list[tuple[float, float]] = []
        for entry in levels:
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                continue
            raw_px = _safe_float(entry[0])
            qty = _safe_float(entry[1])
            if raw_px > 0 and qty > 0:
                parsed.append((raw_px, qty))
        parsed.sort(key=lambda pair: pair[0], reverse=reverse_sort)
        return [
            OrderbookLevel(
                price=_round_px(raw_px * scale),
                contracts=round(qty, 2),
                notional_usd=round(raw_px * qty, 2),
            )
            for raw_px, qty in parsed[:25]
        ]

    return _convert(ob.get("bids") or [], True), _convert(ob.get("asks") or [], False)


def parse_live_funding_history(
    payload: dict[str, Any],
    unit_size: float = CONTRACT_SIZE_SHARES,
) -> list[FundingPoint]:
    """Parse Kalshi /funding_rates/historical payload into chronological daily points."""
    items = payload.get("funding_rates") or []
    scale = 1.0 / unit_size if unit_size > 0 else 50.0
    ordered = sorted(items, key=lambda it: str(it.get("funding_time") or ""))
    points: list[FundingPoint] = []
    for it in ordered[-14:]:
        ts = str(it.get("funding_time") or "")
        rate_bps = round(_safe_float(it.get("funding_rate")) * 10_000.0, 3)
        ann_pct = round((rate_bps / 100.0) * 365.0, 2)
        mark_px = _round_px(_safe_float(it.get("mark_price")) * scale)
        points.append(
            FundingPoint(
                date=ts[:10] if len(ts) >= 10 else ts,
                daily_rate_bps=rate_bps,
                annualized_pct=ann_pct,
                mark_price=mark_px,
                spot_price=mark_px,
            )
        )
    return points


class KalshiMarketDataService:
    """Fetches all active Kalshi /margin contracts directly or via optional relay, with fallback."""

    def __init__(
        self,
        base_url: str = KALSHI_MARGIN_BASE_URL,
        timeout_sec: float = 2.5,
        relay_url: str = DEFAULT_RELAY_URL,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.relay_url = relay_url.rstrip("/")
        self._reference_markets: dict[str, StockPerpMarket] = {
            s.ticker: _build_reference_market(s) for s in _REFERENCE_SEEDS
        }
        self._live_markets: dict[str, StockPerpMarket] = {}
        self._live_cache_ts: float = 0.0
        self._live_fail_ts: float = 0.0
        self._last_live_error: str | None = None
        self._via_relay: bool = False

    def _resolve_ticker(self, ticker: str, pool: dict[str, StockPerpMarket]) -> str:
        up = ticker.upper()
        if up in pool:
            return up
        alias = _TICKER_ALIASES.get(up)
        if alias and alias in pool:
            return alias
        return up

    def get_reference_markets(self) -> list[StockPerpMarket]:
        return list(self._reference_markets.values())

    def get_cached_or_reference_market(self, ticker: str) -> StockPerpMarket | None:
        if self._live_markets:
            key = self._resolve_ticker(ticker, self._live_markets)
            if key in self._live_markets:
                return self._live_markets[key]
        key = self._resolve_ticker(ticker, self._reference_markets)
        return self._reference_markets.get(key)

    async def _fetch_live_markets(
        self,
        force_refresh: bool = False,
        allow_relay: bool = True,
    ) -> tuple[bool, str | None]:
        now = time.monotonic()
        if not force_refresh:
            if self._live_markets and (now - self._live_cache_ts) < 15.0:
                return True, None
            if self._last_live_error and (now - self._live_fail_ts) < 30.0:
                return False, self._last_live_error

        # 1. Try direct Kalshi Margin API
        url = f"{self.base_url}/markets"
        try:
            async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                payload: dict[str, Any] = resp.json()
                raw_markets = payload.get("markets") or []
                parsed: list[StockPerpMarket] = []
                for raw in raw_markets:
                    if isinstance(raw, dict):
                        m = parse_live_market(raw, equities_only=False)
                        if m is not None:
                            parsed.append(m)
                if not parsed:
                    raise ValueError("Kalshi /margin/markets returned zero active contracts.")
                parsed.sort(key=lambda m: m.volume_24h_usd, reverse=True)
                self._live_markets = {m.ticker: m for m in parsed}
                self._live_cache_ts = now
                self._last_live_error = None
                self._via_relay = False
                return True, None
        except Exception as direct_exc:  # noqa: BLE001
            direct_err = f"{type(direct_exc).__name__}: {direct_exc}"

        # 2. If running locally where Kalshi is blocked, optionally fetch live snapshot from Render relay
        if allow_relay and self.relay_url:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    r_relay = await client.get(
                        f"{self.relay_url}/api/v1/markets",
                        params={"live": "true", "relay": "false", "refresh": "true" if force_refresh else "false"},
                    )
                    r_relay.raise_for_status()
                    rdata = r_relay.json()
                    if rdata.get("data_source") == "live_kalshi_api" and rdata.get("markets"):
                        parsed_relay = [StockPerpMarket.model_validate(m) for m in rdata["markets"]]
                        self._live_markets = {m.ticker: m for m in parsed_relay}
                        self._live_cache_ts = now
                        self._last_live_error = None
                        self._via_relay = True
                        return True, None
            except Exception as relay_exc:  # noqa: BLE001
                direct_err = f"{direct_err}; Relay failed: {type(relay_exc).__name__}: {relay_exc}"

        self._last_live_error = direct_err
        self._live_fail_ts = now
        return False, direct_err

    async def get_markets(
        self,
        try_live: bool = True,
        force_refresh: bool = False,
        allow_relay: bool = True,
    ) -> tuple[list[StockPerpMarket], str, str | None]:
        """Return all live Kalshi perp contracts when reachable, else reference feed."""
        if try_live:
            ok, err = await self._fetch_live_markets(force_refresh=force_refresh, allow_relay=allow_relay)
            if ok and self._live_markets:
                return list(self._live_markets.values()), "live_kalshi_api", None
            return self.get_reference_markets(), "reference_feed", err
        return self.get_reference_markets(), "reference_feed", self._last_live_error

    async def get_market_bundle(
        self,
        ticker: str,
        try_live: bool = True,
        allow_relay: bool = True,
    ) -> tuple[StockPerpMarket, list[OrderbookLevel], list[OrderbookLevel], list[FundingPoint], str | None]:
        if try_live:
            ok, err = await self._fetch_live_markets(force_refresh=False, allow_relay=allow_relay)
            if ok and self._live_markets:
                live_key = self._resolve_ticker(ticker, self._live_markets)
                market = self._live_markets.get(live_key)
                if market is not None:
                    # If local host relies on Render relay, fetch live orderbook & funding bundle via relay
                    if self._via_relay and allow_relay and self.relay_url:
                        try:
                            async with httpx.AsyncClient(timeout=10.0) as client:
                                rr = await client.get(
                                    f"{self.relay_url}/api/v1/intelligence/{live_key}",
                                    params={"live": "true", "relay": "false"},
                                )
                                rr.raise_for_status()
                                b = rr.json()
                                live_m = StockPerpMarket.model_validate(b["market"])
                                self._live_markets[live_key] = live_m
                                return (
                                    live_m,
                                    [OrderbookLevel.model_validate(x) for x in b["bids"]],
                                    [OrderbookLevel.model_validate(x) for x in b["asks"]],
                                    [FundingPoint.model_validate(x) for x in b["funding_history"]],
                                    None,
                                )
                        except Exception:  # noqa: BLE001
                            pass
                    else:
                        try:
                            unit_size = market.contract_size_shares * market.underlying_multiplier
                            async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                                ob_req = client.get(f"{self.base_url}/markets/{live_key}/orderbook")
                                hist_req = client.get(f"{self.base_url}/funding_rates/historical?ticker={live_key}&limit=14")
                                est_req = client.get(f"{self.base_url}/funding_rates/estimate?ticker={live_key}")
                                ob_resp, hist_resp, est_resp = await asyncio.gather(ob_req, hist_req, est_req)

                            bids: list[OrderbookLevel] = []
                            asks: list[OrderbookLevel] = []
                            if ob_resp.status_code == 200:
                                bids, asks = parse_live_orderbook(ob_resp.json(), unit_size)

                            history: list[FundingPoint] = []
                            if hist_resp.status_code == 200:
                                history = parse_live_funding_history(hist_resp.json(), unit_size)

                            est_bps: float | None = None
                            if est_resp.status_code == 200:
                                est_rate = est_resp.json().get("funding_rate")
                                if est_rate is not None:
                                    est_bps = round(float(est_rate) * 10_000.0, 3)

                            if est_bps is not None or history:
                                avg_7d = (
                                    round(sum(p.daily_rate_bps for p in history[-7:]) / min(7, len(history)), 3)
                                    if history
                                    else market.avg_7d_daily_funding_bps
                                )
                                current_fund = est_bps if est_bps is not None else history[-1].daily_rate_bps
                                market = market.model_copy(
                                    update={
                                        "current_daily_funding_bps": current_fund,
                                        "avg_7d_daily_funding_bps": avg_7d,
                                        "avg_30d_daily_funding_bps": avg_7d,
                                    }
                                )
                                self._live_markets[live_key] = market

                            if not bids or not asks:
                                bids, asks = _build_reference_orderbook(market)
                            if not history:
                                history = _build_reference_funding_history(market)
                            return market, bids, asks, history, None
                        except Exception as exc:  # noqa: BLE001
                            err = f"{type(exc).__name__}: {exc}"
                            bids, asks = _build_reference_orderbook(market)
                            history = _build_reference_funding_history(market)
                            return market, bids, asks, history, err

        ref_key = self._resolve_ticker(ticker, self._reference_markets)
        market = self._reference_markets.get(ref_key)
        if market is None:
            raise KeyError(f"Unknown stock perp ticker: {ticker}")
        bids, asks = _build_reference_orderbook(market)
        history = _build_reference_funding_history(market)
        return market, bids, asks, history, self._last_live_error

    async def inspect_live_schema(self) -> dict[str, Any]:
        """Fetch and summarize live Kalshi /margin endpoints across all asset classes."""
        result: dict[str, Any] = {"base_url": self.base_url, "endpoints": {}}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r_mkts = await client.get(f"{self.base_url}/markets")
                mkt_info: dict[str, Any] = {"status": r_mkts.status_code}
                if r_mkts.status_code == 200:
                    data = r_mkts.json()
                    items = data.get("markets") or [] if isinstance(data, dict) else []
                    mkt_info["count"] = len(items)
                    by_class: dict[str, int] = {}
                    for it in items:
                        if isinstance(it, dict):
                            ac = str(it.get("asset_class") or "Other")
                            by_class[ac] = by_class.get(ac, 0) + 1
                    mkt_info["by_asset_class"] = by_class
                result["endpoints"]["markets"] = mkt_info
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result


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
                "used_by": "Tools 1–5 (All active Kalshi perps: mark/spot, max leverage, OI, 24h vol)",
            },
            {
                "endpoint": "GET /trade-api/v2/margin/markets/{ticker}/orderbook",
                "auth": "Public (no key required)",
                "used_by": "Tool 5 (Live L2 bids/asks, spread monitor, slippage estimator)",
            },
            {
                "endpoint": "GET /trade-api/v2/margin/funding_rates/historical",
                "auth": "Public (no key required)",
                "used_by": "Tools 3 & 5 (Daily 21:00 UTC / 4 PM ET funding history)",
            },
            {
                "endpoint": "GET /trade-api/v2/margin/funding_rates/estimate",
                "auth": "Public (no key required)",
                "used_by": "Tools 1, 3 & 5 (Next funding estimate)",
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
