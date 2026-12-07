import sys
sys.path.insert(0, "research")
import numpy as np
import pandas as pd
import portfolio as P

HINDSIGHT = ["NVDA", "PLTR", "SMCI", "MSTR", "COIN", "ARM", "AVGO", "TSLA", "AMD", "META", "NFLX", "LLY", "CRWD", "SHOP", "UBER", "ABNB", "SNOW", "DDOG", "MU"]
full = list(P.stocks)
configs = [
    ("mom+trend", {"mom_12_1": 1, "trend_200": 1}, 5, 5),
    ("mom+trend", {"mom_12_1": 1, "trend_200": 1}, 10, 5),
    ("mom+rev5", {"mom_12_1": 1, "rev_5d": 1}, 5, 10),
    ("mom+rev5", {"mom_12_1": 1, "rev_5d": 1}, 10, 5),
    ("mom+trend+rev5", {"mom_12_1": 1, "trend_200": 1, "rev_5d": 1}, 10, 5),
]
for label, universe in [("ALL stocks", full), ("WITHOUT 19 hindsight winners", [s for s in full if s not in HINDSIGHT])]:
    P.stocks = universe
    P.Z = {k: P.z(v) for k, v in P.f.items() if k in ("mom_12_1", "trend_200", "rev_5d")}
    ew = P.oo[universe].mean(axis=1)
    print(f"\n== {label} ({len(universe)} stocks) ==")
    for per, (a, b) in (("2020-23", ("2020-01-01", "2023-12-31")), ("2024-26", ("2024-01-01", "2026-12-31"))):
        s = P.stats(ew.loc[a:b])
        print(f"  equal-weight {per}: CAGR {s['cagr']:.1%} Sharpe {s['sharpe']:.2f} MaxDD {s['mdd']:.1%}")
    for name, w, n, h in configs:
        out = []
        for a, b in (("2020-01-01", "2023-12-31"), ("2024-01-01", "2026-12-31")):
            r = P.simulate(w, n, h, False, a, b)
            ex = r - ew.loc[r.index]
            s = P.stats(r)
            out.append(f"CAGR {s['cagr']:6.1%} Sh {s['sharpe']:.2f} DD {s['mdd']:6.1%} excess/yr {ex.mean()*252:+.1%}")
        print(f"  {name:15s} top{n:<2d} hold{h:<2d} | 2020-23: {out[0]} | 2024-26: {out[1]}")
