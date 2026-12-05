"""
ARCHIVED: report v1 (dollar totals from stock drops). Replaced by report.py (v2) on 2026-10-16.
Run from the tracker folder:  python old_versions\report_v1.py --hours 72

tracker report: what sells in a marketplace category, and for how much.

Reads data/tracker.db (filled by collector.py) and prints:
    1. summary of the time window
    2. sales by product (eggs, scripts, afk stands, gamepasses, ...)
    3. egg sales by location, and by rarity
    4. the 15 individual offers that sold the most
    5. best-selling offers the tagger couldn't classify (to improve tagging.py)

Usage:
    python report.py                    # last 24 hours
    python report.py --hours 6          # last 6 hours
    python report.py --csv out.csv      # also save the grouped tables as a spreadsheet-friendly CSV

How a "sale" is counted:
    Sellers' stock counters go down when someone buys. For every offer we compare each
    snapshot with that offer's PREVIOUS appearance (even if it left the 2,000-offer window in
    between, the counter keeps counting). A drop = a sale. Its value = units dropped x unit price,
    because some sellers price at fractions of a cent and let buyers choose the quantity.
    Stock going UP is a seller restocking or editing, and is ignored.

Drops that are really sellers editing their stock are excluded (and counted in the summary):
    - wiped out: previous stock >= 100 and the new stock is under 5% of it (10,000 -> 1)
    - bulk edit: 3+ offers of the same seller land on the exact same new stock in the same run
"""

import argparse
import csv
import sqlite3
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # this file lives in old_versions/
sys.path.insert(0, str(ROOT))                  # so tagging.py is found

from tagging import clean_title, tag_offer

DB_PATH = ROOT / "data" / "tracker.db"
CATEGORY_ID = 4490

WIPE_MIN_PREV = 100       # "wiped out" rule only applies to stocks at least this big
WIPE_MAX_FRACTION = 0.05  # ...and only when less than this share of the stock is left
BULK_MIN_OFFERS = 3       # this many offers of one seller hitting the same new stock = bulk edit


# ---------------------------------------------------------------- data

SALES_SQL = """
WITH s AS (
    SELECT os.offer_id, os.run_id, r.started_at, os.amount, os.price,
           LAG(os.amount) OVER (PARTITION BY os.offer_id ORDER BY os.run_id) AS prev_amount
    FROM offer_snapshots os
    JOIN runs r ON r.run_id = os.run_id
    WHERE r.category_id = ? AND r.status = 'ok'
)
SELECT s.offer_id, s.run_id, s.started_at, s.prev_amount, s.amount, s.price, o.seller_id
FROM s
JOIN offers o ON o.offer_id = s.offer_id
WHERE s.prev_amount IS NOT NULL AND s.amount < s.prev_amount AND s.started_at >= ?
"""


def split_edits(drops):
    """Separate real sales from stock edits. Returns (sales, edits)."""
    same_target = defaultdict(int)  # (seller, run, new amount) -> how many offers landed there
    for d in drops:
        same_target[(d["seller_id"], d["run_id"], d["amount"])] += 1

    sales, edits = [], []
    for d in drops:
        wiped = d["prev"] >= WIPE_MIN_PREV and d["amount"] < d["prev"] * WIPE_MAX_FRACTION
        bulk = same_target[(d["seller_id"], d["run_id"], d["amount"])] >= BULK_MIN_OFFERS
        (edits if wiped or bulk else sales).append(d)
    return sales, edits


