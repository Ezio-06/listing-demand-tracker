"""
tracker report v2: what sells in a marketplace category, cross-checked across several signals.

v1 (old_versions/report_v1.py) added up dollar values of stock drops. One bad row (a seller
editing stock 10,000 -> 1,000 overnight) could fake a $2,591 "sale" and flip the whole ranking.
v2 counts EVENTS instead of dollars and only calls a trend when independent signals agree.

Time windows (measured back from the latest successful run, not from the clock):
    strong   = last 24 hours          -> rankings and "now"
    medium   = 24 to 72 hours ago     -> the baseline that "rising/falling" is compared against
    cap      = older than 5 days is ignored (markets change with game updates)

The five signals, per product / egg location / egg rarity:
    1. sales       offers whose stock went down (edits filtered out), counted as distinct offers
    2. restocks    stock going back UP on an offer that sold in the previous 48 hours
    3. new lists   brand-new offers (marketplace offer ids only go up, so a new id = a new listing,
                   not an old offer that rotated into the 2,000-offer window)
    4. price       median list price now vs the medium window
    5. reviews     sellers' review counts going up, split across what each seller lists.
                   Counts all their games, so it's the weakest signal: half a vote.

Rules that keep it honest:
    - rates are per hour the collector was actually running (overnight gaps don't look like crashes)
    - trends only compare the same hours of the day: an hour (e.g. 05:00) counts only if the collector
      ran at least MIN_HOUR_UPTIME in that hour in BOTH windows. Night hours sell far less than evenings,
      so comparing "24 h incl. night" with "daytime only" would fake a drop.
    - stock drops that span a collector gap are skipped: a sale and an edit look the same there
    - a signal only says up/down when the change is bigger than random noise (about 2 standard
      errors); with too little data it says "?" instead of guessing
    - a segment is RISING only if signals add up to >= 2.5 votes up and sales are not down
      (FALLING the same way down). Everything else is "steady" or "mixed".

Output (in reports/<local time>/<game>/), one folder per game in GAMES:
    todo.md       plain-language report: what sells, trends, what a seller should do, data warnings
    numbers.csv   every number behind it, one row per segment

Usage:
    python report.py
    python report.py --db path\\to\\other.db     (testing on a copy)
"""

import argparse
import csv
import math
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path

from tagging import MM2_ITEM_PRODUCTS, clean_title, tag_for

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "tracker.db"
REPORTS_DIR = ROOT / "reports"
CATEGORY_ID = 4490          # the game being reported on right now (main() loops over GAMES)

EGG_DELIVERY_NOTE = ("How eggs are delivered: \"seller comes to you\" = the seller joins your game and hands it "
                     "over (\"I'll bring you an egg\"); trade / mail = the marketplace's own delivery methods.")
# One entry per marketplace category. sections: (tag key, only these products, table name, in rankings & to-do, max rows)
GAMES = {
    4490: {"name": "Steal An Egg", "folder": "steal_an_egg", "sections": [
        ("product", None, "product", True, None, None),
        ("location", {"egg"}, "egg location", True, None, None),
        ("delivery", {"egg"}, "egg delivery", True, None, EGG_DELIVERY_NOTE),
        ("rarity", {"egg"}, "egg rarity", False, None, None),
    ]},
    925: {"name": "Murder Mystery 2", "folder": "murder_mystery_2", "sold_out_estimate": True, "sections": [
        ("product", None, "product", True, None, None),
        ("rarity", MM2_ITEM_PRODUCTS, "item rarity", True, None,
         "Rarity comes from the title (\"godly\", \"chroma\"...); items whose title names no tier show as \"-\"."),
        ("item", MM2_ITEM_PRODUCTS, "item", True, 25,
         "Items grouped by name (chroma versions counted separately). Top 25 by offers sold."),
    ]},
    4753: {"name": "Anime Adventures", "folder": "anime_adventures", "sold_out_estimate": True, "sections": [
        ("product", None, "product", True, None, None),
        ("item", {"unit"}, "unit", True, 25,
         "Units grouped by name; both names of a unit count as one (\"Sea God / Poseidon\"). Top 25 by offers sold."),
        ("evo", {"unit"}, "unit evo", True, None,
         "evo = sold evolved, unevo = not evolved, - = the title doesn't say."),
        ("shiny", {"unit"}, "unit shiny", False, None, None),
        ("stats", {"unit"}, "unit stats", False, None,
         "SSS = the title names an SSS stat; rolled = names other stat grades (S+, A-...) or %; - = no stats given."),
        ("pass", {"gamepass"}, "gamepass", True, None, "Gamepasses are gifted; grouped by what the pass is."),
    ]},
}

