import json
from datetime import timedelta

from poller.livebook import RawLog
from poller.replay import frame_json, replay_websocket, websocket_records
from test_ws_kalshi import AT, delta, snapshot
from test_ws_polymarket import book_msg, change_msg


def test_replay_saved_updates_reach_only_their_market_and_outcome(tmp_path):
    pairs = [
        {"id": "first", "kalshi_ticker": "FIRST", "poly_yes_token": "111", "poly_no_token": "112"},
        {"id": "second", "kalshi_ticker": "SECOND", "poly_yes_token": "221", "poly_no_token": "222"},
    ]
    kalshi = RawLog(tmp_path, "kalshi_ws")
    poly = RawLog(tmp_path, "polymarket_ws")
    kalshi.write(snapshot(1, yes=[("0.40", "5")], no=[("0.50", "5")], ticker="FIRST"), AT)
    kalshi.write(snapshot(2, yes=[("0.30", "5")], no=[("0.65", "5")], ticker="SECOND"), AT)
    poly.write(json.dumps([book_msg("112", asks=[("0.58", "5")]),
                           book_msg("222", asks=[("0.60", "5")])]), AT)

    kalshi_update = AT + timedelta(seconds=1)
    poly_update = AT + timedelta(seconds=2)
    kalshi.write(delta(3, "no", "0.55", "4", ticker="FIRST"), kalshi_update)
    poly.write(json.dumps(change_msg(("222", "0.57", "4", "SELL", "", "0.57"))), poly_update)

    day = AT.date().isoformat()
    streams = {"kalshi": websocket_records(kalshi.folder, day),
               "polymarket": websocket_records(poly.folder, day)}
    frames = list(replay_websocket(streams, pairs))
    quotes = {
        (row["pair_id"], row["exchange"], row["market"], row["outcome"]):
        (row["best_ask"], row["quote_at"])
        for row in frame_json(frames[-1])["quotes"]
    }
    assert quotes == {
        ("first", "kalshi", "FIRST", "YES"): ("0.45", kalshi_update.isoformat()),
        ("first", "kalshi", "FIRST", "NO"): ("0.60", AT.isoformat()),
        ("second", "kalshi", "SECOND", "YES"): ("0.35", AT.isoformat()),
        ("second", "kalshi", "SECOND", "NO"): ("0.70", AT.isoformat()),
        ("first", "polymarket", "112", "NO"): ("0.58", AT.isoformat()),
        ("second", "polymarket", "222", "NO"): ("0.57", poly_update.isoformat()),
    }
