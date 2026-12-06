"""Everything the website shows, worked out from the database.

These are plain functions so they can be tested without a web server. api/main.py
just wraps them in routes. Money math uses the same fee model, minimum edge, and
stale-price rule as the opportunity logger, so the site and the log always agree.
"""

import hashlib
import json
import math
import os
import sqlite3
import statistics
from datetime import date, datetime, timezone
from decimal import Decimal
from itertools import islice
from pathlib import Path
from zoneinfo import ZoneInfo

from pairs import load_pairs
from poller import db
from poller import opportunities as opp
from poller.fees import reviewed_pair_fees
from poller.orderbook import AskLevel, OrderBook
from poller.sizing import size_direction

ONE = Decimal("1")
BOOK_LEVELS_SHOWN = 10
EASTERN = ZoneInfo("America/New_York")

# The AI rule checker (scripts/check_rules.py) appends one review per pair per run here.
RULE_REVIEWS_PATH = Path(os.environ.get("ARBCHECK_RULE_REVIEWS", "data/derived/rule_reviews.jsonl"))
# feed_status rows older than this mean the WebSocket runner isn't running, so they're ignored.
FEED_STATUS_MAX_AGE = 30
# Polymarket's books list a 5-contract minimum order, so smaller trades can't actually be placed.
MIN_EXECUTABLE_CONTRACTS = 5
# Checkpoints for "still open after" on the Results page, in seconds.
LIFESPAN_CHECKPOINTS = (10, 30, 60, 300, 900)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _f(value: Decimal, places: int = 6) -> float:
    return float(round(value, places))


# ---------- returns ----------

def annualized(ret: float, days: int | None) -> tuple[float | None, float | None]:
    """Simple and compounded annualized versions of a return over `days` days, as fractions."""
    if days is None or days <= 0 or ret <= -1:
        return None, None
    simple = ret * 365 / days
    try:
        compounded = math.exp(math.log1p(ret) * 365 / days) - 1
    except OverflowError:
        compounded = math.inf
    if not math.isfinite(compounded):
        compounded = None
    return simple, compounded


# ---------- reading books ----------

def load_books(con: sqlite3.Connection) -> dict[tuple[str, str, str], OrderBook]:
    books = {}
    for row in con.execute("SELECT * FROM latest_books"):
        asks = tuple(AskLevel(Decimal(p), Decimal(s)) for p, s in json.loads(row["asks"]))
        books[(row["pair_id"], row["exchange"], row["outcome"])] = OrderBook(
            row["exchange"], row["pair_id"], row["market"] or "", row["outcome"], asks,
            row["fetched_at"], quote_at=row["quote_at"], source=row["source"] or "rest",
            updated_at=row["updated_at"])
    return books


def age_seconds(book: OrderBook, now: datetime) -> float:
    return (now - opp.parse_time(book.fetched_at)).total_seconds()


def book_json(book: OrderBook, now: datetime, levels: int = BOOK_LEVELS_SHOWN) -> dict:
    return {
        "exchange": book.exchange,
        "outcome": book.outcome,
        "market": book.market,
        "fetched_at": book.fetched_at,
        "age_seconds": round(age_seconds(book, now), 1),
        "source": book.source,
        "updated_at": book.updated_at,
        "asks": [[_f(level.price, 4), _f(level.size, 2)] for level in book.asks[:levels]],
    }


# ---------- one direction ----------

