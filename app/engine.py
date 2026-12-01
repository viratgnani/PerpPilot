"""Deterministic Kalshi Stock Perp risk, liquidation, funding, and intelligence engine."""

from __future__ import annotations

import math
from typing import Sequence

from app.models import (
    ComparatorRequest,
    ComparatorResponse,
    FundingCalcRequest,
    FundingCalcResponse,
    FundingPoint,
    HorizonProjection,
    InstrumentScenario,
    LiquidationSimRequest,
    LiquidationSimResponse,
    MarginBufferPoint,
    MarketIntelligenceResponse,
    OrderbookLevel,
    PositionCalcRequest,
    PositionCalcResponse,
    ScenarioRow,
    SlippageEstimate,
    StockPerpMarket,
)

CONTRACT_SIZE_SHARES = 0.02
DEFAULT_TAKER_FEE_BPS = 12.0
DEFAULT_MAKER_FEE_BPS = 5.0


def _resolve_fee_bps(order_type: str, override_bps: float | None, default_taker: float, default_maker: float) -> float:
    if override_bps is not None:
        return override_bps
    return default_taker if order_type == "taker" else default_maker


def _round_price(px: float) -> float:
    if px == 0:
        return 0.0
    abs_px = abs(px)
    if abs_px < 0.01:
        return round(px, 8)
    if abs_px < 1.0:
        return round(px, 4)
    return round(px, 2)


def size_kalshi_contracts(
    margin_usd: float,
    leverage: float,
    entry_price: float,
    rounding_mode: str = "floor",
    contract_unit_size: float = CONTRACT_SIZE_SHARES,
) -> tuple[float, float, float, float, float, list[str]]:
    """Convert USD margin + leverage into Kalshi contracts (whole or 0.01 fractional)."""
    warnings: list[str] = []
    unit_size = contract_unit_size if contract_unit_size > 0 else CONTRACT_SIZE_SHARES
    contract_notional = entry_price * unit_size
    target_notional = margin_usd * leverage
    raw_contracts = target_notional / contract_notional

    if rounding_mode == "fractional":
        contracts = max(0.01, math.floor(raw_contracts * 100.0) / 100.0)
        if raw_contracts < 0.01:
            warnings.append(
                f"Target notional (${target_notional:,.2f}) is below minimum 0.01 Kalshi contract "
                f"(${contract_notional * 0.01:,.4f}); clamped to 0.01 contract."
            )
    elif raw_contracts < 1.0:
        contracts = 1.0
        warnings.append(
            f"Target notional (${target_notional:,.2f}) is below 1 Kalshi contract "
            f"(${contract_notional:,.2f} for {unit_size:g} units); clamped to minimum 1 contract."
        )
    elif rounding_mode == "nearest":
        contracts = float(max(1, round(raw_contracts)))
    else:
        contracts = float(max(1, math.floor(raw_contracts)))

    shares_equivalent = contracts * unit_size
    actual_notional = shares_equivalent * entry_price
    actual_initial_margin = actual_notional / leverage
    unused_margin = max(0.0, margin_usd - actual_initial_margin)
    if actual_initial_margin > margin_usd + 1e-6:
        warnings.append(
            f"Contract sizing requires ${actual_initial_margin:,.2f} initial margin "
            f"(${actual_initial_margin - margin_usd:,.2f} above your ${margin_usd:,.2f} input)."
        )
    return contracts, shares_equivalent, actual_notional, actual_initial_margin, unused_margin, warnings


def exact_liquidation_price(
    side: str,
    entry_price: float,
    shares: float,
    effective_collateral_usd: float,
    maintenance_margin_rate: float,
    close_fee_rate: float = 0.0,
) -> float:
    """Solve E(P) - close_fee(P) = MM(P) exactly for liquidation mark price."""
    if shares <= 0:
        return 0.0
    collateral_per_share = effective_collateral_usd / shares
    if side == "long":
        denom = 1.0 - maintenance_margin_rate - close_fee_rate
        if denom <= 0:
            return entry_price
        return max(0.0, (entry_price - collateral_per_share) / denom)
    denom = 1.0 + maintenance_margin_rate + close_fee_rate
    return max(0.0, (entry_price + collateral_per_share) / denom)


