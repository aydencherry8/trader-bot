"""Simulate ranking strategies as real portfolios with trading costs.
Pick settings on 2019-2023 (train), then check them on 2024-2026 (test)."""

import itertools
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
import factors as F

px, ret, f, market = F.build()
open_ = px["open"]
stocks = [c for c in open_.columns if c not in F.ETFS]
COST = 0.0005  # 5 bps per side (spread + slippage)

# Open-to-open daily returns: decide at close of t, trade at open of t+1.
oo = open_.shift(-1).pct_change(fill_method=None).shift(-1)  # return from open t+1 to open t+2, indexed at t
oo = open_.pct_change(fill_method=None).shift(-2)            # same thing, clearer
spy_oo = oo["SPY"]


def z(df):
    d = df[stocks]
    return d.sub(d.mean(axis=1), axis=0).div(d.std(axis=1), axis=0).clip(-3, 3)


Z = {k: z(v) for k, v in f.items() if k in ("mom_12_1", "trend_200", "rev_5d", "rev_1d", "event_drift", "low_vol")}


def simulate(weights, top_n, hold, market_filter, start, end):
    score = sum(w * Z[k].fillna(0) for k, w in weights.items() if w)
    valid = f["mom_12_1"][stocks].notna()
    score = score.where(valid)
    dates = score.loc[start:end].index
    held = pd.Series(0.0, index=stocks)
    daily = []
    trend_ok = market["spy_trend"] > 0
    for i, d in enumerate(dates):
        if i % hold == 0:
            s = score.loc[d].dropna()
            target = pd.Series(0.0, index=stocks)
            if len(s) >= top_n and (not market_filter or trend_ok.get(d, True)):
                target[s.nlargest(top_n).index] = 1.0 / top_n
            turnover = (target - held).abs().sum()
            held = target
        else:
            turnover = 0.0
        r = (held * oo.loc[d, stocks].fillna(0)).sum() - turnover * COST
        # Drift weights with returns so the next rebalance's turnover is realistic.
        grown = held * (1 + oo.loc[d, stocks].fillna(0))
        held = grown / grown.sum() * held.sum() if grown.sum() > 0 else grown
        daily.append(r)
    return pd.Series(daily, index=dates)


def stats(r):
    r = r.dropna()
    if len(r) < 20:
        return dict(cagr=np.nan, sharpe=np.nan, mdd=np.nan)
    eq = (1 + r).cumprod()
    years = len(r) / 252
    return dict(cagr=eq.iloc[-1] ** (1 / years) - 1, sharpe=r.mean() / r.std() * np.sqrt(252),
                mdd=(eq / eq.cummax() - 1).min())


TRAIN = ("2020-01-01", "2023-12-31")
TEST = ("2024-01-01", "2026-12-31")

if __name__ == "__main__":
    bench = {
        "SPY buy & hold": spy_oo,
        "Equal-weight all stocks": oo[stocks].mean(axis=1),
    }
    print("Benchmarks")
    for name, r in bench.items():
        a, b = stats(r.loc[TRAIN[0]:TRAIN[1]]), stats(r.loc[TEST[0]:TEST[1]])
        print(f"  {name:28s} train CAGR {a['cagr']:6.1%} Sharpe {a['sharpe']:.2f} | "
              f"test CAGR {b['cagr']:6.1%} Sharpe {b['sharpe']:.2f} MaxDD {b['mdd']:.1%}")

    grid = []
    weight_sets = {
        "momentum": {"mom_12_1": 1},
        "mom+trend": {"mom_12_1": 1, "trend_200": 1},
        "mom+trend+rev5": {"mom_12_1": 1, "trend_200": 1, "rev_5d": 1},
        "mom+rev5": {"mom_12_1": 1, "rev_5d": 1},
        "mom+trend+rev5+event": {"mom_12_1": 1, "trend_200": 1, "rev_5d": 1, "event_drift": 0.5},
        "rev5 only": {"rev_5d": 1},
        "rev1 only": {"rev_1d": 1},
    }
    for (wname, w), top_n, hold, mf in itertools.product(weight_sets.items(), [5, 10, 20], [1, 2, 5, 10], [False, True]):
        tr = stats(simulate(w, top_n, hold, mf, *TRAIN))
        grid.append([wname, top_n, hold, mf, tr["cagr"], tr["sharpe"], tr["mdd"]])

    g = pd.DataFrame(grid, columns=["signals", "top_n", "hold_days", "mkt_filter", "cagr", "sharpe", "mdd"])
    g = g.sort_values("sharpe", ascending=False)
    pd.set_option("display.width", 200)
    print("\nTop 15 on TRAIN (2020-2023)")
    print(g.head(15).round(3).to_string(index=False))
    g.to_csv("research/grid_train.csv", index=False)

    print("\nThose same 15 on TEST (2024-2026, never used for choosing)")
    rows = []
    for _, r in g.head(15).iterrows():
        w = weight_sets[r["signals"]]
        te = stats(simulate(w, int(r["top_n"]), int(r["hold_days"]), bool(r["mkt_filter"]), *TEST))
        rows.append([r["signals"], r["top_n"], r["hold_days"], r["mkt_filter"], te["cagr"], te["sharpe"], te["mdd"]])
    print(pd.DataFrame(rows, columns=["signals", "top_n", "hold_days", "mkt_filter", "cagr", "sharpe", "mdd"])
          .round(3).to_string(index=False))