STRONG_HOURS = 24
MEDIUM_HOURS = 72          # medium window = STRONG_HOURS .. MEDIUM_HOURS ago
CAP_DAYS = 5

MAX_RUN_GAP_MIN = 15       # runs further apart than this = the collector was off in between
MIN_HOUR_UPTIME = 0.5      # hours of collection needed in an hour-of-day slot, in each window, to compare it
RESTOCK_AFTER_SALE_H = 48  # a stock increase counts as a restock if the offer sold this recently
Z_TREND = 2.0              # how many standard errors a change must be to count as up/down
MIN_EVENTS = 8             # fewer events than this across both windows = "?"
MIN_PRICE_OFFERS = 5       # offers needed in each window to judge price direction
PRICE_MOVE = 0.10          # median price must move this much (10%) to count

# stock edits (not sales)
WIPE_MIN_PREV = 100        # "wiped": stock >= 100 dropped to under 5% of itself
WIPE_MAX_FRACTION = 0.05
BULK_MIN_OFFERS = 3        # 3+ offers of one seller landing on the same stock in the same run
ROUND_MIN_DROP = 10        # dropped 10+ units onto a round number (10,000 -> 1,000) = edit

# "sold out" estimate (games where many offers have stock 1: a sale makes the offer vanish, no stock drop)
STEADY_RUNS = 24           # an offer counts as steadily on the page if seen in ...
STEADY_MIN = 19            # ... at least 19 of its last 24 snapshots (~2 h)
GONE_RUNS = 24             # and then not seen again for 2 h while the collector kept running

# to-do thresholds
LIST_MIN_SELL_THROUGH = 0.05   # "List it" / "Worth testing" need at least 5% of offers seen to sell ...
LIST_VS_SCOPE = 1.5            # ... and 1.5x the average of the table's scope (eggs for egg tables, game for products)
LIST_MIN_SOLD = 10             # "List it" needs 10+ offers sold; "Worth testing" 3+
CONFIRM_NEW_SHARE = 0.02       # confirmed = restocks, or new listings >= 2% of offers seen (min 3)

SIGNALS = ["sales", "restocks", "new_lists", "price", "reviews"]
WEIGHT = {"sales": 1, "restocks": 1, "new_lists": 1, "price": 1, "reviews": 0.5}
ARROW = {1: "↑", 0: "→", -1: "↓", None: "?"}


# ---------------------------------------------------------------- loading

def parse_time(s):
    return datetime.fromisoformat(s)


def load_runs(conn, cap_start):
    rows = conn.execute(
        "SELECT run_id, started_at FROM runs WHERE category_id = ? AND status = 'ok'", (CATEGORY_ID,),
    ).fetchall()
    # sorted by time, not run_id: runs merged from the phone get new (higher) ids but keep their real time
    runs = sorted(((rid, parse_time(t)) for rid, t in rows if parse_time(t) >= cap_start), key=lambda r: r[1])
    errors = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE category_id = ? AND status != 'ok' AND started_at >= ?",
        (CATEGORY_ID, cap_start.isoformat()),
    ).fetchone()[0]
    return runs, errors


class Timeline:
    """Knows when each run happened and whether the collector was running in between."""

    def __init__(self, runs):
        self.ids = [r for r, _ in runs]
        self.time = dict(runs)
        self.index = {r: i for i, r in enumerate(self.ids)}
        # outage_count[i] = how many collector outages happened before run i
        self.outage_count = [0]
        self.up_segments = []  # (end_time, hours) for every stretch between two close runs
        for (_, a), (_, b) in zip(runs, runs[1:]):
            gap_h = (b - a).total_seconds() / 3600
            is_up = gap_h * 60 <= MAX_RUN_GAP_MIN
            self.outage_count.append(self.outage_count[-1] + (0 if is_up else 1))
            if is_up:
                self.up_segments.append((b, gap_h))

    def continuous(self, run_a, run_b):
        """True if the collector ran without an outage from run_a to run_b."""
        return self.outage_count[self.index[run_a]] == self.outage_count[self.index[run_b]]

    def uptime_hours(self, start, end):
        return sum(h for t, h in self.up_segments if start < t <= end)

    def uptime_by_hour(self, start, end):
        """{UTC hour of day: hours collected} between start and end."""
        out = Counter()
        for t, h in self.up_segments:
            if start < t <= end:
                out[t.hour] += h
        return out


def in_time_order(rows, tl):
    """rows come sorted by (key, run_id); yield them sorted by (key, run time) and skip runs outside tl."""
    group, key = [], object()
    for row in rows:
        if row[1] not in tl.index:
            continue
        if row[0] != key:
            yield from sorted(group, key=lambda r: tl.index[r[1]])
            group, key = [], row[0]
        group.append(row)
    yield from sorted(group, key=lambda r: tl.index[r[1]])


