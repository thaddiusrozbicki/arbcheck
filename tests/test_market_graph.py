from dataclasses import replace
from decimal import Decimal

import pytest

from poller.market_graph import AboveMarket, ImplicationEdge, ResolutionRules, implication_edge


@pytest.fixture
def thresholds():
    rules = ResolutionRules("Policy rate", "percent", "2026-12", "Central bank statement",
                            "Use the upper bound, with identical cancellation rules")
    return (
        AboveMarket("above-4", Decimal("4"), rules, "https://example.test/rules/4"),
        AboveMarket("above-3", Decimal("3"), rules, "https://example.test/rules/3"),
    )


def test_higher_strict_threshold_implies_lower_threshold(thresholds):
    high, low = thresholds
    assert implication_edge(high, low) == ImplicationEdge(
        "above-4", "above-3", "implies", (high.rules_url, low.rules_url))
    assert implication_edge(low, high) is None
    assert implication_edge(high, replace(low, threshold=high.threshold)) is None


@pytest.mark.parametrize("field", ["measure", "unit", "observation_period", "source", "settlement_terms"])
def test_mismatched_resolution_rules_cannot_form_an_edge(thresholds, field):
    high, low = thresholds
    changed_rule = replace(low.rules, **{field: "different"})
    assert implication_edge(high, replace(low, rules=changed_rule)) is None
