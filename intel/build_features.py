"""
Turn market_intelligence.db into daily point-in-time features per stock.

Row (date d, symbol s) only uses records that were public by the close of day d,
so a strategy can trade on it at the next open:
  - insider (Form 4): availableAt is the filing date's end of day (New York), so a filing
    counts from its filing date's close onward.
  - 13F: same availableAt rule, per filing. Holdings are compared manager by manager
    against the previous quarter, only once both filings are public.
  - FINRA short volume: a day's file is published after that day's close.
  - Congressional trades: filedAt is only a date, so they count from the NEXT trading day.
Missing data stays missing (NaN). Amendments (4/A, 13F-HR/A) are left out of the
features so a late correction can't leak back in time; they remain in the database.

Output: data/intel_features.csv.gz
"""

import os
import sqlite3
import sys
from datetime import date

import numpy as np
import pandas as pd

DB = os.environ.get("DB_PATH", "market_intelligence.db")
LOG = "results/intel_features_log.txt"
open(LOG, "w").close()


def log(msg):
    print(msg, flush=True)
    with open(LOG, "a") as f:
        f.write(msg + "\n")


con = sqlite3.connect(DB)
prices = pd.read_csv("data/prices.csv.gz", parse_dates=["date"])
dates = pd.DatetimeIndex(sorted(prices["date"].unique()))
symbols = sorted(prices["symbol"].unique())
closes = prices.pivot(index="date", columns="symbol", values="close")


def et_date(series):
    """availableAt -> New York calendar date. Stored timestamps are UTC (naive or with Z)."""
    ts = pd.to_datetime(series, utc=True, errors="coerce", format="ISO8601")
    return ts.dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()


def to_trading_day(d, lag=0):
    """First trading day on/after calendar date d (+lag trading days). NaT if beyond data."""
    pos = dates.searchsorted(d.values, side="left") + lag
    out = pd.Series(pd.NaT, index=d.index, dtype="datetime64[ns]")
    ok = (pos < len(dates)) & d.notna().values
    out[ok] = dates[pos[ok]]
    return out


def daily_rolling_sum(events, value_col, window_days):
    """events: DataFrame(day, symbol, value) -> trailing calendar-window sum on trading days."""
    if events.empty:  # the source covers every filing, so "none in the window" is a real zero
        return pd.DataFrame(0.0, index=dates, columns=symbols)
    daily = events.groupby(["day", "symbol"])[value_col].sum().unstack().reindex(columns=symbols)
    daily = daily.reindex(daily.index.union(dates)).fillna(0)
    return daily.rolling(f"{window_days}D").sum().reindex(dates)


feats = {}


def section_insider():
    tx = pd.read_sql("""
      SELECT t.accession, t.resolvedTicker AS symbol, t.availableAt, t.formType, t.rowKind,
             t.transactionCode, t.shares, t.pricePerShare, t.totalValue,
             f.ownerCik, f.isOfficer, f.isDirector, f.aff10b5One
      FROM insider_transactions t
      LEFT JOIN insider_filings f ON f.accession = t.accession
    """, con)
    log(f"insider transaction rows: {len(tx):,}")
    if len(tx):
        sample = pd.read_sql("SELECT filingDate, availableAt FROM insider_filings LIMIT 5", con)
        log("availableAt check (filingDate vs availableAt):\n" + sample.to_string(index=False))
        tx = tx[(tx["formType"] == "4") & tx["transactionCode"].isin(["P", "S"])
                & ~tx["rowKind"].fillna("").str.lower().str.startswith("deriv")]
        # Dollar value: the reported total when present, else shares x price when both are reported.
        tx["value"] = tx["totalValue"].where(tx["totalValue"].notna(), tx["shares"] * tx["pricePerShare"])
        tx = tx[tx["value"].notna() & (tx["value"] > 0)]
        tx["day"] = to_trading_day(et_date(tx["availableAt"]))
        tx = tx[tx["day"].notna()]
        # A joint filing has one row per owner; count each transaction leg once per accession+value.
        legs = tx.drop_duplicates(["accession", "transactionCode", "shares", "pricePerShare", "value"])
        buys = legs[legs["transactionCode"] == "P"]
        sells = legs[(legs["transactionCode"] == "S") & (legs["aff10b5One"].fillna(0) == 0)]
        feats["ins_buy_value_90d"] = daily_rolling_sum(buys, "value", 90)
        feats["ins_sell_value_90d"] = daily_rolling_sum(sells, "value", 90)  # excludes 10b5-1 plan sales
        feats["ins_officer_buy_value_90d"] = daily_rolling_sum(buys[buys["isOfficer"] == 1], "value", 90)
        # Distinct buyers in the last 90 days (cluster buying).
        b = tx[tx["transactionCode"] == "P"].drop_duplicates(["day", "symbol", "ownerCik"])
        b = b.assign(one=1.0)
        first = b.groupby(["symbol", "ownerCik", "day"]).size().reset_index()[["symbol", "ownerCik", "day"]]
        first["one"] = 1.0
        feats["ins_buyer_days_90d"] = daily_rolling_sum(first, "one", 90)
        log(f"  open-market buy legs used: {len(buys):,}; discretionary sell legs used: {len(sells):,}")


