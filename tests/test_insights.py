"""Tests for the pair page and Results page additions: feed status, rule reviews, approval,
annualized returns, executable depth, and gap lifespans. Every expected number is worked out by hand."""

import copy
import json
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from api import service
from poller import db
from poller.orderbook import AskLevel, OrderBook

NOW = datetime(2026, 11, 14, 15, 0, 0, tzinfo=timezone.utc)
FEES = {
    "verified": True, "source": "Test fixture only",
    "kalshi": {"formula": "quadratic", "rate": "0.07", "rounding": "kalshi", "balance_precision": "0.01"},
    "polymarket": {"formula": "notional", "rate": "0", "rounding": "polymarket"},
}
PAIR = {"id": "fed", "name": "Fed hikes 25 bps in December", "category": "economics",
        "resolution_date": "2026-12-09", "kalshi_ticker": "KXFED-H25", "poly_slug": "fed-hike",
        "kalshi_rules_url": "https://kalshi.com/markets/kxfed", "poly_rules_url": "https://polymarket.com/event/fed",
        "rule_notes": "Both resolve on the FOMC statement.", "active": True,
        "rules_verified": True, "fee_config": FEES}


def books_at(at):
    def b(exchange, outcome, levels):
        return OrderBook(exchange, "fed", f"{exchange}-{outcome}", outcome,
                         tuple(AskLevel(D(p), D(s)) for p, s in levels), at.isoformat())
    return [b("kalshi", "YES", (("0.41", "80"), ("0.42", "150"))), b("polymarket", "NO", (("0.55", "120"),)),
            b("kalshi", "NO", (("0.60", "100"),)), b("polymarket", "YES", (("0.46", "500"),))]


def site_db(tmp_path):
    con = db.connect(tmp_path / "site.db")
    db.save_books(con, books_at(NOW - timedelta(seconds=1)))
    con.commit()
    return con


def feed_row(exchange, outcome, state, checked_at=NOW):
    return {"pair_id": "fed", "outcome": outcome, "market": f"{exchange}-{outcome}", "state": state,
            "updated_at": checked_at.isoformat(), "last_heard": checked_at.isoformat()}


def set_feed(con, exchange, rows, checked_at=NOW):
    db.save_feed_status(con, exchange, rows, checked_at.isoformat())


# ---------- annualized returns ----------

def test_simple_and_compounded_annualized():
    simple, compounded = service.annualized(0.02, 23)
    assert round(simple, 4) == round(0.02 * 365 / 23, 4) == 0.3174
    assert round(compounded, 4) == round(1.02 ** (365 / 23) - 1, 4) == 0.3692
    assert service.annualized(0.02, None) == (None, None)
    assert service.annualized(-1.0, 10) == (None, None)


def test_trade_plan_shows_both_annualized_returns(tmp_path):
    d = service.pair_detail(site_db(tmp_path), "fed", pairs=[PAIR], now=NOW, reviews={})
    plan = d["trade_plan"]
    ret = plan["return_pct"] / 100   # rounded to 2 decimals, so allow for that below
    days = d["days_to_resolution"]
    assert abs(plan["annualized_pct"] - ret * 365 / days * 100) < 0.1
    assert abs(plan["compounded_pct"] - ((1 + ret) ** (365 / days) - 1) * 100) < 0.15
    assert plan["compounded_pct"] > plan["annualized_pct"] > plan["return_pct"]


# ---------- feed status hides and restores plans ----------

def test_resyncing_book_hides_the_plan_then_it_comes_back(tmp_path):
    con = site_db(tmp_path)
    set_feed(con, "polymarket", [feed_row("polymarket", "NO", "resyncing"), feed_row("polymarket", "YES", "live")])
    d = service.pair_detail(con, "fed", pairs=[PAIR], now=NOW, reviews={})
    assert d["status"] == "resyncing"
    assert d["trade_plan"] is None
    assert d["feed_active"] is True
    assert service.list_pairs(con, pairs=[PAIR], now=NOW)[0]["status"] == "resyncing"

    set_feed(con, "polymarket", [feed_row("polymarket", "NO", "live"), feed_row("polymarket", "YES", "live")])
    d = service.pair_detail(con, "fed", pairs=[PAIR], now=NOW, reviews={})
    assert d["status"] == "trade_plan_ready"
    assert d["trade_plan"] is not None


def test_disconnected_book_hides_the_plan(tmp_path):
    con = site_db(tmp_path)
    set_feed(con, "polymarket", [feed_row("polymarket", "NO", "disconnected")])
    assert service.pair_detail(con, "fed", pairs=[PAIR], now=NOW, reviews={})["status"] == "feed_disconnected"


def test_old_feed_rows_are_ignored_when_the_runner_is_off(tmp_path):
    con = site_db(tmp_path)
    old = NOW - timedelta(seconds=service.FEED_STATUS_MAX_AGE + 30)
    set_feed(con, "polymarket", [feed_row("polymarket", "NO", "resyncing", old)], checked_at=old)
    d = service.pair_detail(con, "fed", pairs=[PAIR], now=NOW, reviews={})
    assert d["status"] == "trade_plan_ready"
    assert d["feed_active"] is False
    assert d["feed"][0]["current"] is False


