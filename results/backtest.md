## Backtest: last 120 days (83 trading days, 40 stocks)

Risk 2.5% per trade, max position 40%, max 6 open, costs 3 bps per side. Returns are simple, not compounded.

| Setup | Trades | Win rate | Avg R | Profit factor | Total return | Max drawdown |
|---|---|---|---|---|---|---|
| Long only, no filter | 737 | 39% | -0.04 | 0.78 | -26.5% | 30.0% |
| Long only + market filter | 568 | 39% | -0.04 | 0.75 | -22.7% | 25.9% |
| Long + short, no filter | 810 | 42% | +0.01 | 0.89 | -13.4% | 15.1% |
| Long + short + filter, target 1.5R | 880 | 43% | +0.02 | 0.89 | -14.4% | 22.1% |
| Long + short + filter, target 2R (live default) | 820 | 42% | +0.02 | 0.87 | -17.3% | 20.3% |
| Long + short + filter, target 3R | 759 | 41% | +0.02 | 0.87 | -16.1% | 17.8% |

**Best setup: Long + short, no filter**

Best stocks: COIN +4.9% (13), NFLX +2.9% (22), AMZN +2.6% (34), MU +1.6% (12), SMCI +1.3% (4)

Worst stocks: META -4.1% (29), XOM -3.9% (30), ADBE -3.0% (16), QCOM -2.5% (18), TSLA -2.0% (18)

Avg R = average result per trade in units of risk (+1R = won the amount risked). Profit factor above 1.0 means winners outweighed losers; above 1.3 is decent.