def section_13f():
    filings = pd.read_sql("""SELECT accession, cik, periodOfReport, availableAt, submissionType, isAmendment
                             FROM institutional_filings""", con)
    filings = filings[(filings["submissionType"] == "13F-HR") & (filings["isAmendment"].fillna(0) == 0)]
    filings["day"] = to_trading_day(et_date(filings["availableAt"]))
    filings["period"] = pd.to_datetime(filings["periodOfReport"], errors="coerce")
    filings = filings.dropna(subset=["day", "period"])
    # One original per manager and period (the earliest).
    filings = filings.sort_values("day").drop_duplicates(["cik", "period"], keep="first")
    log(f"13F original filings: {len(filings):,}")

    hold = pd.read_sql("""
      SELECT accession, COALESCE(ticker_crosswalk, resolvedTicker) AS symbol, SUM(value) AS value,
             SUM(sharesAmount) AS shares
      FROM institutional_holdings
      WHERE putCall IS NULL AND (sharesType = 'SH' OR sharesType IS NULL)
      GROUP BY accession, symbol
    """, con)
    hold = hold.merge(filings[["accession", "cik", "period", "day"]], on="accession", how="inner")
    hold = hold[hold["symbol"].isin(symbols)]
    log(f"13F stock positions (manager x period x symbol): {len(hold):,}")

    if len(hold):
        chk = hold.assign(px=hold["value"] / hold["shares"]).groupby("symbol")["px"].median()
        log("13F sanity: median reported value/share for a few symbols:\n" + chk.head(8).round(2).to_string())

        periods = sorted(filings["period"].unique())
        prev_period = {p: periods[i - 1] for i, p in enumerate(periods) if i > 0}

        # Period-end adjusted closes, to turn value changes into split-adjusted share changes.
        def px_at(period):
            i = closes.index.searchsorted(period, side="right") - 1
            return closes.iloc[i] if i >= 0 else None

        # Managers who filed each period, and when (for the "is this quarter far enough along" rule).
        filers = filings.groupby("period")["day"].apply(lambda s: np.sort(s.values))

        events = []
        by_key = hold.set_index(["cik", "period", "symbol"])["value"]
        filed_by_cik = filings.set_index(["cik", "period"])["day"]
        for p in periods[1:]:
            pp = prev_period[p]
            pe_now, pe_prev = px_at(p), px_at(pp)
            cur = filings[filings["period"] == p]
            prev_ciks = set(filings.loc[filings["period"] == pp, "cik"])
            both = cur[cur["cik"].isin(prev_ciks)]
            hp = hold[hold["period"] == pp].set_index(["cik", "symbol"])["value"]
            hn = hold[hold["period"] == p].set_index(["cik", "symbol"])["value"]
            keys = hp.index.union(hn.index)
            df = pd.DataFrame({"v_prev": hp.reindex(keys), "v_now": hn.reindex(keys)}).reset_index()
            df = df[df["cik"].isin(both["cik"])]
            # Info is known once BOTH filings are public: the later of the two filing days.
            d_now = both[["cik", "day"]].rename(columns={"day": "d_now"})
            d_prev = filings.loc[filings["period"] == pp, ["cik", "day"]].rename(columns={"day": "d_prev"})
            df = df.merge(d_now, on="cik", how="inner").merge(d_prev, on="cik", how="inner")
            df["day"] = df[["d_now", "d_prev"]].max(axis=1)
            ratio = (pe_now / pe_prev) if pe_now is not None and pe_prev is not None else None
            df["adj_chg"] = np.nan
            if ratio is not None:
                r = df["symbol"].map(ratio)
                m = df["v_prev"].gt(0) & df["v_now"].gt(0) & r.gt(0)
                df.loc[m, "adj_chg"] = (df.loc[m, "v_now"] / df.loc[m, "v_prev"]) / r[m] - 1
            had, has = df["v_prev"].fillna(0).gt(0), df["v_now"].fillna(0).gt(0)
            df["dir"] = np.select(
                [~had & has, had & ~has,
                 df["adj_chg"] > 0.02, df["adj_chg"] < -0.02],
                [1, -1, 1, -1], 0)
            df["period"] = p
            events.append(df[["symbol", "cik", "period", "day", "dir", "adj_chg", "v_prev", "v_now"]])
        ev = pd.concat(events, ignore_index=True)
        log(f"13F manager-level changes: {len(ev):,}")

        # For each trading day: use the latest quarter for which at least half as many managers
        # have filed as filed the quarter before; otherwise the quarter before that.
        breadth = pd.DataFrame(np.nan, index=dates, columns=symbols)
        known = pd.DataFrame(np.nan, index=dates, columns=symbols)
        flow = pd.DataFrame(np.nan, index=dates, columns=symbols)
        for p, g in ev.groupby("period"):
            pp = prev_period[p]
            need = 0.5 * len(filers.get(pp, []))
            cnt = np.searchsorted(filers.get(p, np.array([], dtype="datetime64[ns]")), dates.values, side="right")
            active_from = dates[np.argmax(cnt >= need)] if (cnt >= need).any() else None
            if active_from is None:
                continue
            nxt = [q for q in periods if q > p]
            active_to = None
            if nxt:
                q = nxt[0]
                need_q = 0.5 * len(filers.get(p, []))
                cnt_q = np.searchsorted(filers.get(q, np.array([], dtype="datetime64[ns]")), dates.values, side="right")
                if (cnt_q >= need_q).any():
                    active_to = dates[np.argmax(cnt_q >= need_q)]
            window = dates[(dates >= active_from) & ((dates < active_to) if active_to is not None else True)]
            for sym, gs in g.groupby("symbol"):
                gs = gs.sort_values("day")
                d = gs["day"].values
                cum_dir = np.cumsum(gs["dir"].values)
                cum_n = np.arange(1, len(gs) + 1)
                vp = np.nan_to_num(gs["v_prev"].values)
                vn = np.nan_to_num(gs["v_now"].values)
                cum_vp, cum_vn = np.cumsum(vp), np.cumsum(vn)
                idx = np.searchsorted(d, window.values, side="right") - 1
                ok = idx >= 0
                w = window[ok]
                i = idx[ok]
                breadth.loc[w, sym] = cum_dir[i] / cum_n[i]
                known.loc[w, sym] = cum_n[i]
                flow.loc[w, sym] = np.where(cum_vp[i] > 0, cum_vn[i] / np.where(cum_vp[i] > 0, cum_vp[i], 1) - 1, np.nan)
        feats["inst_breadth"] = breadth          # (+buyers/new - sellers/exits) / managers known so far
        feats["inst_managers_known"] = known
        feats["inst_value_flow"] = flow          # value change among known managers (not split-adjusted; see breadth)


