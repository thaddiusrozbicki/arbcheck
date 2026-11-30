"""Tests for scripts/score_rule_checker.py."""

import json

from scripts.score_rule_checker import load_latest_reviews, main, manual_verdict, note_categories, score


def pair(pid, approved, notes="", **extra):
    return {"id": pid, "rules_verified": approved, "rule_notes": notes, "active": True, **extra}


def review(pid, verdict, status="completed", categories=(), at="2026-11-16T10:00:00+00:00"):
    return {"pair_id": pid, "verdict": verdict, "status": status, "confidence": 0.9, "reviewed_at": at,
            "differences": [{"category": c} for c in categories]}


def test_manual_verdicts():
    assert manual_verdict(pair("a", True)) == "equivalent"
    assert manual_verdict(pair("a", False)) == "not_equivalent"
    assert manual_verdict(pair("a", False, manual_verdict="uncertain")) == "uncertain"


def test_note_keywords():
    notes = "Kalshi treats cancellation as no change. Polymarket rounds unusual moves up to a 25-bp bracket."
    assert note_categories(notes) == {"cancellation", "threshold"}


def test_scores_agreement_and_flags_dangerous_misses():
    pairs = [pair("safe", True), pair("risky", False, "Cancellation differs."),
             pair("cautious", True), pair("broken", False), pair("unreviewed", False)]
    reviews = {
        "safe": review("safe", "equivalent"),
        "risky": review("risky", "equivalent"),          # checker says fine, team says no
        "cautious": review("cautious", "uncertain"),     # team says fine, checker unsure
        "broken": review("broken", "equivalent", status="failed"),  # failed reviews never count as safe
    }
    report = score(pairs, reviews)
    assert report["pairs_scored"] == 4
    assert report["agreement"] == 2
    assert report["agreement_pct"] == 50.0
    assert report["dangerous_misses"] == ["risky"]
    assert report["too_cautious"] == ["cautious"]
    assert report["failed_reviews"] == ["broken"]
    assert report["pairs_without_review"] == ["unreviewed"]
    risky = next(r for r in report["pairs"] if r["pair_id"] == "risky")
    assert risky["possibly_missed"] == ["cancellation"]


def test_newest_review_per_pair_wins(tmp_path):
    path = tmp_path / "reviews.jsonl"
    path.write_text("\n".join([
        json.dumps(review("a", "different", at="2026-11-15T10:00:00+00:00")),
        json.dumps(review("a", "equivalent", at="2026-11-16T10:00:00+00:00")),
        "not json",
    ]))
    assert load_latest_reviews(path)["a"]["verdict"] == "equivalent"


def test_command_writes_a_report(tmp_path, capsys=None):
    pairs_path, reviews_path, out = tmp_path / "pairs.json", tmp_path / "reviews.jsonl", tmp_path / "score.json"
    pairs_path.write_text(json.dumps([pair("a", False, "Postponed games settle differently.")]))
    reviews_path.write_text(json.dumps(review("a", "different", categories=["postponement"])) + "\n")
    assert main(["--pairs", str(pairs_path), "--reviews", str(reviews_path), "--json", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["agreement"] == 1
    assert report["pairs"][0]["possibly_missed"] == []
    assert main(["--pairs", str(pairs_path), "--reviews", str(tmp_path / "none.jsonl")]) == 1
