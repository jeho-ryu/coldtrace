"""Loopback collectors and application messages for ColdTrace."""

import json
import socketserver
import sqlite3
import threading


HOST = "127.0.0.1"
THRESHOLD = 8.0
MAX_FRAME = 2048
WINDOW = 120


def encode(message):
    return (json.dumps(message, allow_nan=False, separators=(",", ":")) + "\n").encode()


def temperature(value):
    if type(value) not in (int, float) or not -30 <= value <= 50:
        raise ValueError("Enter a temperature between -30 and 50 °C.")
    return float(value)


def parse_reading(data, session):
    message = json.loads(data)
    if not isinstance(message, dict) or message.get("session") != session:
        raise ValueError("The reading must belong to the current session.")
    seq, at = message.get("seq"), message.get("at")
    if type(seq) is not int or not 1 <= seq <= 2**53 - 1:
        raise ValueError("Invalid sample sequence number.")
    if type(at) not in (int, float) or not 0 < at < 253402300799:
        raise ValueError("Invalid sample timestamp.")
    source = message.get("source")
    if source not in ("demo", "manual"):
        raise ValueError("The sample source must be 'demo' or 'manual'.")
    return dict(session=session, seq=seq, temp=temperature(message.get("temp")),
                at=float(at), source=source), message.get("event_id")


class AlarmLog:
    """Serialize access to one committed SQLite ledger shared by the handlers."""

    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS alarms (
                event_id TEXT PRIMARY KEY, session TEXT NOT NULL, seq INTEGER NOT NULL,
                temp REAL NOT NULL, at REAL NOT NULL, source TEXT NOT NULL
            )""")

    def record(self, reading, event_id):
        if reading["temp"] <= THRESHOLD or event_id != f"{reading['session']}-{reading['seq']}":
            raise ValueError("Invalid alarm ID or temperature.")
        record = dict(event_id=event_id, **reading)
        with self.lock, self.db:
            existing = self.db.execute(
                "SELECT * FROM alarms WHERE event_id = ?", (event_id,)
            ).fetchone()
            if existing:
                if dict(existing) != record:
                    raise ValueError("Another reading already has this alarm ID.")
                return True
            self.db.execute("""INSERT INTO alarms (event_id, session, seq, temp, at, source)
                VALUES (:event_id, :session, :seq, :temp, :at, :source)""", record)
        return False

    def recent(self):
        with self.lock:
            count = self.db.execute("SELECT count(*) FROM alarms").fetchone()[0]
            rows = self.db.execute("SELECT * FROM alarms ORDER BY rowid DESC LIMIT 50")
            return count, [dict(row) for row in rows][::-1]

    def all_rows(self):
        with self.lock:
            return [dict(row) for row in self.db.execute("SELECT * FROM alarms ORDER BY rowid")]

    def close(self):
        with self.lock:
            self.db.close()


class UDPCollector(socketserver.BaseRequestHandler):
    def handle(self):
        data, _ = self.request
        if len(data) > MAX_FRAME:
            return
        lab = self.server.lab
        try:
            reading, _ = parse_reading(data, lab.session)
        except (ValueError, RecursionError):
            return
        lab.receive(reading)


class TCPCollector(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        lab = self.server.lab
        try:
            while True:
                # TCP is a byte stream. A line may span reads or share a read with another.
                line = self.rfile.readline(MAX_FRAME + 1)
                if not line or len(line) > MAX_FRAME or not line.endswith(b"\n"):
                    return
                try:
                    reading, event_id = parse_reading(line, lab.session)
                    duplicate = lab.log.record(reading, event_id)
                    reply = dict(ok=True, event_id=event_id, duplicate=duplicate)
                except (ValueError, RecursionError):
                    reply = dict(ok=False, error="Invalid alarm message.")
                except sqlite3.Error:
                    reply = dict(ok=False, error="The collector could not save the alarm.")
                self.wfile.write(encode(reply))
        except OSError:
            return


class AlarmServer(socketserver.ThreadingTCPServer):
    # Non-daemon handlers finish (or time out) before the database is closed.
    daemon_threads = False


class SampleServer(socketserver.UDPServer):
    max_packet_size = MAX_FRAME + 1
