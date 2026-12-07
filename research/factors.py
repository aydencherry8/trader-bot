"""
Build daily per-stock signals ("factors") from the downloaded data.

Everything for day t uses only information available by that day's 4 PM close,
so a strategy can trade at the next morning's open without peeking ahead.
"""

import numpy as np
import pandas as pd

DATA = "data"
ETFS = {"SPY", "QQQ", "IWM"}


def load_prices():
    p = pd.read_csv(f"{DATA}/prices.csv.gz", parse_dates=["date"])
    wide = {c: p.pivot(index="date", columns="symbol", values=c).sort_index()
            for c in ("open", "high", "low", "close", "volume")}
    return wide


def load_news(index, columns):
    try:
        n = pd.read_csv(f"{DATA}/news.csv.gz", parse_dates=["date"])
    except FileNotFoundError:
        return None
    # Pre-market news on day t is known before the open of t; market and after-hours
    # news on day t is known by the end of day t. For a signal at the close of day t
    # we count everything dated t (after-hours news stamped t is also known by the
    # next open, so it's fair to use for trades placed at the next open).
    n["total"] = n["pre"] + n["market"] + n["after"]
    wide = n.pivot_table(index="date", columns="symbol", values="total", aggfunc="sum")
    # Weekend/holiday news rolls forward to the next trading day.
    wide = wide.reindex(wide.index.union(index)).fillna(0)
    grp = np.searchsorted(index.values, wide.index.values, side="left")
    grp = np.clip(grp, 0, len(index) - 1)
    rolled = wide.groupby(grp).sum()
    rolled.index = index[rolled.index]
    return rolled.reindex(index=index, columns=columns).fillna(0)


def load_earnings(index, columns):
    """Boolean frame: True on the first trading session that can react to an
    earnings release (8-K item 2.02)."""
    try:
        f = pd.read_csv(f"{DATA}/filings.csv.gz")
    except FileNotFoundError:
        return None
    e = f[f["form"] == "8-K-earnings"].copy()
    acc = pd.to_datetime(e["accepted"], utc=True, errors="coerce").dt.tz_convert("America/New_York")
    # Released before 9:30 -> reacts that day; otherwise -> next trading day.
    day = acc.dt.tz_localize(None).dt.normalize()
    after_open = (acc.dt.hour * 60 + acc.dt.minute) >= 570
    e["react_from"] = day + pd.to_timedelta(after_open.astype(int), unit="D")
    out = pd.DataFrame(False, index=index, columns=columns)
    for sym, d in zip(e["symbol"], e["react_from"]):
        if sym not in out.columns or pd.isna(d):
            continue
        pos = index.searchsorted(d)
        if pos < len(index):
            out.iat[pos, out.columns.get_loc(sym)] = True
    return out


def load_insider(index, columns):
    try:
        f = pd.read_csv(f"{DATA}/filings.csv.gz", parse_dates=["filing_date"])
    except FileNotFoundError:
        return None
    f = f[f["form"] == "4"]
    cnt = f.groupby(["filing_date", "symbol"]).size().unstack(fill_value=0)
    cnt = cnt.reindex(cnt.index.union(index)).fillna(0)
    grp = np.clip(np.searchsorted(index.values, cnt.index.values, side="left"), 0, len(index) - 1)
    rolled = cnt.groupby(grp).sum()
    rolled.index = index[rolled.index]
    return rolled.reindex(index=index, columns=columns).fillna(0)


def load_revenue_growth(index, columns):
    """Year-over-year quarterly revenue growth, as known on each day (by filing date)."""
    try:
        s = pd.read_csv(f"{DATA}/sec_facts.csv.gz", parse_dates=["start", "end", "filed"])
    except FileNotFoundError:
        return None
    s = s[s["item"] == "revenue"].copy()
    s["days"] = (s["end"] - s["start"]).dt.days
    q = s[(s["days"] > 80) & (s["days"] < 100)]
    # First time each quarter's value was filed.
    q = q.sort_values("filed").drop_duplicates(["symbol", "end"], keep="first")
    out = pd.DataFrame(np.nan, index=index, columns=columns)
    for sym, g in q.groupby("symbol"):
        if sym not in out.columns:
            continue
        g = g.set_index("end").sort_index()
        rows = []
        for end, r in g.iterrows():
            prev = g[(g.index > end - pd.Timedelta(days=380)) & (g.index < end - pd.Timedelta(days=350))]
            if len(prev) and prev["value"].iloc[0] > 0:
                rows.append((r["filed"], r["value"] / prev["value"].iloc[0] - 1))
        if not rows:
            continue
        ser = pd.Series(dict(rows)).sort_index()
        ser = ser[~ser.index.duplicated(keep="last")]
        out[sym] = ser.reindex(index, method="ffill")
    return out


def build():
    px = load_prices()
    close, open_, vol = px["close"], px["open"], px["volume"]
    idx, cols = close.index, close.columns
    ret = close.pct_change(fill_method=None)
    spy = close["SPY"]

    f = {}
    f["rev_1d"] = -ret                                           # yesterday's loser bounces
    f["rev_5d"] = -(close / close.shift(5) - 1)                  # short-term reversal
    f["mom_1m"] = close / close.shift(21) - 1
    f["mom_12_1"] = close.shift(21) / close.shift(252) - 1       # classic momentum
    f["trend_200"] = close / close.rolling(200).mean() - 1
    f["low_vol"] = -ret.rolling(20).std()
    f["rel_volume"] = vol / vol.rolling(20).mean().shift(1)
    f["gap_today"] = open_ / close.shift(1) - 1
    f["intraday_today"] = close / open_ - 1
    f["dist_20d_high"] = close / close.rolling(20).max() - 1

    news = load_news(idx, cols)
    if news is not None:
        base = news.rolling(60).mean().shift(1)
        f["news_spike"] = (news - base) / (base + 1)
        f["news_x_move"] = f["news_spike"].clip(lower=0) * ret      # news days: follow the move

    earn = load_earnings(idx, cols)
    if earn is not None:
        # Reaction = return on the reaction day relative to the market, scaled by volatility.
        vol20 = ret.rolling(20).std().shift(1)
        excess = ret.sub(ret["SPY"], axis=0)
        react = (excess / vol20).where(earn)
        # Carry the latest reaction forward for 20 trading days (post-earnings drift).
        last = react.ffill(limit=20)
        f["earn_drift"] = last
        f["earn_day"] = react                                      # only on the reaction day

    ins = load_insider(idx, cols)
    if ins is not None:
        f["insider_30d"] = ins.rolling(21).sum()

    rg = load_revenue_growth(idx, cols)
    if rg is not None:
        f["rev_growth"] = rg

    market = pd.DataFrame({
        "spy_trend": spy / spy.rolling(200).mean() - 1,
        "spy_ret_5d": spy / spy.shift(5) - 1,
    })
    return px, ret, f, market
