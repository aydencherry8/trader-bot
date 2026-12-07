"""
Backtest the day trader on recent real 5-minute price data and compare settings.

Run from GitHub: Actions -> Backtest -> Run workflow. The results table appears on
the run's Summary page.

How it simulates (kept close to the live bot):
  - Checks for signals every 10 minutes, like the live schedule, 10:00-3:15 PM ET.
  - Enters at the close of the signal bar. Exits at the stop or target; if a bar
    touches both, it assumes the stop hit first (pessimistic). Closes at 3:40 PM.
  - One trade per stock per day, at most MAX_POSITIONS open at once and
    MAX_TRADES_PER_DAY per day.
  - Position size: RISK_PER_TRADE of equity at risk, capped at MAX_POSITION_PCT.
  - Costs: COST_BPS per side for spread and slippage.
  - Returns are simple (not compounded) and don't include the learning layer.
Past results don't guarantee future ones, but a setup that loses here is unlikely
to make money live.
"""

import os
from datetime import datetime, timedelta, timezone

import daytrader as d

DAYS = int(os.environ.get("BACKTEST_DAYS", "120"))
COST_BPS = float(os.environ.get("COST_BPS", "3"))  # 0.03% per side

CONFIGS = [
    ("Long only, no filter", dict(allow_shorts=False, market_filter=False, reward_risk=2.0)),
    ("Long only + market filter", dict(allow_shorts=False, market_filter=True, reward_risk=2.0)),
    ("Long + short, no filter", dict(allow_shorts=True, market_filter=False, reward_risk=2.0)),
    ("Long + short + filter, target 1.5R", dict(allow_shorts=True, market_filter=True, reward_risk=1.5)),
    ("Long + short + filter, target 2R (live default)", dict(allow_shorts=True, market_filter=True, reward_risk=2.0)),
    ("Long + short + filter, target 3R", dict(allow_shorts=True, market_filter=True, reward_risk=3.0)),
]


def split_days(bars):
    """{date: [regular-session bars]} for one symbol."""
    days = {}
    for b in bars:
        t = b["et"].time()
        if d.time(9, 30) <= t < d.time(16, 0):
            days.setdefault(b["et"].date(), []).append(b)
    return days


def spy_bias_by_time(spy_day):
    """Market bias known at the end of each SPY bar, keyed by bar start time."""
    out, pv, vol = {}, 0.0, 0.0
    for b in spy_day:
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vol += b["v"]
        out[b["et"]] = None if vol <= 0 else ("up" if b["c"] > pv / vol else "down")
    return out


def simulate_exit(day_bars, i, plan):
    """Walk forward from the bar after entry. Returns (exit_price, exit_time)."""
    long = plan["side"] == "long"
    stop, target = plan["stop"], plan["target"]
    for b in day_bars[i + 1:]:
        if b["et"].time() >= d.FLATTEN_AT:
            return b["o"], b["et"]
        if long:
            if b["l"] <= stop:
                return min(b["o"], stop), b["et"]
            if b["h"] >= target:
                return max(b["o"], target), b["et"]
        else:
            if b["h"] >= stop:
                return max(b["o"], stop), b["et"]
            if b["l"] <= target:
                return min(b["o"], target), b["et"]
    last = day_bars[-1]
    return last["c"], last["et"]


def first_signal(day_bars, bias_at, cfg):
    """First signal of the day at a 10-minute check, with its outcome."""
    for i, b in enumerate(day_bars):
        t = b["et"]
        end_minute = (t.minute + 5) % 60
        if end_minute % 10 != 0:      # live bot checks every 10 minutes
            continue
        if not (d.RANGE_END <= t.time() < d.LAST_ENTRY):
            continue
        plan = d.entry_plan(day_bars[:i + 1], bias_at.get(t), **cfg)
        if plan:
            exit_px, exit_t = simulate_exit(day_bars, i, plan)
            return {"entry_t": t, "exit_t": exit_t, "exit": exit_px, **plan}
    return None


