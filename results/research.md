# Research results (December 2026)

Data: daily prices for 110 large US stocks, 2019–Dec 2026 (Alpaca SIP feed), plus ~7 months of news counts.
Costs: 0.05% per side. Settings were chosen on 2020–2023 and then checked on 2024–2026.

## 1. Intraday opening-range breakout (the old day trader)
Backtest on 40 stocks, last 4 months, 5-minute bars: **every version lost money** after costs
(−13% to −27%). See `results/backtest.md`. Retired.

## 2. Single signals (does today's value predict the next 1–10 days?)
- 12-month momentum: small but consistent edge in both periods (the only one that held up clearly).
- Trend (price vs 200-day average) and 5-day dip (short-term reversal): small positive edge.
- 1-month momentum, volume spikes, gaps, low volatility: nothing useful.
- News: only ~7 months of history. Stocks that moved on heavy news tended to *reverse* the next day,
  but the sample is too short to trade on.
- Holding 5–10 days beat 1–2 day holds after costs.

## 3. Portfolio simulations
Hold the top-ranked stocks, equal weight, rebalanced every N days.

With all 110 stocks the results look spectacular (40–80%/yr), but that's misleading: the list was picked
in 2026 and includes stocks we *know* exploded (NVDA, PLTR, MSTR, COIN, SMCI…), which momentum buys.

Removing 19 obvious hindsight winners:

| Strategy | 2020–23 return/yr | 2024–26 return/yr | vs. owning all stocks equally |
|---|---|---|---|
| Own all stocks equally | 14.6% | 18.1% | — |
| Momentum + trend + 5-day dip, top 10, rebalance ~weekly | 15.5% | 22.3% | +2% / +6% per yr, but deeper drawdowns (−31% to −34%) |
| Momentum + 5-day dip, top 5, hold 10 days | 21.9% | 18.8% | +8% / +5% per yr, drawdowns −36% |

**Conclusion:** no strategy here clearly beats simply holding a broad basket once risk is considered.
The momentum swing strategy (row 2) is the best *active* option found and is what the live bot now runs,
on paper. Survivorship bias likely still flatters these numbers somewhat.