def exact_breakeven_move_pct(
    side: str,
    entry_fee_rate: float,
    exit_fee_rate: float,
    funding_cost_usd: float,
    entry_notional_usd: float,
) -> float:
    """Solve exact % move where Net PnL equals zero after entry/exit fees and funding."""
    if entry_notional_usd <= 0:
        return 0.0
    funding_ratio = funding_cost_usd / entry_notional_usd
    numerator = entry_fee_rate + exit_fee_rate + funding_ratio
    if side == "long":
        denom = 1.0 - exit_fee_rate
        return (numerator / denom) * 100.0 if denom > 0 else 0.0
    denom = 1.0 + exit_fee_rate
    return -(numerator / denom) * 100.0


def funding_direction_sign(side: str, daily_funding_bps: float) -> int:
    """Positive daily_funding_bps means longs pay shorts; negative means shorts pay longs."""
    if daily_funding_bps == 0:
        return 0
    if side == "long":
        return 1 if daily_funding_bps > 0 else -1
    return 1 if daily_funding_bps < 0 else -1


def calculate_position(
    req: PositionCalcRequest,
    market: StockPerpMarket | None = None,
) -> PositionCalcResponse:
    """Tool 1: Kalshi Stock Perp Position, Exposure, Fee & Scenario Calculator."""
    default_taker = market.taker_fee_bps if market else DEFAULT_TAKER_FEE_BPS
    default_maker = market.maker_fee_bps if market else DEFAULT_MAKER_FEE_BPS
    max_lev = market.max_leverage if market else 5.0
    mm_rate = (
        req.maintenance_margin_rate
        if req.maintenance_margin_rate is not None
        else (market.maintenance_margin_rate if market else 0.10)
    )

    entry_fee_bps = _resolve_fee_bps(req.order_type, req.entry_fee_bps, default_taker, default_maker)
    exit_fee_bps = _resolve_fee_bps(req.order_type, req.exit_fee_bps, default_taker, default_maker)
    r_entry = entry_fee_bps / 10_000.0
    r_exit = exit_fee_bps / 10_000.0

    unit_size = (
        market.contract_size_shares * market.underlying_multiplier
        if market
        else CONTRACT_SIZE_SHARES
    )
    contracts, shares, notional, init_margin, unused_margin, warnings = size_kalshi_contracts(
        req.margin_usd,
        req.leverage,
        req.entry_price,
        req.rounding_mode,
        unit_size,
    )

    leverage_exceeds = req.leverage > max_lev + 1e-9
    if leverage_exceeds:
        warnings.append(
            f"Requested {req.leverage:.2f}x exceeds {req.ticker}'s typical max leverage ({max_lev:.2f}x)."
        )

    effective_leverage = notional / req.margin_usd if req.margin_usd > 0 else req.leverage
    entry_fee_usd = notional * r_entry

    target_exit_price = req.entry_price * (1.0 + req.price_move_pct / 100.0)
    exit_notional = shares * target_exit_price
    exit_fee_usd = exit_notional * r_exit
    baseline_rt_fee = notional * (r_entry + r_exit)
    fee_drag_pct_of_margin = (baseline_rt_fee / init_margin) * 100.0 if init_margin > 0 else 0.0

    sign = funding_direction_sign(req.side, req.daily_funding_bps)
    funding_cost_usd = notional * (abs(req.daily_funding_bps) / 10_000.0) * sign * req.holding_days

    direction_mult = 1.0 if req.side == "long" else -1.0
    gross_pnl_usd = direction_mult * shares * (target_exit_price - req.entry_price)
    net_pnl_usd = gross_pnl_usd - entry_fee_usd - exit_fee_usd - funding_cost_usd
    net_roi_pct = (net_pnl_usd / init_margin) * 100.0 if init_margin > 0 else 0.0

    fee_be_pct = exact_breakeven_move_pct(req.side, r_entry, r_exit, 0.0, notional)
    total_be_pct = exact_breakeven_move_pct(req.side, r_entry, r_exit, funding_cost_usd, notional)

    effective_collateral = init_margin - entry_fee_usd - funding_cost_usd
    liq_price = exact_liquidation_price(
        req.side,
        req.entry_price,
        shares,
        effective_collateral,
        mm_rate,
        r_exit,
    )
    distance_to_liq_pct = ((liq_price - req.entry_price) / req.entry_price) * 100.0

    scenario_moves = [-15.0, -10.0, -5.0, -3.0, -1.0, 1.0, 3.0, 5.0, 10.0, 15.0]
    scenarios: list[ScenarioRow] = []
    for mv in scenario_moves:
        px = req.entry_price * (1.0 + mv / 100.0)
        sc_gross = direction_mult * shares * (px - req.entry_price)
        sc_exit_fee = shares * px * r_exit
        sc_total_fees = entry_fee_usd + sc_exit_fee
        sc_net = sc_gross - sc_total_fees - funding_cost_usd
        sc_equity = init_margin + sc_gross - entry_fee_usd - sc_exit_fee - funding_cost_usd
        sc_mm = shares * px * mm_rate
        liquidated = (
            sc_equity <= sc_mm
            or (req.side == "long" and px <= liq_price)
            or (req.side == "short" and px >= liq_price)
        )
        scenarios.append(
            ScenarioRow(
                move_pct=mv,
                exit_price=_round_price(px),
                gross_pnl_usd=round(sc_gross, 2),
                fees_usd=round(sc_total_fees, 2),
                funding_usd=round(funding_cost_usd, 2),
                net_pnl_usd=round(sc_net, 2),
                net_roi_pct=round((sc_net / init_margin) * 100.0, 2) if init_margin > 0 else 0.0,
                remaining_equity_usd=round(sc_equity, 2),
                maintenance_margin_usd=round(sc_mm, 2),
                liquidated=liquidated,
            )
        )

    return PositionCalcResponse(
        ticker=req.ticker,
        side=req.side,
        contract_size_shares=unit_size,
        requested_margin_usd=round(req.margin_usd, 2),
        requested_leverage=round(req.leverage, 2),
        max_leverage_for_ticker=round(max_lev, 2),
        leverage_exceeds_ticker_max=leverage_exceeds,
        contracts=contracts,
        shares_equivalent=round(shares, 6),
        entry_price=_round_price(req.entry_price),
        actual_notional_usd=round(notional, 2),
        actual_initial_margin_usd=round(init_margin, 2),
        unused_margin_usd=round(unused_margin, 2),
        effective_leverage=round(effective_leverage, 2),
        entry_fee_bps=round(entry_fee_bps, 2),
        exit_fee_bps=round(exit_fee_bps, 2),
        entry_fee_usd=round(entry_fee_usd, 2),
        exit_fee_usd=round(exit_fee_usd, 2),
        baseline_round_trip_fee_usd=round(baseline_rt_fee, 2),
        fee_drag_pct_of_margin=round(fee_drag_pct_of_margin, 2),
        funding_cost_usd=round(funding_cost_usd, 2),
        target_exit_price=_round_price(target_exit_price),
        gross_pnl_usd=round(gross_pnl_usd, 2),
        net_pnl_usd=round(net_pnl_usd, 2),
        net_roi_pct=round(net_roi_pct, 2),
        fee_breakeven_move_pct=round(fee_be_pct, 3),
        total_breakeven_move_pct=round(total_be_pct, 3),
        liquidation_price=_round_price(liq_price),
        distance_to_liq_pct=round(distance_to_liq_pct, 2),
        maintenance_margin_rate=round(mm_rate, 4),
        warnings=warnings,
        scenarios=scenarios,
    )


