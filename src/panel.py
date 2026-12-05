"""
tracker control panel: one place to check, start, stop, report and clean up.

Double-click panel.bat (or run:  .venv\\Scripts\\python panel.py)

    1  Status          is the collector running, last run, failures, disk use
    2  Run report      report.py (v2), then opens the to-do
    3  Start collector same as double-clicking start_collector.bat
    4  Stop collector  ends the background loop (no Task Manager needed)
    5  Free up space   deletes the oldest data first (raw pages down to 1 day, database down to 1 week)
    6  Log             last lines of data/collector.log
    7  Coverage        gaps and missed snapshots per category (Enter = last 24 h, or type 48, 72...)
    0  Exit

Stopping only lasts until the next login: the Startup-folder shortcut starts the collector again.
Normal cleanup is automatic: the collector deletes database rows older than 4 weeks and raw
pages older than 1 week once a day (housekeeping.py).
"""

import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import coverage
import housekeeping
import sync

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "tracker.db"
RAW_DIR = DATA_DIR / "raw"
LOG_PATH = DATA_DIR / "collector.log"
REPORTS_DIR = ROOT / "reports"
START_BAT = ROOT / "start_collector.bat"
LOCK_PORT = 47490           # must match collector.py: the running loop holds this port


# ---------------------------------------------------------------- helpers

def mb(n_bytes):
    return f"{n_bytes / 1e6:,.1f} MB"


def ask(prompt, default=""):
    try:
        answer = input(prompt).strip()
    except EOFError:
        return default
    return answer or default


def pause():
    ask("\npress Enter to go back to the menu ")


def folder_size(path):
    files = list(path.glob("*")) if path.exists() else []
    return sum(f.stat().st_size for f in files if f.is_file()), len(files)


def open_db():
    # timeout: if the collector is mid-write, wait for it instead of failing
    return sqlite3.connect(DB_PATH, timeout=60)


# ---------------------------------------------------------------- collector process

def collector_running():
    """The collector loop holds LOCK_PORT for as long as it lives. If we can't bind it, it's running."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        return False
    except OSError:
        return True
    finally:
        s.close()


def collector_pids():
    """Process ids of python(w) processes running THIS folder's 'collector.py --loop'.
    (A venv's pythonw.exe starts the real interpreter as a child, so there are usually two.)
    Matching on the folder name matters: other projects (daraz_tracker) also run a 'collector.py --loop',
    and the old pattern stopped them too (found 22 Oct)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
          f"Where-Object {{ $_.CommandLine -like '*{ROOT.name}*collector.py*--loop*' }} | "
          "Select-Object -ExpandProperty ProcessId")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.isdigit()]


def stop_collector(quiet=False):
    if not collector_running():
        if not quiet:
            print("The collector isn't running.")
        return True
    pids = collector_pids()
    if not pids:
        print("The collector is running, but its process couldn't be found. Use Task Manager → pythonw.exe.")
        return False
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    for _ in range(10):
        if not collector_running():
            if not quiet:
                print("Collector stopped. It will start again at your next login (Startup shortcut),")
                print("or with option 3.")
            return True
        time.sleep(0.5)
    print("Tried to stop it, but it still seems to be running. Check Task Manager → pythonw.exe.")
    return False


