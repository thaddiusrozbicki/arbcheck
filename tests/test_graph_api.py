import pytest
from fastapi.testclient import TestClient

from api import graph, main


class Response:
    def __init__(self, body):
        self.body = body
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


@pytest.fixture
def market_api(monkeypatch):
    descriptions = {}
    levels = [56, 50]
    event_slug = "bitcoin-thresholds-on-january-15"

    def get(url, timeout):
        assert url == f"{graph.EVENTS_API}/{event_slug}"
        return Response({"slug": event_slug, "title": "Bitcoin on January 15", "markets": [{
            "slug": f"bitcoin-above-{level}k-on-january-15",
            "question": f"Will Bitcoin be above ${level},000 on January 15?",
            "description": descriptions.get(level, graph.BTC_RULE),
            "endDate": "2027-01-15T17:00:00Z",
            "resolutionSource": "https://www.binance.com/en/trade/BTC_USDT",
            "active": True, "closed": False, "acceptingOrders": True,
            "conditionId": f"condition-{level}", "outcomes": '["No", "Yes"]',
            "clobTokenIds": f'["{level}1", "{level}2"]',
        } for level in levels]})

    def post(url, json, timeout):
        assert url == graph.BOOKS_API
        assert {request["token_id"] for request in json} == {f"{level}{side}" for level in levels for side in (1, 2)}

        def book(token, condition, price):
            return {"asset_id": token, "market": condition,
                    "asks": [{"price": str(price), "size": "10"}]}

        return Response([
            book("502", "condition-50", .98), book("561", "condition-56", .12),
            book("562", "condition-56", .89), book("501", "condition-56", .01),
            book("999", "condition-50", .001),
        ])

    graph.event_metadata.cache_clear()
    monkeypatch.setattr(graph.requests, "get", get)
    monkeypatch.setattr(graph.requests, "post", post)
    yield event_slug, levels, descriptions
    graph.event_metadata.cache_clear()


def test_graph_exposes_direction_official_rules_and_market_specific_asks(market_api):
    client = TestClient(main.app)
    result = client.get("/api/graph", params={"event": market_api[0]}).json()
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
    slug, _, descriptions = market_api
    descriptions[50] = "Different source and observation time."
    result = TestClient(main.app).get("/api/graph", params={"event": slug}).json()
    assert result["edges"] == []
    assert len(result["nodes"]) == 2


def test_graph_discovers_arbitrary_thresholds_and_links_neighbors(market_api):
    slug, levels, _ = market_api
    levels.append(53)
    result = TestClient(main.app).get("/api/graph", params={"event": slug}).json()
    nodes = {node["id"]: node["label"] for node in result["nodes"]}
    assert set(nodes.values()) == {"Above $56,000", "Above $53,000", "Above $50,000"}
    assert [(nodes[edge["source"]], nodes[edge["target"]]) for edge in result["edges"]] == [
        ("Above $56,000", "Above $53,000"),
        ("Above $53,000", "Above $50,000"),
    ]


def test_graph_rejects_invalid_event_slug():
    response = TestClient(main.app).get("/api/graph", params={"event": "../markets"})
    assert response.status_code == 422
