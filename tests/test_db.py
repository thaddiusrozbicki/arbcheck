"""Tests for poller/db.py, the database the poller writes and the website reads."""

import json
from decimal import Decimal as D

from poller import db
from poller.orderbook import AskLevel, OrderBook


def book(outcome, price, at, exchange="kalshi", pair="fed"):
    return OrderBook(exchange, pair, "MKT", outcome, (AskLevel(D(price), D("100")),), at)


def entry(end_reason="open", closed_at=None, result="tradable", opened="2026-11-14T15:00:00+00:00"):
    return {"pair_id": "fed", "direction": "kalshi YES + polymarket NO", "opened_at": opened,
            "last_seen_at": opened, "closed_at": closed_at, "end_reason": end_reason, "result": result,
            "best_net_edge": "0.0200", "max_size": 100, "best_trade_profit": "2.0000"}


def test_connect_creates_tables(tmp_path):
    con = db.connect(tmp_path / "a.db")
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"latest_books", "opportunities"} <= names
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_newer_book_replaces_older_but_not_the_reverse(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.save_books(con, [book("YES", "0.41", "2026-11-14T15:00:10+00:00")])
    db.save_books(con, [book("YES", "0.45", "2026-11-14T15:00:00+00:00")])  # older, ignored
    row = con.execute("SELECT asks, fetched_at FROM latest_books").fetchone()
    assert json.loads(row["asks"]) == [["0.41", "100"]]
    db.save_books(con, [book("YES", "0.43", "2026-11-14T15:00:20+00:00")])  # newer, replaces
    assert json.loads(con.execute("SELECT asks FROM latest_books").fetchone()["asks"]) == [["0.43", "100"]]


def test_open_gap_is_updated_in_place_when_it_closes(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.save_opportunities(con, [entry("open")])
    db.save_opportunities(con, [entry("gap_closed", closed_at="2026-11-14T15:00:30+00:00")])
    rows = con.execute("SELECT end_reason, closed_at FROM opportunities").fetchall()
    assert [(r["end_reason"], r["closed_at"]) for r in rows] == [("gap_closed", "2026-11-14T15:00:30+00:00")]


def test_leftover_open_gaps_become_stale_at_startup(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.save_opportunities(con, [entry("open")])
    assert db.mark_open_as_stale(con) == 1
    row = con.execute("SELECT end_reason, data FROM opportunities").fetchone()
    assert row["end_reason"] == "stale"
    assert json.loads(row["data"])["end_reason"] == "stale"


def test_backfill_never_overwrites_live_rows(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.save_opportunities(con, [entry("gap_closed", closed_at="2026-11-14T15:00:30+00:00")])
    db.save_opportunities(con, [entry("still_open")], overwrite=False)
    assert con.execute("SELECT end_reason FROM opportunities").fetchone()[0] == "gap_closed"


def test_save_cycle_never_raises(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.save_cycle(con, [], [{"pair_id": "broken"}], [])  # missing fields, must only log
    assert con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 0


def test_backfill_replays_with_explicit_fees(tmp_path):
    from poller.fees import ConfiguredFeeModel
    from test_opportunities import cycle, GAP, T0

    raw = tmp_path / "raw"
    raw.mkdir()
    for i, record in enumerate(cycle(T0, GAP)):
        (raw / f"{i}.json").write_text(json.dumps(record))
    model = ConfiguredFeeModel.from_config({
        "kalshi": {"formula": "quadratic", "rate": "0.07", "round_up_to": "0.01"},
        "polymarket": {"formula": "notional", "rate": "0", "round_up_to": "0.0001"},
    })
    con = db.connect(tmp_path / "site.db")
    try:
        assert db.backfill(con, raw, fee_model=model) == 1
        assert con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1
    finally:
        con.close()


def test_feed_status_is_replaced_per_exchange(tmp_path):
    con = db.connect(tmp_path / "a.db")
    row = {"pair_id": "fed", "outcome": "YES", "market": "111", "state": "live",
           "updated_at": "2026-11-16T15:00:00+00:00", "last_heard": "2026-11-16T15:00:01+00:00"}
    db.save_feed_status(con, "polymarket", [row, dict(row, outcome="NO", market="222")], "2026-11-16T15:00:02+00:00")
    db.save_feed_status(con, "kalshi", [dict(row, market="KXFED")], "2026-11-16T15:00:02+00:00")
    db.save_feed_status(con, "polymarket", [dict(row, state="resyncing")], "2026-11-16T15:00:07+00:00")
    rows = con.execute("SELECT exchange, outcome, state FROM feed_status ORDER BY exchange, outcome").fetchall()
    assert [tuple(r) for r in rows] == [("kalshi", "YES", "live"), ("polymarket", "YES", "resyncing")]


def test_book_source_and_change_time_are_saved(tmp_path):
    from dataclasses import replace
    con = db.connect(tmp_path / "a.db")
    at = "2026-11-30T15:00:00+00:00"
    db.save_books(con, [replace(book("YES", "0.41", at), source="websocket",
                                updated_at="2026-11-30T14:59:58+00:00")])
    row = con.execute("SELECT source, updated_at FROM latest_books").fetchone()
    assert (row["source"], row["updated_at"]) == ("websocket", "2026-11-30T14:59:58+00:00")


def test_old_database_files_get_the_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE latest_books (pair_id TEXT NOT NULL, exchange TEXT NOT NULL, outcome TEXT NOT NULL,"
                " market TEXT, asks TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (pair_id, exchange, outcome))")
    old.execute("INSERT INTO latest_books VALUES ('fed', 'kalshi', 'YES', 'M', '[]', '2026-11-01T00:00:00+00:00')")
    old.commit()
    old.close()
    con = db.connect(path)
    row = con.execute("SELECT * FROM latest_books").fetchone()
    assert row["fetched_at"] == "2026-11-01T00:00:00+00:00" and row["source"] is None
    db.connect(path).close()   # running it again is fine


def test_prices_are_saved_on_change_and_heartbeat(tmp_path):
    con = db.connect(tmp_path / "a.db")
    t = "2026-11-14T15:00:{:02d}+00:00"
    assert db.save_prices(con, [book("YES", "0.41", t.format(0))]) == 1
    assert db.save_prices(con, [book("YES", "0.41", t.format(5))]) == 0     # same price, heartbeat not due
    assert db.save_prices(con, [book("YES", "0.42", t.format(10))]) == 1    # changed
    assert db.save_prices(con, [book("YES", "0.42", "2026-11-14T15:01:10+00:00")]) == 1  # heartbeat
    empty = OrderBook("kalshi", "fed", "MKT", "YES", (), "2026-11-14T15:01:20+00:00")
    assert db.save_prices(con, [empty]) == 1
    rows = con.execute("SELECT at, best_ask FROM price_points ORDER BY at").fetchall()
    assert [r["best_ask"] for r in rows] == ["0.41", "0.42", "0.42", None]


def test_backfilled_prices_slot_in_before_newer_live_ones(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.save_prices(con, [book("YES", "0.50", "2026-11-20T00:00:00+00:00")])
    assert db.save_prices(con, [book("YES", "0.41", "2026-11-14T15:00:00+00:00")], {}) == 1
    assert db.save_prices(con, [book("YES", "0.50", "2026-11-20T00:00:00+00:00")]) == 0


def test_save_cycle_records_prices(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.save_cycle(con, [book("YES", "0.41", "2026-11-14T15:00:00+00:00")], [], [])
    assert con.execute("SELECT COUNT(*) FROM price_points").fetchone()[0] == 1
