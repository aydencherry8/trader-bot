"""
Intraday "opening range breakout" day trader for Alpaca (paper trading by default).
Trades BOTH directions: buys breakouts up, short-sells breakdowns.

GitHub Actions runs this every 10 minutes while the market is open. Each run:

  9:30-10:00 ET  Watches the first 30 minutes to set each stock's "opening range"
                 (its high and low). Also closes anything left over from yesterday.
  10:00-15:15    LONG when a stock breaks above its opening-range high, is above VWAP
                 (the day's volume-weighted average price) and the market (SPY) is
                 above its own VWAP.
                 SHORT when a stock breaks below its opening-range low, is below VWAP
                 and SPY is below its VWAP.
                 Every entry is a bracket order: Alpaca itself exits instantly at the
                 take-profit or stop-loss, even between runs.
  15:15-15:40    No new entries. Open trades keep their stop and target.
  15:40 onward   Closes everything, so nothing is held overnight.

Learning: each run reviews the last LEARN_DAYS of its own trades. Stocks with a
winning record get bigger size, repeat losers are benched, and a cold streak
halves risk. See learn().

Risk limits: RISK_PER_TRADE of equity per trade, position capped at MAX_POSITION_PCT,
MAX_POSITIONS open, MAX_TRADES_PER_DAY (one per stock per day), and a DAILY_LOSS_LIMIT
that closes everything and stops for the day. Refuses a live (real-money) account
unless LIVE_TRADING=yes.
"""

import math
import os
import sys
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")


def env(name, default):
    return os.environ.get(name, default)


def env_on(name, default):
    return env(name, default).lower() in ("yes", "true", "1", "on")


# ---------------- Settings (override with environment variables) ------------
BASE_URL = env("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
if BASE_URL.endswith("/v2"):
    BASE_URL = BASE_URL[:-3]
DATA_URL = "https://data.alpaca.markets"
DATA_FEED = env("DATA_FEED", "iex")  # "iex" is real-time on Alpaca's free plan

RISK_PER_TRADE = float(env("RISK_PER_TRADE", "0.025"))
MAX_POSITION_PCT = float(env("MAX_POSITION_PCT", "0.40"))
MAX_POSITIONS = int(env("MAX_POSITIONS", "6"))
MAX_TRADES_PER_DAY = int(env("MAX_TRADES_PER_DAY", "20"))
DAILY_LOSS_LIMIT = float(env("DAILY_LOSS_LIMIT", "0.07"))
REWARD_RISK = float(env("REWARD_RISK", "2.0"))     # target = 2x the risk
ALLOW_SHORTS = env_on("ALLOW_SHORTS", "yes")
MARKET_FILTER = env_on("MARKET_FILTER", "yes")     # trade with SPY's direction only
FRESH_BARS = int(env("FRESH_BARS", "2"))           # breakout must be within the last N bars
DRY_RUN = env_on("DRY_RUN", "no")

RANGE_END = time(10, 0)      # opening range = 9:30-10:00
LAST_ENTRY = time(15, 15)    # no new entries after 3:15 PM
FLATTEN_AT = time(15, 40)    # close everything from 3:40 PM

UNIVERSE = [
    "SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA",
    "AMD", "AVGO", "NFLX", "JPM", "PLTR", "UBER", "MU", "COST", "CRM", "BA",
    "XOM", "ORCL", "ADBE", "INTC", "QCOM", "COIN", "SHOP", "PYPL", "DIS", "NKE",
    "WMT", "BAC", "GS", "LLY", "UNH", "CVX", "ARM", "MRVL", "SMCI", "MSTR",
]

# ---------------- Strategy logic (pure functions, easy to test) -------------


def opening_range(bars):
    """High/low of the bars that start before 10:00 ET. Needs the full 30 minutes."""
    first = [b for b in bars if b["et"].time() < RANGE_END]
    if len(first) < 5:  # 6 five-minute bars expected; allow one missing
        return None
    return max(b["h"] for b in first), min(b["l"] for b in first)


def vwap(bars):
    vol = sum(b["v"] for b in bars)
    if vol <= 0:
        return None
    return sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in bars) / vol


def market_bias(spy_bars):
    """'up' if SPY is above its VWAP, 'down' if below, None if unknown."""
    if not spy_bars:
        return None
    vw = vwap(spy_bars)
    if vw is None:
        return None
    return "up" if spy_bars[-1]["c"] > vw else "down"