def window_of(t, now):
    age_h = (now - t).total_seconds() / 3600
    if age_h <= STRONG_HOURS:
        return "strong"
    if age_h <= MEDIUM_HOURS:
        return "medium"
    return None


# ---------------------------------------------------------------- events

def find_events(conn, tl, offers, now):
    """Walk every offer's snapshots in order. Returns (sales, restocks, edits, seen, last_price)."""
    rows = conn.execute(
        "SELECT offer_id, run_id, amount, price FROM offer_snapshots WHERE run_id >= ? "
        "ORDER BY offer_id, run_id",
        (min(tl.ids),),
    )

    drops, increases = [], []
    seen = {"strong": defaultdict(set), "medium": defaultdict(set)}   # window -> offer -> runs
    last_price = {"strong": {}, "medium": {}}
    vanish = {"vanished": [], "steady": {}}   # for the sold-out estimate
    n_runs = len(tl.ids)
    state = {"oid": None}

    def close_offer():
        """When an offer's snapshots end: did it vanish after being steadily on the page?"""
        if state["oid"] is None:
            return
        last_i, last_amount, last_t = state["last"]
        recent = sum(1 for i in state["recent"] if i > last_i - STEADY_RUNS)
        if (recent >= STEADY_MIN and last_i + GONE_RUNS < n_runs
                and tl.continuous(tl.ids[last_i], tl.ids[last_i + GONE_RUNS])):
            vanish["vanished"].append((state["oid"], last_t, last_amount == 1))
        if state["steady_strong"]:
            vanish["steady"][state["oid"]] = last_amount == 1

    prev = None
    for oid, run, amount, price in in_time_order(rows, tl):
        if oid != state["oid"]:
            close_offer()
            state = {"oid": oid, "recent": deque(maxlen=STEADY_RUNS), "steady_strong": False, "last": None}
        i = tl.index[run]
        state["recent"].append(i)
        state["last"] = (i, amount, tl.time[run])
        if (not state["steady_strong"] and window_of(tl.time[run], now) == "strong"
                and sum(1 for j in state["recent"] if j > i - STEADY_RUNS) >= STEADY_MIN):
            state["steady_strong"] = True
        if run not in tl.index:      # failed run or other category
            continue
        t = tl.time[run]
        w = window_of(t, now)
        if w:
            seen[w][oid].add(run)
            if price is not None:
                last_price[w][oid] = price
        if prev and prev[0] == oid and tl.continuous(prev[1], run) and amount is not None and prev[2] is not None:
            if amount < prev[2]:
                drops.append({"offer_id": oid, "run": run, "t": t, "prev": prev[2], "amount": amount,
                              "value": (prev[2] - amount) * (price or 0.0),
                              "seller": offers.get(oid, {}).get("seller_id")})
            elif amount > prev[2]:
                increases.append({"offer_id": oid, "t": t})
        prev = (oid, run, amount)
    close_offer()

    same_target = Counter((d["seller"], d["run"], d["amount"]) for d in drops)
    sales, edits = [], []
    for d in drops:
        units = d["prev"] - d["amount"]
        wiped = d["prev"] >= WIPE_MIN_PREV and d["amount"] < d["prev"] * WIPE_MAX_FRACTION
        bulk = d["seller"] is not None and same_target[(d["seller"], d["run"], d["amount"])] >= BULK_MIN_OFFERS
        round_target = units >= ROUND_MIN_DROP and d["amount"] >= 100 and d["amount"] % 100 == 0
        (edits if wiped or bulk or round_target else sales).append(d)

    sale_times = defaultdict(list)
    for s in sales:
        sale_times[s["offer_id"]].append(s["t"])
    restocks = []
    for inc in increases:
        if any(timedelta(0) < inc["t"] - st <= timedelta(hours=RESTOCK_AFTER_SALE_H)
               for st in sale_times.get(inc["offer_id"], [])):
            restocks.append(inc)

    return sales, restocks, edits, seen, last_price, vanish


def review_events(conn, tl):
    """(seller_id, time, new_reviews) for every review-count increase without an outage in between."""
    rows = conn.execute(
        "SELECT seller_id, run_id, review_count FROM seller_snapshots WHERE run_id >= ? "
        "ORDER BY seller_id, run_id",
        (min(tl.ids),),
    )
    out, prev = [], None
    for sid, run, count in in_time_order(rows, tl):
        if run not in tl.index:
            continue
        if (prev and prev[0] == sid and count is not None and prev[2] is not None
                and count > prev[2] and tl.continuous(prev[1], run)):
            out.append((sid, tl.time[run], count - prev[2]))
        prev = (sid, run, count)
    return out