def start_collector(quiet=False):
    if collector_running():
        if not quiet:
            print("The collector is already running.")
        return True
    if not START_BAT.exists():
        print(f"Can't find {START_BAT.name}.")
        return False
    subprocess.Popen(["cmd", "/c", str(START_BAT)], cwd=ROOT,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(20):
        if collector_running():
            if not quiet:
                print("Collector started. First snapshot is being taken now, then one every 5 minutes.")
            return True
        time.sleep(0.5)
    print("Started it, but it doesn't look like it's running. Check data/collector.log.")
    return False


# ---------------------------------------------------------------- 1 status

def status():
    print("Collector:", "RUNNING" if collector_running() else "STOPPED")
    if DB_PATH.exists():
        conn = open_db()
        last = conn.execute("SELECT started_at, status FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
        last_ok = conn.execute("SELECT MAX(started_at) FROM runs WHERE status = 'ok'").fetchone()[0]
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        ok24, bad24, phone24 = conn.execute(
            "SELECT SUM(status = 'ok'), SUM(status != 'ok'), SUM(status = 'ok' AND source = 'phone') "
            "FROM runs WHERE started_at >= ?", (since,)
        ).fetchone()
        oldest = conn.execute("SELECT MIN(started_at) FROM runs").fetchone()[0]
        conn.close()
        if last_ok:
            t = datetime.fromisoformat(last_ok)
            age_min = (datetime.now(timezone.utc) - t).total_seconds() / 60
            print(f"Last good snapshot: {t.astimezone():%Y-%m-%d %H:%M} local ({age_min:,.0f} min ago)")
        if last and last[1] != "ok":
            print(f"Most recent attempt FAILED: {last[1][:120]}")
        print(f"Last 24 h: {ok24 or 0} good snapshots, {phone24 or 0} of them from the phone, {bad24 or 0} failed")
        try:  # per category, from the gaps between runs (a raw count can hide holes; see coverage.py)
            from collector import CATEGORIES
            for line in coverage.summarize(CATEGORIES, 24):
                if line.startswith(("[", "  coverage", "  gaps", "    ")):  # skip the header and run counts
                    print("  " + line)
        except Exception as e:
            print(f"  coverage check failed: {e}")
        if oldest:
            print(f"Data goes back to: {datetime.fromisoformat(oldest).astimezone():%Y-%m-%d %H:%M} local")
        print(f"Database: {mb(DB_PATH.stat().st_size)}")
    else:
        print("No database yet.")
    raw_bytes, raw_n = folder_size(RAW_DIR)
    print(f"Raw pages: {raw_n} files, {mb(raw_bytes)}")
    last_clean = None
    if LOG_PATH.exists():
        with open(LOG_PATH, encoding="utf-8", errors="replace") as f:
            last_clean = next((line for line in reversed(f.readlines()) if " cleanup: " in line), None)
    print(f"Auto-cleanup ({housekeeping.KEEP_DB_DAYS} days database, {housekeeping.KEEP_RAW_DAYS} days raw): "
          + (f"last ran {last_clean[:16]}" if last_clean else "hasn't run yet (restart the collector once)"))
    link = sync.read_link_status()
    if not link:
        print("Phone: no link info yet (restart the collector once so it runs the new code)")
    elif not link["phone"]:
        print("Phone: NOT FOUND on the Wi-Fi. If it's running, put its IP in data/phone_address.txt")
    else:
        hb = link["last_heartbeat_ok"]
        hb_txt = f"last heartbeat {datetime.fromisoformat(hb).astimezone():%H:%M}" if hb else "no heartbeat yet"
        imp = link["last_import"]
        imp_txt = (f", last merged {link['last_import_runs']} runs at {datetime.fromisoformat(imp).astimezone():%H:%M}"
                   if imp else "")
        print(f"Phone: found at {link['phone']}{' (manual)' if link['manual_address'] else ''}, {hb_txt}{imp_txt}")
        if link["last_error"]:
            print(f"  heartbeat problem: {link['last_error'][:120]}")
        if link.get("import_error"):
            print(f"  MERGE PROBLEM: {link['import_error'][:160]}")
    free = shutil.disk_usage(ROOT).free
    print(f"Free space on this drive: {free / 1e9:,.1f} GB")


# ---------------------------------------------------------------- 2 report

def run_report():
    result = subprocess.run([sys.executable, str(ROOT / "report.py"), "--quiet"], cwd=ROOT)
    if result.returncode != 0:
        print("The report failed (see the error above).")
        return
    todos = sorted(REPORTS_DIR.glob("*/*/todo.md"), key=lambda p: p.stat().st_mtime)
    if not todos:
        return
    run_folder = todos[-1].parent.parent          # reports/<time>/ holds one folder per game
    games = sorted(p.parent.name for p in run_folder.glob("*/todo.md"))
    print(f"Reports in {run_folder.name}: {', '.join(games)}")
    if ask("Open the folder now? [Y/n] ", "y").lower().startswith("y"):
        os.startfile(run_folder)


# ---------------------------------------------------------------- 5 free up space

def free_up_space():
    """One press: raw pages down to the last day, database down to the last week, file shrunk."""
    files, raw_bytes, runs = housekeeping.preview(housekeeping.FREEUP_RAW_DAYS, housekeeping.FREEUP_DB_DAYS)
    print("Free up space deletes the OLDEST data first:")
    print(f"  raw pages older than {housekeeping.FREEUP_RAW_DAYS} day:  {files} files, {mb(raw_bytes)}")
    print(f"  database older than {housekeeping.FREEUP_DB_DAYS} days: {runs} runs")
    print("The report only needs 5 days, so it keeps working.")
    if files == 0 and runs == 0:
        print("\nNothing that old. Normal cleanup already keeps things small.")
        return
    if not ask("\nGo ahead? [y/N] ").lower().startswith("y"):
        print("Cancelled, nothing deleted.")
        return

    was_running = collector_running()
    if was_running:
        print("Pausing the collector while cleaning...")
        stop_collector(quiet=True)
    try:
        print("Deleting and shrinking the database (can take a minute)...")
        files, raw_freed, runs, db_freed = housekeeping.free_up()
        print(f"Done. Freed {mb(raw_freed + max(db_freed, 0))}: {files} raw pages, {runs} database runs.")
    finally:
        if was_running:
            start_collector(quiet=True)
            print("Collector restarted.")


# ---------------------------------------------------------------- 6 log

def show_log(lines=20):
    if not LOG_PATH.exists():
        print("No log yet.")
        return
    with open(LOG_PATH, encoding="utf-8", errors="replace") as f:
        tail = f.readlines()[-lines:]
    print("".join(tail).rstrip())


# ---------------------------------------------------------------- 7 coverage

def show_coverage():
    """Full coverage summary (coverage.py) for a window you pick. Enter alone = last 24 h."""
    answer = ask("Hours to check (Enter = 24, e.g. 48 or 72): ", "24")
    try:
        hours = int(answer)
    except ValueError:
        print(f"'{answer}' isn't a number of hours.")
        return
    if not 1 <= hours <= housekeeping.KEEP_DB_DAYS * 24:
        print(f"Pick between 1 and {housekeeping.KEEP_DB_DAYS * 24} hours (that's all the database keeps).")
        return
    if not DB_PATH.exists():
        print("No database yet.")
        return
    from collector import CATEGORIES
    print()
    print("\n".join(coverage.summarize(CATEGORIES, hours)).rstrip())


# ---------------------------------------------------------------- menu

MENU = [
    ("1", "Status", status),
    ("2", "Run report", run_report),
    ("3", "Start collector", start_collector),
    ("4", "Stop collector", stop_collector),
    ("5", "Free up space", free_up_space),
    ("6", "Show log", show_log),
    ("7", "Coverage", show_coverage),
]


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    while True:
        os.system("cls" if os.name == "nt" else "clear")
        state = "RUNNING" if collector_running() else "STOPPED"
        print(f"tracker control panel        collector: {state}\n")
        for key, label, _ in MENU:
            print(f"  {key}  {label}")
        print("  0  Exit\n")
        choice = ask("> ")
        if choice in ("0", "q", "exit"):
            return
        action = next((fn for key, _, fn in MENU if key == choice), None)
        if action is None:
            continue
        print()
        try:
            action()
        except Exception as e:  # keep the panel open whatever goes wrong
            print(f"Error: {e}")
        pause()


if __name__ == "__main__":
    main()
