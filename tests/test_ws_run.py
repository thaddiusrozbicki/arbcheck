"""Tests for the WebSocket runner: .env loading and the engine on live books."""

import os

from poller.ws_run import load_env


def test_load_env_fills_missing_values_only(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# comment\nARBCHECK_TEST_A=from-file\nARBCHECK_TEST_B = spaced \n\nNOT A LINE\n")
    monkeypatch.setenv("ARBCHECK_TEST_A", "already-set")
    monkeypatch.delenv("ARBCHECK_TEST_B", raising=False)
    load_env(path)
    assert os.environ["ARBCHECK_TEST_A"] == "already-set"
    assert os.environ["ARBCHECK_TEST_B"] == "spaced"
    monkeypatch.delenv("ARBCHECK_TEST_B")


def test_missing_env_file_is_fine(tmp_path):
    load_env(tmp_path / "nope.env")


# ---------- the engine on live WebSocket books ----------

import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from pairs import load_pairs
from poller import db
from poller.live import LiveCycleChecker
from poller.orderbook import AskLevel, OrderBook
from poller.ws_run import Engine

T0 = datetime(2026, 11, 30, 15, tzinfo=timezone.utc)


@pytest.fixture
def pair():
    pair = copy.deepcopy(load_pairs()[0])
    pair.update(rules_verified=True, fee_config={
        "verified": True, "source": "Test fixture only; not verified market rates",
        "kalshi": {"formula": "quadratic", "rate": "0.07", "rounding": "kalshi", "balance_precision": "0.01"},
        "polymarket": {"formula": "notional", "rate": "0", "rounding": "polymarket"},
    })
    return pair


class FakeFeed:
    def __init__(self, exchange, books=()):
        self.exchange, self.books = exchange, list(books)

    def order_books(self):
        if isinstance(self.books, Exception):
            raise self.books
        return self.books


def spec_example(pair, at=T0):
    """The example trade plan from the project brief, as the two feeds would hand it over."""
    kalshi = OrderBook("kalshi", pair["id"], pair["kalshi_ticker"], "YES",
                       (AskLevel(D("0.41"), D("80")), AskLevel(D("0.42"), D("40"))), at.isoformat())
    poly = OrderBook("polymarket", pair["id"], pair["poly_no_token"], "NO",
                     (AskLevel(D("0.55"), D("120")),), at.isoformat())
    return FakeFeed("kalshi", [kalshi]), FakeFeed("polymarket", [poly])


def engine_for(pair, feeds, tmp_path, clock=lambda: T0):
    con = db.connect(tmp_path / "site.db")
    engine = Engine(list(feeds), [pair], con, checker=LiveCycleChecker(clock=clock),
                    log_path=tmp_path / "opportunities.jsonl")
    return engine, con


def rows(con, table):
    return con.execute(f"SELECT * FROM {table}").fetchall()


def test_live_books_reproduce_the_spec_example(pair, tmp_path):
    engine, con = engine_for(pair, spec_example(pair), tmp_path)
    books, closed = engine.step()
    assert len(books) == 2 and closed == []
    [opened] = engine.checker.just_opened
    assert (opened.best_size, opened.best_profit) == (120, D("2.36"))
    assert len(rows(con, "latest_books")) == 2
    [opp] = rows(con, "opportunities")
    assert opp["end_reason"] == "open" and opp["pair_id"] == pair["id"]


def test_gap_closes_when_the_feed_stops_sending_books(pair, tmp_path):
    kalshi, poly = spec_example(pair)
    engine, con = engine_for(pair, (kalshi, poly), tmp_path)
    engine.step()
    poly.books = []   # Polymarket book resyncing or disconnected, so the feed hands over nothing
    _, closed = engine.step()
    assert [e["end_reason"] for e in closed] == ["stale"]
    assert [r["end_reason"] for r in rows(con, "opportunities")] == ["stale"]
    assert (tmp_path / "opportunities.jsonl").read_text().count("\n") == 1


def test_quotes_older_than_five_seconds_never_open_a_gap(pair, tmp_path):
    engine, con = engine_for(pair, spec_example(pair, at=T0 - timedelta(seconds=6)), tmp_path)
    engine.step()
    assert engine.checker.just_opened == [] and rows(con, "opportunities") == []
    assert len(rows(con, "latest_books")) == 2   # prices still reach the website


def test_unverified_pairs_show_prices_but_never_get_trade_plans(pair, tmp_path):
    pair["rules_verified"] = False
    engine, con = engine_for(pair, spec_example(pair), tmp_path)
    engine.step()
    assert not engine.checker.states and engine.checker.just_opened == []
    assert len(rows(con, "latest_books")) == 2 and rows(con, "opportunities") == []


def test_a_broken_feed_does_not_stop_the_other(pair, tmp_path):
    kalshi, poly = spec_example(pair)
    kalshi.books = RuntimeError("boom")
    engine, con = engine_for(pair, (kalshi, poly), tmp_path)
    books, _ = engine.step()
    assert [b.exchange for b in books] == ["polymarket"]


def test_checker_is_only_reconfigured_when_pairs_change(pair, tmp_path, monkeypatch):
    engine, _ = engine_for(pair, spec_example(pair), tmp_path)
    calls = []
    monkeypatch.setattr(engine.checker, "configure", lambda pairs: calls.append(len(pairs)))
    engine.set_pairs([copy.deepcopy(pair)])
    engine.set_pairs([dict(pair, name="renamed")])
    assert calls == [1]


def test_finish_saves_gaps_that_are_still_open(pair, tmp_path):
    engine, con = engine_for(pair, spec_example(pair), tmp_path)
    engine.step()
    [entry] = engine.finish()
    assert entry["end_reason"] == "still_open"
    assert [r["end_reason"] for r in rows(con, "opportunities")] == ["still_open"]


def test_each_gap_records_the_quotes_it_used(pair, tmp_path):
    from dataclasses import replace
    kalshi_feed, poly_feed = spec_example(pair)
    changed = (T0 - timedelta(seconds=4)).isoformat()
    kalshi_feed.books = [replace(b, source="websocket", updated_at=changed) for b in kalshi_feed.books]
    poly_feed.books = [replace(b, source="websocket", updated_at=changed) for b in poly_feed.books]
    engine, con = engine_for(pair, [kalshi_feed, poly_feed], tmp_path)
    engine.step()
    [entry] = engine.checker.open_entries()
    assert entry["quotes_at_open"] == entry["quotes_at_best"] == [
        {"exchange": "kalshi", "market": pair["kalshi_ticker"], "outcome": "YES", "price": "0.4100",
         "source": "websocket", "fetched_at": T0.isoformat(), "updated_at": changed},
        {"exchange": "polymarket", "market": pair["poly_no_token"], "outcome": "NO", "price": "0.5500",
         "source": "websocket", "fetched_at": T0.isoformat(), "updated_at": changed},
    ]
    import json
    [row] = rows(con, "opportunities")
    assert json.loads(row["data"])["quotes_at_best"][1]["market"] == pair["poly_no_token"]
    book_row = con.execute("SELECT source, updated_at FROM latest_books WHERE exchange = 'polymarket'").fetchone()
    assert tuple(book_row) == ("websocket", changed)
