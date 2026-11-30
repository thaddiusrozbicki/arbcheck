import argparse
from dataclasses import dataclass, replace
from datetime import date, datetime
from heapq import merge
import json
from pathlib import Path
import tarfile

from pairs import load_pairs
from poller.opportunities import books_from_raw, index_raw_files, is_fresh, load_records, parse_time
from poller.orderbook import OrderBook


@dataclass(frozen=True)
class QuoteFrame:
    at: datetime
    books: tuple[OrderBook, ...]


def market_identities(pairs):
    return {
        (pair["id"], exchange, outcome): str(pair[field])
        for pair in pairs
        for exchange, outcome, field in (
            ("kalshi", "YES", "kalshi_ticker"),
            ("kalshi", "NO", "kalshi_ticker"),
            ("polymarket", "YES", "poly_yes_token"),
            ("polymarket", "NO", "poly_no_token"),
        )
        if pair.get(field)
    }


def replay_rest(records, pairs):
    identities = market_identities(pairs)
    latest = {}
    for record in records:
        at = parse_time(record["fetched_at"])
        outcomes = ("YES", "NO") if record.get("exchange") == "kalshi" else (record.get("outcome"),)
        for outcome in outcomes:
            latest.pop((record.get("pair_id"), record.get("exchange"), outcome), None)
        for book in books_from_raw(record):
            key = (book.pair_id, book.exchange, book.outcome)
            if identities.get(key) == book.market:
                latest[key] = book
        yield QuoteFrame(at, tuple(book for book in latest.values() if is_fresh(book, at)))


def websocket_records(folder, day):
    archive = folder / f"{day}.tar.gz"
    if archive.is_file():
        with tarfile.open(archive, "r:gz") as bundle:
            for member in sorted(bundle.getmembers(), key=lambda member: member.name):
                if member.isfile() and member.name.endswith(".jsonl"):
                    with bundle.extractfile(member) as stream:
                        for line in stream:
                            yield json.loads(line)
    else:
        for path in sorted((folder / day).glob("*.jsonl")):
            with path.open() as stream:
                for line in stream:
                    yield json.loads(line)


def _timed_records(exchange, records):
    for row in records:
        yield parse_time(row["received_at"]), exchange, row["raw"]


def replay_websocket(streams, pairs):
    from poller.ws_polymarket import PolymarketFeed

    pairs = [{**pair, "active": True} for pair in pairs]
    feeds = {}
    if "polymarket" in streams:
        feeds["polymarket"] = PolymarketFeed(pairs)
    if "kalshi" in streams:
        try:
            from poller.ws_kalshi import KalshiFeed
        except ModuleNotFoundError as exc:
            if exc.name != "poller.ws_kalshi":
                raise
            raise ValueError("Kalshi WebSocket replay requires the Kalshi feed from PR #18") from exc
        feeds["kalshi"] = KalshiFeed(pairs, env="prod")

    identities = market_identities(pairs)
    merged = merge(*(_timed_records(exchange, rows) for exchange, rows in streams.items()))
    for at, exchange, raw in merged:
        feed = feeds[exchange]
        if not feed.connected or (at - feed.last_heard).total_seconds() > 30:
            feed._on_connect(at)
        try:
            if exchange == "kalshi" and json.loads(raw).get("type") == "subscribed":
                feed._on_connect(at)
            feed.handle(raw, at)
        except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            feed.resync_needed = True
        if feed.resync_needed:
            feed._on_disconnect()

        books = []
        for current in feeds.values():
            quote_times = {(row["market"], row["outcome"]): row["updated_at"]
                           for row in current.status()}
            for book in current.order_books():
                if identities.get((book.pair_id, book.exchange, book.outcome)) != book.market:
                    continue
                quote_at = quote_times[book.market, book.outcome]
                if quote_at:
                    quoted = replace(book, fetched_at=quote_at)
                    if is_fresh(quoted, at):
                        books.append(quoted)
        yield QuoteFrame(at, tuple(books))


def frame_json(frame):
    return {
        "at": frame.at.isoformat(),
        "quotes": [
            {"pair_id": book.pair_id, "exchange": book.exchange, "market": book.market,
             "outcome": book.outcome, "quote_at": book.fetched_at,
             "best_ask": str(book.asks[0].price) if book.asks else None}
            for book in frame.books
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--raw", type=Path, default=Path("data/raw"))
    parser.add_argument("--pairs", type=Path, help="Pair mappings for the recorded day")
    parser.add_argument("--source", choices=("rest", "websocket"), default="rest")
    args = parser.parse_args()
    day = args.date.isoformat()
    pairs = load_pairs(active_only=False) if args.pairs is None else load_pairs(args.pairs, active_only=False)
    if args.source == "rest":
        index = index_raw_files(args.raw, day)
        if not index:
            parser.error(f"No REST order book records for {day} in {args.raw}")
        frames = replay_rest(load_records(index), pairs)
    else:
        streams = {}
        for exchange in ("kalshi", "polymarket"):
            folder = args.raw / f"{exchange}_ws"
            if (folder / f"{day}.tar.gz").is_file() or any((folder / day).glob("*.jsonl")):
                streams[exchange] = websocket_records(folder, day)
        if not streams:
            parser.error(f"No WebSocket records for {day} in {args.raw}")
        frames = replay_websocket(streams, pairs)

    try:
        for frame in frames:
            print(json.dumps(frame_json(frame)))
    except ValueError as exc:
        parser.error(str(exc))

if __name__ == "__main__":
    main()
