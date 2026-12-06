"""SQLite storage shared by the poller (writes) and the website API (reads).

One file, data/arbcheck.db, holds what the website needs:
  latest_books   the newest order book for every pair, exchange, and side
  opportunities  every gap the logger has seen, open or finished
  feed_status    whether each WebSocket book is live, resyncing, or disconnected
  price_points   each book's best ask over time, for the price chart on the pair page

Raw API responses stay as files in data/raw. They don't go in here.

Load gaps from data you saved before the database existed:

    python -m poller.db --backfill --fee-config fees.json


    python -m poller.db --backfill-prices
"""

import argparse
import json
import logging
import os
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH = Path(os.environ.get("ARBCHECK_DB", "data/arbcheck.db"))
PRICE_HEARTBEAT_SECONDS = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS latest_books (
    pair_id    TEXT NOT NULL,
    exchange   TEXT NOT NULL,
    outcome    TEXT NOT NULL,
    market     TEXT,
    asks       TEXT NOT NULL,   -- JSON list of [price, size], best price first
    fetched_at TEXT NOT NULL,   -- UTC, ISO format; last time the book was known to be current
    source     TEXT,            -- rest or websocket
    updated_at TEXT,            -- last time the book changed, UTC (WebSocket only)
    quote_at   TEXT,            -- last update to the quoted side, UTC
    PRIMARY KEY (pair_id, exchange, outcome)
);

CREATE TABLE IF NOT EXISTS opportunities (
    id           TEXT PRIMARY KEY,  -- pair_id|direction|opened_at
    pair_id      TEXT NOT NULL,
    direction    TEXT NOT NULL,
    opened_at    TEXT NOT NULL,
    last_seen_at TEXT,
    closed_at    TEXT,
    end_reason   TEXT NOT NULL,     -- open, gap_closed, stale, still_open
    result       TEXT NOT NULL,     -- tradable, below_minimum, fees_wiped_it_out
    data         TEXT NOT NULL      -- the full log entry as JSON
);

CREATE INDEX IF NOT EXISTS opportunities_by_time ON opportunities (opened_at);

CREATE TABLE IF NOT EXISTS feed_status (
    exchange   TEXT NOT NULL,
    pair_id    TEXT NOT NULL,
    outcome    TEXT NOT NULL,
    market     TEXT,
    state      TEXT NOT NULL,   -- live, resyncing, disconnected
    updated_at TEXT,            -- last change applied to this book, UTC
    last_heard TEXT,            -- last message of any kind on this feed, UTC
    checked_at TEXT NOT NULL,   -- when the WebSocket runner wrote this row, UTC
    PRIMARY KEY (exchange, pair_id, outcome)
);

CREATE TABLE IF NOT EXISTS price_points (
    pair_id  TEXT NOT NULL,
    exchange TEXT NOT NULL,
    outcome  TEXT NOT NULL,
    at       TEXT NOT NULL,   -- the book's fetched_at, UTC
    best_ask TEXT,            -- best ask in dollars, NULL when the book had no asks
    PRIMARY KEY (pair_id, exchange, outcome, at)
);

