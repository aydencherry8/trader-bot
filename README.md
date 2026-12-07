# trader-bot

Momentum **swing trader** for Alpaca **paper trading**. Runs every weekday at about 9:45 AM New York time via GitHub Actions.

**Strategy** (chosen from research, see `results/research.md`): every stock in a 110-stock list gets a score from
12-month momentum, trend (price vs 200-day average) and its 5-day dip. On the first trading day of each week the bot
holds the top 10 in equal amounts, selling anything that dropped out. Kill switch: sells everything if the account
falls 25% below its 1-year peak.

**Files**
- `swingbot.py` – the live bot
- `intel/` – builds `market_intelligence.db` (insider trades, 13F holdings, FINRA short volume, congressional trades)
  from published datasets, turns it into point-in-time features, and `intel/analyze.py` for look-ups.
  The database is attached to the `market-intelligence-db` release. Results: `results/intel_research.md`
  (none of these signals improved the strategy, so the live bot doesn't use them).
- `fetch_data.py` – downloads research data into `data/` (Actions → Download data)
- `research/` – factor study and portfolio simulations
- `results/` – backtest and research write-ups

The earlier day-trading versions are in the git history; their backtest lost money.

**Setup:** repository secrets `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY`. To rebalance immediately:
Actions → Trading bot → Run workflow → force_rebalance = yes.

Not financial advice. Paper trade first.
