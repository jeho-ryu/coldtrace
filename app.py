"""Run a local temperature probe, socket collectors and the ColdTrace dashboard."""

import argparse
import csv
import io
import json
import socket
import sqlite3
import sys
import threading
import time
import uuid
import webbrowser
from collections import deque
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from transport import (AlarmLog, AlarmServer, HOST, MAX_FRAME, SampleServer,
                       TCPCollector, THRESHOLD, UDPCollector, WINDOW, encode, temperature)


ROOT = Path(__file__).resolve().parent
PROFILES = {
    "normal": (4.2, 4.4, 4.7, 4.9, 5.0, 4.7, 4.5, 4.2, 3.9, 3.8, 4.0, 4.1),
    "excursion": (4.4, 5.2, 6.5, 7.6, 8.7, 9.8, 10.6, 10.1, 9.1, 7.7, 6.2, 4.8),
    # The steady cycle crosses 8 C on sequence 3 (mod 12), a discarded UDP sample.
    "loss": (4.4, 6.5, 9.2, 10.7, 9.6, 8.3, 7.2, 5.5, 4.9, 4.5, 4.3, 4.2),
}


class ColdTrace:
    def __init__(self, db_path, udp_port=9101, tcp_port=9102, interval=1.0, autostart=True):
        self.db_path = db_path
        self.udp_port, self.tcp_port = udp_port, tcp_port
        self.interval = interval
        self.session = uuid.uuid4().hex
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.running, self.mode = autostart, "normal"
        self.seq = self.sent = self.received = self.discarded = 0
        self.highest_seq = self.profile_index = 0
        self.samples = {}
        self.discarded_seqs = set()
        self.was_hot = False
        self.pending = deque()
        self.last_ack = None
        self.last_error = None

    def __enter__(self):
        with ExitStack() as stack:
            self.log = AlarmLog(self.db_path)
            stack.callback(self.log.close)
            udp = stack.enter_context(SampleServer((HOST, self.udp_port), UDPCollector))
            tcp = stack.enter_context(AlarmServer((HOST, self.tcp_port), TCPCollector))
            self.udp_port, self.tcp_port = udp.server_address[1], tcp.server_address[1]
            self.sender = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            for server in (udp, tcp):
                server.lab = self
                worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
                worker.start()
                stack.callback(worker.join)
                stack.callback(server.shutdown)
            probe = threading.Thread(target=self._run, name="temperature-probe", daemon=True)
            probe.start()
            stack.callback(probe.join)
            stack.callback(self.stop_event.set)
            self.resources = stack.pop_all()
        return self

    def __exit__(self, *exc):
        self.resources.close()

    def receive(self, reading):
        seq = reading["seq"]
        with self.lock:
            if seq <= self.highest_seq - WINDOW or seq in self.samples or seq in self.discarded_seqs:
                return
            self.highest_seq = max(self.highest_seq, seq)
            cutoff = self.highest_seq - WINDOW
            if cutoff > 0:
                self.samples = {n: r for n, r in self.samples.items() if n > cutoff}
                self.discarded_seqs = {n for n in self.discarded_seqs if n > cutoff}
            if self.mode == "loss" and reading["source"] == "demo" and seq % 3 == 0:
                self.discarded_seqs.add(seq)
                self.discarded += 1
            else:
                self.samples[seq] = reading
                self.received += 1

    def _deliver_pending(self):
        if not self.pending:
            return
        alarm = self.pending[0]
        try:
            with socket.create_connection((HOST, self.tcp_port), timeout=1) as stream:
                stream.sendall(encode(alarm))
                with stream.makefile("rb") as reader:
                    reply = json.loads(reader.readline(MAX_FRAME + 1))
            if not isinstance(reply, dict) or reply.get("ok") is not True or reply.get("event_id") != alarm["event_id"]:
                raise ValueError("The collector did not confirm storage of this alarm.")
        except (OSError, ValueError):
            self.last_error = "Waiting for the collector to confirm storage. The sensor will retry the alarm."
            return
        self.pending.popleft()
        self.last_ack = dict(event_id=alarm["event_id"], at=time.time())
        self.last_error = None

    def _emit(self, temp, source):
        self.seq += 1
        reading = dict(session=self.session, seq=self.seq, temp=temp, at=time.time(), source=source)
        try:
            self.sender.sendto(encode(reading), (HOST, self.udp_port))
            self.sent += 1
        except OSError:
            self.last_error = "The sensor could not send the UDP reading."
        if temp > THRESHOLD and not self.was_hot:
            self.pending.append(dict(**reading, event_id=f"{self.session}-{self.seq}"))
            self._deliver_pending()
        self.was_hot = temp > THRESHOLD
        return reading

    def reading(self, temp):
        value = temperature(temp)
        with self.lock:
            return self._emit(value, "manual")

    def control(self, command):
        action, mode = command.get("action"), command.get("mode")
        if action not in ("start", "stop", "mode") or (action == "mode" and mode not in tuple(PROFILES)):
            raise ValueError("Unknown control action or sampling mode.")
        with self.lock:
            if action == "mode":
                self.mode, self.profile_index = mode, 0
            else:
                self.running = action == "start"
            return dict(running=self.running, mode=self.mode)

    def _run(self):
        due = retry_due = time.monotonic()
        while not self.stop_event.is_set():
            now = time.monotonic()
            with self.lock:
                if now >= retry_due:
                    self._deliver_pending()
                    retry_due = now + 1
                if self.running and now >= due:
                    profile = PROFILES[self.mode]
                    index = self.seq if self.mode == "loss" else self.profile_index
                    self._emit(profile[index % len(profile)], "demo")
                    self.profile_index += 1
                    due = now + self.interval
            self.stop_event.wait(min(0.05, self.interval))

    def state(self):
        with self.lock:
            count, alarms = self.log.recent()
            return dict(session=self.session, now=time.time(), threshold=THRESHOLD,
                        running=self.running, mode=self.mode,
                        ports=dict(udp=self.udp_port, tcp=self.tcp_port),
                        counts=dict(sent=self.sent, received=self.received,
                                    discarded=self.discarded, alarms=count),
                        samples=[self.samples[n] for n in sorted(self.samples)], alarms=alarms,
                        discarded_seqs=sorted(self.discarded_seqs),
                        last_ack=self.last_ack, pending=len(self.pending), last_error=self.last_error)


ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