def section_short():
    sv = pd.read_sql("SELECT date, ticker AS symbol, shortVolume, totalVolume FROM short_volume WHERE market='CNMS'", con)
    log(f"short volume rows: {len(sv):,}")
    if len(sv):
        sv["day"] = to_trading_day(pd.to_datetime(sv["date"]))
        sv = sv.dropna(subset=["day"]).drop_duplicates(["day", "symbol"])
        sv = sv[sv["totalVolume"] > 0]
        ratio = (sv.assign(r=sv["shortVolume"] / sv["totalVolume"])
                 .pivot(index="day", columns="symbol", values="r").reindex(index=dates, columns=symbols))
        feats["short_ratio_5d"] = ratio.rolling(5, min_periods=3).mean()
        base = ratio.rolling(60, min_periods=40)
        feats["short_ratio_z"] = (feats["short_ratio_5d"] - base.mean()) / base.std()
        log(f"  short volume coverage: {ratio.notna().any(axis=1).sum()} trading days, "
            f"{ratio.index[ratio.notna().any(axis=1)].min()} to {ratio.index[ratio.notna().any(axis=1)].max()}")


def section_congress():
    ct = pd.read_sql("SELECT ticker AS symbol, filedAt, side FROM congress_trades WHERE ticker IS NOT NULL", con)
    log(f"congress trade rows: {len(ct):,} (universe: {ct['symbol'].isin(symbols).sum():,})")
    if len(ct):
        ct = ct[ct["symbol"].isin(symbols)]
        ct["day"] = to_trading_day(pd.to_datetime(ct["filedAt"], errors="coerce"), lag=1)
        ct = ct.dropna(subset=["day"])
        ct["net"] = np.where(ct["side"].str.lower().str.startswith("p") | (ct["side"].str.lower() == "buy"), 1.0,
                             np.where(ct["side"].str.lower().str.startswith("s"), -1.0, 0.0))
        feats["congress_net_90d"] = daily_rolling_sum(ct, "net", 90)


import traceback  # noqa: E402

for fn in (section_insider, section_13f, section_short, section_congress):
    try:
        fn()
    except Exception:
        log(f"{fn.__name__} FAILED:\n{traceback.format_exc()}")

# ---------------- Save -------------------------------------------------------
out = []
for name, df in feats.items():
    s = df.reindex(index=dates, columns=symbols).stack(future_stack=True).rename(name)
    out.append(s)
full = pd.concat(out, axis=1)
full.index.names = ["date", "symbol"]
full = full.dropna(how="all").reset_index()
full["date"] = full["date"].dt.date
os.makedirs("data", exist_ok=True)
full.to_csv("data/intel_features.csv.gz", index=False, float_format="%.6g")
log(f"Saved data/intel_features.csv.gz: {len(full):,} rows, columns {list(feats)}")
for name in feats:
    nn = full[name].notna()
    if nn.any():
        log(f"  {name}: {nn.sum():,} values, {full.loc[nn, 'date'].min()} to {full.loc[nn, 'date'].max()}")
