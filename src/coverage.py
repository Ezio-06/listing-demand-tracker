"""
Coverage check: did we actually get a snapshot every 5 minutes?

Counting good runs isn't enough. A raw count can look healthy while hiding a 2-hour hole
(or double-count a slot where the PC and phone both ran during a handoff). So this looks at
the TIME BETWEEN good runs, per category:

    expected   = window / interval            (24 h / 5 min = 288 per category)
    gap        = two good runs more than GAP_AFTER_S apart -> one or more slots were missed
    missed     = slots that fall inside gaps (gap length / interval, minus the one that did run)
    coverage   = (expected - missed) / expected

The PC loop rewrites data/coverage.txt after every cycle (after merging the phone's runs),
so the file is always current and small enough to read anywhere. panel.py's Status uses the
same numbers.

    python coverage.py            print the last 24 h
    python coverage.py --hours 48
"""

import argparse
import os
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "tracker.db"
OUT_PATH = ROOT / "data" / "coverage.txt"

INTERVAL_S = 300        # the loop's interval (start_collector.bat uses --loop 300)
GAP_AFTER_S = 480       # normal spacing drifts between ~4 and ~6 min; 8+ min means a slot was skipped
OVERLAP_S = 120         # two good runs closer than this = PC and phone both collected (handoff)


def _t(s):
    return datetime.fromisoformat(s)


def _local(t):
    return t.astimezone().strftime("%a %H:%M")


def _dur(seconds):
    m = round(seconds / 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def _short_error(status):
    """'error: HTTPSConnectionPool(... SSLEOFError ...)' -> 'SSLEOFError'. Keeps the summary readable."""
    for key in ("SSLEOFError", "Read timed out", "ConnectTimeout", "NameResolution", "502", "503", "403",
                "429", "too few offers"):
        if key in status:
            return key
    return status.removeprefix("error: ")[:40]


def category_coverage(conn, category_id, since, until):
    rows = conn.execute(
        "SELECT started_at, status, source FROM runs WHERE category_id = ? AND started_at >= ? "
        "ORDER BY started_at", (category_id, since.isoformat())
    ).fetchall()
    good = [(_t(t), src) for t, s, src in rows if s == "ok"]
    failed = [s for _, s, _ in rows if s != "ok"]

    # Treat the window edges as boundaries, so "collector off for the first 6 hours" counts too.
    times = [since] + [t for t, _ in good] + [until]
    gaps = []
    for a, b in zip(times, times[1:]):
        span = (b - a).total_seconds()
        if span > GAP_AFTER_S:
            gaps.append((a, b, span))
    # A gap of N intervals means N-1 slots were missed (the run at its end did happen).
    # At the edges there's no run on the window side, so a 10-min lead-in is still 1 missed slot.
    missed = sum(max(1, round(span / INTERVAL_S) - 1) for _, _, span in gaps)
    expected = round((until - since).total_seconds() / INTERVAL_S)
    if not good:
        missed = expected  # no runs at all: the edge-to-edge "gap" is the whole window
    overlaps = sum(1 for (a, sa), (b, sb) in zip(good, good[1:])
                   if (b - a).total_seconds() < OVERLAP_S and sa != sb)
    return {
        "expected": expected,
        "good": len(good),
        "by_source": Counter(src for _, src in good),
        "failed": len(failed),
        "errors": Counter(_short_error(s) for s in failed),
        "gaps": gaps,
        "missed": missed,
        "coverage": max(0.0, (expected - missed) / expected) if expected else 0.0,
        "overlaps": overlaps,
    }


def summarize(categories, hours=24, db_path=DB_PATH, now=None):
    """Returns the summary as a list of text lines. categories: {id: label}."""
    until = now or datetime.now(timezone.utc)
    since = until - timedelta(hours=hours)
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        results = {cid: category_coverage(conn, cid, since, until) for cid in categories}
    finally:
        conn.close()

    lines = [
        f"tracker coverage, last {hours} h ({_local(since)} -> {_local(until)} local)",
        f"as of {until.astimezone():%Y-%m-%d %H:%M:%S} local; expected 1 snapshot per category every "
        f"{INTERVAL_S // 60} min",
        "",
    ]
    for cid, label in categories.items():
        r = results[cid]
        src = ", ".join(f"{n} {s}" for s, n in sorted(r["by_source"].items())) or "none"
        lines.append(f"[{cid}] {label}")
        lines.append(f"  coverage {r['coverage']:.1%}: {r['expected'] - r['missed']} of {r['expected']} slots "
                     f"filled, {r['missed']} missed")
        lines.append(f"  good runs {r['good']} ({src})"
                     + (f", {r['overlaps']} handoff overlaps" if r["overlaps"] else ""))
        errs = ", ".join(f"{n}x {e}" for e, n in r["errors"].most_common())
        lines.append(f"  failed attempts {r['failed']}" + (f" ({errs})" if errs else ""))
        if r["gaps"]:
            lines.append(f"  gaps ({len(r['gaps'])}):")
            for a, b, span in r["gaps"]:
                lines.append(f"    {_local(a)} -> {_local(b)}  {_dur(span)}")
        else:
            lines.append("  gaps: none")
        lines.append("")
    return lines


def write_summary(categories, hours=24, db_path=DB_PATH, out_path=OUT_PATH):
    """Rewrite data/coverage.txt. Written to a temp file first so nobody ever reads half a file."""
    text = "\n".join(summarize(categories, hours, db_path)) + "\n"
    tmp = Path(str(out_path) + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out_path)


def main():
    from collector import CATEGORIES  # only for the command line; the loop passes its own
    parser = argparse.ArgumentParser(description="Show snapshot coverage and gaps.")
    parser.add_argument("--hours", type=int, default=24)
    args = parser.parse_args()
    print("\n".join(summarize(CATEGORIES, args.hours)))


if __name__ == "__main__":
    main()
