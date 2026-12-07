"""
Download research data for ~100 large US stocks and save it to data/ (gzipped CSV).

  data/prices.csv.gz    daily open/high/low/close/volume since 2019 (Alpaca, split/dividend adjusted)
  data/news.csv.gz      news headline counts per stock per day, split into pre-market,
                        market-hours and after-hours (Alpaca / Benzinga news feed)
  data/sec_facts.csv.gz revenue, net income and EPS from SEC filings, with the date each was filed
  data/filings.csv.gz   SEC filing dates: earnings releases (8-K item 2.02), 10-Q, 10-K,
                        and insider trade reports (Form 4)

Runs in GitHub Actions (workflow "Download data"); the files are committed to the repo.
"""

import csv
import gzip
import os
import sys
import time as _time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")
DATA_URL = "https://data.alpaca.markets"
PRICE_START = os.environ.get("PRICE_START", "2019-01-01")
NEWS_START = os.environ.get("NEWS_START", "2022-01-01")
SEC_UA = {"User-Agent": "trader-bot research aydencherry8@users.noreply.github.com"}

UNIVERSE = [
    "SPY", "QQQ", "IWM",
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
ETFS = {"SPY", "QQQ", "IWM"}

session = requests.Session()


LOG_PATH = "results/fetch_log.txt"


def log(msg):
    line = f"[{datetime.now(timezone.utc):%H:%M:%S}] {msg}"
    print(line, flush=True)
    os.makedirs("results", exist_ok=True)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")


def get(url, params=None, headers=None, tries=6):
    for attempt in range(tries):
        r = session.get(url, params=params, headers=headers, timeout=60)
        if r.status_code == 429 or r.status_code >= 500:
            wait = 5 * (attempt + 1)
            log(f"  {r.status_code} from {url.split('?')[0]}, retrying in {wait}s")
            _time.sleep(wait)
            continue
        return r
    return r


def alpaca_headers():
    key, secret = os.environ.get("ALPACA_KEY_ID"), os.environ.get("ALPACA_SECRET_KEY")
    if not key or not secret:
        sys.exit("Missing ALPACA_KEY_ID or ALPACA_SECRET_KEY.")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def write_csv(path, header, rows):
    os.makedirs("data", exist_ok=True)
    with gzip.open(path, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    log(f"Wrote {len(rows):,} rows to {path}")


# ---------------- Prices -----------------------------------------------------


UNIVERSE_RETRY = []


def fetch_prices():
    end = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    used_feed = "iex"
    for feed in ("sip", "iex"):
        UNIVERSE_RETRY.clear()
        rows = []
        ok = True
        for i in range(0, len(UNIVERSE), 25):
            chunk = UNIVERSE[i:i + 25]
            token = None
            while True:
                params = {"symbols": ",".join(chunk), "timeframe": "1Day", "start": PRICE_START,
                          "end": end, "limit": 10000, "adjustment": "all", "feed": feed}
                if token:
                    params["page_token"] = token
                r = get(DATA_URL + "/v2/stocks/bars", params, alpaca_headers())
                if r.status_code == 403 and feed == "sip":
                    log("SIP feed not allowed on this plan, falling back to IEX")
                    ok = False
                    break
                if r.status_code >= 400:
                    log(f"  prices {feed} {chunk[0]}..: {r.status_code} {r.text[:300]}")
                    if len(chunk) > 1:
                        UNIVERSE_RETRY.extend(chunk)
                    break
                data = r.json()
                for sym, bars in (data.get("bars") or {}).items():
                    for b in bars:
                        day = datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(ET).date()
                        rows.append([day.isoformat(), sym, b["o"], b["h"], b["l"], b["c"], b["v"]])
                token = data.get("next_page_token")
                if not token:
                    break
            if not ok:
                break
        if ok:
            log(f"Prices from {feed.upper()} feed")
            used_feed = feed
            break
    if UNIVERSE_RETRY:
        log(f"Retrying {len(UNIVERSE_RETRY)} symbols one at a time")
        have = {r[1] for r in rows}
        for sym in UNIVERSE_RETRY:
            if sym in have:
                continue
            token = None
            while True:
                params = {"symbols": sym, "timeframe": "1Day", "start": PRICE_START, "end": end,
                          "limit": 10000, "adjustment": "all", "feed": used_feed}
                if token:
                    params["page_token"] = token
                r = get(DATA_URL + "/v2/stocks/bars", params, alpaca_headers())
                if r.status_code >= 400:
                    log(f"  {sym}: {r.status_code} {r.text[:200]}")
                    break
                data = r.json()
                for b in (data.get("bars") or {}).get(sym, []):
                    day = datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(ET).date()
                    rows.append([day.isoformat(), sym, b["o"], b["h"], b["l"], b["c"], b["v"]])
                token = data.get("next_page_token")
                if not token:
                    break
    rows.sort(key=lambda r: (r[1], r[0]))
    write_csv("data/prices.csv.gz", ["date", "symbol", "open", "high", "low", "close", "volume"], rows)


# ---------------- News -------------------------------------------------------


def fetch_news():
    counts = {}
    wanted = set(UNIVERSE)
    start = datetime.fromisoformat(NEWS_START).replace(tzinfo=timezone.utc)
    end = datetime.now(timezone.utc)
    pages = 0
    # Walk month by month so one failure doesn't lose everything.
    cur = start
    while cur < end:
        nxt = min(cur + timedelta(days=31), end)
        token = None
        while True:
            params = {"symbols": ",".join(UNIVERSE), "start": cur.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "end": nxt.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 50, "sort": "asc",
                      "include_content": "false"}
            if token:
                params["page_token"] = token
            r = get(DATA_URL + "/v1beta1/news", params, alpaca_headers())
            if r.status_code >= 400:
                log(f"  news request failed {r.status_code}: {r.text[:200]}")
                break
            data = r.json()
            pages += 1
            for a in data.get("news", []):
                t = datetime.fromisoformat(a["created_at"].replace("Z", "+00:00")).astimezone(ET)
                hm = t.hour * 60 + t.minute
                bucket = 0 if hm < 570 else (1 if hm < 960 else 2)  # pre / market / after
                for sym in a.get("symbols", []):
                    if sym in wanted:
                        c = counts.setdefault((t.date().isoformat(), sym), [0, 0, 0])
                        c[bucket] += 1
            token = data.get("next_page_token")
            if not token:
                break
            _time.sleep(0.25)  # stay under 200 requests/minute
        log(f"  news through {nxt:%Y-%m-%d} ({pages} pages, {len(counts):,} stock-days)")
        cur = nxt
    rows = [[d, s, *c] for (d, s), c in sorted(counts.items())]
    write_csv("data/news.csv.gz", ["date", "symbol", "pre", "market", "after"], rows)


# ---------------- SEC --------------------------------------------------------

FACT_TAGS = {
    "Revenues": "revenue",
    "RevenueFromContractWithCustomerExcludingAssessedTax": "revenue",
    "SalesRevenueNet": "revenue",
    "NetIncomeLoss": "net_income",
    "EarningsPerShareDiluted": "eps",
}


def fetch_sec():
    r = get("https://www.sec.gov/files/company_tickers.json", headers=SEC_UA)
    r.raise_for_status()
    cik = {v["ticker"].upper(): int(v["cik_str"]) for v in r.json().values()}
    fact_rows, filing_rows = [], []
    for sym in UNIVERSE:
        if sym in ETFS or sym not in cik:
            continue
        c = f"{cik[sym]:010d}"
        # Financial facts
        r = get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c}.json", headers=SEC_UA)
        if r.ok:
            gaap = r.json().get("facts", {}).get("us-gaap", {})
            for tag, name in FACT_TAGS.items():
                for unit, items in gaap.get(tag, {}).get("units", {}).items():
                    for it in items:
                        if it.get("form") not in ("10-Q", "10-K") or not it.get("start"):
                            continue
                        fact_rows.append([sym, name, tag, it["start"], it["end"], it["val"],
                                          it["form"], it["filed"]])
        else:
            log(f"  {sym}: companyfacts {r.status_code}")
        _time.sleep(0.15)
        # Filing dates
        r = get(f"https://data.sec.gov/submissions/CIK{c}.json", headers=SEC_UA)
        if r.ok:
            rec = r.json().get("filings", {}).get("recent", {})
            for form, fdate, acc, items in zip(rec.get("form", []), rec.get("filingDate", []),
                                               rec.get("acceptanceDateTime", []), rec.get("items", [])):
                if form == "8-K" and "2.02" in (items or ""):
                    form = "8-K-earnings"
                elif form not in ("10-Q", "10-K", "4"):
                    continue
                filing_rows.append([sym, form, fdate, acc])
        else:
            log(f"  {sym}: submissions {r.status_code}")
        _time.sleep(0.15)
    log(f"SEC data for {len({r[0] for r in fact_rows})} companies")
    write_csv("data/sec_facts.csv.gz", ["symbol", "item", "tag", "start", "end", "value", "form", "filed"],
              fact_rows)
    write_csv("data/filings.csv.gz", ["symbol", "form", "filing_date", "accepted"], filing_rows)


if __name__ == "__main__":
    import traceback
    if os.path.exists(LOG_PATH):
        os.remove(LOG_PATH)
    which = sys.argv[1:] or ["prices", "sec", "news"]
    for name, fn in (("prices", fetch_prices), ("sec", fetch_sec), ("news", fetch_news)):
        if name in which:
            log(f"=== {name} ===")
            try:
                fn()
            except Exception:
                log(f"{name} FAILED:\n{traceback.format_exc()}")
    log("All done.")