def evaluate_direction(first: OrderBook, second: OrderBook, now: datetime, verified: bool = True, *, fee_model=None) -> dict:
    """Best-price check for one direction, using the logger's rules."""
    first_age, second_age = age_seconds(first, now), age_seconds(second, now)
    out = {
        "direction": f"{first.exchange} {first.outcome} + {second.exchange} {second.outcome}",
        "kalshi_side": first.outcome,
        "polymarket_side": second.outcome,
        "kalshi_fetched_at": first.fetched_at,
        "polymarket_fetched_at": second.fetched_at,
        "kalshi_price": None, "polymarket_price": None,
        "cost": None, "gross_edge": None, "fee": None, "net_edge": None,
        "stale": not (opp.is_fresh(first, now) and opp.is_fresh(second, now)),
    }
    if not first.asks or not second.asks:
        out["status"] = "no_data"
        return out
    p1, p2 = first.asks[0].price, second.asks[0].price
    gross = ONE - p1 - p2
    out.update(kalshi_price=_f(p1, 4), polymarket_price=_f(p2, 4), cost=_f(p1 + p2, 4), gross_edge=_f(gross))
    if fee_model is None:
        out["status"] = "not_verified"
        return out
    if gross > 0:
        fee = fee_model(first.exchange, p1, ONE) + fee_model(second.exchange, p2, ONE)
        out.update(fee=_f(fee), net_edge=_f(gross - fee))
    if out["stale"]:
        out["status"] = "stale"
    elif gross <= 0:
        out["status"] = "no_gap"
    elif gross - fee <= 0:
        out["status"] = "fees_wipe_it_out"
    elif gross - fee < opp.MIN_EDGE:
        out["status"] = "below_minimum"
    elif not verified:
        out["status"] = "not_verified"
    else:
        out["status"] = "trade_plan_ready"
    return out


def directions_for(pair_id: str, books: dict) -> list[tuple[OrderBook, OrderBook]]:
    found = []
    for first_key, second_key in opp.DIRECTIONS:
        first = books.get((pair_id, *first_key))
        second = books.get((pair_id, *second_key))
        if first is not None and second is not None:
            found.append((first, second))
    return found


def pair_fee_model(pair):
    try:
        return reviewed_pair_fees(pair)
    except (ValueError, TypeError, KeyError):
        return None


def best_direction(pair: dict, books: dict, now: datetime, feed: dict | None = None):
    """The cheaper of the two directions, with its books. None if we don't have both sides yet."""
    options = []
    for first, second in directions_for(pair["id"], books):
        result = evaluate_direction(first, second, now, pair.get("rules_verified") is True, fee_model=pair_fee_model(pair))
        result = apply_feed_gate(result, first, second, feed or {})
        options.append((result, first, second))
    priced = [o for o in options if o[0]["cost"] is not None]
    if priced:
        return min(priced, key=lambda o: o[0]["cost"])
    return options[0] if options else None


# ---------- WebSocket feed status ----------

FEED_STATE_ORDER = {"live": 0, "resyncing": 1, "disconnected": 2}


def load_feed_status(con: sqlite3.Connection, now: datetime) -> dict[tuple[str, str, str], dict]:
    """WebSocket state for every book, keyed by (pair_id, exchange, outcome).

    Each row says whether it's current. Rows the runner hasn't refreshed in FEED_STATUS_MAX_AGE
    seconds mean the WebSocket runner isn't running, so they don't hide any plans.
    """
    try:
        rows = con.execute("SELECT * FROM feed_status").fetchall()
    except sqlite3.OperationalError:
        return {}
    out = {}
    for row in rows:
        item = {key: row[key] for key in row.keys()}
        try:
            age = (now - opp.parse_time(item["checked_at"])).total_seconds()
        except (ValueError, TypeError, AttributeError):
            continue
        item["checked_seconds_ago"] = round(age, 1)
        item["current"] = -5 <= age <= FEED_STATUS_MAX_AGE
        out[(item["pair_id"], item["exchange"], item["outcome"])] = item
    return out


def book_feed_state(feed: dict, pair_id: str, exchange: str, outcome: str) -> str | None:
    """'live', 'resyncing', or 'disconnected' for one book, or None if no current WebSocket row covers it.

    Kalshi sends one book per market, so if there's no row for this exact side, the worst
    current row for that exchange and pair is used.
    """
    row = feed.get((pair_id, exchange, outcome))
    if row is not None:
        rows = [row]
    else:
        rows = [r for (pid, ex, _), r in feed.items() if pid == pair_id and ex == exchange]
    # A feed that never connected (no API key, or the runner just started) says nothing about
    # this book, so it doesn't hide plans. Polled prices still follow the 5-second rule.
    states = [r["state"] for r in rows if r["current"] and r.get("last_heard")]
    if not states:
        return None
    return max(states, key=lambda state: FEED_STATE_ORDER.get(state, 2))


