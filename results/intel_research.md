# Market intelligence signals: do they help? (December 2026)

**Answer: no. None of the new signals improved the strategy reliably, so live trading is unchanged.**

## Data: `market_intelligence.db`

Built by `intel/build_db.py` (Actions → *Build market intelligence DB*) from two published datasets.
No SEC endpoints were called. Published as the `market-intelligence-db` release
(`market_intelligence.db.gz`, 624 MB compressed, ~4.9 GB SQLite). Limited to the 113 stocks/ETFs the bot trades, 2018 onward.

| Table | Rows | Source | Point-in-time column |
|---|---|---|---|
| insider_transactions | ~245k | austin-starks/sec-ownership-disclosures (Hugging Face Parquet, sha256-checked) | `availableAt` (filing day, end of day New York) |
| insider_filings | ~85k | same | `availableAt` |
| institutional_filings | ~304k (all managers) | same | `availableAt` |
| institutional_holdings | ~12.8M | same | `availableAt` |
| short_volume | ~223k | LuxAlgo/market-trackers-data (FINRA), 2018 → Sep 2026 | `date` (published after that day's close) |
| congress_trades | ~25k | LuxAlgo (Senate eFD / House Clerk), 2018 → Sep 2026 | `filedAt` (date only, used from the next trading day) |
| lux_insider_transactions | ~290k | LuxAlgo (EDGAR) | `filedAt` |
| lux_thirteenf_holdings | ~12k | LuxAlgo (EDGAR), mid-2026 only | `filedAt` |
| sources | one row per file | file, URL, sha256 / release tag / commit, publisher timestamp | |

Rules applied: original timestamps stored verbatim; every row has a `source_id` (and LuxAlgo rows keep their
own source URL); duplicates dropped on each publisher's key; amendments kept as their own rows; missing values
left NULL. One derived column: `institutional_holdings.ticker_crosswalk`, a CUSIP→ticker map learned from the
publisher's own `resolvedTicker` (835 CUSIPs → 113 tickers), stored next to the original, not over it.

## Features (`data/intel_features.csv.gz`, from `intel/build_features.py`)

Each value for day *d* uses only records public by the close of *d*:
- **Insider** (Form 4 originals only): 90-day open-market buy value, discretionary sale value (10b5-1 plan sales
  excluded), officer buys, number of distinct buyers.
- **Institutional (13F originals only)**: manager-by-manager change vs. the previous quarter, counted only once
  both filings are public; breadth = (buyers + new holders − sellers − exits) / managers known so far.
  Value changes are split-adjusted using period-end prices.
- **Short volume**: 5-day short-volume ratio and its 60-day z-score.
- **Congress**: net buys minus sells filed in the last 90 days.

## Tests (`research/intel_study.py`)

Settings were judged on 2019–2023 (train) and only then checked on 2024–2026 (test), both on all stocks and
without 19 stocks we know in hindsight became huge winners. Costs: 0.05% per side.

**Predictive power (rank IC, next 5 days)**: every signal's t-stat was below 1.5 in both periods. Short-volume
and congressional signals flipped sign between periods. Insider and 13F signals were positive but tiny
(t ≈ 0.1–0.6) and indistinguishable from zero.

**Portfolio test** (live strategy = momentum + trend + 5-day dip, top 10, ~weekly):

| Variant | Train Sharpe (all / no-hindsight) | Test Sharpe (all / no-hindsight) |
|---|---|---|
| **Live strategy** | **0.98 / 0.48** | **1.00 / 0.90** |
| + insider buying | 0.93–0.94 / 0.55–0.60 | 1.02–1.17 / 1.02–1.13 |
| + insider net buy/sell | 0.93–0.98 / 0.52–0.53 | 1.06–1.19 / 0.92–0.99 |
| + 13F breadth | 0.83–0.87 / 0.57–0.59 | 1.18–1.25 / 0.89–1.03 |
| + 13F value flow | 0.81–0.83 / 0.45–0.54 | 1.26–1.36 / 0.81–0.89 |
| + low short ratio | 0.89–0.94 / 0.60–0.67 | 1.10–1.23 / 0.86–0.87 |
| + congress net | 0.93–0.97 / 0.56 | 1.04–1.08 / 0.91–0.98 |

The pre-set bar for going live was to beat the live strategy on the **train** period in both universes.
No variant cleared it. Several look better on the test period, but they were not identifiable in advance,
and with 18 variants tried some were bound to look good by chance. Adding them now would be fitting to
the test period.

## Caveats
- Large US stocks rarely have insider open-market buys (only ~1,600 buy legs in 8 years for this list).
  These signals are better known for small caps, which the bot doesn't trade.
- LuxAlgo's copy stopped updating in September 2026, so short-volume and congressional data couldn't feed a
  live bot today even if they had worked.