def simulate_liquidation(req: LiquidationSimRequest) -> LiquidationSimResponse:
    """Tool 2: Visual Liquidation Simulator with Maintenance Margin & Gap-Through Analysis."""
    unit_size = req.contract_unit_size or CONTRACT_SIZE_SHARES
    contracts, shares, notional_entry, init_margin, _, _ = size_kalshi_contracts(
        req.margin_usd,
        req.leverage,
        req.entry_price,
        req.rounding_mode,
        unit_size,
    )
    total_allocated_margin = init_margin + req.extra_margin_usd
    r_entry = req.entry_fee_bps / 10_000.0
    r_exit = req.exit_fee_bps / 10_000.0
    entry_fee = notional_entry * r_entry if req.include_fees_in_margin else 0.0
    close_fee_rate = r_exit if req.include_fees_in_margin else 0.0

    effective_collateral = total_allocated_margin - entry_fee - req.accrued_funding_usd
    effective_leverage = notional_entry / total_allocated_margin if total_allocated_margin > 0 else req.leverage

    liq_price = exact_liquidation_price(
        req.side,
        req.entry_price,
        shares,
        effective_collateral,
        req.maintenance_margin_rate,
        close_fee_rate,
    )
    zero_eq_price = exact_liquidation_price(
        req.side,
        req.entry_price,
        shares,
        effective_collateral,
        0.0,
        close_fee_rate,
    )

    sim_price = req.entry_price * (1.0 + req.shock_pct / 100.0)
    notional_sim = shares * sim_price
    direction_mult = 1.0 if req.side == "long" else -1.0
    unrealized_pnl = direction_mult * shares * (sim_price - req.entry_price)
    close_fee_sim = notional_sim * close_fee_rate
    equity_sim = effective_collateral + unrealized_pnl - close_fee_sim
    mm_sim = notional_sim * req.maintenance_margin_rate

    is_liquidated = (
        equity_sim <= mm_sim
        or (req.side == "long" and sim_price <= liq_price)
        or (req.side == "short" and sim_price >= liq_price)
    )

    if equity_sim <= 0:
        margin_util_pct = 100.0
    else:
        margin_util_pct = min(100.0, max(0.0, (mm_sim / equity_sim) * 100.0))

    if is_liquidated:
        health_status = "liquidated"
    elif margin_util_pct >= 75.0:
        health_status = "danger"
    elif margin_util_pct >= 50.0:
        health_status = "caution"
    else:
        health_status = "safe"

    buffer_from_entry_pct = (abs(liq_price - req.entry_price) / req.entry_price) * 100.0
    if is_liquidated:
        dist_sim_to_liq_pct = 0.0
    elif req.side == "long":
        dist_sim_to_liq_pct = max(0.0, ((sim_price - liq_price) / sim_price) * 100.0)
    else:
        dist_sim_to_liq_pct = max(0.0, ((liq_price - sim_price) / sim_price) * 100.0)

    gap_warning: str | None = None
    if is_liquidated:
        if (req.side == "long" and sim_price < zero_eq_price) or (req.side == "short" and sim_price > zero_eq_price):
            gap_warning = (
                f"Gap-through risk: A sudden reopen at ${sim_price:,.2f} jumps past both your "
                f"liquidation mark (${liq_price:,.2f}) and zero-equity level (${zero_eq_price:,.2f}). "
                f"Stop-losses cannot guarantee a fill inside a market-closure gap."
            )
        else:
            gap_warning = (
                f"Maintenance margin breached: Remaining equity (${equity_sim:,.2f}) fell below "
                f"maintenance margin (${mm_sim:,.2f}), triggering liquidation at ${liq_price:,.2f}."
            )

    extra_steps = [0.0, 25.0, 50.0, 100.0, 200.0]
    if req.extra_margin_usd not in extra_steps and req.extra_margin_usd > 0:
        extra_steps = sorted(set(extra_steps + [req.extra_margin_usd]))

    buffer_comparison: list[MarginBufferPoint] = []
    for extra in extra_steps:
        tot_m = init_margin + extra
        eff_coll = tot_m - entry_fee - req.accrued_funding_usd
        lp = exact_liquidation_price(
            req.side,
            req.entry_price,
            shares,
            eff_coll,
            req.maintenance_margin_rate,
            close_fee_rate,
        )
        buf_pct = (abs(lp - req.entry_price) / req.entry_price) * 100.0
        buffer_comparison.append(
            MarginBufferPoint(
                extra_margin_usd=round(extra, 2),
                total_margin_usd=round(tot_m, 2),
                effective_leverage=round(notional_entry / tot_m, 2) if tot_m > 0 else req.leverage,
                liquidation_price=_round_price(lp),
                buffer_from_entry_pct=round(buf_pct, 2),
            )
        )

    return LiquidationSimResponse(
        ticker=req.ticker,
        side=req.side,
        contracts=contracts,
        shares_equivalent=round(shares, 6),
        entry_price=_round_price(req.entry_price),
        simulated_price=_round_price(sim_price),
        shock_pct=round(req.shock_pct, 2),
        notional_at_entry_usd=round(notional_entry, 2),
        notional_at_sim_usd=round(notional_sim, 2),
        base_margin_usd=round(init_margin, 2),
        extra_margin_usd=round(req.extra_margin_usd, 2),
        total_allocated_margin_usd=round(total_allocated_margin, 2),
        effective_collateral_usd=round(effective_collateral, 2),
        effective_leverage=round(effective_leverage, 2),
        liquidation_price=_round_price(liq_price),
        zero_equity_price=_round_price(zero_eq_price),
        buffer_from_entry_pct=round(buffer_from_entry_pct, 2),
        distance_from_sim_to_liq_pct=round(dist_sim_to_liq_pct, 2),
        unrealized_pnl_usd=round(unrealized_pnl, 2),
        equity_at_sim_usd=round(equity_sim, 2),
        maintenance_margin_at_sim_usd=round(mm_sim, 2),
        margin_utilization_pct=round(margin_util_pct, 1),
        health_status=health_status,
        is_liquidated=is_liquidated,
        gap_through_warning=gap_warning,
        buffer_comparison=buffer_comparison,
    )


