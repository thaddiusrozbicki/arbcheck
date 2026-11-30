import pytest
from fastapi.testclient import TestClient

from api import graph, main


class Response:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


@pytest.fixture
def market_api(monkeypatch):
    descriptions = {}
    terms = ('Binance 1 minute candle for BTC/USDT closing at 12:00 ET. The '
             'final "Close" price higher than the price specified in the title determines YES.')

    def get(url, params, timeout):
        assert url == graph.GAMMA_API
        slug = params["slug"]
        level = 56 if slug == graph.slug_for(56000) else 50
        return Response([{
            "slug": slug, "question": f"Will Bitcoin be above ${level},000 on December 1?",
            "description": descriptions.get(level, terms), "endDate": graph.OBSERVATION,
            "active": True, "closed": False, "acceptingOrders": True,
            "conditionId": f"condition-{level}", "outcomes": '["No", "Yes"]',
            "clobTokenIds": f'["{level}1", "{level}2"]',
        }])

    def post(url, json, timeout):
        assert url == graph.BOOKS_API
        assert {request["token_id"] for request in json} == {"561", "562", "501", "502"}

        def book(token, condition, price):
            return {"asset_id": token, "market": condition,
                    "asks": [{"price": str(price), "size": "10"}]}

        return Response([
            book("502", "condition-50", .98), book("561", "condition-56", .12),
            book("562", "condition-56", .89), book("501", "condition-56", .01),
            book("999", "condition-50", .001),
        ])

    graph.market_metadata.cache_clear()
    monkeypatch.setattr(graph.requests, "get", get)
    monkeypatch.setattr(graph.requests, "post", post)
    yield descriptions
    graph.market_metadata.cache_clear()


def test_graph_exposes_direction_official_rules_and_market_specific_asks(market_api):
    client = TestClient(main.app)
    result = client.get("/api/graph").json()
    source, target = result["nodes"]
    [edge] = result["edges"]
    assert (edge["source"], edge["target"], edge["label"]) == (source["id"], target["id"], "implies")
    assert edge["rule_links"] == [source["rules_url"], target["rules_url"]]
    assert all(node["rules_url"].startswith("https://polymarket.com/event/") for node in (source, target))
    assert source["quotes"]["YES"]["ask"] == .89
    assert source["quotes"]["NO"]["ask"] == .12
    assert target["quotes"]["YES"]["ask"] == .98
    assert target["quotes"]["NO"] is None
    assert 'id="market-graph"' in client.get("/graph.html").text
    assert 'href="graph.html"' in client.get("/").text


def test_changed_settlement_rules_hide_the_edge(market_api):
    market_api[50] = "Different source and observation time."
    result = TestClient(main.app).get("/api/graph").json()
    assert result["edges"] == []
    assert len(result["nodes"]) == 2
