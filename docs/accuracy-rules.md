# Accuracy rules

How the report avoids saying things the data doesn't support. Each rule says what it prevents. Source: header of `src/report.py`, `src/coverage.py`, `src/housekeeping.py`.

## Windows

Measured back from the latest successful run, not from the clock.

- **Strong:** last 24 hours. Used for rankings and "now".
- **Medium:** 24 to 72 hours ago. The baseline "rising / falling" is compared against.
- **Cap:** anything older than 5 days is ignored, because markets change with game updates.

## Counting sales

| Rule | Prevents |
|---|---|
| Count distinct offers that sold, not dollars | One bad stock edit faking a huge sale (v1 showed a $2,591 phantom sale) |
| A stock drop caused by an edit is filtered out | Counting a seller correcting a number as demand |
| A drop that spans a collector gap is skipped | Mistaking an edit for a sale when the collector wasn't watching |
| Rates are per hour the collector was running | Overnight gaps looking like a crash in demand |
| New listing = a new offer id (ids only go up) | An old offer rotating back into the 2,000-offer window being counted as new |

## Calling a trend

| Rule | Prevents |
|---|---|
| Compare only hours of the day covered in both windows (an hour counts only if the collector ran enough of it in both) | Comparing "24 h including night" with "daytime only" and inventing a drop |
| A signal says up/down only if the change exceeds about 2 standard errors | Reporting random noise as movement |
| Too little data prints `?` / "not enough data" | Guessing |
| Rising needs signals worth at least 2.5 votes up and sales not down (falling the same, downward) | One loud signal deciding the verdict |
| Seller review growth counts half a vote | Over-weighting a signal that mixes all of a seller's games |

## Data collection quality

| Rule | Prevents |
|---|---|
| Failed attempts are stored as rows | Silent gaps |
| Coverage is computed from the time between good runs | A raw count hiding a long hole, or double-counting a PC/phone handoff overlap |
| Fewer than 50 offers on a page counts as a failure | Storing a block page or changed layout as "the market emptied" |
| Only one collector loop can run (local port lock) | Duplicate snapshots |
| Phone collects only when the PC heartbeat is silent for 6 minutes | PC and phone both collecting; each run records its `source` |

## Keeping data without distorting it

- Rows older than 6 days keep only snapshots where something changed (price, stock, promoted; reviews, online). Every sale, edit and price move survives; the "same as last time" rows go. When each offer was on the page is kept per day.
- Tested on real data: identical change events before and after compression.
- Raw pages are kept for a week so a parsing bug can be fixed and the data re-parsed.

## Known weak points

- Stock decrease as a proxy for a sale is unvalidated against real order data.
- The page window (2,000 offers of 13,000+) means "of seen" is a sample of what the marketplace shows, not the whole market.
- Tagging is keyword-based and will miss new product types until rules are added.
