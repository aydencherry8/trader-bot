"""
Do the market-intelligence signals improve the swing strategy after costs?

1. Per-signal predictive power (rank IC) on 2019-2023 (train) and 2024-2026 (test).
2. Portfolio test: the live strategy (momentum + trend + 5-day dip, top 10, rebalanced
   every 5 days, 0.05% cost per side) with and without each new signal, chosen on
   train only and then checked on test. Also re-run without hindsight winners.
"""

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
import portfolio as P  # noqa: E402

TRAIN = ("2019-06-01", "2023-12-31")
TEST = ("2024-01-01", "2026-12-31")
HINDSIGHT = ["NVDA", "PLTR", "SMCI", "MSTR", "COIN", "ARM", "AVGO", "TSLA", "AMD", "META", "NFLX",
             "LLY", "CRWD", "SHOP", "UBER", "ABNB", "SNOW", "DDOG", "MU"]

raw = pd.read_csv("data/intel_features.csv.gz", parse_dates=["date"])
wide = {c: raw.pivot(index="date", columns="symbol", values=c).reindex(index=P.oo.index, columns=P.oo.columns)
        for c in raw.columns if c not in ("date", "symbol")}

px = P.px
dollar_vol = (px["close"] * px["volume"]).rolling(60).mean()
sig = {}
if "ins_buy_value_90d" in wide:
    b, s = wide["ins_buy_value_90d"], wide["ins_sell_value_90d"]
    sig["insider_buy_intensity"] = np.log1p(b / dollar_vol * 1e4)      # buys vs. normal trading
    sig["insider_net"] = (b - s) / (b + s).where((b + s) > 0)          # +1 all buying, -1 all selling
    sig["insider_cluster"] = wide["ins_buyer_days_90d"]
    sig["insider_officer_buy"] = (wide["ins_officer_buy_value_90d"] > 0).astype(float).where(b.notna())
if "inst_breadth" in wide:
    sig["inst_breadth"] = wide["inst_breadth"].where(wide["inst_managers_known"] >= 100)
    sig["inst_value_flow"] = wide["inst_value_flow"].where(wide["inst_managers_known"] >= 100)
if "short_ratio_z" in wide:
    sig["low_short_pressure"] = -wide["short_ratio_z"]
    sig["low_short_ratio"] = -wide["short_ratio_5d"]
if "congress_net_90d" in wide:
    sig["congress_net"] = wide["congress_net_90d"]

import os  # noqa: E402
only = [x for x in os.environ.get("SIGNALS", "").split(",") if x]
if only:
    sig = {k: v for k, v in sig.items() if k in only}
for k, v in sig.items():
    v = v.replace([np.inf, -np.inf], np.nan)
    cov = v[P.stocks].notna().mean(axis=1)
    print(f"{k:24s} coverage: {cov[cov > 0.5].index.min()} to {cov[cov > 0.5].index.max()}, "
          f"avg {cov.mean():.0%} of stocks/day")
    sig[k] = v

# ---------- 1. Information coefficients ----------
open_ = px["open"]


def fwd(h):
    r = open_.shift(-1 - h) / open_.shift(-1) - 1
    r = r[P.stocks]
    return r.sub(r.mean(axis=1), axis=0)


def ic(fac, target):
    a, b = fac[P.stocks].rank(axis=1), target.rank(axis=1)
    m = a.notna() & b.notna()
    a, b = a.where(m), b.where(m)
    a, b = a.sub(a.mean(axis=1), axis=0), b.sub(b.mean(axis=1), axis=0)
    c = (a * b).sum(axis=1) / np.sqrt((a ** 2).sum(axis=1) * (b ** 2).sum(axis=1))
    return c[m.sum(axis=1) >= 20]


print("\nRank IC vs. next 5 / 10 days (t-stats adjusted for overlap)")
rows = []
for k, v in sig.items():
    for h in (5, 10):
        c = ic(v, fwd(h))
        out = [k, h]
        for a, z in (TRAIN, TEST):
            x = c.loc[a:z]
            out += [x.mean(), x.mean() / x.std() * np.sqrt(len(x) / h) if len(x) > 30 else np.nan, len(x)]
        rows.append(out)
icdf = pd.DataFrame(rows, columns=["signal", "h", "IC_train", "t_train", "n_train", "IC_test", "t_test", "n_test"])
print(icdf.round(4).to_string(index=False))

# ---------- 2. Portfolio test ----------
BASE = {"mom_12_1": 1, "trend_200": 1, "rev_5d": 1}
for k, v in sig.items():
    P.Z[k] = P.z(v)


def run(weights, universe, period):
    P.stocks = universe
    for k in list(P.Z):
        src = P.f.get(k) if k in P.f else sig.get(k)
        P.Z[k] = P.z(src)
    r = P.simulate(weights, 10, 5, False, *period)
    ew = P.oo[universe].mean(axis=1).loc[r.index]
    s = P.stats(r)
    return s["cagr"], s["sharpe"], s["mdd"], (r - ew).mean() * 252


full = [c for c in P.oo.columns if c not in P.F.ETFS]
lean = [s for s in full if s not in HINDSIGHT]
results = []
variants = [("baseline (live strategy)", BASE)]
for k in sig:
    for w in (0.5, 1.0):
        variants.append((f"+ {k} x{w}", {**BASE, k: w}))
for name, w in variants:
    for label, uni in (("all", full), ("no-hindsight", lean)):
        tr = run(w, uni, TRAIN)
        te = run(w, uni, TEST)
        results.append([name, label, *tr, *te])
        print(f"{name:34s} {label:12s} train CAGR {tr[0]:6.1%} Sh {tr[1]:.2f} | test CAGR {te[0]:6.1%} "
              f"Sh {te[1]:.2f} DD {te[2]:6.1%}", flush=True)

res = pd.DataFrame(results, columns=["variant", "universe", "tr_cagr", "tr_sharpe", "tr_mdd", "tr_excess",
                                     "te_cagr", "te_sharpe", "te_mdd", "te_excess"])
tag = "_" + "_".join(only) if only else ""
res.to_csv(f"results/intel_portfolio_tests{tag}.csv", index=False)
icdf.to_csv(f"results/intel_ic{tag}.csv", index=False)