class Dashboard(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data, mime, status=200, download=False):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if download:
            self.send_header("Content-Disposition", 'attachment; filename="coldtrace-alarms.csv"')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def reply(self, data, status=200):
        self.respond(encode(data), "application/json; charset=utf-8", status)

    def do_GET(self):
        path = urlsplit(self.path).path
        lab = self.server.lab
        if path == "/api/state":
            self.reply(lab.state())
        elif path == "/api/export.csv":
            buffer = io.StringIO(newline="")
            writer = csv.DictWriter(buffer, fieldnames=("event_id", "session", "seq", "temp", "at", "source"))
            writer.writeheader()
            writer.writerows(lab.log.all_rows())
            self.respond(buffer.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", download=True)
        elif path in ASSETS:
            name, mime = ASSETS[path]
            self.respond((ROOT / "static" / name).read_bytes(), mime)
        else:
            self.reply(dict(error="Endpoint not found."), 404)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/api/reading", "/api/control"):
            self.reply(dict(error="Endpoint not found."), 404)
            return
        port = self.server.server_port
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            self.reply(dict(error="Send this request from the local dashboard."), 403)
            return
        if self.headers.get_content_type() != "application/json":
            self.reply(dict(error="Use the application/json content type."), 415)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_FRAME:
                raise ValueError(f"The request body must be between 1 and {MAX_FRAME} bytes.")
            command = json.loads(self.rfile.read(length))
            if not isinstance(command, dict):
                raise ValueError("Send a JSON object.")
            if path == "/api/control":
                result = self.server.lab.control(command)
            else:
                result = self.server.lab.reading(command.get("temp"))
        except (ValueError, RecursionError) as error:
            self.reply(dict(error=str(error)), 400)
            return
        self.reply(result)


def make_http_server(lab, port):
    server = ThreadingHTTPServer((HOST, port), Dashboard)
    server.lab = lab
    return server


def main():
    parser = argparse.ArgumentParser(description="ColdTrace refrigerator temperature monitor")
    parser.add_argument("--http-port", type=int, default=8080, help="dashboard HTTP port (default 8080)")
    parser.add_argument("--udp-port", type=int, default=9101, help="temperature sample port (default 9101)")
    parser.add_argument("--tcp-port", type=int, default=9102, help="alarm collector port (default 9102)")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "alarms.sqlite3",
                        help="SQLite alarm database (default data/alarms.sqlite3)")
    parser.add_argument("--open", action="store_true", help="open the dashboard in your default browser")
    args = parser.parse_args()
    if any(not 0 <= p <= 65535 for p in (args.http_port, args.udp_port, args.tcp_port)):
        parser.error("Port numbers must be between 0 and 65535.")
    try:
        args.db.parent.mkdir(parents=True, exist_ok=True)
        with ColdTrace(args.db, args.udp_port, args.tcp_port) as lab:
            with make_http_server(lab, args.http_port) as server:
                url = f"http://{HOST}:{server.server_port}"
                print(f"ColdTrace   {url}\nUDP {lab.udp_port}   TCP {lab.tcp_port}"
                      f"\nAlarm database   {args.db}\nPress Ctrl+C to stop.", flush=True)
                if args.open:
                    webbrowser.open(url)
                server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, sqlite3.Error) as error:
        print(f"ColdTrace could not start. Check the ports and database path.\n{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
