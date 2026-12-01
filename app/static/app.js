(() => {
  const state = {
    markets: [],
    filteredMarkets: [],
    marketMap: {},
    assetClass: "ALL",
    selectedTicker: "KXNVDAPERP",
    posSide: "long",
    liqSide: "long",
    fundSide: "long",
    cmpSide: "long",
    lastPositionInput: null,
  };

  const $ = (id) => document.getElementById(id);
  const fmtUsd = (n, signed = false) => {
    const a = Math.abs(n);
    const dec = a > 0 && a < 0.01 ? 6 : a > 0 && a < 1 ? 4 : 2;
    const abs = a.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec });
    if (!signed) return n < 0 ? `-$${abs}` : `$${abs}`;
    return n >= 0 ? `+$${abs}` : `-$${abs}`;
  };
  const fmtPct = (n, signed = true, digits = 2) => {
    const abs = Math.abs(n).toFixed(digits);
    if (!signed) return `${n.toFixed(digits)}%`;
    return n >= 0 ? `+${abs}%` : `-${abs}%`;
  };

  async function apiGet(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  }

  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  }

  function currentMarket() {
    return state.marketMap[state.selectedTicker] || state.markets[0];
  }

  function updateHeaderTicker() {
    const m = currentMarket();
    if (!m) return;
    const unitSize = m.contract_size_shares * (m.underlying_multiplier || 1);
    const contractPx = m.contract_price > 0 ? m.contract_price : m.mark_price * unitSize;
    $("hdr-contract-px").textContent = `$${contractPx.toFixed(4)} (${Number(unitSize.toPrecision(6))})`;
    $("hdr-mark").textContent = fmtUsd(m.mark_price);
    $("hdr-spot").textContent = fmtUsd(m.spot_price);
    $("hdr-bid-ask").textContent = `${fmtUsd(m.best_bid)} / ${fmtUsd(m.best_ask)}`;
    $("hdr-lev").textContent = `${m.max_leverage.toFixed(2)}x`;
    $("hdr-fund").textContent = `${m.current_daily_funding_bps >= 0 ? "+" : ""}${m.current_daily_funding_bps.toFixed(2)} bps`;

    const pxDec = m.mark_price < 1 ? 4 : 2;
    $("pos-price").value = m.mark_price.toFixed(pxDec);
    $("liq-entry").value = m.mark_price.toFixed(pxDec);
    $("liq-mm-rate").value = (m.maintenance_margin_rate * 100).toFixed(1);
    $("fund-rate").value = m.current_daily_funding_bps.toFixed(2);

    const cappedLev = Math.min(Number($("pos-leverage").value), m.max_leverage);
    $("pos-leverage").max = Math.max(6.5, m.max_leverage).toFixed(1);
    $("pos-leverage").value = cappedLev;
    $("pos-lev-badge").textContent = `${cappedLev.toFixed(1)}x`;
    $("liq-leverage").value = cappedLev;
    $("liq-lev-badge").textContent = `${cappedLev.toFixed(1)}x`;
    $("fund-leverage").value = cappedLev;
    $("cmp-lev").value = cappedLev;
  }

  function updateFeedBadge(dataSource, count, err) {
    const badge = $("data-source-badge");
    if (dataSource === "live_kalshi_api") {
      badge.className = "status-pill status-live";
      badge.textContent = `Live Kalshi API (${count} Contracts)`;
      badge.title = "Live data from Kalshi /trade-api/v2/margin";
    } else {
      badge.className = "status-pill status-ref";
      badge.textContent = "Reference Feed";
      badge.title = err || "Using reference perp feed";
    }
  }

  function bindSegmented(containerId, onChange) {
    const root = $(containerId);
    root.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        root.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        onChange(btn.dataset.val);
      });
    });
  }

  function setupTabs() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        $(`tab-${btn.dataset.tab}`).classList.add("active");
      });
    });
  }

  // ---------------- TOOL 1 ----------------
  async function refreshPosition() {
    const m = currentMarket();
    if (!m) return;
    const payload = {
      ticker: m.ticker,
      side: state.posSide,
      margin_usd: Math.max(1, Number($("pos-margin").value) || 100),
      leverage: Math.max(1, Number($("pos-leverage").value) || 1),
      entry_price: Math.max(0.000001, Number($("pos-price").value) || m.mark_price),
      price_move_pct: Number($("pos-move").value) || 0,
      order_type: $("pos-order-type").value,
      daily_funding_bps: m.current_daily_funding_bps,
      holding_days: Math.max(0, Number($("pos-days").value) || 0),
    };
    state.lastPositionInput = payload;
    const res = await apiPost("/api/v1/calculate/position", payload);

    const warnBox = $("pos-warnings");
    if (res.warnings.length) {
      warnBox.classList.remove("hidden");
      warnBox.textContent = res.warnings.join(" ");
    } else {
      warnBox.classList.add("hidden");
    }

    $("pos-notional").textContent = fmtUsd(res.actual_notional_usd);
    $("pos-contracts").textContent = `${res.contracts.toLocaleString()} contracts (${res.shares_equivalent.toFixed(2)} shares)`;

    const pnlEl = $("pos-net-pnl");
    pnlEl.textContent = fmtUsd(res.net_pnl_usd, true);
    pnlEl.className = `kpi-value ${res.net_pnl_usd >= 0 ? "pos-text" : "danger-text"}`;
    $("pos-net-roi").textContent = `Gross: ${fmtUsd(res.gross_pnl_usd, true)} · Net ROI: ${fmtPct(res.net_roi_pct)}`;

    $("pos-rt-fee").textContent = fmtUsd(res.baseline_round_trip_fee_usd);
    $("pos-fee-drag").textContent = `${res.fee_drag_pct_of_margin.toFixed(2)}% of margin · BE: ${fmtPct(res.total_breakeven_move_pct, true, 2)}`;

    $("pos-liq-price").textContent = fmtUsd(res.liquidation_price);
    $("pos-liq-dist").textContent = `Buffer: ${fmtPct(res.distance_to_liq_pct)} from entry`;

    $("pos-breakdown").innerHTML = [
      ["Initial Margin Used", fmtUsd(res.actual_initial_margin_usd)],
      ["Unused Cash (0.02 rounding)", fmtUsd(res.unused_margin_usd)],
      ["Effective Leverage", `${res.effective_leverage.toFixed(2)}x (max ${res.max_leverage_for_ticker}x)`],
      ["Entry + Exit Fees", `${fmtUsd(res.entry_fee_usd)} + ${fmtUsd(res.exit_fee_usd)}`],
      ["Est. Funding Cost", fmtUsd(res.funding_cost_usd, true)],
      ["Maint. Margin Rate", `${(res.maintenance_margin_rate * 100).toFixed(1)}%`],
    ].map(([k, v]) => `<div class="detail-item"><div class="d-k">${k}</div><div class="d-v">${v}</div></div>`).join("");

    $("pos-scenarios-body").innerHTML = res.scenarios.map((s) => `
      <tr>
        <td>${fmtPct(s.move_pct, true, 1)}</td>
        <td>${fmtUsd(s.exit_price)}</td>
        <td class="${s.gross_pnl_usd >= 0 ? "pos-text" : "danger-text"}">${fmtUsd(s.gross_pnl_usd, true)}</td>
        <td>${fmtUsd(s.fees_usd + s.funding_usd)}</td>
        <td class="${s.net_pnl_usd >= 0 ? "pos-text" : "danger-text"}">${fmtUsd(s.net_pnl_usd, true)}</td>
        <td>${fmtUsd(s.remaining_equity_usd)}</td>
        <td>${s.liquidated ? '<span class="badge badge-liq">LIQUIDATED</span>' : '<span class="badge badge-ok">OPEN</span>'}</td>
      </tr>
    `).join("");
  }

  // ---------------- TOOL 2 ----------------
  async function refreshLiquidation() {
    const m = currentMarket();
    if (!m) return;
    const unitSize = m.contract_size_shares * (m.underlying_multiplier || 1);
    const payload = {
      ticker: m.ticker,
      side: state.liqSide,
      margin_usd: Math.max(1, Number($("liq-margin").value) || 100),
      extra_margin_usd: Math.max(0, Number($("liq-extra-margin").value) || 0),
      leverage: Math.max(1, Number($("liq-leverage").value) || 4),
      entry_price: Math.max(0.000001, Number($("liq-entry").value) || m.mark_price),
      shock_pct: Number($("liq-shock").value) || 0,
      maintenance_margin_rate: Math.max(0.01, (Number($("liq-mm-rate").value) || 10) / 100),
      include_fees_in_margin: $("liq-include-fees").checked,
      contract_unit_size: unitSize,
    };
    const res = await apiPost("/api/v1/calculate/liquidation", payload);

    const warn = $("liq-gap-warning");
    if (res.gap_through_warning) {
      warn.classList.remove("hidden");
      warn.classList.add("danger");
      warn.textContent = res.gap_through_warning;
    } else {
      warn.classList.add("hidden");
    }

    $("liq-sim-price").textContent = fmtUsd(res.simulated_price);
    $("liq-unrealized").textContent = `Unrealized: ${fmtUsd(res.unrealized_pnl_usd, true)} (${fmtPct(res.shock_pct, true, 1)})`;
    $("liq-mark-price").textContent = fmtUsd(res.liquidation_price);
    $("liq-buffer-entry").textContent = `Entry buffer: ${res.buffer_from_entry_pct.toFixed(2)}% · Zero eq: ${fmtUsd(res.zero_equity_price)}`;

    const eqEl = $("liq-equity");
    eqEl.textContent = fmtUsd(res.equity_at_sim_usd);
    eqEl.className = `kpi-value ${res.is_liquidated ? "danger-text" : "pos-text"}`;
    $("liq-mm-req").textContent = `MM Required: ${fmtUsd(res.maintenance_margin_at_sim_usd)}`;

    const utilEl = $("liq-util");
    utilEl.textContent = `${res.margin_utilization_pct.toFixed(1)}%`;
    const badgeClass = res.health_status === "safe" ? "badge-ok" : res.health_status === "caution" ? "badge-warn" : "badge-liq";
    $("liq-health-pill").innerHTML = `<span class="badge ${badgeClass}">${res.health_status.toUpperCase()}</span> (${res.distance_from_sim_to_liq_pct.toFixed(2)}% to liq)`;

    renderLiqLadder(res);

    $("liq-buffer-body").innerHTML = res.buffer_comparison.map((b) => `
      <tr>
        <td>${fmtUsd(b.extra_margin_usd)}</td>
        <td>${fmtUsd(b.total_margin_usd)}</td>
        <td>${b.effective_leverage.toFixed(2)}x</td>
        <td class="danger-text">${fmtUsd(b.liquidation_price)}</td>
        <td>${b.buffer_from_entry_pct.toFixed(2)}%</td>
      </tr>
    `).join("");
  }

  function renderLiqLadder(res) {
    const prices = [res.entry_price, res.simulated_price, res.liquidation_price, res.zero_equity_price];
    const minP = Math.min(...prices) * 0.96;
    const maxP = Math.max(...prices) * 1.04;
    const span = Math.max(1e-6, maxP - minP);
    const W = 720, H = 165, padL = 44, padR = 44;
    const xOf = (p) => padL + ((p - minP) / span) * (W - padL - padR);

    const markers = [
      { label: "Zero Equity", price: res.zero_equity_price, color: "#991b1b", y: 42 },
      { label: "Liquidation", price: res.liquidation_price, color: "#ef4444", y: 122 },
      { label: "Simulated", price: res.simulated_price, color: "#3b82f6", y: 42 },
      { label: "Entry", price: res.entry_price, color: "#10b981", y: 122 },
    ];

    const liqX = xOf(res.liquidation_price);
    const dangerStart = res.side === "long" ? padL : liqX;
    const dangerWidth = res.side === "long" ? Math.max(0, liqX - padL) : Math.max(0, W - padR - liqX);

    $("liq-ladder-svg").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}">
        <rect x="${padL}" y="74" width="${W - padL - padR}" height="16" rx="8" fill="#1e293b"/>
        <rect x="${dangerStart}" y="74" width="${dangerWidth}" height="16" rx="6" fill="rgba(239,68,68,0.35)"/>
        ${markers.map((mk) => {
          const x = xOf(mk.price);
          return `
            <line x1="${x}" y1="62" x2="${x}" y2="102" stroke="${mk.color}" stroke-width="2.5"/>
            <circle cx="${x}" cy="82" r="5" fill="${mk.color}"/>
            <text x="${x}" y="${mk.y}" fill="#e6edf7" font-size="11" font-weight="600" text-anchor="middle">${mk.label}</text>
            <text x="${x}" y="${mk.y + 13}" fill="${mk.color}" font-size="11" font-family="monospace" text-anchor="middle">${fmtUsd(mk.price)}</text>
          `;
        }).join("")}
      </svg>
    `;
  }

  // ---------------- TOOL 3 ----------------
  async function refreshFunding() {
    const m = currentMarket();
    if (!m) return;
    const payload = {
      ticker: m.ticker,
      side: state.fundSide,
      margin_usd: Math.max(1, Number($("fund-margin").value) || 100),
      leverage: Math.max(1, Number($("fund-leverage").value) || 4),
      entry_price: m.mark_price,
      daily_funding_bps: Number($("fund-rate").value) || 0,
      holding_days: Math.max(1, Number($("fund-days").value) || 7),
      order_type: $("fund-order-type").value,
    };
    const res = await apiPost("/api/v1/calculate/funding", payload);

    const dEl = $("fund-daily-usd");
    dEl.textContent = fmtUsd(Math.abs(res.daily_funding_usd));
    dEl.className = `kpi-value ${res.direction_label === "you_pay" ? "danger-text" : res.direction_label === "you_receive" ? "pos-text" : ""}`;
    $("fund-direction-label").textContent =
      res.direction_label === "you_pay"
        ? "YOU PAY daily at 4:00 PM ET"
        : res.direction_label === "you_receive"
        ? "YOU RECEIVE daily at 4:00 PM ET"
        : "Neutral (0 bps)";

    $("fund-apr-notional").textContent = fmtPct(res.annualized_notional_apr_pct, true, 1);
    $("fund-apr-margin").textContent = `On margin: ${fmtPct(res.annualized_margin_apr_pct, true, 1)}`;

    const h = res.selected_horizon;
    $("fund-total-cost").textContent = fmtUsd(h.total_carry_and_fees_usd);
    $("fund-pct-margin").textContent = `${h.pct_of_margin.toFixed(2)}% of initial margin (${h.days}d)`;
    $("fund-be-move").textContent = fmtPct(h.breakeven_move_pct, true, 2);
    $("fund-be-price").textContent = `Target mark: ${fmtUsd(h.breakeven_price)}`;

    $("fund-horizons-body").innerHTML = res.standard_horizons.map((row) => `
      <tr>
        <td>${row.days} days</td>
        <td class="${row.cumulative_funding_usd > 0 ? "danger-text" : "pos-text"}">${fmtUsd(row.cumulative_funding_usd)}</td>
        <td>${fmtUsd(row.round_trip_fees_usd)}</td>
        <td><strong>${fmtUsd(row.total_carry_and_fees_usd)}</strong></td>
        <td>${row.pct_of_margin.toFixed(2)}%</td>
        <td>${fmtPct(row.breakeven_move_pct, true, 2)}</td>
      </tr>
    `).join("");

    renderFundingCurve(res.daily_curve);
  }

  function renderFundingCurve(points) {
    const W = 720, H = 190, padL = 55, padR = 20, padT = 20, padB = 30;
    const vals = points.map((p) => p.total_carry_and_fees_usd);
    const minV = Math.min(0, ...vals);
    const maxV = Math.max(1, ...vals);
    const span = Math.max(1, maxV - minV);
    const xOf = (i) => padL + (i / Math.max(1, points.length - 1)) * (W - padL - padR);
    const yOf = (v) => padT + (1 - (v - minV) / span) * (H - padT - padB);
    const poly = points.map((p, i) => `${xOf(i)},${yOf(p.total_carry_and_fees_usd)}`).join(" ");

    $("fund-curve-svg").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}">
        <line x1="${padL}" y1="${yOf(0)}" x2="${W - padR}" y2="${yOf(0)}" stroke="#334155" stroke-dasharray="4 4"/>
        <polyline fill="none" stroke="#f59e0b" stroke-width="2.5" points="${poly}"/>
        ${points.map((p, i) => `
          <circle cx="${xOf(i)}" cy="${yOf(p.total_carry_and_fees_usd)}" r="3.5" fill="#fbbf24"/>
          <text x="${xOf(i)}" y="${H - 8}" fill="#8ea0bd" font-size="10" text-anchor="middle">${p.days}d</text>
        `).join("")}
        <text x="${padL - 8}" y="${padT + 8}" fill="#8ea0bd" font-size="10" text-anchor="end">${fmtUsd(maxV)}</text>
        <text x="${padL - 8}" y="${H - padB}" fill="#8ea0bd" font-size="10" text-anchor="end">${fmtUsd(minV)}</text>
      </svg>
    `;
  }

  // ---------------- TOOL 4 ----------------
  async function refreshComparator() {
    const m = currentMarket();
    if (!m) return;
    const payload = {
      ticker: m.ticker,
      capital_usd: Math.max(10, Number($("cmp-capital").value) || 1000),
      perp_leverage: Math.max(1, Number($("cmp-lev").value) || 4),
      expected_move_pct: Number($("cmp-move").value) || 0,
      holding_days: Math.max(1, Number($("cmp-days").value) || 14),
      side: state.cmpSide,
    };
    const res = await apiPost("/api/v1/compare", payload);

    $("cmp-cards").innerHTML = res.instruments.map((inst) => `
      <div class="cmp-card ${inst.instrument_id === "kalshi_perp" ? "highlight" : ""}">
        <h3>${inst.name}</h3>
        <div class="cmp-pnl ${inst.estimated_net_pnl_usd >= 0 ? "pos-text" : "danger-text"}">
          ${fmtUsd(inst.estimated_net_pnl_usd, true)} (${fmtPct(inst.estimated_net_roi_pct)})
        </div>
        <div class="cmp-meta">Exposure: <strong>${fmtUsd(inst.notional_exposure_usd)}</strong> (${inst.effective_leverage.toFixed(1)}x)</div>
        <div class="cmp-meta">Fees &amp; Carry/Theta: <strong>${fmtUsd(inst.estimated_fees_and_carry_usd)}</strong></div>
        <div class="cmp-meta">${inst.key_caveat}</div>
      </div>
    `).join("");

    $("cmp-table-body").innerHTML = res.instruments.map((inst) => `
      <tr>
        <td class="prose"><strong>${inst.name}</strong></td>
        <td>${inst.effective_leverage.toFixed(1)}x</td>
        <td class="prose">${inst.expiration}</td>
        <td class="prose">${inst.trading_hours}</td>
        <td class="prose">${inst.ownership_and_dividends}</td>
        <td class="prose">${inst.downside_risk}</td>
        <td class="${inst.estimated_net_pnl_usd >= 0 ? "pos-text" : "danger-text"}">${fmtUsd(inst.estimated_net_pnl_usd, true)}</td>
      </tr>
    `).join("");
  }

  // ---------------- TOOL 5 ----------------
  async function refreshIntelligence(tryLive = true) {
    const m = currentMarket();
    if (!m) return;
    const [intel, caps] = await Promise.all([
      apiGet(`/api/v1/intelligence/${encodeURIComponent(m.ticker)}?live=${tryLive}`),
      apiGet("/api/v1/api-capabilities"),
    ]);

    const mk = intel.market;
    const prevFund = state.marketMap[mk.ticker]?.current_daily_funding_bps;
    state.marketMap[mk.ticker] = mk;
    if (mk.ticker === state.selectedTicker) {
      $("hdr-fund").textContent = `${mk.current_daily_funding_bps >= 0 ? "+" : ""}${mk.current_daily_funding_bps.toFixed(2)} bps`;
      if (prevFund !== undefined && Math.abs(prevFund - mk.current_daily_funding_bps) > 1e-4) {
        $("fund-rate").value = mk.current_daily_funding_bps.toFixed(2);
        refreshFunding();
        refreshPosition();
      }
    }
    $("intel-mark-spot").textContent = `${fmtUsd(mk.mark_price)} / ${fmtUsd(mk.spot_price)}`;
    $("intel-basis").textContent = `Basis: ${mk.basis_bps >= 0 ? "+" : ""}${mk.basis_bps.toFixed(1)} bps`;

    $("intel-oi").textContent = `$${(mk.open_interest_usd / 1e6).toFixed(2)}M`;
    $("intel-vol").textContent = `24h Vol: $${(mk.volume_24h_usd / 1e6).toFixed(2)}M (${intel.volume_vs_7d_avg_ratio.toFixed(2)}x avg · ${intel.volume_spike_label})`;

    $("intel-spread").textContent = `${mk.spread_bps.toFixed(1)} bps`;
    $("intel-imbalance").textContent = `1% Depth: $${(intel.bid_depth_1pct_usd / 1e3).toFixed(0)}k bid / $${(intel.ask_depth_1pct_usd / 1e3).toFixed(0)}k ask (${fmtPct(intel.orderbook_imbalance_pct, true, 1)})`;

    const scEl = $("intel-score");
    scEl.textContent = `${intel.liquidity_score} / 100`;
    scEl.className = `kpi-value ${intel.liquidity_score >= 75 ? "pos-text" : intel.liquidity_score >= 50 ? "warn-text" : "danger-text"}`;
    $("intel-verdict").textContent = intel.liquidity_verdict;
    $("intel-basis-note").textContent = intel.basis_explanation;

    renderDepthChart(intel.bids, intel.asks);
    renderFundingHistoryChart(intel.funding_history);

    $("intel-slippage-body").innerHTML = intel.slippage_estimates.map((s) => `
      <tr>
        <td>${fmtUsd(s.order_size_usd)}</td>
        <td>${s.contracts_needed.toLocaleString()}</td>
        <td>${s.buy_avg_price ? `${fmtUsd(s.buy_avg_price)} (+${s.buy_slippage_bps.toFixed(1)} bps)` : "Insufficient"}</td>
        <td>${s.sell_avg_price ? `${fmtUsd(s.sell_avg_price)} (-${s.sell_slippage_bps.toFixed(1)} bps)` : "Insufficient"}</td>
      </tr>
    `).join("");

    $("intel-api-body").innerHTML = caps.endpoints.map((ep) => `
      <tr>
        <td><code>${ep.endpoint}</code></td>
        <td class="prose">${ep.auth}</td>
        <td class="prose">${ep.used_by}</td>
      </tr>
    `).join("");
  }

  function renderDepthChart(bids, asks) {
    const W = 560, H = 200, padL = 42, padR = 18, padT = 16, padB = 28;
    let cum = 0;
    const bidPts = bids.map((b) => { cum += b.notional_usd; return { price: b.price, cum }; }).reverse();
    cum = 0;
    const askPts = asks.map((a) => { cum += a.notional_usd; return { price: a.price, cum }; });

    const allPrices = [...bidPts, ...askPts].map((p) => p.price);
    const minP = Math.min(...allPrices), maxP = Math.max(...allPrices);
    const maxC = Math.max(...bidPts.map((p) => p.cum), ...askPts.map((p) => p.cum), 1);
    const xOf = (p) => padL + ((p - minP) / Math.max(0.01, maxP - minP)) * (W - padL - padR);
    const yOf = (c) => padT + (1 - c / maxC) * (H - padT - padB);

    const bidLine = bidPts.map((p) => `${xOf(p.price)},${yOf(p.cum)}`).join(" ");
    const askLine = askPts.map((p) => `${xOf(p.price)},${yOf(p.cum)}`).join(" ");

    $("intel-depth-svg").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}">
        <polyline fill="none" stroke="#10b981" stroke-width="2.5" points="${bidLine}"/>
        <polyline fill="none" stroke="#ef4444" stroke-width="2.5" points="${askLine}"/>
        <text x="${padL}" y="${H - 8}" fill="#8ea0bd" font-size="10">${fmtUsd(minP)}</text>
        <text x="${W - padR}" y="${H - 8}" fill="#8ea0bd" font-size="10" text-anchor="end">${fmtUsd(maxP)}</text>
        <text x="${padL - 4}" y="${padT + 8}" fill="#8ea0bd" font-size="10" text-anchor="end">$${Math.round(maxC / 1000)}k</text>
      </svg>
    `;
  }

  function renderFundingHistoryChart(history) {
    const W = 560, H = 200, padL = 38, padR = 16, padT = 18, padB = 28;
    const maxAbs = Math.max(2, ...history.map((h) => Math.abs(h.daily_rate_bps)));
    const zeroY = padT + (H - padT - padB) / 2;
    const barW = (W - padL - padR) / Math.max(1, history.length);

    $("intel-funding-svg").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}">
        <line x1="${padL}" y1="${zeroY}" x2="${W - padR}" y2="${zeroY}" stroke="#334155"/>
        ${history.map((h, i) => {
          const bh = (Math.abs(h.daily_rate_bps) / maxAbs) * ((H - padT - padB) / 2);
          const y = h.daily_rate_bps >= 0 ? zeroY - bh : zeroY;
          const color = h.daily_rate_bps >= 0 ? "#10b981" : "#ef4444";
          const x = padL + i * barW + 3;
          return `<rect x="${x}" y="${y}" width="${Math.max(6, barW - 6)}" height="${Math.max(2, bh)}" rx="2" fill="${color}"/>`;
        }).join("")}
        <text x="${padL - 4}" y="${padT + 6}" fill="#8ea0bd" font-size="10" text-anchor="end">+${maxAbs.toFixed(1)}</text>
        <text x="${padL - 4}" y="${H - padB}" fill="#8ea0bd" font-size="10" text-anchor="end">-${maxAbs.toFixed(1)}</text>
      </svg>
    `;
  }

  async function refreshAll(tryLive = true) {
    await Promise.all([
      refreshPosition(),
      refreshLiquidation(),
      refreshFunding(),
      refreshComparator(),
      refreshIntelligence(tryLive),
    ]);
  }

  function renderContractOptions() {
    state.filteredMarkets =
      state.assetClass === "ALL"
        ? state.markets
        : state.markets.filter((m) => m.asset_class === state.assetClass);
    const sel = $("global-ticker");
    sel.innerHTML = state.filteredMarkets
      .map((m) => `<option value="${m.ticker}">${m.underlying_symbol} · ${m.ticker} (${fmtUsd(m.mark_price)})</option>`)
      .join("");
    if (!state.filteredMarkets.some((m) => m.ticker === state.selectedTicker) && state.filteredMarkets.length) {
      state.selectedTicker = state.filteredMarkets[0].ticker;
    }
    sel.value = state.selectedTicker;
  }

  function populateMarkets(data) {
    state.markets = data.markets;
    state.marketMap = {};
    state.markets.forEach((m) => { state.marketMap[m.ticker] = m; });
    updateFeedBadge(data.data_source, state.markets.length, data.live_probe_error);

    const counts = {};
    state.markets.forEach((m) => {
      counts[m.asset_class] = (counts[m.asset_class] || 0) + 1;
    });
    const clsSel = $("asset-class-filter");
    clsSel.innerHTML = [
      `<option value="ALL">All (${state.markets.length})</option>`,
      ...Object.keys(counts).sort().map((c) => `<option value="${c}">${c} (${counts[c]})</option>`),
    ].join("");
    clsSel.value = state.assetClass;

    renderContractOptions();
  }

  async function init() {
    setupTabs();
    const data = await apiGet("/api/v1/markets?live=true");
    populateMarkets(data);

    $("asset-class-filter").addEventListener("change", (e) => {
      state.assetClass = e.target.value;
      renderContractOptions();
      updateHeaderTicker();
      refreshAll(true);
    });

    const sel = $("global-ticker");
    sel.addEventListener("change", () => {
      state.selectedTicker = sel.value;
      updateHeaderTicker();
      refreshAll(true);
    });

    $("probe-live-btn").addEventListener("click", async () => {
      const btn = $("probe-live-btn");
      btn.textContent = "Refreshing...";
      try {
        const res = await apiGet("/api/v1/markets?live=true&refresh=true");
        populateMarkets(res);
        updateHeaderTicker();
        await refreshAll(true);
      } finally {
        btn.textContent = "Refresh Live";
      }
    });

    bindSegmented("pos-side", (v) => { state.posSide = v; refreshPosition(); });
    bindSegmented("liq-side", (v) => { state.liqSide = v; refreshLiquidation(); });
    bindSegmented("fund-side", (v) => { state.fundSide = v; refreshFunding(); });
    bindSegmented("cmp-side", (v) => { state.cmpSide = v; refreshComparator(); });

    $("pos-leverage").addEventListener("input", (e) => {
      $("pos-lev-badge").textContent = `${Number(e.target.value).toFixed(1)}x`;
      refreshPosition();
    });
    $("pos-lev-chips").querySelectorAll(".chip").forEach((c) => {
      c.addEventListener("click", () => {
        $("pos-lev-chips").querySelectorAll(".chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active");
        $("pos-leverage").value = c.dataset.lev;
        $("pos-lev-badge").textContent = `${Number(c.dataset.lev).toFixed(1)}x`;
        refreshPosition();
      });
    });
    $("pos-move").addEventListener("input", (e) => {
      const v = Number(e.target.value);
      $("pos-move-badge").textContent = fmtPct(v, true, 1);
      refreshPosition();
    });
    $("pos-move-chips").querySelectorAll(".chip").forEach((c) => {
      c.addEventListener("click", () => {
        $("pos-move-chips").querySelectorAll(".chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active");
        $("pos-move").value = c.dataset.move;
        $("pos-move-badge").textContent = fmtPct(Number(c.dataset.move), true, 1);
        refreshPosition();
      });
    });
    ["pos-margin", "pos-price", "pos-order-type", "pos-days"].forEach((id) => {
      $(id).addEventListener("input", refreshPosition);
    });

    $("sync-to-liq-btn").addEventListener("click", () => {
      if (state.lastPositionInput) {
        state.liqSide = state.lastPositionInput.side;
        $("liq-side").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.val === state.liqSide));
        $("liq-margin").value = state.lastPositionInput.margin_usd;
        $("liq-entry").value = state.lastPositionInput.entry_price;
        $("liq-leverage").value = state.lastPositionInput.leverage;
        $("liq-lev-badge").textContent = `${Number(state.lastPositionInput.leverage).toFixed(1)}x`;
        refreshLiquidation();
      }
      document.querySelector('[data-tab="liquidation"]').click();
    });

    $("liq-leverage").addEventListener("input", (e) => {
      $("liq-lev-badge").textContent = `${Number(e.target.value).toFixed(1)}x`;
      refreshLiquidation();
    });
    $("liq-shock").addEventListener("input", (e) => {
      $("liq-shock-badge").textContent = fmtPct(Number(e.target.value), true, 1);
      refreshLiquidation();
    });
    $("liq-shock-chips").querySelectorAll(".chip").forEach((c) => {
      c.addEventListener("click", () => {
        $("liq-shock-chips").querySelectorAll(".chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active");
        $("liq-shock").value = c.dataset.shock;
        $("liq-shock-badge").textContent = fmtPct(Number(c.dataset.shock), true, 1);
        refreshLiquidation();
      });
    });
    ["liq-margin", "liq-extra-margin", "liq-entry", "liq-mm-rate", "liq-include-fees"].forEach((id) => {
      $(id).addEventListener("input", refreshLiquidation);
    });

    $("fund-days").addEventListener("input", (e) => {
      $("fund-days-badge").textContent = `${e.target.value} days`;
      refreshFunding();
    });
    $("fund-day-chips").querySelectorAll(".chip").forEach((c) => {
      c.addEventListener("click", () => {
        $("fund-day-chips").querySelectorAll(".chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active");
        $("fund-days").value = c.dataset.days;
        $("fund-days-badge").textContent = `${c.dataset.days} days`;
        refreshFunding();
      });
    });
    ["fund-margin", "fund-leverage", "fund-rate", "fund-order-type"].forEach((id) => {
      $(id).addEventListener("input", refreshFunding);
    });

    ["cmp-capital", "cmp-lev", "cmp-move", "cmp-days"].forEach((id) => {
      $(id).addEventListener("input", refreshComparator);
    });

    updateHeaderTicker();
    await refreshAll();
  }

  init().catch((err) => {
    console.error("PerpPilot init failed:", err);
    const badge = $("data-source-badge");
    if (badge) {
      badge.className = "status-pill status-ref";
      badge.textContent = "Error loading feed";
      badge.title = String(err);
    }
  });
})();