def test_kalshi_row_for_one_side_covers_the_whole_market():
    feed = {("fed", "kalshi", "YES"): {"state": "resyncing", "current": True, "last_heard": NOW.isoformat()}}
    assert service.book_feed_state(feed, "fed", "kalshi", "NO") == "resyncing"
    assert service.book_feed_state(feed, "fed", "polymarket", "NO") is None


def test_missing_feed_table_is_fine(tmp_path):
    import sqlite3
    con = sqlite3.connect(tmp_path / "old.db")
    con.row_factory = sqlite3.Row
    assert service.load_feed_status(con, NOW) == {}


# ---------- rule reviews and approval ----------

def write_reviews(path, *reviews):
    path.write_text("\n".join(json.dumps(r) for r in reviews) + "\nnot json\n")


def review(pair, verdict, reviewed_at, **extra):
    return {"pair_id": pair["id"], "reviewed_at": reviewed_at, "pair_sha256": service.pair_fingerprint(pair),
            "model": "test-model", "status": "completed", "verdict": verdict, "confidence": 0.8,
            "summary": f"Checker says {verdict}.", "uncertainties": [],
            "sources": [{"id": "kalshi_market", "exchange": "kalshi", "url": "https://k", "text": "long text"}],
            "differences": [{"category": "cancellation", "description": "Cancelled meeting handled differently",
                             "scenario": "Meeting cancelled", "kalshi": {"source_id": "kalshi_terms", "quote": "no change"},
                             "polymarket": {"source_id": "polymarket_market", "quote": "next meeting"}}], **extra}


def test_newest_review_wins_and_source_text_is_left_out(tmp_path):
    path = tmp_path / "reviews.jsonl"
    write_reviews(path, review(PAIR, "different", "2026-11-15T10:00:00+00:00"),
                  review(PAIR, "uncertain", "2026-11-16T10:00:00+00:00"))
    reviews = service.load_rule_reviews(path)
    shown = service.rule_review_json(PAIR, reviews["fed"])
    assert shown["verdict"] == "uncertain"
    assert shown["outdated"] is False
    assert shown["differences"][0]["kalshi_quote"] == "no change"
    assert shown["sources"] == [{"exchange": "kalshi", "url": "https://k"}]
    assert "text" not in json.dumps(shown["sources"])


def test_review_is_flagged_when_the_pair_changed(tmp_path):
    changed = {**PAIR, "rule_notes": "Edited after the review."}
    assert service.rule_review_json(changed, review(PAIR, "equivalent", "2026-11-16T10:00:00+00:00"))["outdated"] is True


def test_missing_review_file():
    assert service.load_rule_reviews("/nonexistent/reviews.jsonl") == {}
    assert service.rule_review_json(PAIR, None) is None


def test_pair_detail_includes_review_and_approval(tmp_path):
    reviews = {"fed": review(PAIR, "equivalent", "2026-11-16T10:00:00+00:00")}
    d = service.pair_detail(site_db(tmp_path), "fed", pairs=[PAIR], now=NOW, reviews=reviews)
    assert d["rule_review"]["verdict"] == "equivalent"
    assert d["approval"] == {"rules_approved": True, "fees_reviewed": True, "fee_source": "Test fixture only"}
    unapproved = {**PAIR, "rules_verified": False}
    d = service.pair_detail(site_db(tmp_path), "fed", pairs=[unapproved], now=NOW, reviews={})
    assert d["approval"]["rules_approved"] is False
    assert d["approval"]["fees_reviewed"] is False


# ---------- lifespans ----------

def test_kaplan_meier_by_hand():
    # Closed at 10s and 20s. Lost track at 15s and 30s.
    samples = [(10, True), (15, False), (20, True), (30, False)]
    curve = service.kaplan_meier(samples)
    # At 10s, 4 at risk and 1 closes: 3/4. At 20s, 2 at risk (20 and 30) and 1 closes: 3/4 * 1/2.
    assert curve == [(0.0, 1.0), (10, 0.75), (20, 0.375)]
    assert service.survival_at(curve, 15) == 0.75
    assert service.median_lifespan(curve) == 20
    assert service.median_lifespan([(0.0, 1.0), (10, 0.75)]) is None


def test_lifespan_of_closed_and_lost_gaps():
    closed = {"opened_at": "2026-11-14T15:00:00+00:00", "closed_at": "2026-11-14T15:00:40+00:00",
              "last_seen_at": "2026-11-14T15:00:30+00:00", "end_reason": "gap_closed"}
    lost = {**closed, "end_reason": "stale", "closed_at": None}
    assert service.lifespan(closed) == (40.0, True)
    assert service.lifespan(lost) == (30.0, False)
    assert service.lifespan({"opened_at": "bad"}) is None


# ---------- results ----------

