"""
Build market_intelligence.db (SQLite) from two publicly published datasets.
No requests go to SEC endpoints; everything comes from the publishers' own copies.

Sources
  1. austin-starks/sec-ownership-disclosures — Parquet snapshot on Hugging Face
     (https://huggingface.co/datasets/austin-starks/sec-ownership-disclosures).
     Tables: insider_transactions, insider_filings, institutional_filings,
     institutional_holdings. Every file is checked against the sha256 in snapshot.json.
  2. LuxAlgo/market-trackers-data — JSON snapshots in the GitHub repo plus yearly
     archive assets on its GitHub releases (listed in archives.json).
     Tables: short volume (FINRA), congressional trades, insider transactions, 13F.

Rules
  - Rows are kept as published: original timestamps (availableAt, filedAt, retrievedAt,
    transaction dates) are stored verbatim, never recomputed.
  - Each row keeps a reference to its source (dataset, file, sha256 or release tag,
    and the publisher's own provenance/source URL where it has one).
  - Duplicates are removed on each publisher's natural key (e.g. accession + rowSk);
    amendments are separate filings, so they are kept as their own rows.
  - Missing values stay NULL. Nothing is filled in or estimated.
  - Only the stocks/ETFs the bot trades are kept (the full lake is ~140M rows).
"""

import gzip
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from swingbot import UNIVERSE as STOCKS  # noqa: E402

UNIVERSE = sorted(set(STOCKS) | {"SPY", "QQQ", "IWM"})
U = set(UNIVERSE)
FIRST_YEAR = int(os.environ.get("FIRST_YEAR", "2018"))
DB = os.environ.get("DB_PATH", "market_intelligence.db")
WORK = os.environ.get("WORK_DIR", "/tmp/intel")
LUX_DIR = os.environ.get("LUX_DIR", "/tmp/market-trackers-data")
HF = "https://huggingface.co/datasets/austin-starks/sec-ownership-disclosures/resolve/main"
LUX_RELEASES = "https://github.com/LuxAlgo/market-trackers-data/releases/download"
LOG = "results/intel_build_log.txt"
os.makedirs(WORK, exist_ok=True)
os.makedirs("results", exist_ok=True)


def log(msg):
    line = f"[{datetime.now(timezone.utc):%H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def mem():
    try:
        avail = int([l for l in open("/proc/meminfo") if l.startswith("MemAvailable")][0].split()[1]) // 1024
        st = os.statvfs(WORK)
        return f"free RAM {avail:,} MB, free disk {st.f_bavail * st.f_frsize // 2**20:,} MB"
    except Exception:  # noqa: BLE001
        return ""


def download(url, dest, sha256=None, tries=5):
    if os.path.exists(dest) and sha256 and file_sha(dest) == sha256:
        return dest
    for attempt in range(tries):
        try:
            with requests.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            if sha256 and file_sha(dest) != sha256:
                raise ValueError(f"sha256 mismatch for {url}")
            return dest
        except Exception as e:  # noqa: BLE001
            log(f"  download failed ({attempt + 1}/{tries}) {url}: {e}")
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"could not download {url}")


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def to_sql_value(v):
    if v is None:
        return None
    if isinstance(v, (datetime,)):
        return v.isoformat()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, bool):
        return int(v)
    return v


# ---------------- Schema -----------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  source_id INTEGER PRIMARY KEY, dataset TEXT, publisher TEXT, file TEXT, url TEXT,
  sha256 TEXT, release_tag TEXT, publisher_generated_at TEXT, retrieved_at TEXT, rows_loaded INTEGER
);

-- austin-starks/sec-ownership-disclosures (Forms 3/4/5)
CREATE TABLE IF NOT EXISTS insider_filings (
  accession TEXT, formType TEXT, filingDate TEXT, availableAt TEXT, availabilitySource TEXT,
  periodOfReport TEXT, dateOfOriginalSubmission TEXT, issuerCik TEXT, issuerName TEXT,
  issuerTicker TEXT, resolvedTicker TEXT, ownerCik TEXT, ownerName TEXT, isDirector INTEGER,
  isOfficer INTEGER, isTenPercentOwner INTEGER, isOther INTEGER, officerTitle TEXT,
  ownerRelationshipText TEXT, aff10b5One INTEGER, rawArchiveKey TEXT, isCeo INTEGER,
  ceoTitleRule TEXT, source_id INTEGER,
  PRIMARY KEY (accession, ownerCik)
);
CREATE TABLE IF NOT EXISTS insider_transactions (
  accession TEXT, rowKind TEXT, rowSk TEXT, formType TEXT, issuerCik TEXT, issuerTicker TEXT,
  resolvedTicker TEXT, availableAt TEXT, availabilitySource TEXT, securityTitle TEXT,
  transactionDate TEXT, deemedExecutionDate TEXT, transactionFormType TEXT, transactionCode TEXT,
  equitySwapInvolved INTEGER, acquiredDisposed TEXT, shares REAL, pricePerShare REAL,
  totalValue REAL, sharesOwnedFollowing REAL, directIndirect TEXT, natureOfOwnership TEXT,
  exercisePrice REAL, exerciseDate TEXT, expirationDate TEXT, underlyingTitle TEXT,
  underlyingShares REAL, rawArchiveKey TEXT, source_id INTEGER,
  PRIMARY KEY (accession, rowKind, rowSk)
);

