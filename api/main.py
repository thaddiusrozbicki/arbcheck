"""ArbCheck web server: the JSON API under /api, plus the website pages.

Run it from the repo root, next to a running poller:

    uvicorn api.main:app --reload --port 8000

Then open http://localhost:8000. On a server, drop --reload.
"""

import os
from contextlib import contextmanager
from datetime import datetime

import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles

from api import service, treasury, graph

from poller import db

SITE_DIR = os.environ.get("ARBCHECK_SITE", "mockups")

app = FastAPI(title="ArbCheck", description="Kalshi and Polymarket price gap scanner")


@contextmanager
def database():
    con = db.connect()
    try:
        yield con
    finally:
        con.close()


@app.get("/api/health")
def health():
    """Is the poller feeding the database? Shows how long since the last order book."""
    with database() as con:
        return service.health(con)


@app.get("/api/pairs")
def pairs():
    """Every active pair with both exchanges' best prices, their ages, and the current edge."""
    with database() as con:
        return service.list_pairs(con)


@app.get("/api/pairs/{pair_id}")
def pair(pair_id: str):
    """One pair: both order books, the best trade plan, and the rules."""
    with database() as con:
        detail = service.pair_detail(con, pair_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"No pair called {pair_id}")
    return detail


@app.get("/api/pairs/{pair_id}/opportunities")
def pair_opportunities(pair_id: str, since: datetime | None = None):
    with database() as con:
        entries = service.pair_opportunities(con, pair_id, since)
    if entries is None:
        raise HTTPException(status_code=404, detail=f"No pair called {pair_id}")
    return entries


@app.get("/api/pairs/{pair_id}/prices")
def pair_prices(pair_id: str, since: datetime | None = None):
    with database() as con:
        prices = service.pair_prices(con, pair_id, since)
    if prices is None:
        raise HTTPException(status_code=404, detail=f"No pair called {pair_id}")
    return prices


@app.get("/api/feeds")
def feeds():
    """WebSocket feed state for every book: live, resyncing, or disconnected, and when each last changed."""
    with database() as con:
        return service.feeds(con)


@app.get("/api/opportunities")
def opportunities(limit: int = 100):
    """The opportunity log, newest first, including gaps that are open right now."""
    with database() as con:
        return service.list_opportunities(con, limit)


@app.get("/api/closest")
def closest(limit: int = Query(default=10, ge=1, le=100)):
    with database() as con:
        return service.closest_gaps(con, limit=limit)


@app.get("/api/graph")
def market_graph(
    event: str = Query(default=graph.DEFAULT_EVENT, max_length=200, pattern=f"^{graph.SLUG.pattern}$"),
):
    try:
        snapshot = graph.graph_snapshot(event)
    except (requests.RequestException, ValueError):
        raise HTTPException(status_code=502, detail="Polymarket event data is unavailable")
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Polymarket event not found")
    return snapshot


@app.get("/api/treasury-benchmark")
def treasury_benchmark(holding_days: int = Query(ge=1)):
    """Treasury comparison for the holding period shown on pair detail."""
    today = datetime.now(service.EASTERN).date()
    return {"benchmark": treasury.current_benchmark(today, holding_days)}


@app.get("/api/results")
def results():
    """How many gaps showed up, how many survived fees, and how big the survivors were."""
    with database() as con:
        return service.results(con)


# The website pages. This has to come after the API routes.
app.mount("/", StaticFiles(directory=SITE_DIR, html=True), name="site")
