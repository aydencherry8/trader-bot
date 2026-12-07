# trader-bot

Dip-buying swing trader for Alpaca **paper trading**. Runs automatically every weekday around 9:40 AM New York time via GitHub Actions.

**Strategy:** buys large US stocks in a long-term uptrend (above 200-day average) after a sharp short-term drop (2-day RSI < 10). Sells on a bounce above the 5-day average, after 5 trading days, or at an 8% loss. Max 5 positions, ~10% of equity each. Stops buying and sells everything if equity falls 10% below its 1-year peak.

**Setup:** add repository secrets `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY` (Settings → Secrets and variables → Actions). Test with Actions → Trading bot → Run workflow while the market is open.

Not financial advice. Paper trade first.
