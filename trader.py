"""
Dip-buying swing trader for Alpaca (paper trading by default).

Runs once per weekday (via GitHub Actions) shortly after the market opens.

Strategy
  BUY  a stock when:  yesterday's close > its 200-day average (long-term uptrend)
                      AND 2-day RSI < 10 (sharp short-term drop)
  SELL a position when: close > its 5-day average (bounced)
                      OR held 5+ trading days
                      OR down 8% or more from entry (stop-loss)

Risk limits
  - At most MAX_POSITIONS open at once, each about POSITION_PCT of equity
  - Kill switch: if equity falls KILL_SWITCH_PCT below its 1-year peak,
    the bot sells everything and stops buying.
  - Refuses to trade a live (real-money) account unless LIVE_TRADING=yes.
"""

import os
import sys
from datetime import datetime, timedelta, timezone

import requests

# ---------------- Settings (can be overridden with environment variables) ----
BASE_URL = os.environ.get("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
if BASE_URL.endswith("/v2"):
    BASE_URL = BASE_URL[:-3]
DATA_URL = "https://data.alpaca.markets"
DATA_FEED = os.environ.get("DATA_FEED", "iex")  # "iex" works on Alpaca's free plan

MAX_POSITIONS = int(os.environ.get("MAX_POSITIONS", "5"))
POSITION_PCT = float(os.environ.get("POSITION_PCT", "0.10"))      # 10% of equity per trade
STOP_LOSS_PCT = float(os.environ.get("STOP_LOSS_PCT", "0.08"))    # sell if down 8%
MAX_HOLD_DAYS = int(os.environ.get("MAX_HOLD_DAYS", "5"))
KILL_SWITCH_PCT = float(os.environ.get("KILL_SWITCH_PCT", "0.10"))  # stop at -10% from peak
RSI_BUY_BELOW = float(os.environ.get("RSI_BUY_BELOW", "10"))
DRY_RUN = os.environ.get("DRY_RUN", "no").lower() == "yes"

UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "JPM", "V",
    "MA", "UNH", "XOM", "JNJ", "PG", "HD", "COST", "ABBV", "MRK", "PEP",
    "KO", "WMT", "BAC", "CVX", "LLY", "ORCL", "CRM", "ADBE", "AMD", "NFLX",
    "CSCO", "QCOM", "TXN", "AMGN", "HON", "IBM", "CAT", "GE", "LOW", "MCD",
    "NKE", "DIS", "GS", "MS", "BLK", "AXP", "T", "VZ", "TMO", "LIN",
]

# ---------------- Indicators ------------------------------------------------


def sma(values, n):
    if len(values) < n:
        return None
    return sum(values[-n:]) / n


def rsi(values, n=2):
    """Wilder's RSI over the whole series; returns the latest value."""
    if len(values) < n + 1:
        return None
    gains, losses = [], []
    for prev, cur in zip(values[:-1], values[1:]):
        change = cur - prev
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:n]) / n
    avg_loss = sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        avg_gain = (avg_gain * (n - 1) + g) / n
        avg_loss = (avg_loss * (n - 1) + l) / n
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def buy_signal(closes):
    """Return the RSI value if this stock is a buy candidate, else None."""
    long_avg = sma(closes, 200)
    r = rsi(closes, 2)
    if long_avg is None or r is None:
        return None
    if closes[-1] > long_avg and r < RSI_BUY_BELOW:
        return r
    return None


def sell_reason(closes, entry_price, days_held):
    """Return a reason string if the position should be sold, else None."""
    last = closes[-1]
    if entry_price and last <= entry_price * (1 - STOP_LOSS_PCT):
        return f"stop-loss ({(last / entry_price - 1) * 100:.1f}%)"
    short_avg = sma(closes, 5)
    if short_avg is not None and last > short_avg:
        return "bounced above 5-day average"
    if days_held is not None and days_held >= MAX_HOLD_DAYS:
        return f"held {days_held} trading days"
    return None


# ---------------- Alpaca API helpers ----------------------------------------


def headers():
    key = os.environ.get("ALPACA_KEY_ID")
    secret = os.environ.get("ALPACA_SECRET_KEY")
    if not key or not secret:
        sys.exit("Missing ALPACA_KEY_ID or ALPACA_SECRET_KEY.")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def api(method, path, base=None, **kwargs):
    url = (base or BASE_URL) + path
    resp = requests.request(method, url, headers=headers(), timeout=30, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"{method} {path} failed: {resp.status_code} {resp.text}")
    return resp.json() if resp.text else None


