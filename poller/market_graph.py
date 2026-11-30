from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class ResolutionRules:
    measure: str
    unit: str
    observation_period: str
    source: str
    settlement_terms: str


@dataclass(frozen=True)
class AboveMarket:
    market_id: str
    threshold: Decimal
    rules: ResolutionRules
    rules_url: str


@dataclass(frozen=True)
class ImplicationEdge:
    source: str
    target: str
    label: str
    rule_links: tuple[str, str]


def implication_edge(source: AboveMarket, target: AboveMarket) -> ImplicationEdge | None:
    rules = source.rules
    if (not all(value.strip() for value in (
            rules.measure, rules.unit, rules.observation_period, rules.source,
            rules.settlement_terms, source.market_id, target.market_id,
            source.rules_url, target.rules_url))
            or source.market_id == target.market_id
            or rules != target.rules
            or not (source.threshold.is_finite() and target.threshold.is_finite())
            or source.threshold <= target.threshold):
        return None
    return ImplicationEdge(source.market_id, target.market_id, "implies",
                           (source.rules_url, target.rules_url))
