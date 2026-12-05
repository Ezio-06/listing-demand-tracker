"""
tracker housekeeping: keeps data/ small. Used by collector.py (once a day) and panel.py.

Normal limits (applied automatically by the collector once a day):
    database   4 weeks
    raw pages  1 week   (raw pages are only needed to re-parse recent data if a parsing bug is found)

Compression (also once a day):
    database   runs older than COMPRESS_AFTER_DAYS (6) keep only the snapshots where something changed
               (price, stock or promoted for offers; review count or online for sellers). Every sale, edit,
               price move and first appearance is still there; "same as last time" rows are dropped.
               When an offer was on the page is kept in offer_presence: one row per offer per day.
               The report only reads the last 5 days, so it never sees the compressed part.
    raw pages  every finished UTC day is packed into data/raw/archive/<category>_<YYYYMMDD>.tar.xz,
               about 7x smaller than the individual .html.gz files (pages from one day are near-identical).
               To read one again: open the .tar.xz with 7-Zip, or tarfile in Python.

Free-up mode (panel option, for when the drive is getting full):
    raw pages  1 day    (oldest go first)
    database   1 week   (the report only looks back 5 days, so it keeps working)

The daily cleanup doesn't shrink the database file: SQLite reuses the freed space for new
snapshots, so the file just stops growing. Free-up mode does shrink it (VACUUM).
"""

import gzip
import io
import re
import sqlite3
import tarfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "tracker.db"
RAW_DIR = DATA_DIR / "raw"

KEEP_DB_DAYS = 28
KEEP_RAW_DAYS = 7
FREEUP_DB_DAYS = 7
FREEUP_RAW_DAYS = 1
COMPRESS_AFTER_DAYS = 6    # a day more than the report's 5-day cap, so the report never touches compressed data
XZ_PRESET = 3              # measured on real pages: ~7x smaller, ~0.04 s per page (preset 6: 7.4x, 5x slower)

RAW_NAME = re.compile(r"^(\d+)_(\d{8})T(\d{6})Z\.html\.gz$")
ARCHIVE_NAME = re.compile(r"^(\d+)_(\d{8})\.tar\.xz$")


def utc_now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- raw pages

def _raw_entries(raw_dir):
    """Every raw page and day archive: (time it covers up to, path). Archives count as the end of their day."""
    out = []
    for f in raw_dir.glob("*.html.gz"):
        m = RAW_NAME.match(f.name)
        if m:
            out.append((datetime.strptime(m.group(2) + m.group(3), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc), f))
    for f in (raw_dir / "archive").glob("*.tar.xz"):
        m = ARCHIVE_NAME.match(f.name)
        if m:
            day = datetime.strptime(m.group(2), "%Y%m%d").replace(tzinfo=timezone.utc)
            out.append((day + timedelta(days=1), f))
    return sorted(out)


def raw_files_before(cutoff, raw_dir=RAW_DIR):
    """Raw pages / archives entirely older than cutoff, oldest first."""
    return [f for t, f in _raw_entries(raw_dir) if t < cutoff]


def delete_raw(cutoff, raw_dir=RAW_DIR):
    """Returns (files deleted, bytes freed)."""
    n = freed = 0
    for f in raw_files_before(cutoff, raw_dir):
        try:
            size = f.stat().st_size
            f.unlink()
            n += 1
            freed += size
        except OSError:
            pass  # in use or already gone: next cleanup gets it
    return n, freed


def archive_raw(raw_dir=RAW_DIR):
    """Pack every finished UTC day of loose pages into one .tar.xz per category and day.
    Returns (pages packed, bytes before, bytes after)."""
    today = utc_now().strftime("%Y%m%d")
    groups = defaultdict(list)
    for f in raw_dir.glob("*.html.gz"):
        m = RAW_NAME.match(f.name)
        if m and m.group(2) < today:
            groups[(m.group(1), m.group(2))].append(f)

    archive_dir = raw_dir / "archive"
    packed = before = after = 0
    for (category, day), files in sorted(groups.items()):
        archive_dir.mkdir(parents=True, exist_ok=True)
        target = archive_dir / f"{category}_{day}.tar.xz"
        tmp = target.with_suffix(".xz.tmp")
        existing = []
        if target.exists():  # a page that arrived late (e.g. merged from the phone): repack with it
            with tarfile.open(target, "r:xz") as tf:
                existing = [(m.name, tf.extractfile(m).read()) for m in tf.getmembers()]
        names = {n for n, _ in existing}
        with tarfile.open(tmp, "w:xz", preset=XZ_PRESET) as tf:
            for name, data in existing:
                _add(tf, name, data)
            for f in sorted(files):
                name = f.name[:-3]  # store the plain .html
                if name not in names:
                    with gzip.open(f, "rb") as g:
                        _add(tf, name, g.read())
        tmp.replace(target)  # only now is the archive complete; then the loose pages can go
        for f in files:
            before += f.stat().st_size
            f.unlink()
        packed += len(files)
        after += target.stat().st_size
    return packed, before, after


