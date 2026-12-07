"""
Quick look-ups in market_intelligence.db.

  python intel/analyze.py insider NVDA          # open-market insider buys/sales, newest first
  python intel/analyze.py holders NVDA          # 13F holders per quarter, by filing availability
  python intel/analyze.py shorts NVDA           # FINRA daily short-volume ratio
  python intel/analyze.py congress NVDA         # congressional trades
  python intel/analyze.py sources               # where every table came from

Get the database from the repo's "market-intelligence-db" release
(market_intelligence.db.gz; gunzip it) or rebuild it with Actions -> Build market intelligence DB.
"""

import os
import sqlite3
import sys

DB = os.environ.get("DB_PATH", "market_intelligence.db")

QUERIES = {
    "insider": """
        SELECT date(t.availableAt, '-5 hours') AS public_date_ny, t.transactionDate, f.ownerName, f.officerTitle,
               t.transactionCode AS code, t.shares, t.pricePerShare, t.totalValue,
               f.aff10b5One AS plan_10b5_1, t.accession, s.file AS source_file
        FROM insider_transactions t
        LEFT JOIN insider_filings f ON f.accession = t.accession
        LEFT JOIN sources s ON s.source_id = t.source_id
        WHERE t.resolvedTicker = ? AND t.transactionCode IN ('P','S') AND t.formType = '4'
        GROUP BY t.accession, t.rowKind, t.rowSk
        ORDER BY t.availableAt DESC LIMIT 40""",
    "holders": """
        SELECT f.periodOfReport AS quarter, COUNT(DISTINCT f.cik) AS managers,
               ROUND(SUM(h.value) / 1e9, 2) AS value_billions, MIN(date(f.availableAt, '-5 hours')) AS first_public,
               MAX(date(f.availableAt, '-5 hours')) AS last_public
        FROM institutional_holdings h
        JOIN institutional_filings f ON f.accession = h.accession
        WHERE COALESCE(h.ticker_crosswalk, h.resolvedTicker) = ? AND h.putCall IS NULL
          AND f.submissionType = '13F-HR' AND COALESCE(f.isAmendment, 0) = 0
        GROUP BY f.periodOfReport ORDER BY f.periodOfReport DESC LIMIT 16""",
    "shorts": """
        SELECT date, ROUND(shortRatio, 3) AS short_ratio, shortVolume, totalVolume, prov_sourceUrl
        FROM short_volume WHERE ticker = ? ORDER BY date DESC LIMIT 30""",
    "congress": """
        SELECT filedAt, transactedAt, member_name, member_party, side, amount_text, prov_sourceUrl
        FROM congress_trades WHERE ticker = ? ORDER BY filedAt DESC LIMIT 30""",
    "sources": """
        SELECT dataset, publisher, file, sha256, release_tag, publisher_generated_at, rows_loaded
        FROM sources ORDER BY source_id""",
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in QUERIES:
        sys.exit(__doc__)
    if not os.path.exists(DB):
        sys.exit(f"{DB} not found. " + __doc__)
    con = sqlite3.connect(DB)
    args = [sys.argv[2].upper()] if sys.argv[1] != "sources" else []
    cur = con.execute(QUERIES[sys.argv[1]], args)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    widths = [max(len(str(c)), *(len(str(r[i])) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]
    print("  ".join(str(c).ljust(w) for c, w in zip(cols, widths)))
    for r in rows:
        print("  ".join(str(v).ljust(w) for v, w in zip(r, widths)))


if __name__ == "__main__":
    main()