def find_new_offers(conn, tl, seen, now):
    """Offers whose id is higher than every id seen before the window began = listed during the window.
    Returns (new offers per window, whether each window had older data to compare against)."""
    starts = {"strong": now - timedelta(hours=STRONG_HOURS), "medium": now - timedelta(hours=MEDIUM_HOURS)}
    max_before, ok = {}, {}
    for w, start in starts.items():
        before = [r for r in tl.ids if tl.time[r] <= start]
        ok[w] = bool(before)
        best = None
        for i in range(0, len(before), 500):
            chunk = before[i:i + 500]
            m = conn.execute(f"SELECT MAX(offer_id) FROM offer_snapshots WHERE run_id IN ({','.join('?' * len(chunk))})",
                             chunk).fetchone()[0]
            if m is not None and (best is None or m > best):
                best = m
        max_before[w] = best

    new = {"strong": set(), "medium": set()}
    if ok["strong"]:
        new["strong"] = {o for o in seen["strong"] if o > max_before["strong"]}
    if ok["medium"]:
        # listed in the medium window: newer than the medium start, but already existing at the strong start
        new["medium"] = {o for o in seen["medium"] if max_before["medium"] < o <= max_before["strong"]}
    return new, ok


# ---------------------------------------------------------------- trend tests

def rate_trend(c1, h1, c2, h2):
    """Compare event rate in the strong window (c1 events over h1 hours) to the medium one.
    Returns +1 / 0 / -1, or None when there isn't enough data to say."""
    if h1 < 3 or h2 < 3 or c1 + c2 < MIN_EVENTS:
        return None
    r1, r2 = c1 / h1, c2 / h2
    se = math.sqrt(max(c1, 1) / h1 ** 2 + max(c2, 1) / h2 ** 2)
    z = (r1 - r2) / se
    return 1 if z >= Z_TREND else -1 if z <= -Z_TREND else 0


def price_trend(now_prices, base_prices):
    if len(now_prices) < MIN_PRICE_OFFERS or len(base_prices) < MIN_PRICE_OFFERS:
        return None
    a, b = statistics.median(now_prices), statistics.median(base_prices)
    if b <= 0:
        return None
    change = a / b - 1
    return 1 if change >= PRICE_MOVE else -1 if change <= -PRICE_MOVE else 0


def verdict(arrows):
    if arrows["sales"] is None:
        return "not enough data"
    known = {k: v for k, v in arrows.items() if v is not None}
    score = sum(WEIGHT[k] * v for k, v in known.items())
    if score >= 2.5 and arrows["sales"] >= 0:
        return "RISING"
    if score <= -2.5 and arrows["sales"] <= 0:
        return "FALLING"
    ups = sum(1 for v in known.values() if v == 1)
    downs = sum(1 for v in known.values() if v == -1)
    return "mixed" if ups and downs else "steady"


# ---------------------------------------------------------------- per-segment numbers