def entry_plan(bars, bias=None, allow_shorts=None, market_filter=None, reward_risk=None):
    """Return dict(side, entry, stop, target, why) for a fresh breakout, else None."""
    allow_shorts = ALLOW_SHORTS if allow_shorts is None else allow_shorts
    market_filter = MARKET_FILTER if market_filter is None else market_filter
    reward_risk = REWARD_RISK if reward_risk is None else reward_risk

    rng = opening_range(bars)
    if not rng or len(bars) < 6 + FRESH_BARS:
        return None
    hi, lo = rng
    last = bars[-1]
    if last["et"].time() < RANGE_END:
        return None
    price = last["c"]
    width = (hi - lo) / price
    if not (0.0025 <= width <= 0.03):           # skip ranges that are too tight or too wild
        return None
    before = bars[-(FRESH_BARS + 1)]["c"]       # close just before the breakout window
    vw = vwap(bars)
    if vw is None:
        return None
    mid = round((hi + lo) / 2, 2)

    # Long: fresh break above the high, not chasing more than 1% past it.
    if hi < price <= hi * 1.01 and before <= hi and price > vw:
        if market_filter and bias == "down":
            return None
        risk = price - mid
        if risk <= 0:
            return None
        return {"side": "long", "entry": price, "stop": mid,
                "target": round(price + reward_risk * risk, 2),
                "why": f"broke above opening high {hi:.2f}, above VWAP {vw:.2f}"}

    # Short: fresh break below the low.
    if allow_shorts and lo * 0.99 <= price < lo and before >= lo and price < vw:
        if market_filter and bias == "up":
            return None
        risk = mid - price
        if risk <= 0:
            return None
        return {"side": "short", "entry": price, "stop": mid,
                "target": round(price - reward_risk * risk, 2),
                "why": f"broke below opening low {lo:.2f}, below VWAP {vw:.2f}"}
    return None


# ---------------- Learning from its own results -----------------------------
#   - Stocks with a proven edge (>= MIN_TRADES trades, positive average) get
#     bigger positions (up to 1.5x).
#   - Stocks that keep losing (>= MIN_TRADES trades, negative average, win rate
#     under 40%) are benched until their older losses age out of the window.
#   - New or barely-traded stocks trade at normal size, so it keeps exploring.
#   - If the last 10 trades overall won less than 30% of the time, risk is halved.
#   - When several stocks break out at once, the best-scoring ones go first.

LEARN_DAYS = int(env("LEARN_DAYS", "30"))
MIN_TRADES = int(env("MIN_TRADES", "5"))


def trades_from_fills(fills):
    """Turn raw fills into round trips: one per symbol per day (it never holds overnight)."""
    groups = {}
    for f in fills:
        day = f["transaction_time"][:10]
        g = groups.setdefault((f["symbol"], day), {"buy": 0.0, "sell": 0.0, "bq": 0.0, "sq": 0.0})
        qty, px = float(f["qty"]), float(f["price"])
        if f["side"] == "buy":
            g["buy"] += qty * px
            g["bq"] += qty
        else:  # "sell" or "sell_short"
            g["sell"] += qty * px
            g["sq"] += qty
    trades = []
    for (sym, day), g in sorted(groups.items(), key=lambda kv: kv[0][1]):
        if g["bq"] > 0 and abs(g["bq"] - g["sq"]) < 1e-6:  # only fully closed trades
            pl = g["sell"] - g["buy"]
            trades.append({"symbol": sym, "day": day, "pl": pl, "ret": pl / g["buy"]})
    return trades


def learn(trades):
    """Per-symbol stats plus an overall risk multiplier."""
    stats = {}
    for t in trades:
        s = stats.setdefault(t["symbol"], {"n": 0, "wins": 0, "ret_sum": 0.0, "pl": 0.0})
        s["n"] += 1
        s["wins"] += t["ret"] > 0
        s["ret_sum"] += t["ret"]
        s["pl"] += t["pl"]
    for s in stats.values():
        s["avg"] = s["ret_sum"] / s["n"]
        s["win_rate"] = s["wins"] / s["n"]
        proven = s["n"] >= MIN_TRADES
        s["benched"] = proven and s["avg"] < 0 and s["win_rate"] < 0.40
        if proven and s["avg"] > 0:
            s["size"] = min(1.5, 1 + s["avg"] * 50)  # +1% avg per trade -> 1.5x
        elif proven and s["avg"] < 0:
            s["size"] = 0.5
        else:
            s["size"] = 1.0
    recent = trades[-10:]
    overall = 1.0
    if len(recent) >= 10 and sum(t["ret"] > 0 for t in recent) / len(recent) < 0.30:
        overall = 0.5
    return stats, overall


