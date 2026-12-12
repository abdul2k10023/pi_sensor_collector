"""Forward accepted DATA records using a local transactional outbox."""
import json
import logging
import sqlite3
import ssl
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from threading import Event, Thread

STATE = Path.home() / ".local/state/moisture-push"
CONFIG = Path.home() / ".config/moisture-push"


class BatchPublisher:
    def __init__(self):
        STATE.mkdir(parents=True, exist_ok=True)
        self.path = STATE / "outbox.sqlite"
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS pending(id INTEGER PRIMARY KEY,body TEXT NOT NULL)")
        self.ready = Event()
        self.stopping = Event()
        self.worker = Thread(target=deliver, args=(self,), daemon=True)
        self.worker.start()

    def enqueue(self, node, session, seq, status, samples):
        item = dict(received_at=datetime.now().astimezone().isoformat(), node=node,
                    session=session, seq=seq, status=status, raw_us=[str(x) for x in samples])
        with self.db:
            self.db.execute("INSERT INTO pending(body) VALUES (?)", (json.dumps(item),))
        self.ready.set()

    def close(self):
        self.stopping.set()
        self.ready.set()
        self.worker.join(timeout=16)
        self.db.close()


def deliver(publisher):
    db = sqlite3.connect(publisher.path)
    while not publisher.stopping.is_set():
        try:
            send_pending(db, publisher)
        except Exception:
            logging.exception("Endpoint delivery paused; queued batches retained")
            publisher.stopping.wait(30)
    db.close()


def send_pending(db, publisher):
    context = ssl.create_default_context(cafile=str(CONFIG / "server.crt"))
    token = (CONFIG / "token").read_text().strip()
    url = (CONFIG / "url").read_text().strip()
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    backoff = 5
    while not publisher.stopping.is_set():
        publisher.ready.clear()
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
            publisher.stopping.wait(backoff)
            backoff = min(backoff * 2, 300)
            continue
        publisher.ready.wait(30)