def build_segments(key, only_product, ctx):
    """One dict per label of `key` (product / location / rarity)."""
    offers, now = ctx["offers"], ctx["now"]
    up, matched = ctx["uptime_matched"], ctx["matched_hours"]   # trends use matched hours only

    def label_of(oid):
        o = offers.get(oid)
        if o is None or (only_product and o["product"] not in only_product):
            return None
        return o[key]

    seg = defaultdict(lambda: {
        "sales": Counter(), "sold_offers": {"strong": set(), "medium": set()}, "sellers_sold": set(),
        "order_values": [],
        # the same things, counted only in hours of the day both windows cover (for trends)
        "sold_m": {"strong": set(), "medium": set()}, "restocks_m": Counter(), "new_m": Counter(),
        "reviews_m": Counter(),
        "restocks": Counter(), "new_lists": Counter(), "reviews": Counter(),
        "seen": {"strong": set(), "medium": set()}, "sellers_seen": set(),
    })

    for s in ctx["sales"]:
        lab, w = label_of(s["offer_id"]), window_of(s["t"], now)
        if lab is None or w is None:
            continue
        g = seg[lab]
        g["sales"][w] += 1
        g["sold_offers"][w].add(s["offer_id"])
        if s["t"].hour in matched:
            g["sold_m"][w].add(s["offer_id"])
        if w == "strong":
            g["sellers_sold"].add(s["seller"])
            g["order_values"].append(s["value"])

    for r in ctx["restocks"]:
        lab, w = label_of(r["offer_id"]), window_of(r["t"], now)
        if lab is not None and w:
            seg[lab]["restocks"][w] += 1
            if r["t"].hour in matched:
                seg[lab]["restocks_m"][w] += 1

    for w in ("strong", "medium"):
        for oid in ctx["seen"][w]:
            lab = label_of(oid)
            if lab is None:
                continue
            seg[lab]["seen"][w].add(oid)
            if w == "strong":
                seg[lab]["sellers_seen"].add(offers[oid]["seller_id"])
        for oid in ctx["new_offers"][w]:
            lab = label_of(oid)
            if lab is not None:
                seg[lab]["new_lists"][w] += 1
                first_seen = min(ctx["tl"].time[r] for r in ctx["seen"][w][oid])
                if first_seen.hour in matched:
                    seg[lab]["new_m"][w] += 1

    # reviews: split each seller's new reviews evenly across the offers they list in that window
    for sid, t, n in ctx["reviews"]:
        w = window_of(t, now)
        listed = ctx["seller_offers"][w].get(sid) if w else None
        if not listed:
            continue
        for oid in listed:
            lab = label_of(oid)
            if lab is not None:
                seg[lab]["reviews"][w] += n / len(listed)
                if t.hour in matched:
                    seg[lab]["reviews_m"][w] += n / len(listed)

    so = ctx["sold_out"]
    est = Counter()
    if so["on"] and so["rate"] is not None:
        v1, s1, v_sellers = Counter(), Counter(), defaultdict(set)
        for oid in so["vanished"]:
            lab = label_of(oid)
            if lab is not None:
                v1[lab] += 1
                v_sellers[lab].add(offers[oid]["seller_id"])
        for oid in so["steady"]:
            lab = label_of(oid)
            if lab is not None:
                s1[lab] += 1
        for lab in set(v1) | set(s1):
            # one seller clearing out or relisting several items is not several sales: at most one per seller
            est[lab] = min(max(0, round(v1[lab] - so["rate"] * s1[lab])), len(v_sellers[lab]))
            seg[lab]  # make sure the label has a row

    rows = []
    for lab, g in seg.items():
        sold_now = g["sold_offers"]["strong"]
        auto_sold = sum(1 for o in sold_now if offers[o]["auto_delivery"])
        prices_now = [ctx["last_price"]["strong"][o] for o in g["seen"]["strong"] if o in ctx["last_price"]["strong"]]
        prices_base = [ctx["last_price"]["medium"][o] for o in g["seen"]["medium"] if o in ctx["last_price"]["medium"]]

        arrows = {
            "sales": rate_trend(len(g["sold_m"]["strong"]), up["strong"], len(g["sold_m"]["medium"]), up["medium"]),
            "restocks": rate_trend(g["restocks_m"]["strong"], up["strong"], g["restocks_m"]["medium"], up["medium"]),
            "new_lists": rate_trend(g["new_m"]["strong"], up["strong"], g["new_m"]["medium"], up["medium"])
            if ctx["new_offers_ok"]["medium"] else None,
            "price": price_trend(prices_now, prices_base),
            "reviews": rate_trend(g["reviews_m"]["strong"], up["strong"], g["reviews_m"]["medium"], up["medium"]),
        }
        seen_now = len(g["seen"]["strong"])
        rows.append({
            "label": lab,
            "offers_sold_24h": len(sold_now),
            "sale_events_24h": g["sales"]["strong"],
            "sellers_with_sales_24h": len(g["sellers_sold"]),
            "offers_seen_24h": seen_now,
            "sellers_seen_24h": len(g["sellers_seen"]),
            "sell_through_24h": len(sold_now) / seen_now if seen_now else 0.0,
            "median_order_value": statistics.median(g["order_values"]) if g["order_values"] else None,
            "median_list_price": statistics.median(prices_now) if prices_now else None,
            "auto_delivery_share_sold": auto_sold / len(sold_now) if sold_now else None,
            "restocks_24h": g["restocks"]["strong"],
            "new_listings_24h": g["new_lists"]["strong"],
            "reviews_24h": g["reviews"]["strong"],
            "offers_sold_medium": len(g["sold_offers"]["medium"]),
            "restocks_medium": g["restocks"]["medium"],
            "new_listings_medium": g["new_lists"]["medium"],
            "reviews_medium": g["reviews"]["medium"],
            "median_list_price_medium": statistics.median(prices_base) if prices_base else None,
            "arrows": arrows,
            "verdict": verdict(arrows),
            # sellers still piling in (or refilling) = demand isn't a one-off
            "sold_out_est_24h": est[lab] if so["on"] else None,
            # sellers still piling in (or refilling) = demand isn't a one-off
            "confirmed": len(sold_now) + est[lab] >= 3 and (
                g["restocks"]["strong"] >= 2 or
                (g["new_lists"]["strong"] >= max(3, CONFIRM_NEW_SHARE * seen_now) and arrows["new_lists"] != -1)),
        })
    rows.sort(key=lambda r: (r["offers_sold_24h"] + (r["sold_out_est_24h"] or 0), r["sale_events_24h"]), reverse=True)
    return rows


