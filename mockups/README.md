# ArbCheck website

The pages in this folder are the live site. They're plain HTML and CSS plus one script, `app.js`, which asks the API for fresh data every few seconds. Every address in it is relative (`/api/...`), so the same files work on localhost and on the VPS.

## How it fits together

```
poller (python -m poller.run)  writes  data/arbcheck.db
API    (./.venv/bin/python -m poller.run --no-opportunities)  reads   data/arbcheck.db, serves /api/... and these pages
browser                        calls   /api/... every 5 to 15 seconds
```

## Running it

From the repo root, in two terminals:

```
python -m poller.run
uvicorn api.main:app --reload --port 8000
```

Then open port 8000. To load gaps from data saved before the database existed, run `python -m poller.db --backfill` once.

## Pages

| Page | File | Data from | Refreshes |
|---|---|---|---|
| Pairs | `index.html` | `/api/pairs` | every 5 seconds |
| Pair detail | `pair.html?id=PAIR_ID` | `/api/pairs/PAIR_ID`, `/api/pairs/PAIR_ID/opportunities` | every 5 seconds |
| Opportunities | `opportunities.html` | `/api/opportunities` | every 10 seconds |
| Results | `results.html` | `/api/results` | every 15 seconds |
| Admin | `admin.html` | not connected yet | |
| Admin sign in | `login.html` | not connected yet | |

The header on every page reads `/api/health` and says whether the poller is feeding data.

## Rules the site follows

These match the opportunity logger, because the API uses the same code.

- A price older than 5 seconds never produces a trade plan. Ages count up in the browser between refreshes.
- A trade plan needs at least 1 cent of edge per pair after fees.
- A pair never gets a trade plan until an admin sets `"rules_verified": true` and a reviewed `fee_config` in `pairs.json`.
- While the WebSocket runner is running, a book that's resyncing or disconnected hides the trade plan. It comes back on its own once every book is live and fresh. Feed rows older than 30 seconds are ignored, since that means the runner is off.
- Fees come from `poller/fees.py` and sizes come from `poller/sizing.py`, so the numbers change when those do.
- Scanner only. No buy buttons, no accounts, no money.

## Pair page extras

- **Opportunity timeline** shows recorded gaps in one lane per direction, colored by result. Choose 24h (the default), 7d, or All, and hover or focus a bar for its times, duration, best net edge, max size, and end reason. Open gaps extend to now and stale gaps stop at their last observation. The API returns up to 1,000 of the newest gaps overlapping the range.
- **Rule check** shows the admin approval, the newest AI review from `data/derived/rule_reviews.jsonl` (verdict, confidence, summary, each difference with quotes from both exchanges, open questions), and a warning if the pair changed after its review. Set `ARBCHECK_RULE_REVIEWS` to read reviews from somewhere else.
- **Feed status** shows each WebSocket book as live, resyncing, or disconnected, and when it was last heard from.
- **Trade plans** show both simple and compounded annualized returns.

## Results page extras

- **Executable depth** counts gaps that survived fees with at least 5 contracts, Polymarket's minimum order size, so they could actually be placed.
- **Annualized returns** use each survivor's return per pair at the best prices, over the days from when it opened to when the pair resolves.
- **Lifespans** use a Kaplan-Meier estimate, so gaps that were still open or lost to a quiet feed count as open for as long as we watched them instead of being treated as closed.

## Scoring the rule checker

```
python -m scripts.check_rules            # needs OPENAI_API_KEY and OPENAI_MODEL
python -m scripts.score_rule_checker     # compares the newest reviews with the team's verdicts
```

The team's verdict is a pair's `manual_verdict` (equivalent, different, or uncertain) if set, otherwise `rules_verified`. The report lists agreement, dangerous misses (checker said equivalent, team said no), overly cautious calls, failed reviews, and differences the team's notes mention that the checker didn't flag.
