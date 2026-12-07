# trader-bot

Intraday **opening range breakout** day trader for Alpaca **paper trading**. GitHub Actions runs it every 10 minutes while the market is open.

**How it trades**
- 9:30–10:00 ET: records each stock's opening range (high/low). Closes anything left from a previous day.
- 10:00–3:00: buys when a stock breaks above its opening-range high and is above VWAP. Each buy is a bracket order, so Alpaca sells automatically at the stop (range midpoint) or the target (2× the risk).
- 3:40 onward: sells everything. Nothing is held overnight.

**Learning:** each run it reviews its last 30 days of trades. Stocks with a winning record get up to 1.5× size, stocks that keep losing get benched, and after a cold streak (under 30% winners in the last 10 trades) it halves its risk.

**Risk limits:** ~2.5% of equity at risk per trade, max 40% of equity per position, max 5 open positions, max 12 trades a day, and it stops for the day after a 7% loss. (Aggressive settings.)

**Setup:** repository secrets `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY`. Test with Actions → Trading bot → Run workflow.

The earlier daily swing-trading version is in the git history.

Not financial advice. Paper trade first.