CREATE INDEX IF NOT EXISTS price_points_by_pair_time ON price_points (pair_id, at);
"""


def connect(path=None) -> sqlite3.Connection:
    """Open the database, creating it and its tables if needed.

    WAL mode lets the API read while the poller writes.
    """
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=10000")
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    _add_missing_columns(con)
    return con


def _add_missing_columns(con: sqlite3.Connection) -> None:
    columns = {"quote_at", "source", "updated_at"}
    existing = {row["name"] for row in con.execute("PRAGMA table_info(latest_books)")}
    if columns <= existing:
        return
    with con:
        con.execute("BEGIN IMMEDIATE")
        existing = {row["name"] for row in con.execute("PRAGMA table_info(latest_books)")}
        for name in sorted(columns - existing):
            con.execute(f"ALTER TABLE latest_books ADD COLUMN {name} TEXT")


def opportunity_id(entry: dict) -> str:
    return f'{entry["pair_id"]}|{entry["direction"]}|{entry["opened_at"]}'


def save_books(con: sqlite3.Connection, books) -> None:
    """Keep the newest book for each pair, exchange, and side."""
    rows = [
        (b.pair_id, b.exchange, b.outcome, b.market,
         json.dumps([[str(level.price), str(level.size)] for level in b.asks]),
         b.fetched_at, b.quote_at, b.source, b.updated_at)
        for b in books
    ]
    con.executemany(
        """
        INSERT INTO latest_books (pair_id, exchange, outcome, market, asks, fetched_at, quote_at, source, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (pair_id, exchange, outcome) DO UPDATE SET
            market = excluded.market,
            asks = excluded.asks,
            fetched_at = excluded.fetched_at,
            quote_at = excluded.quote_at,
            source = excluded.source,
            updated_at = excluded.updated_at
        WHERE excluded.fetched_at >= latest_books.fetched_at
        """,
        rows,
    )


def _seconds_between(earlier: str, later: str) -> float:
    from datetime import datetime

    def parse(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (parse(later) - parse(earlier)).total_seconds()


def save_prices(con: sqlite3.Connection, books, last: dict | None = None) -> int:
    added = 0
    for b in books:
        key = (b.pair_id, b.exchange, b.outcome)
        ask = str(b.asks[0].price) if b.asks else None
        previous = last.get(key) if last is not None else None
        if previous is None:
            row = con.execute(
                "SELECT at, best_ask FROM price_points WHERE pair_id = ? AND exchange = ? AND outcome = ? "
                "AND at <= ? ORDER BY at DESC LIMIT 1", (*key, b.fetched_at)).fetchone()
            previous = (row["at"], row["best_ask"]) if row else None
        if previous is not None:
            seconds = _seconds_between(previous[0], b.fetched_at)
            if seconds <= 0 or (previous[1] == ask and seconds < PRICE_HEARTBEAT_SECONDS):
                continue
        con.execute("INSERT OR IGNORE INTO price_points (pair_id, exchange, outcome, at, best_ask) "
                    "VALUES (?, ?, ?, ?, ?)", (*key, b.fetched_at, ask))
        if last is not None:
            last[key] = (b.fetched_at, ask)
        added += 1
    return added


def save_opportunities(con: sqlite3.Connection, entries, overwrite: bool = True) -> None:
    """Insert or update opportunity entries. With overwrite=False, existing rows are kept."""
    rows = [
        (opportunity_id(e), e["pair_id"], e["direction"], e["opened_at"], e.get("last_seen_at"),
         e.get("closed_at"), e["end_reason"], e["result"], json.dumps(e, sort_keys=True))
        for e in entries
    ]
    if overwrite:
        sql = """
            INSERT INTO opportunities
                (id, pair_id, direction, opened_at, last_seen_at, closed_at, end_reason, result, data)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                last_seen_at = excluded.last_seen_at,
                closed_at = excluded.closed_at,
                end_reason = excluded.end_reason,
                result = excluded.result,
                data = excluded.data
        """
    else:
        sql = """
            INSERT OR IGNORE INTO opportunities
                (id, pair_id, direction, opened_at, last_seen_at, closed_at, end_reason, result, data)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
    con.executemany(sql, rows)


def mark_open_as_stale(con: sqlite3.Connection) -> int:
    """Gaps left 'open' by a poller that stopped without saying so can't be trusted. Call at startup."""
    rows = con.execute("SELECT id, data FROM opportunities WHERE end_reason = 'open'").fetchall()
    for row in rows:
        data = json.loads(row["data"])
        data["end_reason"] = "stale"
        con.execute("UPDATE opportunities SET end_reason = 'stale', data = ? WHERE id = ?",
                    (json.dumps(data, sort_keys=True), row["id"]))
    con.commit()
    return len(rows)


def save_cycle(con: sqlite3.Connection, books, closed, open_entries) -> None:
    """Everything from one poll cycle. Errors are logged so the poller keeps running."""
    try:
        save_books(con, books)
        save_prices(con, books)
        save_opportunities(con, list(closed) + list(open_entries))
        con.commit()
    except Exception:
        logger.exception("Could not save this cycle to the database; the poller keeps running")
        try:
            con.rollback()
        except Exception:
            pass


def save_feed_status(con: sqlite3.Connection, exchange: str, rows, checked_at: str) -> None:
    """Replace one exchange's WebSocket feed status. Errors are logged so the feeds keep running."""
    try:
        con.execute("DELETE FROM feed_status WHERE exchange = ?", (exchange,))
        con.executemany(
            """
            INSERT INTO feed_status (exchange, pair_id, outcome, market, state, updated_at, last_heard, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [(exchange, r["pair_id"], r["outcome"], r["market"], r["state"], r["updated_at"],
              r["last_heard"], checked_at) for r in rows],
        )
        con.commit()
    except Exception:
        logger.exception("Could not save %s feed status; the feeds keep running", exchange)
        try:
            con.rollback()
        except Exception:
            pass


def backfill(con: sqlite3.Connection, raw_dir: Path = Path("data/raw"), date: str | None = None, *, fee_model) -> int:
    """Replay saved raw files and add any gaps the database doesn't have yet."""
    from poller.opportunities import index_raw_files, load_records, replay

    entries = replay(load_records(index_raw_files(raw_dir, date)), fee_model=fee_model)
    save_opportunities(con, entries, overwrite=False)
    con.commit()
    return len(entries)


def backfill_prices(con: sqlite3.Connection, raw_dir: Path = Path("data/raw"), date: str | None = None) -> int:
    from poller.opportunities import books_from_raw, index_raw_files, load_records

    last: dict = {}
    added = 0
    for i, record in enumerate(load_records(index_raw_files(raw_dir, date)), 1):
        added += save_prices(con, books_from_raw(record), last)
        if i % 5000 == 0:
            con.commit()
            logger.info("Read %d saved files, added %d price points so far", i, added)
    con.commit()
    return added


def main(argv=None):
    parser = argparse.ArgumentParser(description="ArbCheck database tools")
    parser.add_argument("--backfill", action="store_true",
                        help="load gaps from saved raw data that the database doesn't have yet")
    parser.add_argument("--backfill-prices", action="store_true",
                        help="load price history for the pair page chart from saved raw data")
    parser.add_argument("--raw", default="data/raw", help="folder of saved raw files")
    parser.add_argument("--date", help="only backfill this UTC date, YYYY-MM-DD")
    parser.add_argument("--fee-config", help="Explicit JSON fee rules required for backfill")
    args = parser.parse_args(argv)
    fee_model = None
    if args.backfill:
        if not args.fee_config:
            parser.error("--fee-config is required with --backfill")
        from poller.fees import load_fee_model
        try:
            fee_model = load_fee_model(args.fee_config)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    con = connect()
    if args.backfill:
        found = backfill(con, Path(args.raw), args.date, fee_model=fee_model)
        print(f"Replayed saved data and found {found} gaps. New ones were added to {DB_PATH}")
    if args.backfill_prices:
        added = backfill_prices(con, Path(args.raw), args.date)
        print(f"Added {added} price points from saved data to {DB_PATH}")
    books = con.execute("SELECT COUNT(*) FROM latest_books").fetchone()[0]
    opps = con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]
    print(f"{DB_PATH}: {books} latest books, {opps} opportunities")
    con.close()


if __name__ == "__main__":
    main()