# ---------------------------------------------------------------- to-do (plain language)

def money(x):
    if x is None:
        return "-"
    return f"${x:,.2f}" if x >= 0.1 else f"${x:.3f}"


def arrows_text(a):
    return "  ".join(f"{k.replace('_', ' ')} {ARROW[a[k]]}" for k in SIGNALS)


def todo_lines(rows, kind, limit=None):
    """Advice for one table. A segment must beat both a fixed floor and its table's own average to be recommended."""
    def sold_of(r):
        return r["offers_sold_24h"] + (r["sold_out_est_24h"] or 0)

    total_sold = sum(sold_of(r) for r in rows)
    total_seen = sum(r["offers_seen_24h"] for r in rows)
    scope_st = total_sold / total_seen if total_seen else 0
    high_st = max(LIST_MIN_SELL_THROUGH, LIST_VS_SCOPE * scope_st)
    usable = [r for r in (rows[:limit] if limit else rows)   # the bar uses every row; advice only the shown ones
              if r["label"] not in ("-", "other", "item (unnamed type)") and sold_of(r) >= 3]

    out = []
    for r in usable:
        bits = []
        sold, seen, sellers = sold_of(r), r["offers_seen_24h"], r["sellers_seen_24h"]
        st = sold / seen if seen else 0
        order, mlp = r["median_order_value"], r["median_list_price"]
        est_note = f", incl. ~{r['sold_out_est_24h']} estimated sold-out single items" if r["sold_out_est_24h"] else ""

        if r["verdict"] == "FALLING":
            bits.append(f"**Avoid / sell down**: demand falling ({arrows_text(r['arrows'])}).")
        elif r["verdict"] == "RISING":
            bits.append(f"**Get in now**: rising on several signals ({arrows_text(r['arrows'])}).")
        elif st >= high_st and sold >= LIST_MIN_SOLD and r["confirmed"]:
            bits.append(f"**List it**: {sold} of {seen} offers seen sold in 24 h ({st:.0%}{est_note}), {sellers} sellers, "
                        f"vs {scope_st:.0%} for this table overall. Confirmed by restocks/new listings.")
        elif st >= high_st:
            why = "few sales so far" if sold < LIST_MIN_SOLD else "not yet confirmed by restocks or new listings"
            bits.append(f"**Worth testing**: {sold} of {seen} offers sold ({st:.0%}{est_note}) vs {scope_st:.0%} "
                        f"overall, but {why}.")
        else:
            bits.append(f"Sells but crowded: {sold} of {seen} offers sold ({st:.0%}{est_note}) vs {scope_st:.0%} "
                        f"overall, {sellers} sellers.")

        if order is not None:
            bits.append(f"Typical order {money(order)}; typical list price {money(mlp)}"
                        f"{' and rising' if r['arrows']['price'] == 1 else ' and falling' if r['arrows']['price'] == -1 else ''}.")
        if order is not None and order < 0.05:
            bits.append("Sells for cents: only worth it with auto-delivery and volume.")
        ad = r["auto_delivery_share_sold"]
        if ad is not None and ad >= 0.7:
            bits.append(f"{ad:.0%} of offers that sold had auto-delivery.")
        out.append(f"- **{r['label']}** ({kind}): " + " ".join(bits))
    return out


def table(rows, first_col, sold_out=False):
    extra_h, extra_s = (" sold out (est.) |", "---|") if sold_out else ("", "")
    L = [f"| {first_col} | offers sold |{extra_h} of seen | sellers | typical order | trend |",
         f"|---|---|{extra_s}---|---|---|---|"]
    for r in rows:
        est = r["sold_out_est_24h"] or 0
        if r["offers_sold_24h"] or est:
            extra = f" {est} |" if sold_out else ""
            L.append(f"| {r['label']}{' ✔' if r['confirmed'] else ''} | {r['offers_sold_24h']} |{extra} "
                     f"{r['offers_seen_24h']} | {r['sellers_seen_24h']} | {money(r['median_order_value'])} | "
                     f"{r['verdict']} |")
    return L


