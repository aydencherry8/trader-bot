"""
Momentum swing trader for Alpaca (paper trading by default).

Chosen from research on 2019-2026 data (see results/research.md). Each stock gets a
score from three signals, ranked against the other stocks:
  - 12-month momentum (return from 12 months ago to 1 month ago): winners keep winning
  - Trend: how far the price is above its 200-day average
  - 5-day dip: stocks that fell over the last week tend to bounce

Once a week (first trading day of the week), it holds the TOP_N highest-scoring stocks
in equal amounts: sells anything that dropped out of the top list, buys new entries.
It runs every weekday shortly after the open, but only trades on rebalance days, or to
go to cash if the kill switch trips.

Safety: if equity falls KILL_SWITCH_PCT below its 1-year peak it sells everything and
stops buying. Refuses a live (real-money) account unless LIVE_TRADING=yes.
"""

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")
BASE_URL = os.environ.get("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
if BASE_URL.endswith("/v2"):
    BASE_URL = BASE_URL[:-3]
DATA_URL = "https://data.alpaca.markets"
DATA_FEED = os.environ.get("DATA_FEED", "sip")

TOP_N = int(os.environ.get("TOP_N", "10"))
INVESTED = float(os.environ.get("INVESTED", "0.98"))           # share of equity to invest
KILL_SWITCH_PCT = float(os.environ.get("KILL_SWITCH_PCT", "0.25"))
FORCE_REBALANCE = os.environ.get("FORCE_REBALANCE", "no").lower() == "yes"
DRY_RUN = os.environ.get("DRY_RUN", "no").lower() == "yes"
TAG = "swing-"  # client_order_id prefix, so it can tell its own orders apart

UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "JPM", "V",
    "MA", "UNH", "XOM", "JNJ", "PG", "HD", "COST", "ABBV", "MRK", "PEP",
    "KO", "WMT", "BAC", "CVX", "LLY", "ORCL", "CRM", "ADBE", "AMD", "NFLX",
    "CSCO", "QCOM", "TXN", "AMGN", "HON", "IBM", "CAT", "GE", "LOW", "MCD",
    "NKE", "DIS", "GS", "MS", "BLK", "AXP", "T", "VZ", "TMO", "LIN",
    "INTC", "MU", "PLTR", "UBER", "COIN", "SHOP", "PYPL", "ARM", "MRVL", "SMCI",
    "MSTR", "INTU", "NOW", "ISRG", "BKNG", "SBUX", "GILD", "MDT", "ADP", "DE",
    "LMT", "RTX", "BA", "UPS", "PFE", "BMY", "CVS", "CI", "ELV", "SCHW",
    "C", "WFC", "SPGI", "PGR", "CB", "PLD", "AMT", "EQIX", "NEE", "DUK",
    "SO", "COP", "SLB", "EOG", "PANW", "CRWD", "SNOW", "DDOG", "ABNB", "LRCX",
    "AMAT", "KLAC", "ADI", "MDLZ", "CL", "MO", "PM", "TGT", "F", "GM",
]

# ---------------- Scoring (pure functions) ----------------------------------