def run(config, by_sym_day, spy_bias):
    trades = []
    dates = sorted({day for days in by_sym_day.values() for day in days})
    for day in dates:
        bias_at = spy_bias.get(day, {})
        cands = []
        for sym, days in by_sym_day.items():
            if day in days:
                s = first_signal(days[day], bias_at, config)
                if s:
                    s["symbol"], s["day"] = sym, day
                    cands.append(s)
        cands.sort(key=lambda s: s["entry_t"])
        open_trades, count = [], 0
        for s in cands:
            open_trades = [o for o in open_trades if o["exit_t"] > s["entry_t"]]
            if len(open_trades) >= d.MAX_POSITIONS or count >= d.MAX_TRADES_PER_DAY:
                continue
            entry, stop, exit_px = s["entry"], s["stop"], s["exit"]
            risk = abs(entry - stop)
            sign = 1 if s["side"] == "long" else -1
            pos_frac = min(d.RISK_PER_TRADE * entry / risk, d.MAX_POSITION_PCT)
            gross = sign * (exit_px - entry) / entry
            s["r"] = sign * (exit_px - entry) / risk
            s["ret"] = pos_frac * (gross - 2 * COST_BPS / 10000)  # share of account equity
            trades.append(s)
            open_trades.append(s)
            count += 1
    return trades


def summarize(name, trades):
    if not trades:
        return f"| {name} | 0 | - | - | - | - | - |"
    wins = [t for t in trades if t["ret"] > 0]
    gains = sum(t["ret"] for t in wins)
    losses = -sum(t["ret"] for t in trades if t["ret"] <= 0)
    pf = gains / losses if losses else float("inf")
    daily = {}
    for t in trades:
        daily[t["day"]] = daily.get(t["day"], 0) + t["ret"]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for day in sorted(daily):
        eq += daily[day]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    total = sum(t["ret"] for t in trades)
    avg_r = sum(t["r"] for t in trades) / len(trades)
    return (f"| {name} | {len(trades)} | {len(wins) / len(trades) * 100:.0f}% | {avg_r:+.2f} | "
            f"{pf:.2f} | {total * 100:+.1f}% | {mdd * 100:.1f}% |")


def main():
    now = datetime.now(timezone.utc)
    end = now.astimezone(d.ET).replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=DAYS)
    print(f"Downloading 5-minute bars for {len(d.UNIVERSE)} stocks, {start:%Y-%m-%d} to {end:%Y-%m-%d}...")
    raw = d.fetch_bars(d.UNIVERSE, start, end)
    by_sym_day = {sym: split_days(bars) for sym, bars in raw.items() if bars}
    spy_bias = {day: spy_bias_by_time(b) for day, b in by_sym_day.get("SPY", {}).items()}
    n_days = len(spy_bias)
    print(f"Got data for {len(by_sym_day)} stocks over {n_days} trading days.")

    lines = [
        f"## Backtest: last {DAYS} days ({n_days} trading days, {len(by_sym_day)} stocks)",
        "",
        f"Risk {d.RISK_PER_TRADE * 100:.1f}% per trade, max position {d.MAX_POSITION_PCT * 100:.0f}%, "
        f"max {d.MAX_POSITIONS} open, costs {COST_BPS:g} bps per side. Returns are simple, not compounded.",
        "",
        "| Setup | Trades | Win rate | Avg R | Profit factor | Total return | Max drawdown |",
        "|---|---|---|---|---|---|---|",
    ]
    results = {}
    for name, cfg in CONFIGS:
        trades = run(cfg, by_sym_day, spy_bias)
        results[name] = trades
        lines.append(summarize(name, trades))
        print(lines[-1], flush=True)

    best_name = max(results, key=lambda n: sum(t["ret"] for t in results[n]))
    lines += ["", f"**Best setup: {best_name}**", ""]
    per = {}
    for t in results[best_name]:
        per.setdefault(t["symbol"], []).append(t["ret"])
    ranked = sorted(per.items(), key=lambda kv: sum(kv[1]), reverse=True)
    if ranked:
        lines.append("Best stocks: " + ", ".join(f"{s} {sum(r) * 100:+.1f}% ({len(r)})" for s, r in ranked[:5]))
        lines.append("")
        lines.append("Worst stocks: " + ", ".join(f"{s} {sum(r) * 100:+.1f}% ({len(r)})" for s, r in ranked[::-1][:5]))
    lines += ["", "Avg R = average result per trade in units of risk (+1R = won the amount risked). "
              "Profit factor above 1.0 means winners outweighed losers; above 1.3 is decent."]

    report = "\n".join(lines)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(report + "\n")


if __name__ == "__main__":
    main()