def entry(opened, closed, end_reason, result, size, net="0.0200", prices=("0.4100", "0.5500"), fee="0.0169"):
    return {"pair_id": "fed", "direction": "kalshi YES + polymarket NO", "opened_at": opened,
            "last_seen_at": closed or opened, "closed_at": closed, "end_reason": end_reason, "result": result,
            "best_prices": list(prices), "best_fee": fee, "best_net_edge": net, "best_gross_edge": "0.0400",
            "max_size": size, "best_trade_size": size, "best_trade_profit": "1.0000"}


def test_results_depth_returns_and_lifespans(tmp_path):
    con = db.connect(tmp_path / "site.db")
    db.save_opportunities(con, [
        entry("2026-11-14T14:00:00+00:00", "2026-11-14T14:00:10+00:00", "gap_closed", "tradable", 120),
        entry("2026-11-14T14:10:00+00:00", "2026-11-14T14:10:20+00:00", "gap_closed", "below_minimum", 3, net="0.0050"),
        entry("2026-11-14T14:20:00+00:00", "2026-11-14T14:20:15+00:00", "stale", "fees_wiped_it_out", 50, net="-0.0010"),
        entry("2026-11-14T14:30:00+00:00", "2026-11-14T14:30:30+00:00", "still_open", "tradable", 8),
    ])
    con.commit()
    r = service.results(con, now=NOW, pairs=[PAIR])
    assert (r["gaps_before_fees"], r["survived_fees"], r["survived_fees_pct"]) == (4, 3, 75.0)
    # 120 and 8 contracts are at least 5. The 3-contract survivor can't be placed.
    assert (r["survived_at_depth"], r["survived_at_depth_pct"], r["tradable_at_depth"]) == (2, 50.0, 2)
    life = r["lifespans"]
    assert (life["gaps"], life["seen_closing"], life["lost_track"]) == (4, 2, 2)
    # Same shape as the hand example above: closes at 10s and 20s, lost at 15s and 30s.
    assert life["median_seconds"] == 20
    assert life["still_open_after"][0] == {"seconds": 10, "pct": 75.0}
    # Survivor returns per pair: 0.02/0.9769 twice and 0.005/0.9769, held 25 days to Dec 9.
    ret = 0.02 / (0.41 + 0.55 + 0.0169)
    assert abs(r["median_annualized_pct"] - ret * 365 / 25 * 100) < 0.01
    assert abs(r["median_compounded_pct"] - ((1 + ret) ** (365 / 25) - 1) * 100) < 0.01


def test_results_with_no_gaps(tmp_path):
    r = service.results(db.connect(tmp_path / "site.db"), now=NOW, pairs=[PAIR])
    assert r["gaps_before_fees"] == 0
    assert r["survived_at_depth_pct"] is None
    assert r["lifespans"]["median_seconds"] is None


# ---------- poller: unapproved pairs still show prices ----------

def test_unapproved_pair_prices_reach_the_website_but_never_get_sized(monkeypatch, tmp_path):
    import pytest
    import poller.opportunities as opp
    from poller import run
    from poller.live import LiveCycleChecker

    pair = {**copy.deepcopy(PAIR), "rules_verified": False, "poly_no_token": "pm-no", "poly_yes_token": "pm-yes"}
    at = NOW.isoformat()
    monkeypatch.setattr(run, "load_pairs", lambda: [pair])
    monkeypatch.setitem(run.COLLECTORS, "kalshi", lambda p: [{
        "pair_id": p["id"], "ticker": p["kalshi_ticker"], "fetched_at": at,
        "book": {"no_dollars": [["0.59", "80"]], "yes_dollars": []}}])
    monkeypatch.setitem(run.COLLECTORS, "polymarket", lambda p: [{
        "pair_id": p["id"], "outcome": "NO", "fetched_at": at,
        "book": {"asset_id": "pm-no", "asks": [{"price": "0.55", "size": "120"}]}}])

    def forbidden(*args, **kwargs):
        pytest.fail("Sizing an unapproved pair")
    monkeypatch.setattr(opp, "size_direction", forbidden)

    checker = LiveCycleChecker(clock=lambda: NOW)
    run._cycle_books.clear()
    assert run.poll_once(checker) == []  # nothing unapproved goes on to sizing
    shown = list(run._cycle_books)       # but every price is kept for the website
    assert {(b.exchange, b.outcome) for b in shown} == {("kalshi", "YES"), ("kalshi", "NO"), ("polymarket", "NO")}
    assert checker.check_cycle(shown) == []
    assert not checker.just_opened

    con = db.connect(tmp_path / "site.db")
    db.save_cycle(con, shown, [], checker.open_entries())
    assert service.health(con, pairs=[pair], now=NOW)["seconds_since_last_book"] == 0
    [shown] = service.list_pairs(con, pairs=[pair], now=NOW)
    assert shown["status"] == "not_verified"
    assert shown["best"]["kalshi_price"] == 0.41


def test_feed_that_never_connected_does_not_hide_plans(tmp_path):
    con = site_db(tmp_path)
    row = {**feed_row("kalshi", "YES", "disconnected"), "last_heard": None, "updated_at": None}
    set_feed(con, "kalshi", [row])
    d = service.pair_detail(con, "fed", pairs=[PAIR], now=NOW, reviews={})
    assert d["status"] == "trade_plan_ready"
    assert d["trade_plan"] is not None
