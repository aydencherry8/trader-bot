# trader-bot

Intraday **opening range breakout** day trader for Alpaca **paper trading**, trading both directions. GitHub Actions runs it every 10 minutes while the market is open.

**How it trades**
- 9:30–10:00 ET: records each stock's opening range (high/low). Closes anything left from a previous day.
- 10:00–3:15: **long** when a stock breaks above its opening-range high and VWAP while the market (SPY) is above its VWAP; **short** when a stock breaks below its opening-range low and VWAP while SPY is below its VWAP. Each entry is a bracket order, so Alpaca exits automatically at the stop (range midpoint) or target (2× the risk).
- 3:40 onward: closes everything. Nothing is held overnight.
- Watches 40 heavily traded stocks and ETFs.

**Learning:** each run it reviews its last 30 days of trades. Stocks with a winning record get up to 1.5× size, stocks that keep losing get benched, and after a cold streak (under 30% winners in the last 10 trades) it halves its risk.

**Risk limits (aggressive):** ~2.5% of equity at risk per trade, max 40% of equity per position, max 6 open positions, max 20 trades a day, and it stops for the day after a 7% loss.

**Backtest:** Actions → Backtest → Run workflow. Tests several setups on recent real data; results appear on the run's Summary page. Settings can be changed with environment variables in `.github/workflows/trade.yml` (e.g. `ALLOW_SHORTS`, `MARKET_FILTER`, `REWARD_RISK`).

**Setup:** repository secrets `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY`.

Not financial advice. Paper trade first.
