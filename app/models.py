"""Pydantic request/response schemas for PerpPilot Tools 1–5."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

Side = Literal["long", "short"]
OrderType = Literal["taker", "maker"]
RoundingMode = Literal["floor", "nearest", "fractional"]
DataSource = Literal["live_kalshi_api", "reference_feed"]


class OrderbookLevel(BaseModel):
    price: float = Field(..., gt=0)
    contracts: float = Field(..., ge=0)
    notional_usd: float = Field(..., ge=0)


class FundingPoint(BaseModel):
    date: str
    daily_rate_bps: float
    annualized_pct: float
    mark_price: float
    spot_price: float


class StockPerpMarket(BaseModel):
    ticker: str
    underlying_symbol: str
    company_name: str
    sector: str
    asset_class: str = "Equities"
    contract_size_shares: float = 0.02
    underlying_multiplier: float = 1.0
    contracts_per_share: float = 50.0
    contract_price: float = 0.0
    spot_price: float
    mark_price: float
    liquidation_mark_price: float
    best_bid: float
    best_ask: float
    spread_bps: float
    basis_bps: float
    max_leverage: float
    min_initial_margin_rate: float
    maintenance_margin_rate: float
    taker_fee_bps: float = 12.0
    maker_fee_bps: float = 5.0
    current_daily_funding_bps: float
    avg_7d_daily_funding_bps: float
    avg_30d_daily_funding_bps: float
    open_interest_contracts: float
    open_interest_usd: float
    volume_24h_contracts: float
    volume_24h_usd: float
    volume_7d_avg_usd: float
    implied_vol_30d_pct: float
    fractional_trading_enabled: bool = True
    minimum_quantity: float = 0.01
    is_market_open: bool = True
    trading_schedule: str
    funding_schedule: str = "Daily at 4:00 PM ET"
    next_dividend_note: str
    data_source: DataSource = "reference_feed"


class PositionCalcRequest(BaseModel):
    ticker: str = "NVDA-PERP"
    side: Side = "long"
    margin_usd: float = Field(100.0, gt=0, le=10_000_000)
    leverage: float = Field(4.0, ge=1.0, le=20.0)
    entry_price: float = Field(..., gt=0)
    price_move_pct: float = Field(3.0, ge=-99.0, le=500.0)
    order_type: OrderType = "taker"
    entry_fee_bps: float | None = Field(default=None, ge=0, le=500)
    exit_fee_bps: float | None = Field(default=None, ge=0, le=500)
    maintenance_margin_rate: float | None = Field(default=None, gt=0, lt=0.95)
    rounding_mode: RoundingMode = "floor"
    daily_funding_bps: float = Field(default=0.0, ge=-500, le=500)
    holding_days: int = Field(default=0, ge=0, le=365)


class ScenarioRow(BaseModel):
    move_pct: float
    exit_price: float
    gross_pnl_usd: float
    fees_usd: float
    funding_usd: float
    net_pnl_usd: float
    net_roi_pct: float
    remaining_equity_usd: float
    maintenance_margin_usd: float
    liquidated: bool


class PositionCalcResponse(BaseModel):
    ticker: str
    side: Side
    contract_size_shares: float
    requested_margin_usd: float
    requested_leverage: float
    max_leverage_for_ticker: float
    leverage_exceeds_ticker_max: bool
    contracts: float
    shares_equivalent: float
    entry_price: float
    actual_notional_usd: float
    actual_initial_margin_usd: float
    unused_margin_usd: float
    effective_leverage: float
    entry_fee_bps: float
    exit_fee_bps: float
    entry_fee_usd: float
    exit_fee_usd: float
    baseline_round_trip_fee_usd: float
    fee_drag_pct_of_margin: float
    funding_cost_usd: float
    target_exit_price: float
    gross_pnl_usd: float
    net_pnl_usd: float
    net_roi_pct: float
    fee_breakeven_move_pct: float
    total_breakeven_move_pct: float
    liquidation_price: float
    distance_to_liq_pct: float
    maintenance_margin_rate: float
    warnings: list[str]
    scenarios: list[ScenarioRow]


class LiquidationSimRequest(BaseModel):
    ticker: str = "NVDA-PERP"
    side: Side = "long"
    margin_usd: float = Field(100.0, gt=0, le=10_000_000)
    extra_margin_usd: float = Field(0.0, ge=0, le=10_000_000)
    leverage: float = Field(4.0, ge=1.0, le=20.0)
    entry_price: float = Field(..., gt=0)
    shock_pct: float = Field(-4.0, ge=-95.0, le=300.0)
    maintenance_margin_rate: float = Field(0.10, gt=0.005, lt=0.95)
    entry_fee_bps: float = Field(12.0, ge=0, le=500)
    exit_fee_bps: float = Field(12.0, ge=0, le=500)
    accrued_funding_usd: float = Field(0.0, ge=-1_000_000, le=1_000_000)
    include_fees_in_margin: bool = True
    rounding_mode: RoundingMode = "floor"
    contract_unit_size: float | None = Field(default=None, gt=0)


class MarginBufferPoint(BaseModel):
    extra_margin_usd: float
    total_margin_usd: float
    effective_leverage: float
    liquidation_price: float
    buffer_from_entry_pct: float


class LiquidationSimResponse(BaseModel):
    ticker: str
    side: Side
    contracts: float
    shares_equivalent: float
    entry_price: float
    simulated_price: float
    shock_pct: float
    notional_at_entry_usd: float
    notional_at_sim_usd: float
    base_margin_usd: float
    extra_margin_usd: float
    total_allocated_margin_usd: float
    effective_collateral_usd: float
    effective_leverage: float
    liquidation_price: float
    zero_equity_price: float
    buffer_from_entry_pct: float
    distance_from_sim_to_liq_pct: float
    unrealized_pnl_usd: float
    equity_at_sim_usd: float
    maintenance_margin_at_sim_usd: float
    margin_utilization_pct: float
    health_status: Literal["safe", "caution", "danger", "liquidated"]
    is_liquidated: bool
    gap_through_warning: str | None
    buffer_comparison: list[MarginBufferPoint]


class FundingCalcRequest(BaseModel):
    ticker: str = "NVDA-PERP"
    side: Side = "long"
    margin_usd: float = Field(100.0, gt=0, le=10_000_000)
    leverage: float = Field(4.0, ge=1.0, le=20.0)
    entry_price: float = Field(..., gt=0)
    daily_funding_bps: float = Field(4.5, ge=-500, le=500)
    holding_days: int = Field(7, ge=1, le=365)
    order_type: OrderType = "taker"
    entry_fee_bps: float | None = Field(default=None, ge=0, le=500)
    exit_fee_bps: float | None = Field(default=None, ge=0, le=500)


class HorizonProjection(BaseModel):
    days: int
    cumulative_funding_usd: float
    round_trip_fees_usd: float
    total_carry_and_fees_usd: float
    pct_of_margin: float
    breakeven_move_pct: float
    breakeven_price: float


class FundingCalcResponse(BaseModel):
    ticker: str
    side: Side
    contracts: float
    actual_notional_usd: float
    actual_initial_margin_usd: float
    daily_funding_bps: float
    direction_label: Literal["you_pay", "you_receive", "neutral"]
    daily_funding_usd: float
    annualized_notional_apr_pct: float
    annualized_margin_apr_pct: float
    entry_fee_usd: float
    exit_fee_usd: float
    round_trip_fees_usd: float
    selected_horizon: HorizonProjection
    standard_horizons: list[HorizonProjection]
    daily_curve: list[HorizonProjection]


class ComparatorRequest(BaseModel):
    ticker: str = "NVDA-PERP"
    capital_usd: float = Field(1000.0, gt=0, le=10_000_000)
    perp_leverage: float = Field(4.0, ge=1.0, le=20.0)
    expected_move_pct: float = Field(5.0, ge=-90.0, le=300.0)
    holding_days: int = Field(14, ge=1, le=365)
    side: Side = "long"


class InstrumentScenario(BaseModel):
    instrument_id: Literal["stock", "kalshi_perp", "call_option", "trad_futures"]
    name: str
    supported_for_short: bool
    capital_deployed_usd: float
    notional_exposure_usd: float
    effective_leverage: float
    expiration: str
    trading_hours: str
    ownership_and_dividends: str
    downside_risk: str
    estimated_fees_and_carry_usd: float
    estimated_gross_pnl_usd: float
    estimated_net_pnl_usd: float
    estimated_net_roi_pct: float
    key_caveat: str


class ComparatorResponse(BaseModel):
    ticker: str
    underlying_symbol: str
    spot_price: float
    capital_usd: float
    expected_move_pct: float
    holding_days: int
    side: Side
    instruments: list[InstrumentScenario]


class SlippageEstimate(BaseModel):
    order_size_usd: float
    contracts_needed: int
    buy_avg_price: float | None
    buy_slippage_bps: float | None
    buy_filled_pct: float
    sell_avg_price: float | None
    sell_slippage_bps: float | None
    sell_filled_pct: float


class MarketIntelligenceResponse(BaseModel):
    market: StockPerpMarket
    bids: list[OrderbookLevel]
    asks: list[OrderbookLevel]
    bid_depth_1pct_usd: float
    ask_depth_1pct_usd: float
    orderbook_imbalance_pct: float
    volume_vs_7d_avg_ratio: float
    volume_spike_label: Literal["elevated", "normal", "quiet"]
    liquidity_score: int
    liquidity_verdict: str
    slippage_estimates: list[SlippageEstimate]
    funding_history: list[FundingPoint]
    basis_explanation: str
