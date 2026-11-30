"""Score the AI rule checker against the team's own verdicts.

The checker (scripts/check_rules.py) writes reviews to data/derived/rule_reviews.jsonl.
This compares the newest review for each pair with the team's manual verdict and reports
how often they agree and what the checker missed.

    python -m scripts.score_rule_checker
    python -m scripts.score_rule_checker --json data/derived/rule_checker_score.json

Manual verdicts come from pairs.json. A pair's "manual_verdict" field (equivalent, different,
or uncertain) is used when it's there. Otherwise "rules_verified": true counts as equivalent
and anything else counts as not equivalent.

The question that matters for trading is whether a pair is safe to treat as one event, so the
main score is that yes/no answer. The worst mistake is the checker calling a pair equivalent
when the team said it isn't, because that's how a fake arbitrage would get through.
"""

import argparse
import json
from pathlib import Path

from pairs import PAIRS_PATH, load_pairs

REVIEWS_PATH = Path("data/derived/rule_reviews.jsonl")
VERDICTS = ("equivalent", "different", "uncertain")

# Words in the team's rule notes that point at each kind of difference the checker reports.
# This is a rough keyword match, only meant to flag notes worth a second look.
NOTE_KEYWORDS = {
    "cancellation": ("cancel",),
    "postponement": ("postpon", "delay", "reschedul"),
    "deadline": ("deadline", "time zone", "timezone", "expiration", "end date"),
    "resolution_source": ("resolution source", "media call", "certif", "associated press", "sworn",
                          "inaugurat", "official"),
    "threshold": ("round", "threshold", "bracket", "basis point", " bp", "at or above"),
    "ties": ("tie", "50-50", "50/50", "shared winner"),
}


def load_latest_reviews(path: Path) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    if not path.exists():
        return latest
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            review = json.loads(line)
        except ValueError:
            continue
        pid = review.get("pair_id") if isinstance(review, dict) else None
        if not isinstance(pid, str):
            continue
        if pid not in latest or str(review.get("reviewed_at", "")) >= str(latest[pid].get("reviewed_at", "")):
            latest[pid] = review
    return latest


def manual_verdict(pair: dict) -> str:
    verdict = pair.get("manual_verdict")
    if verdict in VERDICTS:
        return verdict
    return "equivalent" if pair.get("rules_verified") is True else "not_equivalent"


def note_categories(notes: str) -> set[str]:
    text = (notes or "").lower()
    return {category for category, words in NOTE_KEYWORDS.items() if any(w in text for w in words)}


def score(pairs: list[dict], reviews: dict[str, dict]) -> dict:
    rows, missing = [], []
    for pair in pairs:
        review = reviews.get(pair["id"])
        if review is None:
            missing.append(pair["id"])
            continue
        manual = manual_verdict(pair)
        checker = review.get("verdict", "uncertain")
        completed = review.get("status") == "completed"
        checker_safe = completed and checker == "equivalent"
        manual_safe = manual == "equivalent"
        flagged = {d.get("category") for d in review.get("differences") or [] if isinstance(d, dict)}
        in_notes = note_categories(pair.get("rule_notes", ""))
        rows.append({
            "pair_id": pair["id"],
            "manual": manual,
            "checker": checker,
            "confidence": review.get("confidence"),
            "review_status": review.get("status"),
            "agrees": checker_safe == manual_safe,
            "exact_match": manual in VERDICTS and checker == manual,
            "dangerous_miss": checker_safe and not manual_safe,
            "too_cautious": manual_safe and not checker_safe,
            "checker_flagged": sorted(c for c in flagged if c),
            "notes_mention": sorted(in_notes),
            "possibly_missed": sorted(in_notes - flagged),
        })

    scored = len(rows)
    agree = sum(r["agrees"] for r in rows)
    return {
        "pairs_scored": scored,
        "pairs_without_review": missing,
        "agreement": agree,
        "agreement_pct": round(100 * agree / scored, 1) if scored else None,
        "dangerous_misses": [r["pair_id"] for r in rows if r["dangerous_miss"]],
        "too_cautious": [r["pair_id"] for r in rows if r["too_cautious"]],
        "failed_reviews": [r["pair_id"] for r in rows if r["review_status"] != "completed"],
        "pairs": rows,
    }


def print_report(report: dict) -> None:
    print(f"Pairs scored: {report['pairs_scored']}")
    if report["agreement_pct"] is not None:
        print(f"Agreed with the team on whether a pair is safe: {report['agreement']} of "
              f"{report['pairs_scored']} ({report['agreement_pct']}%)")
    print(f"Dangerous misses (checker said equivalent, team said no): {len(report['dangerous_misses'])}"
          + (f"  {', '.join(report['dangerous_misses'])}" if report["dangerous_misses"] else ""))
    print(f"Too cautious (team said equivalent, checker didn't): {len(report['too_cautious'])}"
          + (f"  {', '.join(report['too_cautious'])}" if report["too_cautious"] else ""))
    if report["failed_reviews"]:
        print(f"Reviews that failed and need a rerun: {', '.join(report['failed_reviews'])}")
    if report["pairs_without_review"]:
        print(f"Pairs with no review yet: {', '.join(report['pairs_without_review'])}")
    print()
    for r in report["pairs"]:
        confidence = f"{r['confidence']:.0%}" if isinstance(r["confidence"], (int, float)) else "n/a"
        mark = "agree" if r["agrees"] else "DISAGREE"
        print(f"{r['pair_id']}: team {r['manual']}, checker {r['checker']} ({confidence}), {mark}")
        if r["possibly_missed"]:
            print(f"    team notes mention {', '.join(r['possibly_missed'])}, which the checker didn't flag")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Score the AI rule checker against the team's verdicts")
    parser.add_argument("--reviews", type=Path, default=REVIEWS_PATH)
    parser.add_argument("--pairs", type=Path, default=PAIRS_PATH)
    parser.add_argument("--all", action="store_true", help="include inactive pairs")
    parser.add_argument("--json", type=Path, help="also save the full report to this file")
    args = parser.parse_args(argv)

    pairs = load_pairs(args.pairs, active_only=not args.all)
    reviews = load_latest_reviews(args.reviews)
    if not reviews:
        print(f"No reviews found in {args.reviews}. Run python -m scripts.check_rules first.")
        return 1
    report = score(pairs, reviews)
    print_report(report)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2) + "\n")
        print(f"\nSaved {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