def calculate_funding(
    req: FundingCalcRequest,
    market: StockPerpMarket | None = None,
) -> FundingCalcResponse:
    """Tool 3: Daily 4 PM ET Funding & Multi-Day Holding Cost Projector."""
    default_taker = market.taker_fee_bps if market else DEFAULT_TAKER_FEE_BPS
    default_maker = market.maker_fee_bps if market else DEFAULT_MAKER_FEE_BPS
    entry_bps = _resolve_fee_bps(req.order_type, req.entry_fee_bps, default_taker, default_maker)
    exit_bps = _resolve_fee_bps(req.order_type, req.exit_fee_bps, default_taker, default_maker)
    r_entry = entry_bps / 10_000.0
    r_exit = exit_bps / 10_000.0
    unit_size = (
        market.contract_size_shares * market.underlying_multiplier
        if market
        else CONTRACT_SIZE_SHARES
    )

    contracts, _, notional, init_margin, _, _ = size_kalshi_contracts(
        req.margin_usd,
        req.leverage,
        req.entry_price,
        "floor",
        unit_size,
    )

    entry_fee = notional * r_entry
    exit_fee = notional * r_exit
    rt_fees = entry_fee + exit_fee

    sign = funding_direction_sign(req.side, req.daily_funding_bps)
    if sign > 0:
        direction_label = "you_pay"
    elif sign < 0:
        direction_label = "you_receive"
    else:
        direction_label = "neutral"

    daily_funding_usd = notional * (abs(req.daily_funding_bps) / 10_000.0) * sign
    ann_notional_apr = (abs(req.daily_funding_bps) / 100.0) * 365.0 * (1 if sign >= 0 else -1)
    ann_margin_apr = ann_notional_apr * (notional / init_margin if init_margin > 0 else req.leverage)

    def _project(days: int) -> HorizonProjection:
        cum_funding = daily_funding_usd * days
        total_cost = rt_fees + cum_funding
        pct_margin = (total_cost / init_margin) * 100.0 if init_margin > 0 else 0.0
        be_move = exact_breakeven_move_pct(req.side, r_entry, r_exit, cum_funding, notional)
        be_price = req.entry_price * (1.0 + be_move / 100.0)
        return HorizonProjection(
            days=days,
            cumulative_funding_usd=round(cum_funding, 2),
            round_trip_fees_usd=round(rt_fees, 2),
            total_carry_and_fees_usd=round(total_cost, 2),
            pct_of_margin=round(pct_margin, 2),
            breakeven_move_pct=round(be_move, 3),
            breakeven_price=round(be_price, 2),
        )

    selected = _project(req.holding_days)
    standard = [_project(d) for d in (1, 7, 30, 90)]
    curve_days = sorted(set([1, 3, 7, 14, 21, 30, 45, 60, 75, 90, req.holding_days]))
    daily_curve = [_project(d) for d in curve_days if d <= 365]

    return FundingCalcResponse(
        ticker=req.ticker,
        side=req.side,
        contracts=contracts,
        actual_notional_usd=round(notional, 2),
        actual_initial_margin_usd=round(init_margin, 2),
        daily_funding_bps=round(req.daily_funding_bps, 2),
        direction_label=direction_label,
        daily_funding_usd=round(daily_funding_usd, 2),
        annualized_notional_apr_pct=round(ann_notional_apr, 2),
        annualized_margin_apr_pct=round(ann_margin_apr, 2),
        entry_fee_usd=round(entry_fee, 2),
        exit_fee_usd=round(exit_fee, 2),
        round_trip_fees_usd=round(rt_fees, 2),
        selected_horizon=selected,
        standard_horizons=standard,
        daily_curve=daily_curve,
    )


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_call_price(spot: float, strike: float, t_years: float, rate: float, vol: float) -> float:
    """Black-Scholes European call price for illustrative option comparison."""
    if t_years <= 0:
        return max(0.0, spot - strike)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    return spot * _norm_cdf(d1) - strike * math.exp(-rate * t_years) * _norm_cdf(d2)


