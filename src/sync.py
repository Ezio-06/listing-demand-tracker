"""
tracker sync: lets a phone cover for the PC when the PC is off, with no IP addresses to set up.

How the two find and talk to each other (same Wi-Fi):

    phone  --UDP broadcast "tracker-phone 47492" every 30 s-->  PC    (so the PC learns the phone's address)
    PC     --HTTP GET /heartbeat every 60 s---------------->  phone (so the phone knows the PC is collecting)
    PC     --HTTP GET /export?since=...--------------------->  phone (PC pulls snapshots it doesn't have yet)

The phone only collects when it hasn't had a heartbeat for PC_TIMEOUT_S (6 minutes): PC off, asleep,
or its collector stopped. When the PC comes back, its heartbeats make the phone stand down, and the
PC merges the night's snapshots into its own database (they keep their real timestamps).

If broadcasts don't get through (some routers block them), put the phone's IP address in
data/phone_address.txt on the PC (one line, e.g. 192.168.1.23) and the PC uses that instead.

Status for the control panel is written to data/link_status.json on the PC once a minute.
"""

import gzip
import json
import logging
import os
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("tracker")

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
PHONE_ADDRESS_FILE = DATA_DIR / "phone_address.txt"
LINK_STATUS_FILE = DATA_DIR / "link_status.json"

BEACON_PORT = int(os.environ.get("TRACKER_BEACON_PORT", 47493))   # UDP: phone -> everyone
PHONE_PORT = int(os.environ.get("TRACKER_PHONE_PORT", 47492))     # HTTP on the phone
BEACON_ADDR = os.environ.get("TRACKER_BEACON_ADDR", "255.255.255.255")
BEACON_EVERY_S = 30
HEARTBEAT_EVERY_S = 60
PC_TIMEOUT_S = 6 * 60          # phone takes over after this long without a heartbeat
PHONE_LOST_S = 5 * 60          # PC forgets the phone's address after this long without a beacon
EXPORT_BATCH = 10              # runs per /export request (small: a phone with its screen off is slow)
MAX_BATCHES_PER_PULL = 40      # at most 400 runs merged per collector cycle (a full night is ~150)
HTTP_TIMEOUT = 20              # heartbeat
EXPORT_TIMEOUT = 120           # building an export on a sleepy phone can take a while


def utc_now():
    return datetime.now(timezone.utc)


# ================================================================ phone side

