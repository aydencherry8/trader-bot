"""
Intraday "opening range breakout" day trader for Alpaca (paper trading by default).

GitHub Actions runs this every 10 minutes while the market is open. Each run:

  9:30-10:00 ET  Watches the first 30 minutes to set each stock's "opening range"
                 (its high and low). Also closes anything left over from yesterday.
  10:00-15:00    BUYS a stock when its price breaks above the opening-range high
                 and is above VWAP (the day's average price, weighted by volume).
                 Every buy is a bracket order: Alpaca itself watches the price and
                 sells instantly at the take-profit or the stop-loss, between runs too.
  15:00-15:40    No new buys. Open trades keep their stop and target.
  15:40 onward   Sells everything, so nothing is held overnight.

Risk limits
  - Risks about RISK_PER_TRADE (2.5%) of equity per trade; position capped at 40% of equity
  - At most MAX_POSITIONS open and MAX_TRADES_PER_DAY entries per day, one per stock
  - Daily loss limit: if equity drops DAILY_LOSS_LIMIT (7%) below yesterday's close,
    it sells everything and stops trading for the day
  - Refuses to trade a live (real-money) account unless LIVE_TRADING=yes
"""

import math
import os
import sys
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")

# ---------------- Settings (override with environment variables) ------------
BASE_URL = os.environ.get("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
if BASE_URL.endswith("/v2"):
    BASE_URL = BASE_URL[:-3]
DATA_URL = "https://data.alpaca.markets"
DATA_FEED = os.environ.get("DATA_FEED", "iex")  # "iex" is real-time on Alpaca's free plan

RISK_PER_TRADE = float(os.environ.get("RISK_PER_TRADE", "0.025"))
MAX_POSITION_PCT = float(os.environ.get("MAX_POSITION_PCT", "0.40"))
MAX_POSITIONS = int(os.environ.get("MAX_POSITIONS", "5"))
MAX_TRADES_PER_DAY = int(os.environ.get("MAX_TRADES_PER_DAY", "12"))
DAILY_LOSS_LIMIT = float(os.environ.get("DAILY_LOSS_LIMIT", "0.07"))
REWARD_RISK = float(os.environ.get("REWARD_RISK", "2.0"))  # target = 2x the risk
DRY_RUN = os.environ.get("DRY_RUN", "no").lower() == "yes"

RANGE_END = time(10, 0)      # opening range = 9:30-10:00
LAST_ENTRY = time(15, 0)     # no new buys after 3:00 PM
FLATTEN_AT = time(15, 40)    # sell everything from 3:40 PM

UNIVERSE = [
    "SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AMD",
    "AVGO", "NFLX", "JPM", "PLTR", "UBER", "MU", "COST", "CRM", "BA", "XOM",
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


def entry_plan(bars):
    """Return (entry, stop, target, why) if there's a breakout to buy, else None."""
    rng = opening_range(bars)
    if not rng or len(bars) < 7:
        return None
    hi, lo = rng
    last = bars[-1]
    price = last["c"]
    width = (hi - lo) / price
    if not (0.003 <= width <= 0.03):          # skip ranges that are too tight or too wild
        return None
    if last["et"].time() < RANGE_END:
        return None
    if not (price > hi and price <= hi * 1.01):  # fresh breakout, don't chase >1% above
        return None
    # Only fresh breakouts: the previous bar must still have closed inside the range.
    if bars[-2]["c"] > hi:
        return None
    vw = vwap(bars)
    if vw is None or price <= vw:
        return None
    stop = round((hi + lo) / 2, 2)               # midpoint of the opening range
    risk = price - stop
    if risk <= 0:
        return None
    target = round(price + REWARD_RISK * risk, 2)
    why = f"broke above opening high {hi:.2f}, above VWAP {vw:.2f}"
    return price, stop, target, why


def share_qty(equity, buying_power, entry, stop):
    risk_per_share = entry - stop
    by_risk = (equity * RISK_PER_TRADE) / risk_per_share
    by_size = (equity * MAX_POSITION_PCT) / entry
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


def todays_bars(symbols, session_open, now):
    """Completed 5-minute bars since the open, per symbol (oldest first)."""
    out = {s: [] for s in symbols}
    token = None
    while True:
        params = {
            "symbols": ",".join(symbols), "timeframe": "5Min",
            "start": iso(session_open), "end": iso(now),
            "limit": 10000, "feed": DATA_FEED,
        }
        if token:
            params["page_token"] = token
        data = api("GET", "/v2/stocks/bars", base=DATA_URL, params=params)
        for sym, bars in (data.get("bars") or {}).items():
            for b in bars:
                start = datetime.fromisoformat(b["t"].replace("Z", "+00:00"))
                if start + timedelta(minutes=5) <= now:  # skip the bar still forming
                    out.setdefault(sym, []).append(
                        {"et": start.astimezone(ET), "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]}
                    )
        token = data.get("next_page_token")
        if not token:
            break
    return out


def log(msg):
    print(f"[{datetime.now(ET):%H:%M ET}] {msg}", flush=True)


def flatten(reason):
    log(f"SELL ALL: {reason}")
    if not DRY_RUN:
        api("DELETE", "/v2/positions", params={"cancel_orders": "true"})


# ---------------- Main ------------------------------------------------------


def main():
    is_paper = "paper" in BASE_URL
    if not is_paper and os.environ.get("LIVE_TRADING", "no").lower() != "yes":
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
        log(f"Holding {p['symbol']}: {p['qty']} sh, P/L ${float(p['unrealized_pl']):+,.2f}")

    # Before 10:00: clear out anything left from yesterday.
    if now_et.time() < RANGE_END:
        if positions:
            flatten("clearing positions left over from a previous day")
        log("Building today's opening range. Buying starts at 10:00.")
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
        log("After 3:00 PM: no new buys. Open trades keep their stop and target.")
        return

    # Which stocks were already traded today?
    todays_orders = api("GET", "/v2/orders", params={
        "status": "all", "after": iso(session_open), "limit": 500, "nested": "false"})
    traded = {o["symbol"] for o in todays_orders if o["side"] == "buy"}
    held = {p["symbol"] for p in positions}
    slots = min(MAX_POSITIONS - len(held), MAX_TRADES_PER_DAY - len(traded))
    if slots <= 0:
        log(f"Limit reached ({len(held)} open, {len(traded)} trades today). No new buys.")
        return

    bars = todays_bars(UNIVERSE, session_open, now)
    buying_power = float(account["buying_power"])
    signals = []
    for sym in UNIVERSE:
        if sym in traded or sym in held:
            continue
        plan = entry_plan(bars.get(sym, []))
        if plan:
            signals.append((sym, plan))

    if not signals:
        log("No breakouts right now.")
        return

    for sym, (entry, stop, target, why) in signals[:slots]:
        qty = share_qty(equity, buying_power, entry, stop)
        if qty < 1:
            log(f"Skip {sym}: not enough buying power for 1 share.")
            continue
        log(f"BUY {qty} {sym} ~${entry:.2f} | stop ${stop:.2f} | target ${target:.2f} | {why}")
        if not DRY_RUN:
            api("POST", "/v2/orders", json={
                "symbol": sym, "qty": str(qty), "side": "buy", "type": "market",
                "time_in_force": "gtc", "order_class": "bracket",
                "take_profit": {"limit_price": f"{target:.2f}"},
                "stop_loss": {"stop_price": f"{stop:.2f}"},
            })
        buying_power -= qty * entry

    log("Done.")


if __name__ == "__main__":
    main()