def _bs_put_price(spot: float, strike: float, t_years: float, rate: float, vol: float) -> float:
    """Black-Scholes European put price for short-direction option comparison."""
    if t_years <= 0:
        return max(0.0, strike - spot)
    call_px = _bs_call_price(spot, strike, t_years, rate, vol)
    return call_px - spot + strike * math.exp(-rate * t_years)


def compare_instruments(req: ComparatorRequest, market: StockPerpMarket) -> ComparatorResponse:
    """Tool 4: Compare Cash Stock vs Kalshi Stock Perp vs Options vs Traditional Futures."""
    spot = market.spot_price
    move_frac = req.expected_move_pct / 100.0
    end_spot = spot * (1.0 + move_frac)
    direction = 1.0 if req.side == "long" else -1.0

    # 1. Cash Stock (1x unlevered long; or 2x Reg-T / borrow fee if short)
    stock_notional = req.capital_usd
    stock_gross = direction * stock_notional * move_frac
    # Shorting cash stock incurs ~1% annualized borrow cost; long spot zero commission
    stock_carry = (stock_notional * 0.01 * (req.holding_days / 365.0)) if req.side == "short" else 0.0
    stock_net = stock_gross - stock_carry
    stock_roi = (stock_net / req.capital_usd) * 100.0

    # 2. Kalshi Stock Perp
    effective_lev = min(req.perp_leverage, market.max_leverage)
    unit_size = market.contract_size_shares * market.underlying_multiplier
    _, _, perp_notional, perp_margin, _, _ = size_kalshi_contracts(
        req.capital_usd, effective_lev, market.mark_price, "floor", unit_size
    )
    r_taker = market.taker_fee_bps / 10_000.0
    perp_fees = perp_notional * r_taker + (perp_notional * (1.0 + move_frac)) * r_taker
    sign = funding_direction_sign(req.side, market.current_daily_funding_bps)
    perp_funding = perp_notional * (abs(market.current_daily_funding_bps) / 10_000.0) * sign * req.holding_days
    perp_carry_and_fees = perp_fees + perp_funding
    perp_gross = direction * perp_notional * move_frac
    perp_net = perp_gross - perp_carry_and_fees
    perp_roi = (perp_net / perp_margin) * 100.0 if perp_margin > 0 else 0.0

    # 3. 30-DTE ATM Option (Call for long, Put for short; clamped if holding_days >= 30)
    iv = market.implied_vol_30d_pct / 100.0
    rf = 0.045
    t0 = max(30, req.holding_days + 7) / 365.0
    t1 = max(0.0, t0 - (req.holding_days / 365.0))
    opt_pricer = _bs_call_price if req.side == "long" else _bs_put_price
    opt_entry = opt_pricer(spot, spot, t0, rf, iv)
    opt_exit = opt_pricer(end_spot, spot, t1, rf, iv)
    opt_units = req.capital_usd / opt_entry if opt_entry > 0 else 0.0
    opt_notional = opt_units * spot
    opt_fee = max(0.65, (opt_units / 100.0) * 0.65 * 2.0)
    opt_net = (opt_exit - opt_entry) * opt_units - opt_fee
    # Estimate theta decay portion at unchanged price
    opt_flat_exit = opt_pricer(spot, spot, t1, rf, iv)
    opt_theta_cost = (opt_entry - opt_flat_exit) * opt_units + opt_fee
    opt_roi = (opt_net / req.capital_usd) * 100.0

    # 4. Traditional Index/Single-Stock Futures (illustrative ~5x margin, quarterly expiry)
    fut_lev = min(5.0, max(2.0, effective_lev))
    fut_notional = req.capital_usd * fut_lev
    fut_gross = direction * fut_notional * move_frac
    # Futures embed risk-free rate in basis (~4.5% annualized cost for longs, benefit for shorts)
    fut_basis_carry = direction * fut_notional * rf * (req.holding_days / 365.0)
    fut_fees = max(2.50, fut_notional * 0.0002)
    fut_total_cost = fut_fees + fut_basis_carry
    fut_net = fut_gross - fut_total_cost
    fut_roi = (fut_net / req.capital_usd) * 100.0

    instruments = [
        InstrumentScenario(
            instrument_id="stock",
            name="Actual Shares (Brokerage)",
            supported_for_short=True,
            capital_deployed_usd=round(req.capital_usd, 2),
            notional_exposure_usd=round(stock_notional, 2),
            effective_leverage=1.0,
            expiration="None (perpetual ownership)",
            trading_hours="9:30 AM – 4:00 PM ET + extended hours",
            ownership_and_dividends="Full share ownership, voting rights, direct dividends",
            downside_risk="Capped at 100% loss for long; uncapped if shorting shares",
            estimated_fees_and_carry_usd=round(stock_carry, 2),
            estimated_gross_pnl_usd=round(stock_gross, 2),
            estimated_net_pnl_usd=round(stock_net, 2),
            estimated_net_roi_pct=round(stock_roi, 2),
            key_caveat="Shorting requires margin account + share locate & stock borrow fees.",
        ),
        InstrumentScenario(
            instrument_id="kalshi_perp",
            name=f"Kalshi Stock Perp ({effective_lev:.1f}x)",
            supported_for_short=True,
            capital_deployed_usd=round(perp_margin, 2),
            notional_exposure_usd=round(perp_notional, 2),
            effective_leverage=round(effective_lev, 2),
            expiration="No expiry (daily 4:00 PM ET funding)",
            trading_hours=market.trading_schedule,
            ownership_and_dividends="Synthetic price exposure (0.02 shares/contract); cash dividend adjustments",
            downside_risk=f"Isolated margin; liquidated if equity breaches {market.maintenance_margin_rate*100:.1f}% MM",
            estimated_fees_and_carry_usd=round(perp_carry_and_fees, 2),
            estimated_gross_pnl_usd=round(perp_gross, 2),
            estimated_net_pnl_usd=round(perp_net, 2),
            estimated_net_roi_pct=round(perp_roi, 2),
            key_caveat="Taker/maker fees apply to full leveraged notional; daily funding accrues at 4 PM ET.",
        ),
        InstrumentScenario(
            instrument_id="call_option",
            name=f"ATM {'Call' if req.side == 'long' else 'Put'} Option (~{int(t0*365)} DTE)",
            supported_for_short=True,
            capital_deployed_usd=round(req.capital_usd, 2),
            notional_exposure_usd=round(opt_notional, 2),
            effective_leverage=round(opt_notional / req.capital_usd, 2) if req.capital_usd > 0 else 1.0,
            expiration=f"Fixed expiry ({int(t0*365)} DTE)",
            trading_hours="9:30 AM – 4:00 PM ET only (no extended hours)",
            ownership_and_dividends="No ownership or dividends (priced into option)",
            downside_risk="Max loss capped at premium paid (no margin call or liquidation)",
            estimated_fees_and_carry_usd=round(opt_theta_cost, 2),
            estimated_gross_pnl_usd=round(opt_net + opt_fee, 2),
            estimated_net_pnl_usd=round(opt_net, 2),
            estimated_net_roi_pct=round(opt_roi, 2),
            key_caveat=f"Time decay (theta) erodes value daily (~${opt_theta_cost:,.2f} over {req.holding_days}d at {market.implied_vol_30d_pct:.0f}% IV).",
        ),
        InstrumentScenario(
            instrument_id="trad_futures",
            name=f"Traditional Futures (~{fut_lev:.1f}x)",
            supported_for_short=True,
            capital_deployed_usd=round(req.capital_usd, 2),
            notional_exposure_usd=round(fut_notional, 2),
            effective_leverage=round(fut_lev, 2),
            expiration="Fixed quarterly expiry (must roll contracts)",
            trading_hours="Nearly 24/5 (CME Globex / exchange schedule)",
            ownership_and_dividends="No direct share ownership; dividends priced into futures basis",
            downside_risk="Mark-to-market variation margin; can owe beyond initial margin on extreme gaps",
            estimated_fees_and_carry_usd=round(fut_total_cost, 2),
            estimated_gross_pnl_usd=round(fut_gross, 2),
            estimated_net_pnl_usd=round(fut_net, 2),
            estimated_net_roi_pct=round(fut_roi, 2),
            key_caveat="Large contract minimums (often $10k–$200k+ notional) & quarterly roll friction.",
        ),
    ]

    return ComparatorResponse(
        ticker=market.ticker,
        underlying_symbol=market.underlying_symbol,
        spot_price=round(spot, 2),
        capital_usd=round(req.capital_usd, 2),
        expected_move_pct=round(req.expected_move_pct, 2),
        holding_days=req.holding_days,
        side=req.side,
        instruments=instruments,
    )