def load(conn, since_iso):
    """Returns (sales, edits, offers, latest_run). Sales/edits are dicts; offers maps offer_id -> info + tags."""
    drops = []
    for oid, run_id, at, prev, amount, price, seller in conn.execute(SALES_SQL, (CATEGORY_ID, since_iso)):
        units = prev - amount
        drops.append({"offer_id": oid, "run_id": run_id, "at": at, "prev": prev, "amount": amount,
                      "seller_id": seller, "units": units, "value": units * (price or 0.0)})
    sales, edits = split_edits(drops)

    offers = {}
    for oid, seller, title, f_type in conn.execute(
        "SELECT offer_id, seller_id, title, f_type FROM offers WHERE category_id = ?", (CATEGORY_ID,)
    ):
        offers[oid] = {"seller_id": seller, "title": title, **tag_offer(title, f_type)}

    latest_run = conn.execute(
        "SELECT run_id, started_at, total_offers FROM runs "
        "WHERE category_id = ? AND status = 'ok' ORDER BY run_id DESC LIMIT 1",
        (CATEGORY_ID,),
    ).fetchone()
    return sales, edits, offers, latest_run


def current_listings(conn, run_id):
    """Offers on the page in the latest run: offer_id -> price."""
    return dict(conn.execute("SELECT offer_id, price FROM offer_snapshots WHERE run_id = ?", (run_id,)))


# ---------------------------------------------------------------- grouping

def group_table(sales, offers, listings, key, only_product=None):
    """One row per label of `key` (product / location / rarity)."""
    rows = defaultdict(lambda: {"sales": 0, "dollars": 0.0, "values": [], "per_egg": [],
                                "sellers_sold": set(), "offers_now": 0, "sellers_now": set(), "prices_now": []})

    for s in sales:
        o = offers.get(s["offer_id"])
        if o is None or (only_product and o["product"] != only_product):
            continue
        r = rows[o[key]]
        r["sales"] += 1
        r["dollars"] += s["value"]
        r["values"].append(s["value"])
        r["sellers_sold"].add(o["seller_id"])
        if o.get("qty"):
            r["per_egg"].append(s["value"] / (s["units"] * o["qty"]))

    for oid, price in listings.items():
        o = offers.get(oid)
        if o is None or (only_product and o["product"] != only_product):
            continue
        r = rows[o[key]]
        r["offers_now"] += 1
        r["sellers_now"].add(o["seller_id"])
        if price is not None:
            r["prices_now"].append(price)

    table = []
    for label, r in rows.items():
        table.append({
            "label": label,
            "sales": r["sales"],
            "dollars": r["dollars"],
            "median_sale": statistics.median(r["values"]) if r["values"] else None,
            "max_sale": max(r["values"]) if r["values"] else None,
            "median_per_egg": statistics.median(r["per_egg"]) if r["per_egg"] else None,
            "sellers_with_sales": len(r["sellers_sold"]),
            "offers_listed": r["offers_now"],
            "sellers_listed": len(r["sellers_now"]),
            "median_list_price": statistics.median(r["prices_now"]) if r["prices_now"] else None,
        })
    table.sort(key=lambda t: t["dollars"], reverse=True)
    return table


# ---------------------------------------------------------------- printing

def money(x):
    if x is None:
        return "-"
    return f"${x:,.2f}" if x >= 0.1 else f"${x:.4f}"


def print_table(title, table, show_per_egg=False):
    print(f"\n{title}")
    header = f"  {'':<20}{'sales':>7}{'$ total':>11}{'$/sale (med)':>14}{'$/sale (max)':>14}"
    if show_per_egg:
        header += f"{'$/egg (med)':>13}"
    header += f"{'listed now':>12}{'sellers now':>13}{'list price (med)':>18}"
    print(header)
    for t in table:
        line = (f"  {t['label']:<20}{t['sales']:>7}{money(t['dollars']):>11}"
                f"{money(t['median_sale']):>14}{money(t['max_sale']):>14}")
        if show_per_egg:
            line += f"{money(t['median_per_egg']):>13}"
        line += f"{t['offers_listed']:>12}{t['sellers_listed']:>13}{money(t['median_list_price']):>18}"
        print(line)


def top_offers(sales, offers, n=15, only_product=None):
    per_offer = defaultdict(lambda: {"sales": 0, "dollars": 0.0, "units": 0})
    for s in sales:
        o = offers.get(s["offer_id"])
        if o is None or (only_product and o["product"] != only_product):
            continue
        p = per_offer[s["offer_id"]]
        p["sales"] += 1
        p["dollars"] += s["value"]
        p["units"] += s["units"]
    return sorted(per_offer.items(), key=lambda kv: kv[1]["dollars"], reverse=True)[:n]


