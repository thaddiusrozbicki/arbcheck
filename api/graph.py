import json
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from time import monotonic

import requests

from poller.market_graph import AboveMarket, ResolutionRules, implication_edge
from poller.orderbook import normalize_polymarket
from poller.polymarket import CLOB_API, GAMMA_API

EVENT = "bitcoin-above-on-december-1-2026"
THRESHOLDS = (56000, 50000)
OBSERVATION = "2026-12-01T17:00:00Z"
SETTLEMENT_SUMMARY = "Binance BTC/USDT one-minute candle closing at noon ET on December 1, 2026."
BOOKS_API = CLOB_API.rsplit("/", 1)[0] + "/books"


def slug_for(threshold):
    return f"bitcoin-above-{threshold // 1000}k-on-december-1-2026"


@lru_cache(maxsize=4)
def market_metadata(threshold, refresh_window):
    slug = slug_for(threshold)
    try:
        response = requests.get(GAMMA_API, params={"slug": slug}, timeout=3)
        response.raise_for_status()
        matches = [row for row in response.json() if row["slug"] == slug]
        if len(matches) == 1:
            return matches[0]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass
    return {}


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


def graph_snapshot():
    refresh = int(monotonic() // 30)
    nodes, reviewed, contracts, tokens_by_node = [], [], {}, {}
    for threshold in THRESHOLDS:
        slug = slug_for(threshold)
        row = market_metadata(threshold, refresh)
        rules_url = f"https://polymarket.com/event/{EVENT}/{slug}"
        is_open = row.get("active") is True and row.get("closed") is False and row.get("acceptingOrders") is True
        status = "open" if is_open else "closed" if row.get("closed") is True else "unavailable"
        nodes.append({"id": slug, "label": f"Above ${threshold:,}", "rules_url": rules_url, "status": status})

        terms = " ".join(str(row.get("description") or "").split())
        if (row.get("endDate") == OBSERVATION
                and f"above ${threshold:,} on december 1" in str(row.get("question", "")).casefold()
                and "Binance 1 minute candle for BTC/USDT closing at 12:00" in terms
                and 'final "Close" price higher than the price specified in the title' in terms):
            rules = ResolutionRules("Binance BTC/USDT candle close", "USD", OBSERVATION, "Binance", terms)
            reviewed.append(AboveMarket(slug, Decimal(threshold), rules, rules_url))

        condition = row.get("conditionId")
        tokens = market_tokens(row)
        if is_open and isinstance(condition, str) and condition and tokens:
            tokens_by_node[slug] = tokens
            contracts.update({token: (slug, condition, outcome) for outcome, token in tokens.items()})

    quotes = live_asks(contracts)
    for node in nodes:
        tokens = tokens_by_node.get(node["id"], {})
        node["quotes"] = {outcome: quotes.get(tokens.get(outcome)) for outcome in ("YES", "NO")}

    edge = implication_edge(*reviewed) if len(reviewed) == 2 else None
    return {
        "nodes": nodes,
        "edges": [asdict(edge)] if edge else [],
        "settlement": SETTLEMENT_SUMMARY,
    }
