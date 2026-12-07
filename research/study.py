"""Which signals predict next-days returns? Rank correlation (IC) per factor and horizon,
on a training period and a later test period the model never saw."""

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
import factors as F

px, ret, f, market = F.build()
open_ = px["open"]
stocks = [c for c in open_.columns if c not in F.ETFS]

TRAIN_END = "2023-12-31"
HORIZONS = [1, 2, 5, 10]


def fwd(h):
    # Enter at next day's open, exit at the open h days later; excess over equal-weight universe.
    r = open_.shift(-1 - h) / open_.shift(-1) - 1
    r = r[stocks]
    return r.sub(r.mean(axis=1), axis=0)


def ic(fac, target):
    a = fac[stocks].rank(axis=1)
    b = target.rank(axis=1)
    m = a.notna() & b.notna()
    a, b = a.where(m), b.where(m)
    a = a.sub(a.mean(axis=1), axis=0)
    b = b.sub(b.mean(axis=1), axis=0)
    c = (a * b).sum(axis=1) / np.sqrt((a ** 2).sum(axis=1) * (b ** 2).sum(axis=1))
    return c[m.sum(axis=1) >= 20]


rows = []
targets = {h: fwd(h) for h in HORIZONS}
for name, fac in f.items():
    for h in HORIZONS:
        c = ic(fac, targets[h])
        tr, te = c[:TRAIN_END], c[TRAIN_END:]
        def t(x):
            return x.mean() / x.std() * np.sqrt(len(x) / h) if len(x) > 30 else np.nan
        rows.append([name, h, tr.mean(), t(tr), te.mean(), t(te), len(te)])

df = pd.DataFrame(rows, columns=["factor", "h", "IC_train", "t_train", "IC_test", "t_test", "n_test"])
pd.set_option("display.width", 200)
print(df.round(4).to_string(index=False))