-- austin-starks/sec-ownership-disclosures (13F)
CREATE TABLE IF NOT EXISTS institutional_filings (
  accession TEXT PRIMARY KEY, filingDate TEXT, availableAt TEXT, availabilitySource TEXT,
  submissionType TEXT, cik TEXT, managerName TEXT, periodOfReport TEXT,
  reportCalendarOrQuarter TEXT, isAmendment INTEGER, amendmentNo TEXT, amendmentType TEXT,
  dateReported TEXT, rawArchiveKey TEXT, source_id INTEGER
);
CREATE TABLE IF NOT EXISTS institutional_holdings (
  accession TEXT, infoTableSk TEXT, availableAt TEXT, availabilitySource TEXT, issuerName TEXT,
  titleOfClass TEXT, cusip TEXT, figi TEXT, value REAL, sharesAmount REAL, sharesType TEXT,
  putCall TEXT, discretion TEXT, otherManager TEXT, votingSole REAL, votingShared REAL,
  votingNone REAL, resolvedTicker TEXT, ticker_crosswalk TEXT, valueUnitSource TEXT,
  rawArchiveKey TEXT, source_id INTEGER,
  PRIMARY KEY (accession, infoTableSk)
);

-- LuxAlgo/market-trackers-data
CREATE TABLE IF NOT EXISTS short_volume (
  id TEXT PRIMARY KEY, date TEXT, ticker TEXT, market TEXT, shortVolume REAL,
  shortExemptVolume REAL, totalVolume REAL, shortRatio REAL,
  prov_source TEXT, prov_sourceUrl TEXT, prov_retrievedAt TEXT, prov_parser TEXT,
  prov_confidence REAL, prov_needsReview INTEGER, source_id INTEGER
);
CREATE TABLE IF NOT EXISTS congress_trades (
  id TEXT PRIMARY KEY, chamber TEXT, docId TEXT, rowIndex INTEGER, member_name TEXT,
  member_bioguideId TEXT, member_party TEXT, member_state TEXT, filedAt TEXT, transactedAt TEXT,
  ticker TEXT, assetDescription TEXT, assetType TEXT, side TEXT, amount_min REAL,
  amount_max REAL, amount_text TEXT, owner TEXT, prov_source TEXT, prov_sourceUrl TEXT,
  prov_retrievedAt TEXT, prov_parser TEXT, prov_confidence REAL, prov_needsReview INTEGER,
  source_id INTEGER
);
CREATE TABLE IF NOT EXISTS lux_insider_transactions (
  id TEXT PRIMARY KEY, accessionNumber TEXT, formType TEXT, ticker TEXT, issuerCik TEXT,
  issuerName TEXT, insider_name TEXT, insider_cik TEXT, insider_title TEXT,
  insider_isDirector INTEGER, insider_isOfficer INTEGER, insider_isTenPctOwner INTEGER,
  transactedAt TEXT, filedAt TEXT, code TEXT, acquiredDisposed TEXT, securityTitle TEXT,
  shares REAL, pricePerShare REAL, sharesOwnedAfter REAL, ownership TEXT, isDerivative INTEGER,
  prov_source TEXT, prov_sourceUrl TEXT, prov_retrievedAt TEXT, prov_parser TEXT,
  prov_confidence REAL, prov_needsReview INTEGER, source_id INTEGER
);
CREATE TABLE IF NOT EXISTS lux_thirteenf_holdings (
  id TEXT PRIMARY KEY, raw_json TEXT, ticker TEXT, filedAt TEXT, prov_sourceUrl TEXT,
  prov_retrievedAt TEXT, source_id INTEGER
);
"""


def add_source(con, **kw):
    kw.setdefault("retrieved_at", datetime.now(timezone.utc).isoformat())
    cols = ",".join(kw)
    cur = con.execute(f"INSERT INTO sources ({cols}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    return cur.lastrowid


def insert(con, table, cols, rows):
    if not rows:
        return 0
    q = f"INSERT OR IGNORE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
    before = con.total_changes
    con.executemany(q, rows)
    return con.total_changes - before


# ---------------- austin-starks ---------------------------------------------


def austin_snapshot():
    snap_path = download(f"{HF}/snapshot.json", f"{WORK}/snapshot.json")
    snap = json.load(open(snap_path))
    gen = snap.get("generatedAt") or snap.get("createdAt")
    log(f"austin-starks snapshot: dataset={snap.get('dataset')} generated={gen}")

    def files(table):
        t = snap["tables"][table]
        for m in t["manifests"]:
            if m["year"] >= FIRST_YEAR:
                for f in m["files"]:
                    yield m["year"], f
    return gen, files


def load_austin_insider(con):
    gen, files = austin_snapshot()
    # Insider tables: filter on resolvedTicker.
    for table, key_cols in (("insider_transactions", None), ("insider_filings", None)):
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})") if r[1] != "source_id"]
        for year, f in files(table):
            dest = download(f"{HF}/{f['publicPath']}", f"{WORK}/{table}-{year}.parquet", f["sha256"])
            sid = add_source(con, dataset=table, publisher="austin-starks/sec-ownership-disclosures",
                             file=f["publicPath"], url=f"{HF}/{f['publicPath']}", sha256=f["sha256"],
                             publisher_generated_at=gen)
            pf = pq.ParquetFile(dest)
            loaded = seen = 0
            for batch in pf.iter_batches(batch_size=200_000):
                seen += batch.num_rows
                mask = pc.is_in(batch.column("resolvedTicker"), value_set=pa.array(UNIVERSE))
                sub = batch.filter(pc.fill_null(mask, False)).to_pylist()
                rows = [[to_sql_value(r.get(c)) for c in cols] + [sid] for r in sub]
                loaded += insert(con, table, cols + ["source_id"], rows)
            con.execute("UPDATE sources SET rows_loaded=? WHERE source_id=?", (loaded, sid))
            con.commit()
            log(f"  {table} {year}: kept {loaded:,} of {seen:,} rows")
            os.remove(dest)



def load_austin_13f(con):
    gen, files = austin_snapshot()
    # 13F filings: keep all (small), needed for manager identity and period.
    cols = [r[1] for r in con.execute("PRAGMA table_info(institutional_filings)") if r[1] != "source_id"]
    for year, f in files("institutional_filings"):
        dest = download(f"{HF}/{f['publicPath']}", f"{WORK}/if-{year}.parquet", f["sha256"])
        sid = add_source(con, dataset="institutional_filings", publisher="austin-starks/sec-ownership-disclosures",
                         file=f["publicPath"], url=f"{HF}/{f['publicPath']}", sha256=f["sha256"],
                         publisher_generated_at=gen)
        rows = [[to_sql_value(r.get(c)) for c in cols] + [sid] for r in pq.read_table(dest).to_pylist()]
        n = insert(con, "institutional_filings", cols + ["source_id"], rows)
        con.execute("UPDATE sources SET rows_loaded=? WHERE source_id=?", (n, sid))
        con.commit()
        log(f"  institutional_filings {year}: {n:,} rows")

    # 13F holdings. resolvedTicker is not filled for every year, so learn a CUSIP -> ticker
    # crosswalk from rows that do carry a resolvedTicker, then match older rows by CUSIP.
    # The crosswalk column is stored separately; resolvedTicker stays as published.
    hold_files = list(files("institutional_holdings"))
    cusip_votes = {}
    for year, f in sorted(hold_files, reverse=True):
        dest = download(f"{HF}/{f['publicPath']}", f"{WORK}/ih-{year}.parquet", f["sha256"])
        n = 0
        for t in pq.ParquetFile(dest).iter_batches(batch_size=500_000, columns=["cusip", "resolvedTicker"]):
            t = t.filter(pc.fill_null(pc.is_in(t.column("resolvedTicker"), value_set=pa.array(UNIVERSE)), False))
            n += t.num_rows
            for c, tk in zip(t.column("cusip").to_pylist(), t.column("resolvedTicker").to_pylist()):
                cusip_votes.setdefault(c, {}).setdefault(tk, 0)
                cusip_votes[c][tk] += 1
        log(f"  13F crosswalk pass {year}: {n:,} rows with a universe resolvedTicker; {mem()}")
    crosswalk = {c: max(v, key=v.get) for c, v in cusip_votes.items() if c and c != "000000000"}
    log(f"  crosswalk: {len(crosswalk)} CUSIPs -> {len(set(crosswalk.values()))} tickers")
    con.execute("CREATE TABLE IF NOT EXISTS cusip_crosswalk (cusip TEXT PRIMARY KEY, ticker TEXT, votes INTEGER)")
    con.executemany("INSERT OR REPLACE INTO cusip_crosswalk VALUES (?,?,?)",
                    [(c, t, cusip_votes[c][t]) for c, t in crosswalk.items()])

    cols = [r[1] for r in con.execute("PRAGMA table_info(institutional_holdings)")
            if r[1] not in ("source_id", "ticker_crosswalk")]
    cusips = pa.array(sorted(crosswalk))
    for year, f in sorted(hold_files):
        dest = download(f"{HF}/{f['publicPath']}", f"{WORK}/ih-{year}.parquet", f["sha256"])
        sid = add_source(con, dataset="institutional_holdings", publisher="austin-starks/sec-ownership-disclosures",
                         file=f["publicPath"], url=f"{HF}/{f['publicPath']}", sha256=f["sha256"],
                         publisher_generated_at=gen)
        pf = pq.ParquetFile(dest)
        loaded = seen = 0
        for batch in pf.iter_batches(batch_size=200_000):
            seen += batch.num_rows
            m1 = pc.fill_null(pc.is_in(batch.column("resolvedTicker"), value_set=pa.array(UNIVERSE)), False)
            m2 = pc.fill_null(pc.is_in(batch.column("cusip"), value_set=cusips), False)
            sub = batch.filter(pc.or_(m1, m2)).to_pylist()
            rows = [[to_sql_value(r.get(c)) for c in cols] + [crosswalk.get(r.get("cusip")), sid] for r in sub]
            loaded += insert(con, "institutional_holdings", cols + ["ticker_crosswalk", "source_id"], rows)
        con.execute("UPDATE sources SET rows_loaded=? WHERE source_id=?", (loaded, sid))
        con.commit()
        log(f"  institutional_holdings {year}: kept {loaded:,} of {seen:,} rows; {mem()}")
        os.remove(dest)


# ---------------- LuxAlgo ----------------------------------------------------


def flat_prov(r):
    p = r.get("provenance") or {}
    return [p.get("source"), p.get("sourceUrl"), p.get("retrievedAt"), p.get("parser"),
            p.get("confidence"), int(bool(p.get("needsReview"))) if p.get("needsReview") is not None else None]


def lux_files(dataset_key, export_dir, archives):
    """Yield (label, path, release_tag) for every yearly archive asset plus the repo snapshot."""
    years = (archives["datasets"].get(dataset_key) or {}).get("years") or {}
    for y, meta in sorted(years.items()):
        if not meta or int(y) < FIRST_YEAR:
            continue
        url = f"{LUX_RELEASES}/{meta['tag']}/{meta['asset']}"
        dest = f"{WORK}/lux-{dataset_key}-{y}.json.gz"
        try:
            download(url, dest)
            yield f"{meta['tag']}/{meta['asset']}", dest, meta["tag"], url
        except RuntimeError as e:
            log(f"  {e}")
    snap = f"{LUX_DIR}/{export_dir}/snapshot.json.gz"
    if os.path.exists(snap):
        yield f"{export_dir}/snapshot.json.gz", snap, None, \
            f"https://github.com/LuxAlgo/market-trackers-data/blob/main/{export_dir}/snapshot.json.gz"


def load_lux(con):
    archives = json.load(open(f"{LUX_DIR}/archives.json"))
    manifest = json.load(open(f"{LUX_DIR}/manifest.json"))
    commit = os.popen(f"git -C {LUX_DIR} rev-parse HEAD").read().strip()
    gen = manifest.get("generatedAt")
    log(f"LuxAlgo repo commit {commit}, manifest generated {gen}")

    try:
        cw = dict(con.execute("SELECT cusip, ticker FROM cusip_crosswalk").fetchall())
    except sqlite3.Error:
        cw = {}

    def lux13f_ticker(r):
        return r.get("ticker") or cw.get(r.get("cusip"))

    specs = [
        ("short-volume", "short-volume/daily", "short_volume",
         lambda r: r.get("ticker") in U,
         lambda r: [r.get("id"), r.get("date"), r.get("ticker"), r.get("market"), r.get("shortVolume"),
                    r.get("shortExemptVolume"), r.get("totalVolume"), r.get("shortRatio"), *flat_prov(r)]),
        ("congress-trades", "congress/trades", "congress_trades",
         lambda r: True,
         lambda r: [r.get("id"), r.get("chamber"), r.get("docId"), r.get("rowIndex"),
                    (r.get("member") or {}).get("name"), (r.get("member") or {}).get("bioguideId"),
                    (r.get("member") or {}).get("party"), (r.get("member") or {}).get("state"),
                    r.get("filedAt"), r.get("transactedAt"), r.get("ticker"), r.get("assetDescription"),
                    r.get("assetType"), r.get("side"), (r.get("amountRange") or {}).get("min"),
                    (r.get("amountRange") or {}).get("max"), (r.get("amountRange") or {}).get("text"),
                    r.get("owner"), *flat_prov(r)]),
        ("insider-transactions", "insider/transactions", "lux_insider_transactions",
         lambda r: r.get("ticker") in U,
         lambda r: [r.get("id"), r.get("accessionNumber"), r.get("formType"), r.get("ticker"),
                    r.get("issuerCik"), r.get("issuerName"), (r.get("insider") or {}).get("name"),
                    (r.get("insider") or {}).get("cik"), (r.get("insider") or {}).get("title"),
                    (r.get("insider") or {}).get("isDirector"), (r.get("insider") or {}).get("isOfficer"),
                    (r.get("insider") or {}).get("isTenPctOwner"), r.get("transactedAt"), r.get("filedAt"),
                    r.get("code"), r.get("acquiredDisposed"), r.get("securityTitle"), r.get("shares"),
                    r.get("pricePerShare"), r.get("sharesOwnedAfter"), r.get("ownership"),
                    r.get("isDerivative"), *flat_prov(r)]),
        ("thirteenf-holdings", "thirteenf/holdings", "lux_thirteenf_holdings",
         lambda r: lux13f_ticker(r) in U,
         lambda r: [r.get("id"), json.dumps(r, sort_keys=True), lux13f_ticker(r),
                    r.get("filedAt"), (r.get("provenance") or {}).get("sourceUrl"),
                    (r.get("provenance") or {}).get("retrievedAt")]),
    ]
    for key, export_dir, table, keep, row in specs:
        cols = [c[1] for c in con.execute(f"PRAGMA table_info({table})")]
        for label, path, tag, url in lux_files(key, export_dir, archives):
            try:
                data = json.load(gzip.open(path))
            except Exception as e:  # noqa: BLE001
                log(f"  {table}: could not read {label}: {e}")
                continue
            rows = data if isinstance(data, list) else data.get("rows", [])
            sid = add_source(con, dataset=table, publisher="LuxAlgo/market-trackers-data", file=label, url=url,
                             sha256=file_sha(path), release_tag=tag or f"commit {commit}",
                             publisher_generated_at=gen)
            vals = [row(r) + [sid] for r in rows if keep(r)]
            n = insert(con, table, cols, vals)
            con.execute("UPDATE sources SET rows_loaded=? WHERE source_id=?", (n, sid))
            con.commit()
            log(f"  {table} {label}: {n:,} new rows (of {len(rows):,}; duplicates skipped)")
            if path.startswith(WORK):
                os.remove(path)


def finish(con):
    log("Indexing...")
    con.executescript("""
      CREATE INDEX IF NOT EXISTS ix_it_tk ON insider_transactions(resolvedTicker, availableAt);
      CREATE INDEX IF NOT EXISTS ix_if_tk ON insider_filings(resolvedTicker, availableAt);
      CREATE INDEX IF NOT EXISTS ix_ih_tk ON institutional_holdings(ticker_crosswalk, availableAt);
      CREATE INDEX IF NOT EXISTS ix_ih_acc ON institutional_holdings(accession);
      CREATE INDEX IF NOT EXISTS ix_sv ON short_volume(ticker, date);
      CREATE INDEX IF NOT EXISTS ix_ct ON congress_trades(ticker, filedAt);
    """)
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        log(f"  {t}: {con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:,} rows")
    con.commit()
    con.execute("VACUUM")


def main():
    part = sys.argv[1] if len(sys.argv) > 1 else "all"
    global LOG
    LOG = f"results/intel_build_log_{part}.txt"
    open(LOG, "w").close()
    log(f"part={part}; {mem()}")
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    steps = {"insider": load_austin_insider, "13f": load_austin_13f, "lux": load_lux, "finish": finish}
    todo = list(steps) if part == "all" else [part]
    for name in todo:
        log(f"=== {name} ===")
        try:
            steps[name](con)
        except Exception:
            import traceback
            log(f"{name} FAILED:\n{traceback.format_exc()}")
            con.commit()
            con.close()
            sys.exit(1)
    con.commit()
    con.close()
    log(f"Done. {DB} is {os.path.getsize(DB) / 1e6:,.0f} MB; {mem()}")


if __name__ == "__main__":
    main()