def score(stats, sym):
    s = stats.get(sym)
    return s["avg"] if s and s["n"] >= MIN_TRADES else 0.0


def share_qty(equity, buying_power, entry, stop, size_mult=1.0):
    risk_per_share = abs(entry - stop)
    if risk_per_share <= 0:
        return 0
    by_risk = (equity * RISK_PER_TRADE * size_mult) / risk_per_share
    by_size = (equity * min(MAX_POSITION_PCT * size_mult, 0.5)) / entry  # never over 50%
    by_cash = (buying_power * 0.95) / entry
    return max(0, math.floor(min(by_risk, by_size, by_cash)))


# ---------------- Alpaca API helpers ----------------------------------------


def headers():
    key = os.environ.get("ALPACA_KEY_ID")
    secret = os.environ.get("ALPACA_SECRET_KEY")
    if not key or not secret:
        sys.exit("Missing ALPACA_KEY_ID or ALPACA_SECRET_KEY.")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def api(method, path, base=None, **kwargs):
    resp = requests.request(method, (base or BASE_URL) + path, headers=headers(), timeout=30, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"{method} {path} failed: {resp.status_code} {resp.text}")
    return resp.json() if resp.text else None


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def fetch_bars(symbols, start, end, timeframe="5Min"):
    """5-minute bars per symbol (oldest first), each tagged with its ET start time.
    Bars that haven't finished by `end` are dropped."""
    out = {s: [] for s in symbols}
    for i in range(0, len(symbols), 50):
        chunk = symbols[i:i + 50]
        token = None
        while True:
            params = {"symbols": ",".join(chunk), "timeframe": timeframe,
                      "start": iso(start), "end": iso(end), "limit": 10000, "feed": DATA_FEED}
            if token:
                params["page_token"] = token
            data = api("GET", "/v2/stocks/bars", base=DATA_URL, params=params)
            for sym, bars in (data.get("bars") or {}).items():
                for b in bars:
                    t = datetime.fromisoformat(b["t"].replace("Z", "+00:00"))
                    if t + timedelta(minutes=5) <= end:
                        out.setdefault(sym, []).append({"et": t.astimezone(ET), "o": b["o"],
                                                        "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]})
            token = data.get("next_page_token")
            if not token:
                break
    return out


def recent_fills(now):
    fills, token = [], None
    after = iso(now - timedelta(days=LEARN_DAYS))
    for _ in range(20):  # up to 2,000 fills
        params = {"after": after, "direction": "asc", "page_size": 100}
        if token:
            params["page_token"] = token
        page = api("GET", "/v2/account/activities/FILL", params=params)
        if not page:
            break
        fills.extend(page)
        if len(page) < 100:
            break
        token = page[-1]["id"]
    return fills


def can_short(sym, cache={}):
    if sym not in cache:
        try:
            a = api("GET", f"/v2/assets/{sym}")
            cache[sym] = bool(a.get("shortable") and a.get("easy_to_borrow"))
        except RuntimeError:
            cache[sym] = False
    return cache[sym]


def log(msg):
    print(f"[{datetime.now(ET):%H:%M ET}] {msg}", flush=True)


def flatten(reason):
    log(f"CLOSE ALL: {reason}")
    if not DRY_RUN:
        api("DELETE", "/v2/positions", params={"cancel_orders": "true"})


# ---------------- Main ------------------------------------------------------


def main():
    is_paper = "paper" in BASE_URL
    if not is_paper and not env_on("LIVE_TRADING", "no"):
        sys.exit("Refusing to trade a live account. Set LIVE_TRADING=yes if you really mean it.")

    clock = api("GET", "/v2/clock")
    if not clock.get("is_open"):
        log("Market is closed. Nothing to do.")
        return

    account = api("GET", "/v2/account")
    if account.get("trading_blocked"):
        sys.exit("Account is blocked from trading.")

    now = datetime.now(timezone.utc)
    now_et = now.astimezone(ET)
    session_open = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
    equity = float(account["equity"])
    day_start = float(account.get("last_equity") or equity)
    day_pl = equity - day_start
    log(f"{'PAPER' if is_paper else 'LIVE'}{' (dry run)' if DRY_RUN else ''} | "
        f"Equity ${equity:,.2f} | Today ${day_pl:+,.2f} ({day_pl / day_start * 100:+.2f}%)")

    positions = api("GET", "/v2/positions")
    for p in positions:
        log(f"Holding {p['symbol']} {p['side']}: {p['qty']} sh, P/L ${float(p['unrealized_pl']):+,.2f}")

    if now_et.time() < RANGE_END:
        if positions:
            flatten("clearing positions left over from a previous day")
        log("Building today's opening range. Trading starts at 10:00.")
        return

    if now_et.time() >= FLATTEN_AT:
        if positions:
            flatten("end of day, not holding overnight")
        log("Done for the day.")
        return

    if day_pl <= -DAILY_LOSS_LIMIT * day_start:
        if positions:
            flatten(f"daily loss limit hit ({day_pl / day_start * 100:.2f}%)")
        log("Daily loss limit reached. No more trades today.")
        return

    if now_et.time() >= LAST_ENTRY:
        log("After 3:15 PM: no new entries. Open trades keep their stop and target.")
        return

    todays_orders = api("GET", "/v2/orders", params={
        "status": "all", "after": iso(session_open), "limit": 500, "nested": "false"})
    traded = {o["symbol"] for o in todays_orders}
    held = {p["symbol"] for p in positions}
    slots = min(MAX_POSITIONS - len(held), MAX_TRADES_PER_DAY - len(traded))
    if slots <= 0:
        log(f"Limit reached ({len(held)} open, {len(traded)} stocks traded today). No new entries.")
        return

    # Learn from past trades.
    trades = trades_from_fills(recent_fills(now))
    stats, overall = learn(trades)
    if trades:
        wins = sum(t["ret"] > 0 for t in trades)
        log(f"Learning: {len(trades)} trades in {LEARN_DAYS} days, {wins / len(trades) * 100:.0f}% winners, "
            f"P/L ${sum(t['pl'] for t in trades):+,.2f}")
        ranked = sorted((s["avg"], sym) for sym, s in stats.items() if s["n"] >= MIN_TRADES)
        if ranked:
            log("  Best: " + ", ".join(f"{sym} {a * 100:+.2f}%" for a, sym in ranked[::-1][:3]))
            log("  Worst: " + ", ".join(f"{sym} {a * 100:+.2f}%" for a, sym in ranked[:3]))
        benched = [sym for sym, s in stats.items() if s["benched"]]
        if benched:
            log("  Benched for losing: " + ", ".join(benched))
        if overall < 1:
            log("  Cold streak: risk halved until results improve.")
    else:
        log("Learning: no completed trades yet. Trading at normal size.")

    bars = fetch_bars(UNIVERSE, session_open, now)
    bias = market_bias(bars.get("SPY"))
    log(f"Market (SPY vs VWAP): {bias or 'unknown'}")
    shorting_ok = ALLOW_SHORTS and account.get("shorting_enabled", True)

    signals = []
    for sym in UNIVERSE:
        if sym in traded or sym in held or stats.get(sym, {}).get("benched"):
            continue
        plan = entry_plan(bars.get(sym, []), bias, allow_shorts=shorting_ok)
        if plan and plan["side"] == "short" and not can_short(sym):
            continue
        if plan:
            signals.append((sym, plan))

    if not signals:
        log("No breakouts right now.")
        return

    signals.sort(key=lambda x: score(stats, x[0]), reverse=True)  # best track record first
    buying_power = float(account["buying_power"])
    for sym, plan in signals[:slots]:
        mult = stats.get(sym, {}).get("size", 1.0) * overall
        why = plan["why"] + (f" | size x{mult:.2f} from past results" if mult != 1.0 else "")
        qty = share_qty(equity, buying_power, plan["entry"], plan["stop"], mult)
        if qty < 1:
            log(f"Skip {sym}: not enough buying power for 1 share.")
            continue
        action = "BUY" if plan["side"] == "long" else "SHORT"
        log(f"{action} {qty} {sym} ~${plan['entry']:.2f} | stop ${plan['stop']:.2f} | "
            f"target ${plan['target']:.2f} | {why}")
        if not DRY_RUN:
            api("POST", "/v2/orders", json={
                "symbol": sym, "qty": str(qty), "side": "buy" if plan["side"] == "long" else "sell",
                "type": "market", "time_in_force": "gtc", "order_class": "bracket",
                "take_profit": {"limit_price": f"{plan['target']:.2f}"},
                "stop_loss": {"stop_price": f"{plan['stop']:.2f}"},
            })
        buying_power -= qty * plan["entry"]

    log("Done.")


if __name__ == "__main__":
    main()