class PhoneLink:
    """Runs on the phone: answers heartbeats and exports, and broadcasts where it is."""

    def __init__(self, db_path):
        self.db_path = db_path
        self.last_heartbeat = 0.0        # wall clock (time.time()), survives the phone dozing
        self._pc_was_active = None

        link = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(url.query)
                try:
                    if url.path == "/heartbeat":
                        link.last_heartbeat = time.time()
                        self._send(b"ok", "text/plain")
                    elif url.path == "/export":
                        since = q.get("since", [""])[0]
                        limit = int(q.get("limit", [EXPORT_BATCH])[0])
                        body = gzip.compress(json.dumps(export_runs(link.db_path, since, limit)).encode())
                        self._send(body, "application/json", gzipped=True)
                    else:
                        self.send_error(404)
                except Exception as e:  # never let one bad request kill the server thread
                    log.exception("phone server error: %s", e)
                    self.send_error(500)

            def _send(self, body, ctype, gzipped=False):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                if gzipped:
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # keep the collector log clean
                pass

        self.server = ThreadingHTTPServer(("0.0.0.0", PHONE_PORT), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self._beacon, daemon=True).start()
        log.info("phone link: serving on port %s, broadcasting on %s", PHONE_PORT, BEACON_PORT)

    def _beacon(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        msg = f"tracker-phone {PHONE_PORT}".encode()
        while True:
            try:
                s.sendto(msg, (BEACON_ADDR, BEACON_PORT))
            except OSError:
                pass  # Wi-Fi down for a moment; try again next time
            time.sleep(BEACON_EVERY_S)

    def pc_active(self):
        """True if the PC sent a heartbeat recently. Logs only when this changes."""
        active = time.time() - self.last_heartbeat < PC_TIMEOUT_S
        if active != self._pc_was_active:
            log.info("PC is collecting: phone standing by" if active else "no PC heartbeat: phone collecting")
            self._pc_was_active = active
        return active


def export_runs(db_path, since, limit=EXPORT_BATCH):
    """The next `limit` runs after `since` (UTC ISO time), with everything needed to merge them."""
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        runs = conn.execute(
            "SELECT run_id, category_id, started_at, status, offer_count, total_offers FROM runs "
            "WHERE started_at > ? ORDER BY started_at LIMIT ?", (since or "", limit),
        ).fetchall()
        if not runs:
            return {"runs": []}
        ids = [r[0] for r in runs]
        marks = ",".join("?" * len(ids))
        snaps = conn.execute(
            f"SELECT run_id, offer_id, price, amount, promoted FROM offer_snapshots WHERE run_id IN ({marks})", ids
        ).fetchall()
        sellers_snaps = conn.execute(
            f"SELECT run_id, seller_id, review_count, online FROM seller_snapshots WHERE run_id IN ({marks})", ids
        ).fetchall()
        offer_ids = sorted({s[1] for s in snaps})
        offers = []
        for i in range(0, len(offer_ids), 5000):
            chunk = offer_ids[i:i + 5000]
            offers += conn.execute(
                "SELECT offer_id, category_id, seller_id, title, f_type, f_method, auto_delivery FROM offers "
                f"WHERE offer_id IN ({','.join('?' * len(chunk))})", chunk,
            ).fetchall()
        seller_ids = sorted({s[1] for s in sellers_snaps} | {o[2] for o in offers if o[2] is not None})
        sellers = []
        for i in range(0, len(seller_ids), 5000):
            chunk = seller_ids[i:i + 5000]
            sellers += conn.execute(
                f"SELECT seller_id, name FROM sellers WHERE seller_id IN ({','.join('?' * len(chunk))})", chunk
            ).fetchall()
        return {"runs": runs, "offer_snapshots": snaps, "seller_snapshots": sellers_snaps,
                "offers": offers, "sellers": sellers}
    finally:
        conn.close()


# ================================================================ PC side

class PcLink:
    """Runs on the PC: finds the phone, sends heartbeats, pulls the phone's snapshots."""

    def __init__(self):
        self.phone = None            # (ip, port)
        self.phone_seen = 0.0
        self.last_heartbeat_ok = None
        self.last_import = None      # (time, runs merged)
        self.last_error = None         # heartbeat problem
        self.import_error = None       # merge problem (kept separately so a heartbeat can't hide it)
        self._import_failing = False
        threading.Thread(target=self._listen, daemon=True).start()
        threading.Thread(target=self._heartbeat, daemon=True).start()

    def _manual_address(self):
        try:
            ip = PHONE_ADDRESS_FILE.read_text(encoding="utf-8").strip()
            return (ip, PHONE_PORT) if ip else None
        except OSError:
            return None

    def phone_address(self):
        manual = self._manual_address()
        if manual:
            return manual
        if self.phone and time.time() - self.phone_seen < PHONE_LOST_S:
            return self.phone
        return None

    def _listen(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("", BEACON_PORT))
        except OSError as e:
            log.error("pc link: can't listen for the phone on UDP %s: %s", BEACON_PORT, e)
            return
        while True:
            try:
                data, (ip, _) = s.recvfrom(256)
            except OSError:
                time.sleep(5)
                continue
            parts = data.decode(errors="replace").split()
            if len(parts) == 2 and parts[0] == "tracker-phone" and parts[1].isdigit():
                if self.phone != (ip, int(parts[1])):
                    log.info("pc link: found phone at %s", ip)
                self.phone, self.phone_seen = (ip, int(parts[1])), time.time()

    def _get(self, path, timeout=HTTP_TIMEOUT):
        addr = self.phone_address()
        if addr is None:
            return None
        url = f"http://{addr[0]}:{addr[1]}{path}"
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return body

    def _heartbeat(self):
        while True:
            try:
                if self._get("/heartbeat") is not None:
                    self.last_heartbeat_ok = utc_now()
                    self.last_error = None
            except Exception as e:
                self.last_error = f"heartbeat: {e}"
            self.write_status()
            time.sleep(HEARTBEAT_EVERY_S)

    def pull(self, db_path):
        """Merge every phone run the PC doesn't have yet. Call from the collector loop. Returns runs merged."""
        if self.phone_address() is None:
            return 0
        conn = sqlite3.connect(db_path, timeout=60)
        merged = 0
        try:
            for _ in range(MAX_BATCHES_PER_PULL):
                since = conn.execute("SELECT MAX(started_at) FROM runs WHERE source = 'phone'").fetchone()[0] or ""
                started = time.monotonic()
                try:
                    body = self._get(f"/export?since={urllib.parse.quote(since)}&limit={EXPORT_BATCH}",
                                     timeout=EXPORT_TIMEOUT)
                except Exception as e:
                    self.import_error = f"{utc_now():%Y-%m-%d %H:%M} UTC: {e}"
                    if not self._import_failing:  # log the first failure, not one every 5 minutes
                        log.error("pc link: fetching phone data failed: %s", e)
                    self._import_failing = True
                    break
                if self._import_failing:
                    log.info("pc link: fetching phone data works again (%.0f s per batch)", time.monotonic() - started)
                self._import_failing = False
                self.import_error = None
                if body is None:
                    break
                batch = json.loads(body)
                if not batch["runs"]:
                    break
                merged += import_batch(conn, batch)
                if len(batch["runs"]) < EXPORT_BATCH:
                    break
        finally:
            conn.close()
        if merged:
            self.last_import = (utc_now(), merged)
            log.info("pc link: merged %s runs from the phone", merged)
        self.write_status()
        return merged

    def write_status(self):
        addr = self.phone_address()
        status = {
            "updated": utc_now().isoformat(),
            "phone": addr[0] if addr else None,
            "manual_address": self._manual_address() is not None,
            "last_heartbeat_ok": self.last_heartbeat_ok.isoformat() if self.last_heartbeat_ok else None,
            "last_import": self.last_import[0].isoformat() if self.last_import else None,
            "last_import_runs": self.last_import[1] if self.last_import else 0,
            "last_error": self.last_error,
            "import_error": self.import_error,
        }
        try:
            LINK_STATUS_FILE.write_text(json.dumps(status, indent=1), encoding="utf-8")
        except OSError:
            pass


def import_batch(conn, batch):
    """Insert one exported batch with fresh run ids. Runs already present (same time) are skipped."""
    merged = 0
    with conn:
        run_map = {}
        for run_id, category_id, started_at, status, offer_count, total_offers in batch["runs"]:
            exists = conn.execute("SELECT 1 FROM runs WHERE category_id = ? AND started_at = ?",
                                  (category_id, started_at)).fetchone()
            if exists:
                continue
            cur = conn.execute(
                "INSERT INTO runs (category_id, started_at, status, offer_count, total_offers, raw_path, source) "
                "VALUES (?, ?, ?, ?, ?, NULL, 'phone')",
                (category_id, started_at, status, offer_count, total_offers),
            )
            run_map[run_id] = cur.lastrowid
            merged += 1
        if not run_map:
            return 0
        any_run = min(run_map.values())

        for seller_id, name in batch["sellers"]:
            conn.execute("INSERT INTO sellers (seller_id, name, first_seen_run, last_seen_run) VALUES (?, ?, ?, ?) "
                         "ON CONFLICT (seller_id) DO NOTHING", (seller_id, name, any_run, any_run))
        for oid, cat, seller, title, f_type, f_method, auto in batch["offers"]:
            conn.execute(
                "INSERT INTO offers (offer_id, category_id, seller_id, title, f_type, f_method, auto_delivery, "
                "first_seen_run, last_seen_run) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (offer_id) DO NOTHING",
                (oid, cat, seller, title, f_type, f_method, auto, any_run, any_run),
            )
        conn.executemany(
            "INSERT OR IGNORE INTO offer_snapshots (run_id, offer_id, price, amount, promoted) VALUES (?, ?, ?, ?, ?)",
            [(run_map[r], o, p, a, pr) for r, o, p, a, pr in batch["offer_snapshots"] if r in run_map],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO seller_snapshots (run_id, seller_id, review_count, online) VALUES (?, ?, ?, ?)",
            [(run_map[r], s, rc, on) for r, s, rc, on in batch["seller_snapshots"] if r in run_map],
        )
    return merged


def read_link_status():
    """For the control panel. Returns a dict, or None if the PC collector hasn't written one."""
    try:
        return json.loads(LINK_STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