def write_todo(path, ctx, game, sections, untagged):
    up, now = ctx["uptime"], ctx["now"]
    L = [f"# {game['name']}: what sells (report v2)", "",
         f"Latest data: {now:%Y-%m-%d %H:%M} UTC. Last 24 h compared against 24–72 h ago. "
         f"Data older than {CAP_DAYS} days ignored.", "",
         "## Data quality",
         f"- Collector running: {up['strong']:.1f} h of the last 24 h, {up['medium']:.1f} h of the 48 h before. "
         f"{ctx['errors']} failed runs in the last {CAP_DAYS} days.",
         f"- Stock drops ignored as seller edits in the last 24 h: {ctx['edits_24h']}. "
         f"Drops that span a collector gap are skipped entirely."]
    if up["strong"] < 12:
        L.append(f"- ⚠ The collector only ran {up['strong']:.1f} of the last 24 hours, so rates are rough.")
    n_matched = len(ctx["matched_hours"])
    L.append(f"- Trends compare only the hours of the day both windows cover: {n_matched} of 24 hours "
             f"({ctx['uptime_matched']['strong']:.1f} h vs {ctx['uptime_matched']['medium']:.1f} h of data).")
    if n_matched < 12:
        L.append(f"- ⚠ Only {n_matched} hours of the day can be compared, so trends are limited to those hours "
                 f"(missing ones are mostly hours the collector wasn't running yet).")
    if not ctx["new_offers_ok"]["medium"]:
        L.append("- ⚠ Not enough older data to spot new listings in the baseline window.")
    so = ctx["sold_out"]
    if so["on"]:
        rate = f"{so['rate']:.0%}" if so["rate"] is not None else "unknown"
        L.append(f"- Many offers here are single items (stock 1): when one sells, the offer just disappears, so no "
                 f"stock drop is seen. \"Sold out (est.)\" estimates those: stock-1 offers that were steadily on the page "
                 f"and then vanished for good, minus the share that vanishes anyway (multi-stock offers: {rate} in 24 h). "
                 f"It's an estimate per group, not a list of confirmed sales; to-do advice counts it in.")
    L += ["", "## What sells most (last 24 h)",
          "Ranked by how many different offers sold, not dollars. \"Of seen\" = offers of that kind seen on the page in 24 h. "
          "Typical order = median units × price per sale (approximate). ✔ = sellers are still adding listings "
          "or refilling stock, so the demand isn't a one-off.", ""]
    for name, rows, ranked, limit, note in sections:
        if not ranked:
            continue
        if note:
            L += [note, ""]
        L += table(rows[:limit] if limit else rows, name, ctx["sold_out"]["on"]) + [""]

    L += ["## Trends, signal by signal",
          "↑ up, → no clear change, ↓ down, ? not enough data. A trend is only called when the signals agree.", ""]
    for name, rows, ranked, limit, note in sections:
        L += [f"**{name}**", ""]
        shown = [r for r in rows if r["offers_sold_24h"] + r["offers_sold_medium"]]
        for r in (shown[:limit] if limit else shown):
            L.append(f"- {r['label']}: **{r['verdict']}** ({arrows_text(r['arrows'])})")
        L.append("")

    L += ["## To do (for a seller in this market)",
          "Built only from the numbers above. Segments with fewer than 3 offers sold in 24 h are left out.", ""]
    for name, rows, ranked, limit, note in sections:
        if ranked:
            L += todo_lines(rows, name, limit)
    L.append("")

    if untagged:
        L.append("## Offers that sold without a clear product type (add keywords to tagging.py if a pattern shows)")
        L += [f"- {n}× {title}" for title, n in untagged]
        L.append("")

    text = "\n".join(L)
    path.write_text(text, encoding="utf-8")
    return text


def write_csv(path, sections):
    cols = ["verdict", "confirmed", "offers_sold_24h", "sold_out_est_24h", "sale_events_24h", "sellers_with_sales_24h",
            "offers_seen_24h", "sellers_seen_24h", "sell_through_24h", "median_order_value", "median_list_price",
            "auto_delivery_share_sold", "restocks_24h", "new_listings_24h", "reviews_24h",
            "offers_sold_medium", "restocks_medium", "new_listings_medium", "reviews_medium",
            "median_list_price_medium"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig so Excel shows symbols right
        w = csv.writer(f)
        w.writerow(["group", "label"] + cols + [f"trend_{s}" for s in SIGNALS])
        for group, rows in sections:
            for r in rows:
                vals = [round(r[c], 4) if isinstance(r[c], float) else r[c] for c in cols]
                w.writerow([group, r["label"]] + vals + [ARROW[r["arrows"][s]] for s in SIGNALS])


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="Report v2 (cross-checked signals + to-do), one per game.")
    parser.add_argument("--db", default=str(DB_PATH), help="database to read (default data/tracker.db)")
    parser.add_argument("--out", default=str(REPORTS_DIR), help="folder to write reports into")
    parser.add_argument("--quiet", action="store_true", help="don't print the report, only where it was saved")
    parser.add_argument("--game", type=int, choices=sorted(GAMES), help="only this marketplace category id")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    conn = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro", uri=True)  # read-only
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    for category_id, game in GAMES.items():
        if args.game and category_id != args.game:
            continue
        report_game(conn, category_id, game, Path(args.out) / stamp, args.quiet)


