"""
tracker collector: takes snapshots of marketplace category pages and stores them in SQLite.

One run = for each category in CATEGORIES:
    1. download the category page
    2. save the raw HTML (gzipped) to data/raw/
    3. parse every offer row
    4. write a run row + offer and seller snapshots to data/tracker.db

Later scripts compare snapshots between runs (e.g. stock dropping = units sold).
This file only collects; it never analyses.

Usage:
    python collector.py              # one run, then exit
    python collector.py --loop 300   # run every 300 seconds until stopped (what start_collector.bat uses)
    python collector.py --loop 300 --role phone    # on the phone: only collects while the PC isn't

Roles (sync.py):
    pc     (default) collects every cycle, sends the phone a heartbeat, merges the phone's snapshots
    phone  collects only when the PC's heartbeat has stopped (PC off/asleep), serves its data to the PC

The loop also cleans up after itself once a day (housekeeping.py). PC: database rows older than
4 weeks and raw pages older than 1 week are deleted. Phone: 3 days and 1 day.
"""

import argparse
import gzip
import logging
import re
import socket
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

import housekeeping  # deletes old data
import sync          # PC <-> phone handoff


# ---------------------------------------------------------------- settings

# Marketplace category id -> label. Add more categories here later.
CATEGORIES = {
    4490: "Roblox / Steal An Egg",
    925: "Roblox / Murder Mystery 2",
    4753: "Roblox / Anime Adventures",
}

# Site name replaced with a placeholder for safety reasons (see README, "Redactions"). The code runs
# only if you point this at a site whose category pages match parse_offers().
BASE_URL = "https://marketplace.example/en/lots/{}/"

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DB_PATH = DATA_DIR / "tracker.db"
LOG_PATH = DATA_DIR / "collector.log"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/129.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

LOCK_PORT = 47490          # local port held while a loop runs, so two loops can't run at once
REQUEST_TIMEOUT = 30        # seconds to wait for the marketplace before giving up
GAP_BETWEEN_PAGES = 5       # seconds between categories, to stay polite
MIN_EXPECTED_OFFERS = 50    # fewer than this = probably blocked or layout changed
CLEANUP_EVERY_HOURS = 24    # how often the loop deletes old data (see housekeeping.py for the limits)
KEEP = {                    # role -> (database days, raw page days)
    "pc": (housekeeping.KEEP_DB_DAYS, housekeeping.KEEP_RAW_DAYS),
    "phone": (3, 1),        # the PC merges the phone's data; the phone only needs a buffer
}

ROLE = "pc"                 # set from --role; stored on every run so merged data shows where it came from


# ---------------------------------------------------------------- database

SCHEMA = """
-- One row per attempt to collect one category (failed attempts too, so gaps are visible).
CREATE TABLE IF NOT EXISTS runs (
    run_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id  INTEGER NOT NULL,
    started_at   TEXT    NOT NULL,   -- UTC, ISO 8601
    status       TEXT    NOT NULL,   -- 'ok' or 'error: ...'
    offer_count  INTEGER,            -- offers on the page (the marketplace caps this, e.g. 2000)
    total_offers INTEGER,            -- the category's true total, from the counter pills
    raw_path     TEXT,
    source       TEXT                -- 'pc' or 'phone' (which device took the snapshot)
);

-- Facts about an offer that rarely change. One row per offer, updated to the latest values.
-- (Old titles are still in the raw HTML if ever needed.)
CREATE TABLE IF NOT EXISTS offers (
    offer_id        INTEGER PRIMARY KEY,
    category_id     INTEGER NOT NULL,
    seller_id       INTEGER,
    title           TEXT,
    f_type          TEXT,
    f_method        TEXT,
    auto_delivery   INTEGER,         -- 1/0
    first_seen_run  INTEGER NOT NULL,
    last_seen_run   INTEGER NOT NULL
);

-- What changes between runs. One row per offer per run.
CREATE TABLE IF NOT EXISTS offer_snapshots (
    run_id    INTEGER NOT NULL,
    offer_id  INTEGER NOT NULL,
    price     REAL,                  -- USD
    amount    INTEGER,               -- stock shown on the page
    promoted  INTEGER,               -- 1/0
    PRIMARY KEY (run_id, offer_id)
);

CREATE TABLE IF NOT EXISTS sellers (
    seller_id       INTEGER PRIMARY KEY,
    name            TEXT,
    first_seen_run  INTEGER NOT NULL,
    last_seen_run   INTEGER NOT NULL
);

-- Seller's total review count per run. Rising count = new reviews = sales.
CREATE TABLE IF NOT EXISTS seller_snapshots (
    run_id        INTEGER NOT NULL,
    seller_id     INTEGER NOT NULL,
    review_count  INTEGER,
    online        INTEGER,           -- 1/0
    PRIMARY KEY (run_id, seller_id)
);

CREATE INDEX IF NOT EXISTS idx_offer_snapshots_offer ON offer_snapshots (offer_id);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs (started_at);
CREATE INDEX IF NOT EXISTS idx_seller_snapshots_seller ON seller_snapshots (seller_id);
"""


