#Poll active pairs continuously: python -m poller.run. (Stop with Ctrl+C.)
import argparse
import logging
import math
import signal
import time

from pairs import load_pairs
from poller import db
from poller.kalshi import collect_kalshi
from poller.polymarket import collect_polymarket
from poller.orderbook import normalize_kalshi, normalize_polymarket
from poller.opportunities import finish_log, log_cycle
from poller.live import LiveCycleChecker

logger = logging.getLogger(__name__)

COLLECTORS = {"kalshi": collect_kalshi, "polymarket": collect_polymarket}
NORMALIZERS = {"kalshi": normalize_kalshi, "polymarket": normalize_polymarket}

# Every book from the latest cycle, approved or not. The website shows prices for all active
# pairs, while poll_once only returns approved pairs' books, so only those ever reach sizing.
_cycle_books = []
_noted_unapproved = set()


def poll_once(checker=None):
    books = []
    try:
        pairs = load_pairs()
    except (OSError, ValueError, TypeError, AttributeError):
        logger.exception("Could not load pairs; will retry next cycle")
        if checker is not None:
            checker.configure([])
        return books

    if checker is not None:
        checker.configure(pairs)
    if not pairs:
        logger.info("No active pairs to poll")
    for pair in pairs:
        for exchange, collect in COLLECTORS.items():
            try:
                records = collect(pair)
                logger.info("%s %s: saved %d order books",exchange, pair.get("id", "unknown"), len(records),)
                approved = pair.get("rules_verified") is True
                if not approved and pair.get("id") not in _noted_unapproved:
                    _noted_unapproved.add(pair.get("id"))
                    logger.info("Showing prices for %s on the website, but no opportunity estimates "
                                "until an admin approves its rules", pair.get("id"))
                for record in records:
                    try:
                        normalized = NORMALIZERS[exchange](record)
                    except (ValueError, TypeError, KeyError):
                        logger.exception("Invalid %s book for %s", exchange, pair["id"])
                        continue
                    _cycle_books.extend(normalized)
                    if approved:
                        books.extend(normalized)
            except Exception:
                logger.exception("%s collection failed for pair %r", exchange, pair)
    return books


def open_database(*, recover_opportunities=True):
    """Open the website database. If it fails, the poller still runs and saves raw files."""
    try:
        con = db.connect()
        if recover_opportunities:
            stale = db.mark_open_as_stale(con)
            if stale:
                logger.info("Marked %d gaps from the last run as stale", stale)
        return con
    except Exception:
        logger.exception("Could not open the database; continuing without it")
        return None


def _stop(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    # A server stops a service with SIGTERM. Treat it like Ctrl+C so open gaps get saved.
    signal.signal(signal.SIGTERM, _stop)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=float, default=10,
        help="seconds between cycle starts (default: 10); slow cycles do not overlap",
    )
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    parser.add_argument("--no-opportunities", action="store_true",
        help="save raw data and prices without tracking opportunities",
    )
    parser.add_argument("--no-db", action="store_true",
        help="don't write to the database (the website won't update)",
    )
    args = parser.parse_args(argv)
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be a finite number greater than zero")

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    checker = None if args.no_opportunities else LiveCycleChecker()
    con = None if args.no_db else open_database(recover_opportunities=checker is not None)
    try:
        while True:
            started = time.monotonic()
            _cycle_books.clear()
            books = poll_once(checker)
            closed = log_cycle(checker, books) if checker is not None else []
            if con is not None:
                open_now = checker.open_entries() if checker is not None else []
                # Save every pair's prices for the website, not just the approved ones
                db.save_cycle(con, list(_cycle_books) or books, closed, open_now)
            if args.once:
                break
            time.sleep(max(0, args.interval - (time.monotonic() - started)))
    except KeyboardInterrupt:
        logger.info("Poller stopped")
    finally:
        if checker is not None:
            still_open = finish_log(checker)
            if con is not None:
                db.save_cycle(con, [], still_open, [])
        if con is not None:
            con.close()


if __name__ == "__main__":
    main()