def report_game(conn, category_id, game, out_root, quiet):
    global CATEGORY_ID
    CATEGORY_ID = category_id
    latest = conn.execute(
        "SELECT MAX(started_at) FROM runs WHERE category_id = ? AND status = 'ok'", (CATEGORY_ID,)
    ).fetchone()[0]
    if latest is None:
        print(f"{game['name']}: no successful runs in the database yet.")
        return
    now = parse_time(latest)
    runs, errors = load_runs(conn, now - timedelta(days=CAP_DAYS))
    tl = Timeline(runs)

    offers = {}
    for oid, seller, title, f_type, f_method, auto in conn.execute(
        "SELECT offer_id, seller_id, title, f_type, f_method, auto_delivery FROM offers WHERE category_id = ?",
        (CATEGORY_ID,),
    ):
        offers[oid] = {"seller_id": seller, "title": title, "auto_delivery": auto,
                       **tag_for(CATEGORY_ID, title, f_type, f_method)}

    sales, restocks, edits, seen, last_price, vanish = find_events(conn, tl, offers, now)
    new_offers, new_offers_ok = find_new_offers(conn, tl, seen, now)

    seller_offers = {"strong": defaultdict(set), "medium": defaultdict(set)}
    for w in ("strong", "medium"):
        for oid in seen[w]:
            o = offers.get(oid)
            if o and o["seller_id"] is not None:
                seller_offers[w][o["seller_id"]].add(oid)

    strong_start = now - timedelta(hours=STRONG_HOURS)
    medium_start = now - timedelta(hours=MEDIUM_HOURS)
    by_hour = {"strong": tl.uptime_by_hour(strong_start, now), "medium": tl.uptime_by_hour(medium_start, strong_start)}
    matched = {h for h in range(24)
               if by_hour["strong"][h] >= MIN_HOUR_UPTIME and by_hour["medium"][h] >= MIN_HOUR_UPTIME}
    # baseline: how often steadily-listed multi-stock offers vanish anyway (rotation, delisting)
    vanished_strong = [(o, one) for o, t, one in vanish["vanished"] if window_of(t, now) == "strong"]
    steady_multi = sum(1 for one in vanish["steady"].values() if not one)
    vanish_rate = (sum(1 for o, one in vanished_strong if not one) / steady_multi) if steady_multi else None
    ctx = {
        "tl": tl, "matched_hours": matched,
        "sold_out": {"on": bool(game.get("sold_out_estimate")), "rate": vanish_rate,
                     "vanished": [o for o, one in vanished_strong if one],
                     "steady": [o for o, one in vanish["steady"].items() if one]},
        "uptime_matched": {w: sum(by_hour[w][h] for h in matched) for w in by_hour},
        "offers": offers, "now": now, "sales": sales, "restocks": restocks, "seen": seen,
        "last_price": last_price, "new_offers": new_offers, "new_offers_ok": new_offers_ok,
        "reviews": review_events(conn, tl), "seller_offers": seller_offers, "errors": errors,
        "uptime": {"strong": tl.uptime_hours(strong_start, now),
                   "medium": tl.uptime_hours(medium_start, strong_start)},
        "edits_24h": sum(1 for e in edits if window_of(e["t"], now) == "strong"),
    }

    sections = [(name, build_segments(key, only, ctx), ranked, limit, note)
                for key, only, name, ranked, limit, note in game["sections"]]

    untagged = Counter()
    for s in sales:
        o = offers.get(s["offer_id"])
        if o and o["product"] in ("other", "item (unnamed type)") and window_of(s["t"], now) == "strong":
            untagged[clean_title(o["title"])[:90]] += 1

    out_dir = out_root / game["folder"]
    out_dir.mkdir(parents=True, exist_ok=True)
    text = write_todo(out_dir / "todo.md", ctx, game, sections, untagged.most_common(10))
    write_csv(out_dir / "numbers.csv", [(name, rows) for name, rows, *_ in sections])
    if not quiet:
        print(text)
    print(f"\nsaved {out_dir / 'todo.md'} and {out_dir / 'numbers.csv'}")


if __name__ == "__main__":
    main()