def zscores(values):
    """{sym: value} -> {sym: z-score clipped to +-3}."""
    xs = list(values.values())
    if len(xs) < 2:
        return {k: 0.0 for k in values}
    mean = sum(xs) / len(xs)
    sd = (sum((x - mean) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5 or 1.0
    return {k: max(-3.0, min(3.0, (v - mean) / sd)) for k, v in values.items()}


def score_stocks(closes):
    """closes: {sym: [daily closes, oldest first]} -> {sym: score}. Needs 253+ days."""
    mom, trend, dip = {}, {}, {}
    for sym, c in closes.items():
        if len(c) < 253 or c[-253] <= 0:
            continue
        mom[sym] = c[-22] / c[-253] - 1
        trend[sym] = c[-1] / (sum(c[-200:]) / 200) - 1
        dip[sym] = -(c[-1] / c[-6] - 1)
    zm, zt, zd = zscores(mom), zscores(trend), zscores(dip)
    return {s: zm[s] + zt[s] + zd[s] for s in mom}


# ---------------- Alpaca helpers --------------------------------------------


def headers():
    key, secret = os.environ.get("ALPACA_KEY_ID"), os.environ.get("ALPACA_SECRET_KEY")
    if not key or not secret:
        sys.exit("Missing ALPACA_KEY_ID or ALPACA_SECRET_KEY.")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def api(method, path, base=None, **kw):
    r = requests.request(method, (base or BASE_URL) + path, headers=headers(), timeout=30, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"{method} {path} failed: {r.status_code} {r.text}")
    return r.json() if r.text else None


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def daily_closes(symbols, end):
    start = end - timedelta(days=420)
    closes = {s: [] for s in symbols}
    for i in range(0, len(symbols), 50):
        chunk, token = symbols[i:i + 50], None
        while True:
            params = {"symbols": ",".join(chunk), "timeframe": "1Day", "start": iso(start), "end": iso(end),
                      "limit": 10000, "adjustment": "all", "feed": DATA_FEED}
            if token:
                params["page_token"] = token
            data = api("GET", "/v2/stocks/bars", base=DATA_URL, params=params)
            for sym, bars in (data.get("bars") or {}).items():
                closes[sym].extend(b["c"] for b in bars)
            token = data.get("next_page_token")
            if not token:
                break
    return closes


def log(msg):
    print(f"[{datetime.now(ET):%Y-%m-%d %H:%M ET}] {msg}", flush=True)


def order(sym, side, **amount):
    tag = f"{TAG}{sym}-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    if not DRY_RUN:
        api("POST", "/v2/orders", json={"symbol": sym, "side": side, "type": "market",
                                        "time_in_force": "day", "client_order_id": tag, **amount})


# ---------------- Main ------------------------------------------------------


def main():
    is_paper = "paper" in BASE_URL
    if not is_paper and os.environ.get("LIVE_TRADING", "no").lower() != "yes":
        sys.exit("Refusing to trade a live account. Set LIVE_TRADING=yes if you really mean it.")

    if not api("GET", "/v2/clock").get("is_open"):
        log("Market is closed. Nothing to do.")
        return

    account = api("GET", "/v2/account")
    equity = float(account["equity"])
    log(f"{'PAPER' if is_paper else 'LIVE'}{' (dry run)' if DRY_RUN else ''} | Equity ${equity:,.2f}")

    positions = {p["symbol"]: p for p in api("GET", "/v2/positions")}
    for s, p in sorted(positions.items()):
        log(f"  Holding {s}: {p['qty']} sh, ${float(p['market_value']):,.0f}, "
            f"P/L ${float(p['unrealized_pl']):+,.2f} ({float(p['unrealized_plpc']) * 100:+.1f}%)")

    # Kill switch.
    hist = api("GET", "/v2/account/portfolio/history", params={"period": "1A", "timeframe": "1D"})
    peak = max([e for e in (hist.get("equity") or []) if e] + [equity])
    dd = 1 - equity / peak
    log(f"Peak ${peak:,.2f} | Drawdown {dd * 100:.1f}%")
    if dd >= KILL_SWITCH_PCT:
        if positions:
            log("KILL SWITCH: selling everything.")
            if not DRY_RUN:
                api("DELETE", "/v2/positions", params={"cancel_orders": "true"})
        log("Kill switch active. No buying until you review it.")
        return

    # Rebalance on the first trading day of each week (or on the very first run).
    now = datetime.now(ET)
    week_start = (now - timedelta(days=now.weekday())).date()
    cal = api("GET", "/v2/calendar", params={"start": week_start.isoformat(), "end": now.date().isoformat()})
    first_day_of_week = bool(cal) and cal[0]["date"] == now.date().isoformat()
    recent = api("GET", "/v2/orders", params={"status": "all", "limit": 500,
                                              "after": iso(now - timedelta(days=10))})
    never_ran = not any((o.get("client_order_id") or "").startswith(TAG) for o in recent)
    if not (first_day_of_week or never_ran or FORCE_REBALANCE):
        log("Not a rebalance day (first trading day of the week). Holding.")
        return

    today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    scores = score_stocks(daily_closes(UNIVERSE, today_midnight))
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    target = [s for s, _ in ranked[:TOP_N]]
    log("Top picks: " + ", ".join(f"{s} ({v:+.2f})" for s, v in ranked[:TOP_N]))

    # Cancel leftover open orders from older bots (e.g. the day trader's stop/target orders).
    for o in api("GET", "/v2/orders", params={"status": "open", "limit": 500}):
        if not (o.get("client_order_id") or "").startswith(TAG):
            log(f"Cancel old order: {o['side']} {o['symbol']} ({o.get('order_class') or o['type']})")
            if not DRY_RUN:
                api("DELETE", f"/v2/orders/{o['id']}")

    # Sell what's no longer wanted (including anything left from older bots).
    sold = False
    for s, p in positions.items():
        if s not in target:
            qty = abs(float(p["qty"]))
            side = "sell" if p["side"] == "long" else "buy"
            log(f"{'SELL' if side == 'sell' else 'COVER'} {s}: not in the top {TOP_N}")
            order(s, side, qty=f"{qty:g}")
            sold = True

    # Let the sells fill before buying, so the cash is available.
    if sold and not DRY_RUN:
        for _ in range(30):
            time.sleep(2)
            pending = [o for o in api("GET", "/v2/orders", params={"status": "open", "limit": 500})
                       if (o.get("client_order_id") or "").startswith(TAG)]
            if not pending:
                break
        account = api("GET", "/v2/account")
        equity = float(account["equity"])
        positions = {p["symbol"]: p for p in api("GET", "/v2/positions")}

    # Buy new picks; top up existing ones that are well under their share.
    slot = equity * INVESTED / TOP_N
    for s in target:
        have = float(positions[s]["market_value"]) if s in positions else 0.0
        need = slot - have
        if need > slot * 0.25:
            log(f"BUY {s}: ${need:,.0f}")
            order(s, "buy", notional=f"{need:.2f}")
        elif have > slot * 1.5:
            trim = have - slot
            log(f"TRIM {s}: ${trim:,.0f} (grew well past its share)")
            order(s, "sell", notional=f"{trim:.2f}")
        else:
            log(f"KEEP {s}")
    log("Rebalance done.")


if __name__ == "__main__":
    main()
