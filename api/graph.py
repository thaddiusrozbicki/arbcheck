import json
import re
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise
from time import monotonic

import requests

from poller.market_graph import AboveMarket, ResolutionRules, implication_edge
from poller.orderbook import normalize_polymarket
from poller.polymarket import CLOB_API, GAMMA_API

DEFAULT_EVENT = "bitcoin-above-on-december-1-2026"
EVENTS_API = GAMMA_API.rsplit("/", 1)[0] + "/events/slug"
BOOKS_API = CLOB_API.rsplit("/", 1)[0] + "/books"
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
BTC_THRESHOLD = re.compile(
    r"Will (?:the price of )?Bitcoin be above \$([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+) on ([^?]+)\?",
    re.IGNORECASE,
)
BTC_RULE = (
    'This market will resolve to "Yes" if the Binance 1 minute candle for BTC/USDT closing '
    'at 12:00 in the ET timezone (noon) on the date specified in the title has a final '
    '"Close" price higher than the price specified in the title. Otherwise, this market will resolve to "No".'
)


@lru_cache(maxsize=64)
def event_metadata(slug, refresh_window):
    response = requests.get(f"{EVENTS_API}/{slug}", timeout=3)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    event = response.json()
    if not isinstance(event, dict) or event.get("slug") != slug or not isinstance(event.get("markets"), list):
        raise ValueError("Unexpected Polymarket event response")
    return event


def threshold_market(slug, question, row, rules_url):
    match = BTC_THRESHOLD.fullmatch(question)
    terms = " ".join(str(row.get("description") or "").split())
    observed = row.get("endDate")
    source = row.get("resolutionSource")
    if (not match or not terms.startswith(BTC_RULE) or not isinstance(observed, str)
            or source != "https://www.binance.com/en/trade/BTC_USDT"):
        return None
    threshold = Decimal(match[1].replace(",", ""))
    observation = f"{match[2].casefold()} ({observed})"
    rules = ResolutionRules("Binance BTC/USDT candle close", "USD", observation, source, terms)
    return AboveMarket(slug, threshold, rules, rules_url)


def market_tokens(row):
    try:
        outcomes, tokens = (row[field] if isinstance(row[field], list) else json.loads(row[field])
                            for field in ("outcomes", "clobTokenIds"))
        mapped = {outcome.upper(): token for outcome, token in zip(outcomes, tokens, strict=True)}
        if (len(outcomes) == 2 and set(mapped) == {"YES", "NO"}
                and all(isinstance(token, str) and token.isdigit() for token in mapped.values())
                and len(set(mapped.values())) == 2):
            return mapped
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return {}


def live_asks(contracts):
    if not contracts:
        return {}
    try:
        response = requests.post(BOOKS_API, json=[{"token_id": token} for token in contracts], timeout=3)
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            return {}
    except (requests.RequestException, ValueError):
        return {}

    received_at = datetime.now(timezone.utc).isoformat()
    quotes = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        token = row.get("asset_id")
        if not isinstance(token, str) or token not in contracts:
            continue
        slug, condition, outcome = contracts[token]
        if row.get("market") != condition:
            continue
        try:
            [book] = normalize_polymarket({
                "book": row, "pair_id": slug, "outcome": outcome, "fetched_at": received_at,
            })
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if book.asks:
            quotes[token] = {"ask": float(book.asks[0].price), "received_at": received_at}
    return quotes


def graph_snapshot(event_slug=DEFAULT_EVENT):
    refresh = int(monotonic() // 30)
    event = event_metadata(event_slug, refresh)
    if event is None:
        return None

    nodes, groups, contracts, tokens_by_node = {}, {}, {}, {}
    for row in event["markets"]:
        if not isinstance(row, dict):
            continue
        slug = row.get("slug")
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug in nodes:
            continue

        question = str(row.get("question") or slug)
        rules_url = f"https://polymarket.com/event/{event_slug}/{slug}"
        is_open = row.get("active") is True and row.get("closed") is False and row.get("acceptingOrders") is True
        status = "open" if is_open else "closed" if row.get("closed") is True else "unavailable"
        market = threshold_market(slug, question, row, rules_url)
        if market:
            groups.setdefault(market.rules, []).append(market)

        nodes[slug] = {
            "id": slug, "label": f"Above ${market.threshold:,}" if market else question,
            "rules_url": rules_url, "status": status,
            "settlement": str(row.get("description") or ""),
        }
        condition = row.get("conditionId")
        tokens = market_tokens(row)
        if is_open and isinstance(condition, str) and condition and tokens:
            tokens_by_node[slug] = tokens
            contracts.update({token: (slug, condition, outcome) for outcome, token in tokens.items()})

    quotes = live_asks(contracts)
    for slug, node in nodes.items():
        tokens = tokens_by_node.get(slug, {})
        node["quotes"] = {outcome: quotes.get(tokens.get(outcome)) for outcome in ("YES", "NO")}

    edges = []
    for group in groups.values():
        for source, target in pairwise(sorted(group, key=lambda market: market.threshold, reverse=True)):
            edge = implication_edge(source, target)
            if edge:
                edges.append(asdict(edge))
    return {"event": event_slug, "title": event.get("title") or event_slug,
            "nodes": list(nodes.values()), "edges": edges}
