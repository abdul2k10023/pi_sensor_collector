"""Forward accepted DATA records using a local transactional outbox."""
import json
import logging
import os
import sqlite3
import ssl
from threading import Event, Thread
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from sensor_collector import DATA

STATE = Path.home() / ".local/state/moisture-push"
CONFIG = Path.home() / ".config/moisture-push"


def enqueue(db, path):
    with path.open("rb") as stream, db:
        stat = os.fstat(stream.fileno())
        # The first complete line also distinguishes reused inode numbers.
        first = stream.readline()
        if not first.endswith(b"\n"):
            return
        key = f"{stat.st_dev}/{stat.st_ino}/{first.hex()}"
        row = db.execute("SELECT pos FROM cursor WHERE id=?", (key,)).fetchone()
        pos = row[0] if row and row[0] <= stat.st_size else 0
        stream.seek(pos)
        for line in stream:
            if not line.endswith(b"\n"):
                break
            pos += len(line)
            stamp, _, message = line.rstrip().partition(b" DATA ")
            if not message or len(stamp) != 23:
                continue
            match = DATA.fullmatch(b"DATA " + message)
            if not match:
                raise ValueError(f"Unrecognized DATA at {path}:{pos}")
            received = datetime.strptime(stamp.decode(), "%Y-%m-%d %H:%M:%S,%f").astimezone()
            item = dict(received_at=received.isoformat(), node=match["node"].decode(),
                        session=int(match["session"]), seq=int(match["seq"]),
                        status=int(match["status"]), raw_us=match["samples"].decode().split(","))
            db.execute("INSERT INTO pending(body) VALUES (?)", (json.dumps(item),))
        db.execute("INSERT OR REPLACE INTO cursor VALUES (?,?)", (key, pos))


class BatchPublisher:
    def __init__(self, log_file):
        self.log = Path(log_file)
        self.stop = Event()
        self.thread = Thread(target=self.run, name="https-publisher", daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                publish(self.log, self.stop)
            except Exception:
                logging.exception("Publisher paused; will retry from its checkpoint")
                self.stop.wait(30)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=16)


def publish(log, stop):
    STATE.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(STATE / "outbox.sqlite")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cursor(id TEXT PRIMARY KEY,pos INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS pending(id INTEGER PRIMARY KEY,body TEXT NOT NULL);
    """)
    context = ssl.create_default_context(cafile=str(CONFIG / "server.crt"))
    token = (CONFIG / "token").read_text().strip()
    url = (CONFIG / "url").read_text().strip()
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    backoff = 5
    retry_at = 0
    while not stop.is_set():
        for path in reversed(sorted(log.parent.glob(log.name + "*"))):
            if path != log and not path.suffix[1:].isdigit():
                continue
            try:
                enqueue(db, path)
            except FileNotFoundError:
                continue  # rotation raced directory traversal
        if time.monotonic() >= retry_at:
            try:
                while rows := db.execute("SELECT id,body FROM pending ORDER BY id LIMIT 100").fetchall():
                    body = json.dumps({"batches": [json.loads(row[1]) for row in rows]}).encode()
                    request = urllib.request.Request(url, data=body, headers={
                        "Content-Type": "application/json", "Authorization": "Bearer " + token})
                    with urllib.request.urlopen(request, context=context, timeout=15) as result:
                        inserted = json.load(result)
                    if type(inserted) is not int or not 0 <= inserted <= len(rows):
                        raise ValueError("unexpected acknowledgement")
                    with db:
                        db.execute("DELETE FROM pending WHERE id<=?", (rows[-1][0],))
                    logging.info("acknowledged %d batches (%d new)", len(rows), inserted)
                backoff = 5
            except (OSError, ValueError) as error:
                logging.warning("delivery deferred: %s", error)
                retry_at = time.monotonic() + backoff
                backoff = min(backoff * 2, 300)
        stop.wait(5)
    db.close()
