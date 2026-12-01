"""Unit tests verifying Kalshi Stock Perps math invariants across Tools 1–5."""

from __future__ import annotations

import pytest

from app.engine import (
    build_market_intelligence,
    calculate_funding,
    calculate_position,
    compare_instruments,
    exact_liquidation_price,
    simulate_liquidation,
    size_kalshi_contracts,
)
from app.kalshi_client import (
    KalshiMarketDataService,
    _build_reference_funding_history,
    _build_reference_orderbook,
)
from app.models import (
    ComparatorRequest,
    FundingCalcRequest,
    LiquidationSimRequest,
    PositionCalcRequest,
)


def test_contract_sizing_0_02_shares() -> None:
    contracts, shares, notional, init_m, unused, warnings = size_kalshi_contracts(
        margin_usd=100.0,
        leverage=5.0,
        entry_price=100.0,
        rounding_mode="floor",
    )
    assert contracts == 250
    assert shares == pytest.approx(5.0)
    assert notional == pytest.approx(500.0)
    assert init_m == pytest.approx(100.0)
    assert unused == pytest.approx(0.0)
    assert warnings == []

    # Non-exact divisor: $400 target on $180 -> 111 contracts ($399.60 notional)
    c2, s2, n2, im2, u2, _ = size_kalshi_contracts(100.0, 4.0, 180.0, "floor")
    assert c2 == 111
    assert s2 == pytest.approx(2.22)
    assert n2 == pytest.approx(399.60)
    assert im2 == pytest.approx(99.90)
    assert u2 == pytest.approx(0.10)


def test_contract_sizing_min_clamp_warns() -> None:
    contracts, _, _, _, _, warnings = size_kalshi_contracts(1.0, 1.0, 500.0, "floor")
    assert contracts == 1
    assert len(warnings) >= 1


@pytest.mark.parametrize("side", ["long", "short"])
def test_exact_liquidation_equity_equals_maintenance_margin(side: str) -> None:
    entry = 200.0
    shares = 5.0
    collateral = 200.0
    mm_rate = 0.10
    close_fee_rate = 0.0012

    liq_px = exact_liquidation_price(side, entry, shares, collateral, mm_rate, close_fee_rate)
    if side == "long":
        pnl = shares * (liq_px - entry)
    else:
        pnl = shares * (entry - liq_px)

    close_fee = shares * liq_px * close_fee_rate
    remaining_equity = collateral + pnl - close_fee
    mm_required = shares * liq_px * mm_rate
    assert remaining_equity == pytest.approx(mm_required, abs=1e-6)


@pytest.mark.parametrize("side", ["long", "short"])
def test_breakeven_move_produces_zero_net_pnl(side: str) -> None:
    svc = KalshiMarketDataService()
    nvda = svc.get_reference_market("NVDA-PERP")
    assert nvda is not None

    initial = calculate_position(
        PositionCalcRequest(
            ticker="NVDA-PERP",
            side=side,
            margin_usd=250.0,
            leverage=4.0,
            entry_price=nvda.mark_price,
            price_move_pct=0.0,
            order_type="taker",
            daily_funding_bps=4.8,
            holding_days=7,
        ),
        market=nvda,
    )

    at_breakeven = calculate_position(
        PositionCalcRequest(
            ticker="NVDA-PERP",
            side=side,
            margin_usd=250.0,
            leverage=4.0,
            entry_price=nvda.mark_price,
            price_move_pct=initial.total_breakeven_move_pct,
            order_type="taker",
            daily_funding_bps=4.8,
            holding_days=7,
        ),
        market=nvda,
    )
    assert abs(at_breakeven.net_pnl_usd) < 0.05


def test_liquidation_simulator_extra_margin_widens_buffer() -> None:
    base = simulate_liquidation(
        LiquidationSimRequest(
            ticker="NVDA-PERP",
            side="long",
            margin_usd=100.0,
            extra_margin_usd=0.0,
            leverage=5.0,
            entry_price=180.0,
            shock_pct=-15.0,
            maintenance_margin_rate=0.10,
        )
    )
    padded = simulate_liquidation(
        LiquidationSimRequest(
            ticker="NVDA-PERP",
            side="long",
            margin_usd=100.0,
            extra_margin_usd=100.0,
            leverage=5.0,
            entry_price=180.0,
            shock_pct=-15.0,
            maintenance_margin_rate=0.10,
        )
    )
    assert base.is_liquidated is True
    assert base.gap_through_warning is not None
    assert padded.liquidation_price < base.liquidation_price
    assert padded.buffer_from_entry_pct > base.buffer_from_entry_pct
    assert padded.is_liquidated is False


def test_funding_direction_sign_flip_and_horizons() -> None:
    long_pos = calculate_funding(
        FundingCalcRequest(
            ticker="NVDA-PERP",
            side="long",
            margin_usd=100.0,
            leverage=4.0,
            entry_price=200.0,
            daily_funding_bps=5.0,
            holding_days=30,
        )
    )
    short_pos = calculate_funding(
        FundingCalcRequest(
            ticker="NVDA-PERP",
            side="short",
            margin_usd=100.0,
            leverage=4.0,
            entry_price=200.0,
            daily_funding_bps=5.0,
            holding_days=30,
        )
    )
    assert long_pos.direction_label == "you_pay"
    assert long_pos.daily_funding_usd > 0
    assert short_pos.direction_label == "you_receive"
    assert short_pos.daily_funding_usd < 0
    assert long_pos.selected_horizon.cumulative_funding_usd == pytest.approx(
        long_pos.daily_funding_usd * 30.0, abs=0.05
    )


def test_comparator_returns_all_four_and_caps_option_loss() -> None:
    svc = KalshiMarketDataService()
    tsla = svc.get_reference_market("TSLA-PERP")
    assert tsla is not None
    res = compare_instruments(
        ComparatorRequest(
            ticker="TSLA-PERP",
            capital_usd=1000.0,
            perp_leverage=10.0,  # Should cap to TSLA max_leverage (4.0x)
            expected_move_pct=-60.0,
            holding_days=14,
            side="long",
        ),
        market=tsla,
    )
    assert len(res.instruments) == 4
    by_id = {inst.instrument_id: inst for inst in res.instruments}
    assert by_id["kalshi_perp"].effective_leverage <= tsla.max_leverage
    assert by_id["call_option"].estimated_net_pnl_usd >= -1005.0


def test_market_intelligence_slippage_and_history() -> None:
    svc = KalshiMarketDataService()
    aapl = svc.get_reference_market("AAPL-PERP")
    assert aapl is not None
    bids, asks = _build_reference_orderbook(aapl)
    hist = _build_reference_funding_history(aapl, days=14)
    intel = build_market_intelligence(aapl, bids, asks, hist)

    assert 0 <= intel.liquidity_score <= 100
    assert len(intel.funding_history) == 14
    assert len(intel.slippage_estimates) == 4
    slips = [s.buy_slippage_bps for s in intel.slippage_estimates if s.buy_slippage_bps is not None]
    assert slips == sorted(slips)