def _walk_orderbook_slippage(
    levels: Sequence[OrderbookLevel],
    order_size_usd: float,
    reference_mid: float,
    is_buy: bool,
) -> tuple[float | None, float | None, float]:
    """Walk ask (buy) or bid (sell) L2 book to compute VWAP execution & slippage in bps."""
    if order_size_usd <= 0 or reference_mid <= 0 or not levels:
        return None, None, 0.0

    remaining_usd = order_size_usd
    total_shares = 0.0
    total_spent = 0.0

    for lvl in levels:
        if remaining_usd <= 1e-9:
            break
        lvl_usd = lvl.notional_usd
        take_usd = min(remaining_usd, lvl_usd)
        take_shares = take_usd / lvl.price
        total_shares += take_shares
        total_spent += take_usd
        remaining_usd -= take_usd

    if total_shares <= 0:
        return None, None, 0.0

    vwap = total_spent / total_shares
    filled_pct = (total_spent / order_size_usd) * 100.0
    if is_buy:
        slip_bps = ((vwap - reference_mid) / reference_mid) * 10_000.0
    else:
        slip_bps = ((reference_mid - vwap) / reference_mid) * 10_000.0
    return round(vwap, 3), round(max(0.0, slip_bps), 2), round(filled_pct, 1)


def build_market_intelligence(
    market: StockPerpMarket,
    bids: list[OrderbookLevel],
    asks: list[OrderbookLevel],
    funding_history: list[FundingPoint],
) -> MarketIntelligenceResponse:
    """Tool 5: Compute L2 depth, spread health, slippage estimates, and volume spike signals."""
    mid = (market.best_bid + market.best_ask) / 2.0
    bid_1pct = sum(lvl.notional_usd for lvl in bids if lvl.price >= mid * 0.99)
    ask_1pct = sum(lvl.notional_usd for lvl in asks if lvl.price <= mid * 1.01)
    total_1pct = bid_1pct + ask_1pct
    imbalance_pct = ((bid_1pct - ask_1pct) / total_1pct) * 100.0 if total_1pct > 0 else 0.0

    vol_ratio = (
        market.volume_24h_usd / market.volume_7d_avg_usd
        if market.volume_7d_avg_usd > 0
        else 1.0
    )
    if vol_ratio >= 1.35:
        spike_label = "elevated"
    elif vol_ratio <= 0.70:
        spike_label = "quiet"
    else:
        spike_label = "normal"

    # Liquidity score (0–100): rewards tight spreads + deep 1% book + healthy 24h volume
    spread_score = max(0.0, 40.0 - market.spread_bps * 1.6)
    depth_score = min(35.0, (min(bid_1pct, ask_1pct) / 200_000.0) * 35.0)
    vol_score = min(25.0, (market.volume_24h_usd / 15_000_000.0) * 25.0)
    liq_score = int(round(min(100.0, spread_score + depth_score + vol_score)))

    if liq_score >= 75:
        verdict = "Deep & Tight — Suitable for market or limit orders on typical retail sizes"
    elif liq_score >= 50:
        verdict = "Moderate Depth — Limit orders recommended above $5,000 notional"
    else:
        verdict = "Thin Book — Use resting limit orders to avoid spread slippage"

    slippage_estimates: list[SlippageEstimate] = []
    unit_size = market.contract_size_shares * market.underlying_multiplier
    for size_usd in (500.0, 2_500.0, 10_000.0, 25_000.0):
        contracts_needed = max(1, round(size_usd / (mid * unit_size))) if mid * unit_size > 0 else 1
        buy_vwap, buy_bps, buy_fill = _walk_orderbook_slippage(asks, size_usd, mid, True)
        sell_vwap, sell_bps, sell_fill = _walk_orderbook_slippage(bids, size_usd, mid, False)
        slippage_estimates.append(
            SlippageEstimate(
                order_size_usd=size_usd,
                contracts_needed=contracts_needed,
                buy_avg_price=buy_vwap,
                buy_slippage_bps=buy_bps,
                buy_filled_pct=buy_fill,
                sell_avg_price=sell_vwap,
                sell_slippage_bps=sell_bps,
                sell_filled_pct=sell_fill,
            )
        )

    if market.basis_bps > 2.0:
        basis_exp = (
            f"{market.ticker} trades at +{market.basis_bps:.1f} bps above spot (${market.spot_price:,.2f}), "
            f"indicating net long demand; at 4:00 PM ET, longs typically pay shorts to pull the perp back toward spot."
        )
    elif market.basis_bps < -2.0:
        basis_exp = (
            f"{market.ticker} trades at {market.basis_bps:.1f} bps below spot (${market.spot_price:,.2f}), "
            f"indicating net short pressure; at 4:00 PM ET, shorts typically pay longs."
        )
    else:
        basis_exp = (
            f"{market.ticker} is tightly anchored to spot (${market.spot_price:,.2f}) within "
            f"{abs(market.basis_bps):.1f} bps."
        )

    return MarketIntelligenceResponse(
        market=market,
        bids=bids,
        asks=asks,
        bid_depth_1pct_usd=round(bid_1pct, 2),
        ask_depth_1pct_usd=round(ask_1pct, 2),
        orderbook_imbalance_pct=round(imbalance_pct, 1),
        volume_vs_7d_avg_ratio=round(vol_ratio, 2),
        volume_spike_label=spike_label,
        liquidity_score=liq_score,
        liquidity_verdict=verdict,
        slippage_estimates=slippage_estimates,
        funding_history=funding_history,
        basis_explanation=basis_exp,
    )
