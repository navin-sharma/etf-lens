# ETF Lens

Discover UCITS ETFs and quality-growth stocks to research for long-term wealth
growth, from a Swiss (CHF) investor's perspective. Candidates are scored and
ranked transparently, prices are converted to CHF, and every scan is kept as a
point-in-time snapshot you can restore.

**Live dashboard:** https://navin-sharma.github.io/etf-lens/

> **Not financial advice.** ETF Lens is a discovery/research tool. Scores rank
> recent price behaviour, not quality, valuation or suitability. Past
> performance does not predict future returns. Check the fund factsheet/KID,
> tax treatment and your own goals before investing.

## What it does

- **ETF sleeves** (weights sum to 100%): US Core 35%, Developed ex-US 15%,
  Emerging Markets 10%, Swiss Home Bias 10%, Nasdaq/Tech Growth 10%,
  India Growth 10%, Quality/Dividend/Small-Cap 5%, AI/Semiconductor 5%.
  UCITS ETFs, SIX (`.SW`) listings preferred, Xetra/London as fallback.
- **Stock watchlist:** Swiss, European, US and Indian quality-growth names.
  Stocks carry weight 0 — they are discovery candidates and never distort the
  ETF sleeve allocation.
- Each sleeve shows its top candidates ranked by score. The ★ top ETF carries
  the sleeve's target weight, so target CHF and estimated shares sum to your
  portfolio input.
- A curated **seed universe** per sleeve guarantees a usable result even when
  Yahoo search is rate-limited (HTTP 429); Yahoo search hits are added on top.

## Scoring (0–100)

Computed from 3 years of Yahoo Finance price history. Missing components are
renormalised out, so a candidate is never punished for unavailable data.

| Component | Weight | Scaling |
| --- | --- | --- |
| Momentum | 35 | 1y return −20%…+40% and 3y annualised −10%…+25% (averaged) |
| Risk-adjusted | 25 | 1y return ÷ 1y volatility, −1…2 |
| Drawdown resilience | 15 | Max drawdown 0%…−50% (smaller is better) |
| Liquidity | 15 | log₁₀ average daily volume (3m), 2…6 |
| Cost (ETFs only) | 10 | Expense ratio 0%…1% p.a. (lower is better) |

## Run discovery

### From the dashboard (no local setup)

1. Open the live dashboard and click **Set GitHub PAT**.
2. Paste a fine-grained GitHub personal access token scoped to
   `navin-sharma/etf-lens` with **Actions: Read and write**. It is stored only
   in your browser's localStorage.
3. Set your portfolio size in CHF and click **Run Discovery**. The GitHub
   Actions workflow scans, commits a new snapshot and redeploys the site.

A scheduled scan also runs automatically **weekdays at 18:00 UTC**
(`.github/workflows/scan-and-deploy.yml`).

### Locally

```bash
python3 -m venv .venv && .venv/bin/pip install yfinance pandas
.venv/bin/python etf_scanner.py --portfolio-chf 50000
npm install && npm run dev        # dashboard at http://localhost:5173/etf-lens/
python3 -m unittest discover -s tests -v
```

Restore an older snapshot with
`python etf_scanner.py --restore <snapshot_id>` or the dashboard dropdown.

## Edit the universe

`discovery_criteria.json` is the single source of truth. Per sleeve you can
change `weight` (ETF weights are normalised to 100%), `top_n` candidates
shown, Yahoo `queries`, `include_patterns` a search hit's name must match, and
`seed_tickers` (Yahoo symbols, e.g. `SPXS.SW`, `RELIANCE.NS`) that are always
scored. Add a stock by appending it to the `Quality-Growth Stocks` sleeve.

## Data

Snapshots live in `history/snapshots/` (mirrored to `public/history/` for
GitHub Pages); `etf_scan_latest.csv` is the newest. Columns include
`asset_type` (ETF/Stock), `score`, `return_1y`, `return_3y_ann`,
`volatility_1y`, `max_drawdown_3y`, `avg_volume_3m`, `expense_ratio`,
`price_chf`, `target_weight`, `target_chf` and `source` (seed/search).