def print_top(title, ranked, offers):
    print(f"\n{title}")
    print(f"  {'sales':>5}{'$ total':>10}  {'product':<16}{'location':<18}title")
    for oid, p in ranked:
        o = offers[oid]
        print(f"  {p['sales']:>5}{money(p['dollars']):>10}  {o['product']:<16}{o['location']:<18}{clean_title(o['title'])[:70]}")


def write_csv(path, sections):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig so Excel shows emoji/Russian right
        w = csv.writer(f)
        w.writerow(["group", "label", "sales", "dollars", "median_sale", "max_sale", "median_per_egg",
                    "sellers_with_sales", "offers_listed", "sellers_listed", "median_list_price"])
        for group, table in sections:
            for t in table:
                w.writerow([group, t["label"], t["sales"], round(t["dollars"], 4),
                            t["median_sale"], t["max_sale"], t["median_per_egg"],
                            t["sellers_with_sales"], t["offers_listed"], t["sellers_listed"], t["median_list_price"]])


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="What sells in Steal An Egg, and for how much.")
    parser.add_argument("--hours", type=float, default=24, help="time window to report on (default 24)")
    parser.add_argument("--csv", help="also save the grouped tables to this CSV file")
    args = parser.parse_args()

    # Windows consoles can choke on emoji in titles; replace anything unprintable instead of crashing.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    conn = sqlite3.connect(DB_PATH)
    since = datetime.now(timezone.utc) - timedelta(hours=args.hours)
    sales, edits, offers, latest = load(conn, since.isoformat())
    if latest is None:
        print("No successful runs in the database yet.")
        return
    listings = current_listings(conn, latest[0])

    runs_in_window = conn.execute(
        "SELECT COUNT(*), MIN(started_at), MAX(started_at) FROM runs "
        "WHERE category_id = ? AND status = 'ok' AND started_at >= ?",
        (CATEGORY_ID, since.isoformat()),
    ).fetchone()
    errors = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE category_id = ? AND status != 'ok' AND started_at >= ?",
        (CATEGORY_ID, since.isoformat()),
    ).fetchone()[0]

    total = sum(s["value"] for s in sales)
    print(f"Steal An Egg: last {args.hours:g} hours")
    print(f"  runs: {runs_in_window[0]} ok, {errors} failed | first {(runs_in_window[1] or '-')[:16]} "
          f"| last {(runs_in_window[2] or '-')[:16]} (UTC)")
    print(f"  sales seen: {len(sales)} | total {money(total)} | "
          f"latest page: {len(listings)} of {latest[2] or '?'} offers in the category")
    print(f"  excluded as stock edits: {len(edits)} drops worth {money(sum(e['value'] for e in edits))} "
          f"(stock wiped out, or bulk edits across a seller's offers)")
    print("  note: covers offers that appeared on the page at least twice; listing counts are from the latest run")

    by_product = group_table(sales, offers, listings, "product")
    by_location = group_table(sales, offers, listings, "location", only_product="egg")
    by_rarity = group_table(sales, offers, listings, "rarity", only_product="egg")

    print_table("BY PRODUCT", by_product)
    print_table("EGGS BY LOCATION", by_location, show_per_egg=True)
    print_table("EGGS BY RARITY", by_rarity, show_per_egg=True)
    print_top("TOP 15 OFFERS BY $ SOLD", top_offers(sales, offers), offers)

    untagged = top_offers(sales, offers, n=10, only_product="other")
    if untagged:
        print_top("BEST-SELLING UNTAGGED OFFERS (add keywords to tagging.py if these are real products)",
                  untagged, offers)

    if args.csv:
        write_csv(args.csv, [("product", by_product), ("egg location", by_location), ("egg rarity", by_rarity)])
        print(f"\nsaved {args.csv}")


if __name__ == "__main__":
    main()