def _add(tf, name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    tf.addfile(info, io.BytesIO(data))


def read_raw(path_or_name, raw_dir=RAW_DIR):
    """Read a raw page back, loose or from its day archive. Accepts '4490_20261015T110231Z.html(.gz)'."""
    name = Path(path_or_name).name
    loose = raw_dir / (name if name.endswith(".gz") else name + ".gz")
    if loose.exists():
        with gzip.open(loose, "rt", encoding="utf-8") as f:
            return f.read()
    m = RAW_NAME.match(loose.name)
    if not m:
        raise FileNotFoundError(name)
    with tarfile.open(raw_dir / "archive" / f"{m.group(1)}_{m.group(2)}.tar.xz", "r:xz") as tf:
        # same newline handling as reading the loose .gz in text mode
        return io.TextIOWrapper(tf.extractfile(loose.name[:-3]), encoding="utf-8").read()


# ---------------------------------------------------------------- database

PRESENCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS offer_presence (
    offer_id    INTEGER NOT NULL,
    day         TEXT    NOT NULL,    -- UTC date, YYYY-MM-DD
    runs_seen   INTEGER NOT NULL,    -- snapshots that day that showed this offer
    first_run   INTEGER NOT NULL,
    last_run    INTEGER NOT NULL,
    PRIMARY KEY (offer_id, day)
);
"""


def _prepare(conn):
    conn.executescript(PRESENCE_SCHEMA)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    if "compressed" not in cols:
        conn.execute("ALTER TABLE runs ADD COLUMN compressed INTEGER DEFAULT 0")
    conn.commit()


def compress_old(db_path=DB_PATH, days=COMPRESS_AFTER_DAYS):
    """Drop unchanged snapshot rows from runs older than `days`. Returns (runs compressed, rows removed)."""
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        _prepare(conn)
        cutoff = (utc_now() - timedelta(days=days)).isoformat()
        batch = [r for r, in conn.execute(
            "SELECT run_id FROM runs WHERE started_at < ? AND COALESCE(compressed, 0) = 0", (cutoff,))]
        if not batch:
            return 0, 0
        with conn:  # all-or-nothing
            conn.execute("CREATE TEMP TABLE batch (run_id INTEGER PRIMARY KEY)")
            conn.executemany("INSERT INTO batch VALUES (?)", [(r,) for r in batch])

            # 1. remember when each offer was on the page (before any rows go)
            conn.execute("""
                INSERT INTO offer_presence (offer_id, day, runs_seen, first_run, last_run)
                SELECT os.offer_id, substr(r.started_at, 1, 10), COUNT(*), MIN(os.run_id), MAX(os.run_id)
                FROM offer_snapshots os JOIN runs r ON r.run_id = os.run_id
                WHERE os.run_id IN (SELECT run_id FROM batch)
                GROUP BY os.offer_id, substr(r.started_at, 1, 10)
                ON CONFLICT (offer_id, day) DO UPDATE SET
                    runs_seen = runs_seen + excluded.runs_seen,
                    first_run = MIN(first_run, excluded.first_run),
                    last_run  = MAX(last_run, excluded.last_run)
            """)

            # 2. offer rows identical to the same offer's previous snapshot (in time order)
            removed = conn.execute("""
                DELETE FROM offer_snapshots WHERE rowid IN (
                    SELECT rid FROM (
                        SELECT os.rowid AS rid, os.run_id,
                               os.price IS LAG(os.price) OVER w AND os.amount IS LAG(os.amount) OVER w
                               AND os.promoted IS LAG(os.promoted) OVER w AND LAG(os.run_id) OVER w IS NOT NULL
                               AS same
                        FROM offer_snapshots os JOIN runs r ON r.run_id = os.run_id
                        WHERE os.offer_id IN (SELECT DISTINCT offer_id FROM offer_snapshots
                                              WHERE run_id IN (SELECT run_id FROM batch))
                        WINDOW w AS (PARTITION BY os.offer_id ORDER BY r.started_at)
                    ) WHERE same AND run_id IN (SELECT run_id FROM batch)
                )
            """).rowcount

            # 3. same for sellers
            removed += conn.execute("""
                DELETE FROM seller_snapshots WHERE rowid IN (
                    SELECT rid FROM (
                        SELECT ss.rowid AS rid, ss.run_id,
                               ss.review_count IS LAG(ss.review_count) OVER w AND ss.online IS LAG(ss.online) OVER w
                               AND LAG(ss.run_id) OVER w IS NOT NULL AS same
                        FROM seller_snapshots ss JOIN runs r ON r.run_id = ss.run_id
                        WHERE ss.seller_id IN (SELECT DISTINCT seller_id FROM seller_snapshots
                                               WHERE run_id IN (SELECT run_id FROM batch))
                        WINDOW w AS (PARTITION BY ss.seller_id ORDER BY r.started_at)
                    ) WHERE same AND run_id IN (SELECT run_id FROM batch)
                )
            """).rowcount

            conn.execute("UPDATE runs SET compressed = 1 WHERE run_id IN (SELECT run_id FROM batch)")
            conn.execute("DROP TABLE batch")
        return len(batch), removed
    finally:
        conn.close()


def delete_db(cutoff, db_path=DB_PATH, vacuum=False):
    """Delete runs before cutoff and everything hanging off them. Returns runs deleted."""
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        _prepare(conn)
        c = cutoff.isoformat()
        with conn:  # all-or-nothing
            old = "SELECT run_id FROM runs WHERE started_at < ?"
            n_runs = conn.execute("SELECT COUNT(*) FROM runs WHERE started_at < ?", (c,)).fetchone()[0]
            if n_runs:
                conn.execute(f"DELETE FROM offer_snapshots WHERE run_id IN ({old})", (c,))
                conn.execute(f"DELETE FROM seller_snapshots WHERE run_id IN ({old})", (c,))
                conn.execute("DELETE FROM offer_presence WHERE day < ?", (c[:10],))
                conn.execute("DELETE FROM runs WHERE started_at < ?", (c,))
                # offers / sellers that no longer appear in any remaining snapshot
                conn.execute("DELETE FROM offers WHERE offer_id NOT IN (SELECT DISTINCT offer_id FROM offer_snapshots)")
                conn.execute("DELETE FROM sellers WHERE seller_id NOT IN (SELECT DISTINCT seller_id FROM seller_snapshots) "
                             "AND seller_id NOT IN (SELECT seller_id FROM offers WHERE seller_id IS NOT NULL)")
        if vacuum:
            conn.execute("VACUUM")  # rewrites the file without the freed space
        return n_runs
    finally:
        conn.close()


# ---------------------------------------------------------------- entry points

def daily_cleanup(db_path=DB_PATH, raw_dir=RAW_DIR, db_days=KEEP_DB_DAYS, raw_days=KEEP_RAW_DAYS):
    """Normal limits (the phone passes smaller ones) plus compression. Returns a one-line summary for the log."""
    now = utc_now()
    files, freed = delete_raw(now - timedelta(days=raw_days), raw_dir)
    runs = delete_db(now - timedelta(days=db_days), db_path)
    packed, before, after = archive_raw(raw_dir)
    compressed, rows = compress_old(db_path) if db_days > COMPRESS_AFTER_DAYS else (0, 0)
    return (f"cleanup: deleted {files} raw files ({freed / 1e6:.1f} MB) older than {raw_days} days, "
            f"{runs} runs older than {db_days} days | packed {packed} pages ({before / 1e6:.1f} -> "
            f"{after / 1e6:.1f} MB) | compressed {compressed} old runs ({rows} unchanged rows dropped)")


def free_up(db_path=DB_PATH, raw_dir=RAW_DIR):
    """Aggressive limits plus shrinking the file. Returns (raw files, raw bytes, runs, db bytes freed)."""
    now = utc_now()
    files, raw_freed = delete_raw(now - timedelta(days=FREEUP_RAW_DAYS), raw_dir)
    before = db_path.stat().st_size
    runs = delete_db(now - timedelta(days=FREEUP_DB_DAYS), db_path, vacuum=True)
    return files, raw_freed, runs, before - db_path.stat().st_size


def preview(raw_days, db_days, db_path=DB_PATH, raw_dir=RAW_DIR):
    """What a cleanup with these limits would delete: (raw files, raw bytes, runs)."""
    now = utc_now()
    raw = raw_files_before(now - timedelta(days=raw_days), raw_dir)
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        runs = conn.execute("SELECT COUNT(*) FROM runs WHERE started_at < ?",
                            ((now - timedelta(days=db_days)).isoformat(),)).fetchone()[0]
    finally:
        conn.close()
    return len(raw), sum(f.stat().st_size for f in raw), runs
