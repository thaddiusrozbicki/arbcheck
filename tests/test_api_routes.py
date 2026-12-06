"""Tests for api/main.py through a real HTTP client. Needs fastapi and httpx installed."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from api import main, service, treasury
from poller import db  # noqa: E402

PAIR = {"id": "fed", "name": "Fed hikes 25 bps in December", "category": "economics",
        "resolution_date": "2026-12-09", "active": True}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "site.db")
    monkeypatch.setattr(service, "load_pairs", lambda active_only=True: [PAIR])
    return TestClient(main.app)


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["last_book_at"] is None


def test_pairs_and_unknown_pair(client):
    assert client.get("/api/pairs").json()[0]["status"] == "no_data"
    assert client.get("/api/pairs/fed").status_code == 200
    assert client.get("/api/pairs/nope").status_code == 404


def test_log_and_results(client):
    assert client.get("/api/opportunities").json() == []
    closest = client.get("/api/closest").json()
    assert closest["closest"] == [] and closest["compared"] == 0
    assert client.get("/api/closest?limit=0").status_code == 422
    assert client.get("/api/results").json()["gaps_before_fees"] == 0


def test_pair_opportunities_route(client):
    entry = {
        "pair_id": "fed", "direction": "kalshi YES + polymarket NO",
        "opened_at": "2026-11-14T15:00:00+00:00", "last_seen_at": "2026-11-14T15:01:00+00:00",
        "closed_at": "2026-11-14T15:01:00+00:00", "end_reason": "gap_closed", "result": "tradable",
    }
    with main.database() as con:
        db.save_opportunities(con, [entry])
        con.commit()

    url = "/api/pairs/fed/opportunities"
    assert client.get(url).json() == [entry]
    assert client.get(url, params={"since": "2026-11-14T10:00:30-05:00"}).json() == [entry]
    assert client.get(url, params={"since": "2026-11-14T15:02:00Z"}).json() == []
    assert client.get(url, params={"since": "invalid"}).status_code == 422
    assert client.get("/api/pairs/fed/prices").json()["points"] == []
    assert client.get("/api/pairs/nope/prices").status_code == 404
    missing = client.get("/api/pairs/nope/opportunities")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "No pair called nope"}


def test_feeds(client):
    r = client.get("/api/feeds")
    assert r.status_code == 200
    assert r.json()["exchanges"] == {} and r.json()["books"] == []


def test_website_is_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "app.js" in r.text
    assert 'href="graph.html"' not in r.text
    assert client.get("/graph.html").status_code == 404
    assert 'id="timeline"' in client.get("/pair.html").text


def test_treasury_benchmark_route_passes_through_holding_period(client, monkeypatch):
    monkeypatch.setattr(treasury, "current_benchmark", lambda as_of, days: {"holding_days": days})
    assert client.get("/api/treasury-benchmark?holding_days=25").json() == {
        "benchmark": {"holding_days": 25},
    }
    assert client.get("/api/treasury-benchmark?holding_days=0").status_code == 422
    assert 'id="treasury-benchmark"' in client.get("/pair.html").text