def apply_feed_gate(result: dict, first: OrderBook, second: OrderBook, feed: dict) -> dict:
    """Hide the plan while either book is resyncing or disconnected. It comes back once both are live."""
    states = {
        first.exchange: book_feed_state(feed, first.pair_id, first.exchange, first.outcome),
        second.exchange: book_feed_state(feed, second.pair_id, second.exchange, second.outcome),
    }
    result["feed_states"] = states
    blocking = [state for state in states.values() if state is not None and state != "live"]
    if blocking and result["status"] not in ("no_data", "not_verified"):
        result["status"] = "resyncing" if "resyncing" in blocking else "feed_disconnected"
    return result


def _seconds_ago(value, now: datetime) -> float | None:
    try:
        return round((now - opp.parse_time(value)).total_seconds(), 1) if value else None
    except (ValueError, TypeError, AttributeError):
        return None


def feeds(con: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Every WebSocket book's state, plus a summary per exchange, for /api/feeds."""
    now = now or utcnow()
    rows = []
    for row in sorted(load_feed_status(con, now).values(),
                      key=lambda r: (r["exchange"], r["pair_id"], r["outcome"])):
        rows.append({**row,
                     "updated_seconds_ago": _seconds_ago(row["updated_at"], now),
                     "last_heard_seconds_ago": _seconds_ago(row["last_heard"], now)})
    exchanges = {}
    for row in rows:
        summary = exchanges.setdefault(row["exchange"], {
            "running": False, "books": 0, "states": {}, "last_heard": None, "checked_at": None})
        summary["books"] += 1
        summary["running"] = summary["running"] or row["current"]
        summary["states"][row["state"]] = summary["states"].get(row["state"], 0) + 1
        for key in ("last_heard", "checked_at"):
            if row[key] and (summary[key] is None or row[key] > summary[key]):
                summary[key] = row[key]
    for summary in exchanges.values():
        summary["last_heard_seconds_ago"] = _seconds_ago(summary["last_heard"], now)
        summary["all_live"] = summary["running"] and set(summary["states"]) == {"live"}
    return {
        "now": now.isoformat(),
        "status_max_age_seconds": FEED_STATUS_MAX_AGE,
        "max_price_age_seconds": opp.MAX_AGE_SECONDS,
        "exchanges": exchanges,
        "books": rows,
    }


def feed_rows_for(pair_id: str, feed: dict) -> list[dict]:
    rows = [r for (pid, _, _), r in feed.items() if pid == pair_id]
    return sorted(rows, key=lambda r: (r["exchange"], r["outcome"]))


# ---------- rule reviews and admin approval ----------

def pair_fingerprint(pair: dict) -> str:
    """Same hash scripts/check_rules.py stores, so we can tell if a pair changed since its review."""
    return hashlib.sha256(json.dumps(pair, sort_keys=True).encode()).hexdigest()


def load_rule_reviews(path=None) -> dict[str, dict]:
    """The newest AI rule review for each pair, from the checker's JSON lines file."""
    path = Path(path or RULE_REVIEWS_PATH)
    latest: dict[str, dict] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return latest
    for line in lines:
        try:
            review = json.loads(line)
        except ValueError:
            continue
        pid = review.get("pair_id") if isinstance(review, dict) else None
        if not isinstance(pid, str):
            continue
        if pid not in latest or str(review.get("reviewed_at", "")) >= str(latest[pid].get("reviewed_at", "")):
            latest[pid] = review
    return latest


def rule_review_json(pair: dict, review: dict | None) -> dict | None:
    """What the pair page shows from a review. Leaves out the full source text."""
    if not review:
        return None
    differences = []
    for d in review.get("differences") or []:
        if not isinstance(d, dict):
            continue
        differences.append({
            "category": d.get("category"),
            "description": d.get("description"),
            "scenario": d.get("scenario"),
            "kalshi_quote": (d.get("kalshi") or {}).get("quote"),
            "polymarket_quote": (d.get("polymarket") or {}).get("quote"),
        })
    return {
        "verdict": review.get("verdict"),
        "confidence": review.get("confidence"),
        "summary": review.get("summary"),
        "differences": differences,
        "uncertainties": [u for u in review.get("uncertainties") or [] if isinstance(u, str)],
        "status": review.get("status"),
        "model": review.get("model"),
        "reviewed_at": review.get("reviewed_at"),
        "outdated": review.get("pair_sha256") != pair_fingerprint(pair),
        "sources": [{"exchange": src.get("exchange"), "url": src.get("url")}
                    for src in review.get("sources") or [] if isinstance(src, dict)],
    }


def approval_json(pair: dict) -> dict:
    config = pair.get("fee_config") if isinstance(pair.get("fee_config"), dict) else {}
    return {
        "rules_approved": pair.get("rules_verified") is True,
        "fees_reviewed": pair_fee_model(pair) is not None,
        "fee_source": config.get("source"),
    }


# ---------- pages ----------

def pair_meta(pair: dict) -> dict:
    return {
        "id": pair["id"],
        "name": pair.get("name", pair["id"]),
        "category": pair.get("category"),
        "resolution_date": pair.get("resolution_date"),
        "verified": pair_fee_model(pair) is not None,
        "active": pair.get("active", True),
    }


def list_pairs(con: sqlite3.Connection, pairs=None, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    pairs = load_pairs() if pairs is None else pairs
    books = load_books(con)
    feed = load_feed_status(con, now)
    out = []
    for pair in pairs:
        best = best_direction(pair, books, now, feed)
        out.append({**pair_meta(pair),
                    "best": best[0] if best else None,
                    "status": best[0]["status"] if best else "no_data"})
    return out


UNUSABLE_STATUSES = {"no_data", "stale", "resyncing", "feed_disconnected"}


def closest_gaps(con: sqlite3.Connection, pairs=None, now: datetime | None = None, limit: int = 10) -> dict:
    now = now or utcnow()
    pairs = load_pairs() if pairs is None else pairs
    books = load_books(con)
    feed = load_feed_status(con, now)
    rows = []
    skipped = {"no_data": 0, "stale": 0}
    for pair in pairs:
        fee_model = pair_fee_model(pair)
        candidates, seen = [], set()
        for first, second in directions_for(pair["id"], books):
            result = evaluate_direction(first, second, now, pair.get("rules_verified") is True, fee_model=fee_model)
            result = apply_feed_gate(result, first, second, feed)
            if result["stale"] and result["status"] == "not_verified":
                result["status"] = "stale" 
            seen.add(result["status"])
            if result["status"] in UNUSABLE_STATUSES:
                continue
            p1, p2 = first.asks[0].price, second.asks[0].price
            net = fee = None
            if fee_model is not None:
                fee = fee_model(first.exchange, p1, ONE) + fee_model(second.exchange, p2, ONE)
                net = ONE - p1 - p2 - fee
            candidates.append((net if net is not None else ONE - p1 - p2, fee, net, result))
        if not candidates:
            skipped["no_data" if not seen or seen == {"no_data"} else "stale"] += 1
            continue
        _, fee, net, result = max(candidates, key=lambda c: c[0])
        rows.append({**pair_meta(pair), **result,
                     "fee": None if fee is None else _f(fee),
                     "net_edge": None if net is None else _f(net),
                     "short_by": None if net is None else _f(max(Decimal("0"), opp.MIN_EDGE - net))})
    rows.sort(key=lambda r: (r["net_edge"] is None, -(r["net_edge"] if r["net_edge"] is not None else r["gross_edge"])))
    return {
        "now": now.isoformat(),
        "min_edge": _f(opp.MIN_EDGE),
        "compared": len(rows),
        "with_fees": sum(1 for r in rows if r["net_edge"] is not None),
        "clearing_minimum": sum(1 for r in rows if r["short_by"] == 0),
        "skipped": skipped,
        "closest": rows[:max(1, limit)],
    }


def days_until(resolution_date: str | None, now: datetime) -> int | None:
    if not resolution_date:
        return None
    try:
        remaining = (date.fromisoformat(resolution_date) - now.astimezone(EASTERN).date()).days
    except ValueError:
        return None
    return max(1, remaining) if remaining >= 0 else None


def trade_plan(first: OrderBook, second: OrderBook, days: int | None, now: datetime, *, fee_model,
               feed: dict | None = None) -> dict | None:
    """Sizes the trade with the team's sizing engine. None if no size makes money.

    Each leg says which quote it used: the market and outcome, whether it came from the REST
    poller or the WebSocket feed, when the book was last known current (fetched_at), when it
    last changed (updated_at), and the feed's state for that book.
    """
    sizing = size_direction(first, second, fee_model, max_contracts=opp.MAX_CONTRACTS)
    trade = sizing.best_trade
    if trade.quantity < 1:
        return None
    legs = []
    for leg, book in zip(trade.legs, (first, second)):
        quote_at = book.quote_at or book.fetched_at
        legs.append({
            "exchange": leg.exchange,
            "market": book.market,
            "outcome": leg.outcome,
            "quote_at": quote_at,
            "source": book.source,
            "fetched_at": book.fetched_at,
            "updated_at": book.updated_at,
            "feed_state": book_feed_state(feed or {}, book.pair_id, book.exchange, book.outcome),
            "fills": [[_f(f.price, 4), _f(f.size, 2)] for f in leg.fills],
            "cost": _f(leg.cost, 2),
            "fees": _f(leg.fees, 2),
            "price_age_seconds": round((now - opp.parse_time(quote_at)).total_seconds(), 1),
        })
    contracts_cost = sum((leg.cost for leg in trade.legs), Decimal("0"))
    total_cost = contracts_cost + trade.fees
    profit = trade.estimated_profit
    ret = profit / total_cost if total_cost else Decimal("0")
    simple, compounded = annualized(float(ret), days)
    return {
        "quantity": trade.quantity,
        "legs": legs,
        "contracts_cost": _f(contracts_cost, 2),
        "fees": _f(trade.fees, 2),
        "total_cost": _f(total_cost, 2),
        "payout": trade.quantity,
        "profit": _f(profit, 2),
        "return_pct": _f(ret * 100, 2),
        "annualized_pct": round(simple * 100, 2) if simple is not None else None,
        "compounded_pct": round(compounded * 100, 2) if compounded is not None else None,
        "days_to_resolution": days,
    }


def pair_detail(con: sqlite3.Connection, pair_id: str, pairs=None, now: datetime | None = None,
                reviews: dict | None = None) -> dict | None:
    now = now or utcnow()
    pairs = load_pairs(active_only=False) if pairs is None else pairs
    pair = next((p for p in pairs if p["id"] == pair_id), None)
    if pair is None:
        return None
    books = load_books(con)
    feed = load_feed_status(con, now)
    reviews = load_rule_reviews() if reviews is None else reviews
    best = best_direction(pair, books, now, feed)
    days = days_until(pair.get("resolution_date"), now)
    detail = {
        **pair_meta(pair),
        "kalshi_ticker": pair.get("kalshi_ticker"),
        "poly_slug": pair.get("poly_slug"),
        "kalshi_rules_url": pair.get("kalshi_rules_url"),
        "poly_rules_url": pair.get("poly_rules_url"),
        "rule_notes": pair.get("rule_notes", ""),
        "days_to_resolution": days,
        "directions": [apply_feed_gate(
                           evaluate_direction(f, s, now, pair.get("rules_verified") is True, fee_model=pair_fee_model(pair)),
                           f, s, feed)
                       for f, s in directions_for(pair_id, books)],
        "approval": approval_json(pair),
        "rule_review": rule_review_json(pair, reviews.get(pair_id)),
        "feed": feed_rows_for(pair_id, feed),
        "feed_active": any(r["current"] for r in feed_rows_for(pair_id, feed)),
        "best": best[0] if best else None,
        "status": best[0]["status"] if best else "no_data",
        "books": [],
        "trade_plan": None,
    }
    if best:
        result, first, second = best
        detail["books"] = [book_json(first, now), book_json(second, now)]
        if result["status"] == "trade_plan_ready":
            detail["trade_plan"] = trade_plan(first, second, days, now, fee_model=pair_fee_model(pair),
                                              feed=feed)
    return detail


def effective_entry(entry: dict, now: datetime) -> dict:
    """An 'open' gap the poller hasn't touched lately means the poller stopped. Show it as stale."""
    if entry["end_reason"] == "open" and entry.get("last_seen_at"):
        quiet = (now - opp.parse_time(entry["last_seen_at"])).total_seconds()
        if quiet > opp.MAX_SILENCE_SECONDS:
            return {**entry, "end_reason": "stale"}
    return entry


def pair_opportunities(con: sqlite3.Connection, pair_id: str, since: datetime | None = None,
                       pairs=None, now: datetime | None = None) -> list[dict] | None:
    pairs = load_pairs(active_only=False) if pairs is None else pairs
    if not any(pair["id"] == pair_id for pair in pairs):
        return None
    now = now or utcnow()
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    rows = con.execute(
        "SELECT data FROM opportunities WHERE pair_id = ? ORDER BY julianday(opened_at) DESC, opened_at DESC, id DESC",
        (pair_id,),
    )

    def overlapping_entries():
        for row in rows:
            entry = effective_entry(json.loads(row["data"]), now)
            end = entry.get("last_seen_at") if entry["end_reason"] == "stale" else entry.get("closed_at")
            if entry["end_reason"] == "open":
                overlaps = since is None or now >= since
            else:
                end = end or entry.get("last_seen_at") or entry["opened_at"]
                overlaps = since is None or opp.parse_time(end) >= since
            if overlaps:
                yield entry

    entries = list(islice(overlapping_entries(), 1000))
    entries.reverse()
    return entries


def list_opportunities(con: sqlite3.Connection, limit: int = 100, pairs=None,
                       now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    pairs = load_pairs(active_only=False) if pairs is None else pairs
    names = {p["id"]: p.get("name", p["id"]) for p in pairs}
    out = []
    rows = con.execute(
        "SELECT data FROM opportunities ORDER BY opened_at DESC LIMIT ?", (max(1, min(limit, 1000)),))
    for row in rows:
        entry = effective_entry(json.loads(row["data"]), now)
        entry["name"] = names.get(entry["pair_id"], entry["pair_id"])
        out.append(entry)
    return out


PRICE_BUCKETS = 480
PRICE_GAP_SECONDS = 2 * db.PRICE_HEARTBEAT_SECONDS


def _direction_name(first_key, second_key) -> str:
    return f"{first_key[0]} {first_key[1]} + {second_key[0]} {second_key[1]}"


def pair_prices(con: sqlite3.Connection, pair_id: str, since: datetime | None = None, pairs=None,
                now: datetime | None = None, buckets: int = PRICE_BUCKETS) -> dict | None:
    pairs = load_pairs(active_only=False) if pairs is None else pairs
    if not any(pair["id"] == pair_id for pair in pairs):
        return None
    now = now or utcnow()
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    bounds = con.execute("SELECT MIN(at), MAX(at) FROM price_points WHERE pair_id = ?", (pair_id,)).fetchone()
    first_at, last_at = bounds[0], bounds[1]
    directions = [_direction_name(a, b) for a, b in opp.DIRECTIONS]
    out = {"pair_id": pair_id, "directions": directions, "first_at": first_at, "last_at": last_at,
           "start": None, "end": now.isoformat(), "bucket_seconds": None, "points": []}
    if first_at is None:
        return out
    start = since or opp.parse_time(first_at)
    if start >= now:
        return out

    state: dict[tuple[str, str], tuple[datetime, Decimal | None]] = {}
    for exchange, outcome in {key for pair_keys in opp.DIRECTIONS for key in pair_keys}:
        row = con.execute(
            "SELECT at, best_ask FROM price_points WHERE pair_id = ? AND exchange = ? AND outcome = ? AND at < ? "
            "ORDER BY at DESC LIMIT 1", (pair_id, exchange, outcome, start.isoformat())).fetchone()
        if row:
            state[(exchange, outcome)] = (opp.parse_time(row["at"]),
                                          Decimal(row["best_ask"]) if row["best_ask"] is not None else None)
    events = con.execute(
        "SELECT exchange, outcome, at, best_ask FROM price_points WHERE pair_id = ? AND at >= ? AND at <= ? ORDER BY at",
        (pair_id, start.isoformat(), now.isoformat()))

    def cost_at(moment: datetime, first_key, second_key):
        legs = []
        for key in (first_key, second_key):
            seen = state.get(key)
            if seen is None or seen[1] is None or (moment - seen[0]).total_seconds() > PRICE_GAP_SECONDS:
                return None
            legs.append(seen[1])
        return legs[0] + legs[1], legs[0], legs[1]

    def lower(best, candidate):
        return candidate if candidate is not None and (best is None or candidate[0] < best[0]) else best

    span = (now - start) / max(1, buckets)
    pending = next(events, None)
    points = []
    for i in range(max(1, buckets)):
        t0, t1 = start + span * i, start + span * (i + 1)
        lows = [cost_at(t0, a, b) for a, b in opp.DIRECTIONS]
        while pending is not None and opp.parse_time(pending["at"]) < t1:
            moment = opp.parse_time(pending["at"])
            price = Decimal(pending["best_ask"]) if pending["best_ask"] is not None else None
            state[(pending["exchange"], pending["outcome"])] = (moment, price)
            lows = [lower(low, cost_at(moment, a, b)) for low, (a, b) in zip(lows, opp.DIRECTIONS)]
            pending = next(events, None)
        points.append({
            "t": (t0 + span / 2).isoformat(),
            "costs": [None if low is None else
                      {"cost": _f(low[0], 4), "kalshi": _f(low[1], 4), "polymarket": _f(low[2], 4)}
                      for low in lows],
        })
    out.update(start=start.isoformat(), bucket_seconds=round(span.total_seconds(), 1), points=points)
    return out


def lifespan(entry: dict) -> tuple[float, bool] | None:
    """(seconds open, whether we actually saw it close). Gaps we lost track of are 'censored'."""
    try:
        opened = opp.parse_time(entry["opened_at"])
        if entry.get("end_reason") == "gap_closed" and entry.get("closed_at"):
            return max(0.0, (opp.parse_time(entry["closed_at"]) - opened).total_seconds()), True
        end = entry.get("last_seen_at") or entry["opened_at"]
        return max(0.0, (opp.parse_time(end) - opened).total_seconds()), False
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def kaplan_meier(samples: list[tuple[float, bool]]) -> list[tuple[float, float]]:
    """Kaplan-Meier survival curve as (seconds, fraction of gaps still open) steps.

    Gaps that were still open, or whose feed went quiet, count as open for as long as we
    watched them and then drop out, instead of being treated as closed.
    """
    curve = [(0.0, 1.0)]
    survival = 1.0
    for t in sorted({t for t, observed in samples if observed}):
        at_risk = sum(1 for d, _ in samples if d >= t)
        closed = sum(1 for d, observed in samples if observed and d == t)
        if at_risk:
            survival *= 1 - closed / at_risk
            curve.append((t, survival))
    return curve


def survival_at(curve: list[tuple[float, float]], seconds: float) -> float:
    value = 1.0
    for t, s in curve:
        if t > seconds:
            break
        value = s
    return value


def median_lifespan(curve: list[tuple[float, float]]) -> float | None:
    """First time at least half the gaps had closed. None if we never saw half close."""
    return next((t for t, s in curve if s <= 0.5), None)


def entry_return(entry: dict) -> float | None:
    """Return per pair at the best prices: edge after fees over what one pair costs."""
    try:
        p1, p2 = (float(x) for x in entry["best_prices"])
        fee, net = float(entry["best_fee"]), float(entry["best_net_edge"])
    except (KeyError, ValueError, TypeError):
        return None
    cost = p1 + p2 + fee
    return net / cost if cost > 0 else None


def entry_days(entry: dict, resolution_dates: dict) -> int | None:
    resolves = resolution_dates.get(entry.get("pair_id"))
    try:
        return days_until(resolves, opp.parse_time(entry["opened_at"]))
    except (KeyError, ValueError, TypeError):
        return None


def results(con: sqlite3.Connection, now: datetime | None = None, pairs=None) -> dict:
    now = now or utcnow()
    pairs = load_pairs(active_only=False) if pairs is None else pairs
    resolution_dates = {p["id"]: p.get("resolution_date") for p in pairs}
    entries = [effective_entry(json.loads(r["data"]), now) for r in con.execute("SELECT data FROM opportunities")]
    survivors = [e for e in entries if e["result"] in ("tradable", "below_minimum")]
    tradable = [e for e in entries if e["result"] == "tradable"]
    at_depth = [e for e in survivors if (e.get("best_trade_size") or 0) >= MIN_EXECUTABLE_CONTRACTS]
    tradable_at_depth = [e for e in at_depth if e["result"] == "tradable"]

    def median(values):
        return round(statistics.median(values), 6) if values else None

    def pct(part, whole):
        return round(100 * part / whole, 1) if whole else None

    simple_returns, compounded_returns = [], []
    for e in survivors:
        ret, days = entry_return(e), entry_days(e, resolution_dates)
        if ret is None:
            continue
        simple, compounded = annualized(ret, days)
        if simple is not None:
            simple_returns.append(simple * 100)
        if compounded is not None:
            compounded_returns.append(compounded * 100)

    samples = [s for s in (lifespan(e) for e in entries) if s is not None]
    curve = kaplan_meier(samples)
    profits = [float(e["best_trade_profit"]) for e in survivors]
    return {
        "gaps_before_fees": len(entries),
        "survived_fees": len(survivors),
        "survived_fees_pct": pct(len(survivors), len(entries)),
        "tradable": len(tradable),
        "min_executable_contracts": MIN_EXECUTABLE_CONTRACTS,
        "survived_at_depth": len(at_depth),
        "survived_at_depth_pct": pct(len(at_depth), len(entries)),
        "tradable_at_depth": len(tradable_at_depth),
        "open_now": sum(1 for e in entries if e["end_reason"] == "open"),
        "median_net_edge": median([float(e["best_net_edge"]) for e in survivors]),
        "median_size": median([e["max_size"] for e in survivors]),
        "median_profit": median(profits),
        "largest_profit": max(profits) if profits else None,
        "median_annualized_pct": median(simple_returns),
        "median_compounded_pct": median(compounded_returns),
        "lifespans": {
            "gaps": len(samples),
            "seen_closing": sum(1 for _, observed in samples if observed),
            "lost_track": sum(1 for _, observed in samples if not observed),
            "median_seconds": median_lifespan(curve),
            "still_open_after": [{"seconds": t, "pct": round(100 * survival_at(curve, t), 1)}
                                 for t in LIFESPAN_CHECKPOINTS],
            "curve": [[round(t, 1), round(100 * s, 1)] for t, s in curve[:500]],
        },
        "first_seen": min((e["opened_at"] for e in entries), default=None),
        "fee_model": "poller.fees.reviewed_pair_fees",
    }


def health(con: sqlite3.Connection, pairs=None, now: datetime | None = None) -> dict:
    now = now or utcnow()
    pairs = load_pairs() if pairs is None else pairs
    last = con.execute("SELECT MAX(fetched_at) FROM latest_books").fetchone()[0]
    open_now = con.execute("SELECT COUNT(*) FROM opportunities WHERE end_reason = 'open'").fetchone()[0]
    return {
        "ok": True,
        "now": now.isoformat(),
        "last_book_at": last,
        "seconds_since_last_book": round((now - opp.parse_time(last)).total_seconds(), 1) if last else None,
        "active_pairs": len(pairs),
        "open_opportunities": open_now,
        "max_price_age_seconds": opp.MAX_AGE_SECONDS,
    }
