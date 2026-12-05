<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/banner-dark.svg">
  <img alt="listing-demand-tracker: works out what sells on a marketplace by watching public listing pages. 3 categories, a snapshot every 5 minutes, 98% of snapshots captured, 40 million snapshot rows stored." src="assets/diagrams/banner-light.svg" width="100%">
</picture>

![Python 3.14](https://img.shields.io/badge/python-3.14-3776AB?logo=python&logoColor=white)
![requests + BeautifulSoup](https://img.shields.io/badge/deps-requests%20%2B%20BeautifulSoup-2a78d6)
![SQLite](https://img.shields.io/badge/data-SQLite-003B57?logo=sqlite&logoColor=white)
![Status: retired](https://img.shields.io/badge/status-retired%20Dec%202026-818b98)
![All rights reserved](https://img.shields.io/badge/license-all%20rights%20reserved-818b98)

A friend who resells game goods on an online marketplace asked a simple question: **what is actually selling right now, and is it going up or down?** The marketplace publishes no sales figures. So I built a system that watches the public listing pages, works out sales from what changes between looks, and writes a plain-language report.

The interesting part isn't the scraping. It's the rules that stop the report from saying things the data can't support.

**[The short version](#the-short-version)** · **[In plain words](#in-plain-words)** · **[How it works](#how-it-works)** · **[Accuracy rules](#the-accuracy-rules)** · **[Reliability](#reliability)** · **[What the report says](#what-the-report-says)** · **[Limits](#limits-stated-honestly)** · **[Redactions](#redactions)**

---

## The short version

**What it was.** A collector that ran from 10 Oct to 5 Dec 2026. Every 5 minutes it saved a snapshot of 3 marketplace category pages (three Roblox games' item listings). A phone running the same collector covered the hours the PC was off.

**What it produced.** A report per category: what sells, how fast, at what price, and whether each segment is rising, falling or steady. Real output is in [`samples/`](samples/).

**What it got right.** It counts *events* instead of dollars, compares like hours with like hours, discards changes it can't interpret, and shows "not enough data" instead of guessing. Details below.

**What it didn't prove.** Sales are inferred from stock counters, and I had no real order data to check that against. See [Limits](#limits-stated-honestly).

> About 2,800 lines of Python. Not a product; a working piece of data engineering that ran unattended for about two months.

---

## In plain words

Picture standing outside a shop window every five minutes, writing down how many of each item are on the shelf.

- Tins of beans go from 12 to 11? Someone probably bought one.
- The shopkeeper rewrites the label from 10,000 to 1,000? Nobody bought 9,000 tins. It's an edit.
- You walked off for an hour and came back to find 40 tins had become 25? You can't tell whether that was sales or an edit, so you don't count it.

That's the whole idea. This project does it for an online marketplace, around the clock, for three product categories, and is strict about which changes it will believe. A second "watcher" (an Android phone) stands in when the main one goes home for the night.

### Words you'll see

| Word | Plain meaning |
|---|---|
| **Offer** | One listing from one seller: a title, a price and a stock number. |
| **Snapshot** | A saved copy of a category page at one moment, plus every offer's numbers at that moment. |
| **Signal** | One kind of evidence that demand is moving: sales, restocks, new listings, price, or seller reviews. |
| **Coverage** | The share of the expected 5-minute snapshots that actually got saved. 98% means about 6 missed out of 288 a day. |
| **Not enough data** | The report's honest answer when it can't tell. It is a visible result, not a blank. |

---

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/pipeline-dark.svg">
  <img alt="Pipeline: snapshot, store, spot stock drops, filter out edits and gaps, count distinct offers sold per hour of collector uptime, five signals vote. When unsure the report says so instead of guessing." src="assets/diagrams/pipeline-light.svg" width="100%">
</picture>

Two devices share the job, so one outage doesn't leave a hole in the data:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/architecture-dark.svg">
  <img alt="Architecture: a PC collector and a phone backup collector feed one SQLite database plus raw pages; the report, coverage check and housekeeping job read from it." src="assets/diagrams/architecture-light.svg" width="100%">
</picture>

| Stage | File | What it does |
|---|---|---|
| Collect | `src/collector.py` | Fetches each category page, saves the raw HTML (gzipped), parses every offer, writes snapshots to SQLite. Failed attempts are stored too, so gaps are visible. |
| Hand off | `src/sync.py` | The phone only collects when the PC's heartbeat has been silent for 6 minutes, so exactly one device collects at a time. The PC merges the phone's snapshots using their real timestamps. |
| Check | `src/coverage.py` | Measures the *time between* good runs, not just a count, so a 2-hour hole can't hide behind a healthy-looking total. |
| Label | `src/tagging.py` | Turns free-text titles into product, rarity, location and quantity with ordered keyword rules built from real titles (about 4,900 for one category alone). |
| Report | `src/report.py` | Counts sale events, compares the last 24 h with the previous 48 h, and calls a trend only when several signals agree. |
| Maintain | `src/housekeeping.py` | Deletes old rows, compresses unchanged snapshots, archives raw pages (about 7x smaller). Checked on real data: identical change events before and after. |
| Operate | `src/panel.py` | A small text menu: status, run report, start/stop, free disk space, log tail. Everything launches from double-clickable `.bat` files. |

---

## The accuracy rules

This is the part worth reading. Full detail with what each rule prevents: [`docs/accuracy-rules.md`](docs/accuracy-rules.md).

### 1. Count events, not dollars

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/charts/edit_vs_sale-dark.svg">
  <img alt="Three cases: a real sale (stock 12 to 11), a seller edit (10,000 to 1,000, which version 1 counted as a fake $2,591 sale and version 2 ignores), and a drop across a collector gap (skipped and flagged)." src="assets/charts/edit_vs_sale-light.svg" width="100%">
</picture>

Version 1 added up the value of stock drops. One seller editing stock from 10,000 to 1,000 overnight produced a fake $2,591 "sale" and flipped the ranking. Version 2 counts distinct offers that sold and throws out edits. The old report stays in `src/old_versions/` as the before picture.

### 2. Require agreement

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/signals-dark.svg">
  <img alt="Five signals (sales, restocks, new listings, list price, seller reviews at half weight) vote. Rising needs 2.5 or more votes up and sales not down; otherwise steady, mixed, or not enough data." src="assets/diagrams/signals-light.svg" width="100%">
</picture>

### The other rules, short

- **Never guess.** Too little data shows `?` / "not enough data".
- **Show how much was handled, not only how good it was.** Every report opens with a data-quality block: hours the collector actually ran, failed runs, drops discarded as edits.
- **Compare like with like.** A trend only compares hours of the day covered in *both* windows. Night sells far less than evening, so mixing them would fake a drop.
- **Skip what's ambiguous.** A stock drop across a collector gap looks the same as an edit, so it is skipped.
- **Beat the noise.** A signal says up or down only when the change is about 2 standard errors.
- **Show the sample.** The page shows only the first 2,000 offers (4,000 for one category) of 13,000 or more. Reports print "of seen" so it's clear this is a window, not the whole market.

---

## Reliability

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/charts/coverage-dark.svg">
  <img alt="Coverage for the 24 hours to 23 Nov 2026: 97.9% of expected snapshots for one category and 98.3% for the other two; the misses were name-resolution errors." src="assets/charts/coverage-light.svg" width="100%">
</picture>

Real check from the 24 hours to 2026-11-23 ([`samples/coverage_2026-11-23.txt`](samples/coverage_2026-11-23.txt)): **97.9% to 98.3%** of the 288 expected snapshots per category. Every failed attempt was a name-resolution (DNS) error. Most of that day's snapshots came from the phone, which is exactly why there is one.

---

## What the report says

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/charts/what_sells-dark.svg">
  <img alt="Steal An Egg, 24 hours to 12 Nov 2026: eggs 79 offers sold, scripts 50, gamepasses 24, other 18, AFK stands 10, farm on account 8, guides 8." src="assets/charts/what_sells-light.svg" width="100%">
</picture>

The report for each category is a plain-language `todo.md` plus a `numbers.csv` with every number behind it. Look at [`samples/report_2026-11-12/steal_an_egg/todo.md`](samples/report_2026-11-12/steal_an_egg/todo.md) for the full thing, including the trend-by-signal tables and the data warnings.

---

## Limits (stated honestly)

- **Sales are inferred.** A stock decrease between two snapshots is treated as units sold. That is a reasonable proxy, not a verified sales figure. I had no access to real order data to validate it.
- **Window, not census.** The report sees what the marketplace shows, not the whole market.
- **No automated test suite.** Checks were done against real data (for example, compression produced identical change events before and after). The weakest assumption is the first one above.
- **Tagging is keyword rules.** New products need new lines in `tagging.py`; the report lists best-sellers it couldn't label so gaps stay visible.

## Mistakes I made

- **v1 counted dollars.** One edited stock number faked a $2,591 sale. That's why v2 exists.
- **Windows Task Scheduler.** I first used its 5-minute repeat to run the collector. It kept silently stopping, so I replaced it with a background loop and a startup shortcut.

---

## Scraping approach: what was actually used

- **Public category pages only.** No logins, no paywalled content, no requests with side effects.
- **Volume:** one page request per category per 5-minute cycle (3 categories), with a 5-second pause between categories and a 30-second timeout.
- **User-agent: a browser-style string, not an identifying one.** Every request sent a desktop Chrome user-agent (`Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36`) plus `Accept-Language: en-US`. The collector did not identify itself as a bot. It is kept as it ran, in `HEADERS` in `src/collector.py`.
- **robots.txt:** the collector has no robots.txt handling, and I did not check the file against these paths for this write-up, so I make no claim of compliance.
- **Block detection:** a page that parses to fewer than 50 offers is recorded as a failed run, not stored as data.

## Who did what

Built end to end by me (Ezio): the collector, phone handoff, parser and tagger, the accuracy rules, the reports and the maintenance jobs. The friend who asked the question supplied the problem and the marketplace knowledge.

**Tools:** Python, SQLite, requests, BeautifulSoup, Termux on Android, VS Code and Git. AI assistance: a tool used for help with coding.

## Redactions

For safety reasons the real marketplace name and address have been replaced with its purpose ("marketplace", `marketplace.example`) in the code, comments, sample reports and this README. The original project name was also replaced, because it came from a private nickname. Specifically:

- `BASE_URL` in `src/collector.py` is a placeholder, so **the code will not fetch anything as shipped**. Everything downstream of the fetch (parsing, storage, tagging, reports, coverage, housekeeping) is unchanged.
- Identifiers that carried the names were renamed (for example `MARKETPLACE_TYPES`, `marketplace_type`, `tracker.db`, `TRACKER_*` environment variables).
- Not included: the raw collected data, the database, and a saved copy of a seller's profile page.

Everything else (the logic, the numbers in `samples/`, the rules) is as it was.

---

<details>
<summary><b>Repo map</b></summary>

| Path | What it is |
|---|---|
| `src/collector.py`, `src/sync.py` | Collection loop and PC/phone handoff. |
| `src/tagging.py`, `src/report.py` | Title labelling and the report. |
| `src/coverage.py`, `src/housekeeping.py` | Coverage check and data maintenance. |
| `src/panel.py`, `src/*.bat`, `src/phone_setup.sh` | Control menu, launchers, Android setup. |
| `src/old_versions/report_v1.py` | The dollar-counting report, kept as the before picture. |
| `samples/` | A real report for each of the 3 categories and a real coverage check. |
| `docs/accuracy-rules.md` | Every rule with what it prevents. |
| `assets/`, `tools/make_readme_graphics.py` | The graphics above and the script that draws them from numbers in `samples/`. |

</details>

<details>
<summary><b>Running it</b></summary>

The marketplace address is a placeholder, so the collector cannot fetch as shipped. To try the parts that don't need the network, regenerate the graphics:

```
python tools/make_readme_graphics.py
```

To run the pipeline against your own source, point `BASE_URL` at a site whose category pages match `parse_offers()` in `src/collector.py`, then:

```
cd src
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python collector.py            # one snapshot
python report.py               # after a day or more of data
```

Data is written to `src/data/` (git-ignored). Phone setup is in `src/phone_setup.sh`.

</details>

## License

Copyright (c) 2026 Ezio-06. **All rights reserved.** This repository is shown as a portfolio sample. You may read it, but you may not copy, modify, redistribute or use it, in whole or in part, without written permission. See [LICENSE](LICENSE).

<sub>Research and engineering sample only. Figures come from public listing data and are estimates, not verified sales.</sub>