def get_daily_closes(symbols):
    """Completed daily closes (oldest first) for each symbol, up to yesterday."""
    end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=420)
    closes = {s: [] for s in symbols}
    token = None
    while True:
        params = {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": start.isoformat().replace("+00:00", "Z"),
            "end": end.isoformat().replace("+00:00", "Z"),
            "limit": 10000,
            "adjustment": "all",
            "feed": DATA_FEED,
        }
        if token:
            params["page_token"] = token
        data = api("GET", "/v2/stocks/bars", base=DATA_URL, params=params)
        for sym, bars in (data.get("bars") or {}).items():
            closes.setdefault(sym, []).extend(b["c"] for b in bars)
        token = data.get("next_page_token")
        if not token:
            break
    return closes


def trading_days_since(date_str):
    """Approximate trading days between a fill time and today (weekdays only)."""
    if not date_str:
        return None
    start = datetime.fromisoformat(date_str.replace("Z", "+00:00")).date()
    today = datetime.now(timezone.utc).date()
    days, d = 0, start
    while d < today:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days += 1
    return days


def last_buy_times():
    """Most recent filled buy time per symbol."""
    orders = api("GET", "/v2/orders", params={"status": "closed", "limit": 500, "direction": "desc"})
    times = {}
    for o in orders:
        if o.get("side") == "buy" and o.get("filled_at") and o["symbol"] not in times:
            times[o["symbol"]] = o["filled_at"]
    return times


# ---------------- Main ------------------------------------------------------


def log(msg):
    print(f"[{datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}] {msg}", flush=True)


def main():
    account = api("GET", "/v2/account")
    is_paper = "paper" in BASE_URL
    if not is_paper and os.environ.get("LIVE_TRADING", "no").lower() != "yes":
        sys.exit("Refusing to trade a live account. Set LIVE_TRADING=yes if you really mean it.")
    log(f"Mode: {'PAPER' if is_paper else 'LIVE'}{' (dry run)' if DRY_RUN else ''}")

    clock = api("GET", "/v2/clock")
    if not clock.get("is_open"):
        log("Market is closed today. Nothing to do.")
        return

    if account.get("trading_blocked"):
        sys.exit("Account is blocked from trading.")

    equity = float(account["equity"])
    cash = float(account["cash"])
    log(f"Equity ${equity:,.2f} | Cash ${cash:,.2f}")

    # Kill switch: compare equity with its 1-year peak.
    history = api("GET", "/v2/account/portfolio/history", params={"period": "1A", "timeframe": "1D"})
    peak = max([e for e in (history.get("equity") or []) if e] + [equity])
    drawdown = 1 - equity / peak if peak else 0
    log(f"Peak equity ${peak:,.2f} | Drawdown {drawdown * 100:.1f}%")
    kill = drawdown >= KILL_SWITCH_PCT

    positions = api("GET", "/v2/positions")
    open_orders = api("GET", "/v2/orders", params={"status": "open"})
    pending = {o["symbol"] for o in open_orders}
    held = {p["symbol"]: p for p in positions}

    closes = get_daily_closes(sorted(set(UNIVERSE) | set(held)))
    buy_times = last_buy_times()

    # ---- Sells
    for sym, p in held.items():
        if sym in pending:
            continue
        reason = "kill switch triggered" if kill else sell_reason(
            closes.get(sym, []), float(p["avg_entry_price"]), trading_days_since(buy_times.get(sym))
        )
        if reason:
            log(f"SELL {sym} ({p['qty']} shares, P/L ${float(p['unrealized_pl']):,.2f}): {reason}")
            if not DRY_RUN:
                api("DELETE", f"/v2/positions/{sym}")
            pending.add(sym)

    if kill:
        log(f"KILL SWITCH: equity is {drawdown * 100:.1f}% below its peak. No new buys. "
            "Review the strategy before lowering KILL_SWITCH_PCT or resetting.")
        return

    # ---- Buys
    still_held = [s for s in held if s not in pending]
    slots = MAX_POSITIONS - len(still_held)
    if slots <= 0:
        log("Max positions held. No new buys.")
        return

    candidates = []
    for sym in UNIVERSE:
        if sym in held or sym in pending:
            continue
        r = buy_signal(closes.get(sym, []))
        if r is not None:
            candidates.append((r, sym))
    candidates.sort()  # most oversold first

    if not candidates:
        log("No buy signals today.")
        return

    for r, sym in candidates[:slots]:
        amount = round(min(equity * POSITION_PCT, cash * 0.95), 2)
        if amount < 1:
            log("Not enough cash for more buys.")
            break
        log(f"BUY {sym} ${amount:,.2f} (RSI2 {r:.1f}, last close {closes[sym][-1]:.2f})")
        if not DRY_RUN:
            api("POST", "/v2/orders", json={
                "symbol": sym, "notional": str(amount), "side": "buy",
                "type": "market", "time_in_force": "day",
            })
        cash -= amount

    log("Done.")


if __name__ == "__main__":
    main()