def open_db(path=DB_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def migrate(conn):
    """Add columns introduced after a database was first created.

    CREATE TABLE IF NOT EXISTS skips tables that already exist, so new columns
    never reach an old database on their own. Each entry here adds one if missing.
    """
    added_later = [
        ("runs", "total_offers", "INTEGER"),
        ("runs", "source", "TEXT"),
    ]
    for table, column, col_type in added_later:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_started ON runs (started_at)")
    conn.commit()


# ---------------------------------------------------------------- fetch + save

def fetch(url):
    """Download a page and return its HTML. Raises on network errors or non-200 status."""
    resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.text


def save_raw(html, category_id, started_at):
    """Save the page gzipped, named by category and UTC time. Returns the path."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    stamp = started_at.strftime("%Y%m%dT%H%M%SZ")
    path = RAW_DIR / f"{category_id}_{stamp}.html.gz"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write(html)
    return path


def load_raw(path):
    """Read a saved page back (for re-parsing old snapshots later)."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------- parse

def to_int(text):
    """'99 987' -> 99987, '5 reviews' -> 5, None/'' / 'No reviews' -> None."""
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    return int(digits) if digits else None


def text_of(row, selector):
    """Visible text of the first match inside row, or None if it isn't there."""
    el = row.select_one(selector)
    return el.get_text(strip=True) if el else None


def parse_seller_id(row):
    # data-user only exists on promoted offers, so read the avatar link instead.
    avatar = row.select_one(".avatar-photo")
    if not avatar:
        return None
    match = re.search(r"/users/(\d+)/", avatar.get("data-href", ""))
    return int(match.group(1)) if match else None


def parse_review_count(row):
    # Established sellers: <span class="rating-mini-count">295</span>
    # New sellers have no stars, just text: "5 reviews" or "No reviews".
    count = text_of(row, ".rating-mini-count")
    if count is not None:
        return to_int(count)
    box = text_of(row, ".media-user-reviews")
    if box is not None:
        return to_int(box) or 0
    return None


def parse_price(row):
    # data-s is the exact USD price; the visible text is rounded.
    el = row.select_one(".tc-price")
    if el is None or not el.has_attr("data-s"):
        return None
    try:
        return float(el["data-s"])
    except ValueError:
        return None


def parse_total_offers(html, category_id):
    """The category's true offer count from the counter pills at the top of the page.

    The offer list itself is capped (Steal An Egg: 2000 of ~13000), but each pill shows
    the full count:  <a href=".../lots/4490/" class="counter-item"> ... <div class="counter-value">13029</div>
    """
    soup = BeautifulSoup(html, "html.parser")
    for pill in soup.select("a.counter-item"):
        if pill.get("href", "").rstrip("/").endswith(f"/lots/{category_id}"):
            return to_int(text_of(pill, ".counter-value"))
    return None


def parse_offers(html):
    """Return a list of dicts, one per offer row on a category page."""
    soup = BeautifulSoup(html, "html.parser")
    offers = {}  # offer_id -> dict, so each offer is stored once

    for row in soup.select("a.tc-item"):
        id_match = re.search(r"id=(\d+)", row.get("href", ""))
        if not id_match:
            continue  # without an offer id we can't track it across runs
        offer_id = int(id_match.group(1))
        promoted = "offer-promoted" in row.get("class", [])

        # Promoted offers appear twice: pinned at the top AND in their normal position.
        # Keep the first copy, but remember it was promoted.
        if offer_id in offers:
            offers[offer_id]["promoted"] = offers[offer_id]["promoted"] or promoted
            continue

        offers[offer_id] = {
            "offer_id": offer_id,
            "seller_id": parse_seller_id(row),
            "seller_name": text_of(row, ".media-user-name"),
            "seller_reviews": parse_review_count(row),
            "online": row.get("data-online") == "1",
            "title": text_of(row, ".tc-desc-text"),
            "f_type": row.get("data-f-type"),
            "f_method": row.get("data-f-method"),
            "auto_delivery": row.get("data-auto") == "1",
            "promoted": promoted,
            "price": parse_price(row),
            "amount": to_int(text_of(row, ".tc-amount")),
        }

    return list(offers.values())


# ---------------------------------------------------------------- store

def store_run(conn, category_id, started_at, raw_path, offers, total_offers=None):
    """Write one successful run and all its snapshots in a single transaction."""
    with conn:  # commits at the end, or rolls everything back if anything fails
        cur = conn.execute(
            "INSERT INTO runs (category_id, started_at, status, offer_count, total_offers, raw_path, source) "
            "VALUES (?, ?, 'ok', ?, ?, ?, ?)",
            (category_id, started_at.isoformat(), len(offers), total_offers, str(raw_path), ROLE),
        )
        run_id = cur.lastrowid

        for o in offers:
            conn.execute(
                """
                INSERT INTO offers (offer_id, category_id, seller_id, title, f_type, f_method,
                                    auto_delivery, first_seen_run, last_seen_run)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (offer_id) DO UPDATE SET
                    seller_id     = excluded.seller_id,
                    title         = excluded.title,
                    f_type        = excluded.f_type,
                    f_method      = excluded.f_method,
                    auto_delivery = excluded.auto_delivery,
                    last_seen_run = excluded.last_seen_run
                """,
                (o["offer_id"], category_id, o["seller_id"], o["title"], o["f_type"],
                 o["f_method"], int(o["auto_delivery"]), run_id, run_id),
            )
            conn.execute(
                "INSERT INTO offer_snapshots (run_id, offer_id, price, amount, promoted) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, o["offer_id"], o["price"], o["amount"], int(o["promoted"])),
            )

            if o["seller_id"] is None:
                continue
            conn.execute(
                """
                INSERT INTO sellers (seller_id, name, first_seen_run, last_seen_run)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (seller_id) DO UPDATE SET
                    name          = excluded.name,
                    last_seen_run = excluded.last_seen_run
                """,
                (o["seller_id"], o["seller_name"], run_id, run_id),
            )
            # A seller has many offers on the page; keep one snapshot row per seller per run.
            conn.execute(
                "INSERT OR IGNORE INTO seller_snapshots (run_id, seller_id, review_count, online) "
                "VALUES (?, ?, ?, ?)",
                (run_id, o["seller_id"], o["seller_reviews"], int(o["online"])),
            )

    return run_id


def store_failure(conn, category_id, started_at, error, raw_path=None):
    with conn:
        conn.execute(
            "INSERT INTO runs (category_id, started_at, status, offer_count, raw_path, source) "
            "VALUES (?, ?, ?, NULL, ?, ?)",
            (category_id, started_at.isoformat(), f"error: {error}"[:500],
             str(raw_path) if raw_path else None, ROLE),
        )


# ---------------------------------------------------------------- run

def collect_category(conn, category_id):
    """Fetch, save, parse and store one category. Returns True on success."""
    started_at = datetime.now(timezone.utc)
    url = BASE_URL.format(category_id)
    raw_path = None

    try:
        html = fetch(url)
        raw_path = save_raw(html, category_id, started_at)
        offers = parse_offers(html)

        if len(offers) < MIN_EXPECTED_OFFERS:
            raise ValueError(f"only {len(offers)} offers parsed (blocked or layout changed?)")

        total_offers = parse_total_offers(html, category_id)
        run_id = store_run(conn, category_id, started_at, raw_path, offers, total_offers)

    except Exception as e:
        log.error("category %s failed: %s", category_id, e)
        store_failure(conn, category_id, started_at, e, raw_path)
        return False

    sellers = {o["seller_id"] for o in offers}
    missing_seller = sum(1 for o in offers if o["seller_id"] is None)
    if total_offers:
        coverage = f"{len(offers)} of {total_offers} offers ({len(offers) / total_offers:.0%})"
    else:
        coverage = f"{len(offers)} offers (total not found)"
    log.info(
        "category %s ok | run %s | %s | %s sellers | %s offers without seller id",
        category_id, run_id, coverage, len(sellers), missing_seller,
    )
    return True


def setup_logging():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


log = logging.getLogger("tracker")


def run_once():
    """Collect every category once. Returns True if all succeeded."""
    conn = open_db()
    results = []
    try:
        for i, category_id in enumerate(CATEGORIES):
            if i > 0:
                time.sleep(GAP_BETWEEN_PAGES)
            results.append(collect_category(conn, category_id))
    finally:
        conn.close()
    return all(results)


def acquire_single_instance_lock():
    """Hold a local port for as long as this process lives.

    If another loop already holds it, bind() fails and we know not to start a second one.
    Windows releases the port automatically when the process exits or crashes,
    so there's no stale lock file to clean up.
    """
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        return None
    return lock  # must stay referenced, or Python closes it and frees the port


def run_loop(interval):
    lock = acquire_single_instance_lock()
    if lock is None:
        log.info("another collector loop is already running; exiting")
        return

    log.info("loop started (%s): every %s seconds", ROLE, interval)
    open_db().close()  # create / migrate the database before the link threads touch it
    link = sync.PhoneLink(DB_PATH) if ROLE == "phone" else sync.PcLink()
    if ROLE == "phone":
        time.sleep(15)  # give a running PC the chance to send its first heartbeat before deciding
    last_cleanup = None  # wall-clock time, so a laptop that slept overnight still cleans once a day
    while True:
        started = time.monotonic()
        try:
            if ROLE == "pc" or not link.pc_active():
                run_once()
        except Exception as e:  # one bad cycle (disk, DB, anything) must not kill the loop
            log.exception("cycle crashed: %s", e)

        if ROLE == "pc":
            try:
                link.pull(DB_PATH)  # merge whatever the phone collected while this PC was off
            except Exception as e:
                log.exception("merging phone data failed: %s", e)
            try:
                import coverage  # here, not at the top: the phone's copy of tracker doesn't have it
                coverage.write_summary(CATEGORIES)  # data/coverage.txt, after the merge so phone runs count
            except Exception as e:
                log.exception("coverage summary failed: %s", e)

        # Self-cleaning: right after the first snapshot of each session, then every 24 hours.
        now = datetime.now(timezone.utc)
        if last_cleanup is None or now - last_cleanup >= timedelta(hours=CLEANUP_EVERY_HOURS):
            try:
                db_days, raw_days = KEEP[ROLE]
                log.info(housekeeping.daily_cleanup(db_days=db_days, raw_days=raw_days))
            except Exception as e:  # a failed cleanup just waits for the next try
                log.exception("cleanup failed: %s", e)
            last_cleanup = now

        # Sleep for whatever is left of the interval. If the laptop slept in between,
        # the next cycle simply starts as soon as it wakes up.
        elapsed = time.monotonic() - started
        time.sleep(max(1, interval - elapsed))


def main():
    parser = argparse.ArgumentParser(description="Snapshot marketplace category pages into SQLite.")
    parser.add_argument("--loop", type=int, metavar="SECONDS",
                        help="keep running, one collection every SECONDS (e.g. 300)")
    parser.add_argument("--role", choices=["pc", "phone"], default="pc",
                        help="pc (default) or phone: the phone only collects while the PC isn't")
    args = parser.parse_args()

    global ROLE
    ROLE = args.role

    setup_logging()
    if args.loop:
        run_loop(args.loop)
    else:
        sys.exit(0 if run_once() else 1)


if __name__ == "__main__":
    main()
