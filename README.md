# PerpPilot — Kalshi Stock Perps Safety & Intelligence Toolkit

PerpPilot is the intelligence and safety layer for **Kalshi Single Stock Perpetual Futures** (Tools 1–5):

1. **Position Calculator** — Discrete `0.02 shares/contract` sizing, actual notional exposure, full-notional entry/exit fees, margin fee-drag, break-even price move, and shock scenario matrix.
2. **Liquidation Simulator** — Exact maintenance margin liquidation solver (`E(P) - close_fee = MM(P)`), interactive price ladder, margin utilization gauge, extra-collateral buffer comparison, and market-closure gap-through warnings.
3. **Funding & Holding Cost Projector** — Models Kalshi's daily 4:00 PM ET funding settlement (`you_pay` vs `you_receive`), annualized carry on notional & margin, 1d/7d/30d/90d carry projections, and break-even target price.
4. **Perp vs. Stock vs. Options vs. Traditional Futures Comparator** — Quantitative side-by-side thesis simulator plus structural comparison (ownership, dividends, theta/funding, hours, downside risk).
5. **Perp Market Intelligence Dashboard** — Mark vs. spot basis, L2 orderbook depth & imbalance, market-order slippage estimator ($500–$25,000), 14-day funding history, liquidity health score, and verified Kalshi `/margin` API capability matrix.

## Run Locally

```powershell
$env:PYTHONPATH=".venv\Lib\site-packages;."
C:\Users\user\AppData\Roaming\uv\python\cpython-3.12-windows-x86_64-none\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open `http://127.0.0.1:8000`.

## Run Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```

## Deploy to Render

This repository includes `render.yaml`, `.python-version` (`3.12`), and `requirements.txt`:

1. Push this repo to GitHub.
2. In the Render Dashboard, choose **New → Blueprint** (to use `render.yaml` automatically) or **New → Web Service** connected to your GitHub repo:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - **Health Check Path:** `/api/v1/health`
