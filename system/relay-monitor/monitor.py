"""Read Xray StatsService without resetting counters. Never load client secrets."""
import datetime as dt
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import threading
import time

WEBSOCKET = os.getenv("WEBSOCKET", "1") == "1"
TAGS = ("websocket", "reality") if WEBSOCKET else ("reality",)
SERVICES = ("cf-relay-xray", "cf-relay-tunnel") if WEBSOCKET else ("xray",)
ZONE = dt.timezone(dt.timedelta(hours=8))
STEP = 10
PORT = int(os.getenv("MONITOR_PORT", "9091"))
REALITY_PORT = int(os.getenv("REALITY_PORT", "443"))
LIMIT = float(os.getenv("MONTHLY_GIB", "0"))
ACCOUNT = re.compile(r"client-[0-9]+")
snapshot = b'{"ready":false}'


def run(*args):
    return subprocess.check_output(args, text=True, timeout=3, stderr=subprocess.DEVNULL)


def api(command):
    return json.loads(run("xray", "api", command, "--server=127.0.0.1:62789"))


def counters(stats, online):
    totals = {}
    active = set()
    for name in online.get("users", []):
        # Different Xray releases return the counter name or just its label.
        for part in name.split(">>>"):
            if ACCOUNT.fullmatch(part):
                active.add(part)
    for item in stats.get("stat", []):
        parts = item["name"].split(">>>")
        if len(parts) != 4 or parts[2] != "traffic":
            continue
        kind, key, _, direction = parts
        if not ((kind == "inbound" and key in TAGS) or
                (kind == "user" and ACCOUNT.fullmatch(key))):
            continue
        if direction in ("uplink", "downlink"):
            # Proto JSON can omit the zero value of an observed counter.
            # Missing the entire counter is different: retain its last baseline.
            value = int(item.get("value", 0))
            if value < 0:
                raise ValueError("Negative traffic counter")
            totals.setdefault(key, [None, None])[direction == "downlink"] = value
    return totals, active


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS baseline (
          name TEXT PRIMARY KEY, epoch TEXT, up INTEGER, down INTEGER, ts INTEGER);
        CREATE TABLE IF NOT EXISTS buckets (
          ts INTEGER, name TEXT, up INTEGER, down INTEGER, PRIMARY KEY(ts,name));
        CREATE TABLE IF NOT EXISTS last_traffic (name TEXT PRIMARY KEY, ts INTEGER);
        CREATE TABLE IF NOT EXISTS seen (name TEXT PRIMARY KEY, ts INTEGER);
    """)


def record(db, now, epoch, totals, active):
    rate = [0.0, 0.0]
    with db:
        # Xray creates per-user counters lazily. Once the relay has a baseline,
        # a newly observed user starts at zero, even after an Xray restart.
        established = db.execute(
            "SELECT 1 FROM baseline WHERE name IN ('websocket','reality') LIMIT 1"
        ).fetchone()
        for name, pair in totals.items():
            old = db.execute("SELECT epoch,up,down,ts FROM baseline WHERE name=?", (name,)).fetchone()
            same = old is not None and old[0] == epoch
            # A known restart or a newly created account starts at zero.
            # An incomplete first observation of an existing relay is unknown.
            fresh = (old is not None and not same) or (
                old is None and established is not None and ACCOUNT.fullmatch(name) is not None
            )
            baseline = list(pair)
            delta = [0, 0]
            for i, value in enumerate(pair):
                previous = old[i+1] if same else (0 if fresh else None)
                if value is None:
                    baseline[i] = previous
                    continue
                if previous is not None:
                    delta[i] = value - previous if value >= previous else value
                if name in TAGS and old and old[3] is not None and 0 < now - old[3] <= 3 * STEP:
                    rate[i] += delta[i] / (now - old[3])
            # A partial pair no longer has a common timestamp. Suppress the
            # next instantaneous rate instead of attributing a gap to one step.
            timestamp = now if None not in pair else None
            db.execute("INSERT OR REPLACE INTO baseline VALUES(?,?,?,?,?)",
                       (name, epoch, *baseline, timestamp))
            db.execute("""INSERT INTO buckets VALUES(?,?,?,?) ON CONFLICT(ts,name)
                       DO UPDATE SET up=up+excluded.up,down=down+excluded.down""",
                       (now // 300 * 300, name, *delta))
            if ACCOUNT.fullmatch(name) and any(delta):
                db.execute("INSERT OR REPLACE INTO last_traffic VALUES(?,?)", (name, now))
                db.execute("INSERT OR REPLACE INTO seen VALUES(?,?)", (name, now))
        for name in active:
            db.execute("INSERT OR REPLACE INTO seen VALUES(?,?)", (name, now))
        db.execute("DELETE FROM buckets WHERE ts < ?", (now - 35 * 86400,))
    return rate


def presence(db, now, active):
    # API-only activity updates "seen" but must not extend the traffic window.
    online = set(active)
    idle = set()
    for name, ts in db.execute("SELECT name,ts FROM last_traffic WHERE ts BETWEEN ? AND ?",
                               (now - 300, now)):
        if now - ts <= 60:
            online.add(name)
        elif name not in online:
            idle.add(name)
    return dict(online=sorted(online), idle=sorted(idle))


def report(db, now):
    day = dt.datetime.fromtimestamp(now, ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    def sums(start):
        return {k: [u, d] for k, u, d in db.execute(
            "SELECT name,sum(up),sum(down) FROM buckets WHERE ts>=? GROUP BY name", (start,))}

    def series(step, count, shift):
        end = (now + shift) // step * step - shift
        start = end - (count-1) * step
        data = [[start+i*step, None, None] for i in range(count)]
        for idx, u, d in db.execute("""SELECT (ts-?)/?,sum(up),sum(down) FROM buckets
            WHERE ts>=? AND ts<? AND name IN ('websocket','reality') GROUP BY 1""",
            (start, step, start, end+step)):
            data[idx][1:] = [u, d]
        return data

    return dict(today=sums(int(day.timestamp())), month=sums(int(day.replace(day=1).timestamp())),
                seen=dict(db.execute("SELECT name,ts FROM seen")),
                hours=series(3600, 24, 0), days=series(86400, 30, 28800))


def system():
    status = {}
    for name in SERVICES:
        output = run("systemctl", "show", name, "-p", "ActiveState", "-p", "InvocationID")
        status[name] = dict(line.split("=", 1) for line in output.splitlines())
    mem = {line.split(":")[0]: int(line.split()[1]) for line in
           Path("/proc/meminfo").read_text().splitlines() if line.startswith(("MemTotal:", "MemAvailable:"))}
    disk = shutil.disk_usage("/")
    ports = {"websocket": 10000, "reality": REALITY_PORT}
    query = " or ".join(f"sport = :{ports[tag]}" for tag in TAGS)
    tcp = run("ss", "-Hnt", "state", "established", f"( {query} )")
    # Cloudflare Tunnel forwards WebSocket sessions to the loopback backend.
    clients = [line.split()[2] for line in tcp.splitlines()]
    return dict(services={k: v["ActiveState"] for k, v in status.items()},
                memory=round(100*(1-mem["MemAvailable"]/mem["MemTotal"])),
                disk=round(100*disk.used/disk.total),
                connections=[sum(s.endswith(f":{ports[t]}") for s in clients) for t in TAGS]), status[SERVICES[0]]["InvocationID"]


def cpu():
    ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(ticks), ticks[3]+ticks[4]


def collect(aliases):
    global snapshot
    with sqlite3.connect("history.sqlite") as db:
        init(db)
        previous = cpu()
        while True:
            start = time.monotonic()
            info = dict(ready=False, limit=LIMIT)
            try:
                info, epoch = system()
                current = cpu()
                info["cpu"] = round(100*(1-(current[1]-previous[1])/max(1,current[0]-previous[0])))
                previous = current
                totals, active = counters(api("statsquery"), api("statsgetallonlineusers"))
                now = int(time.time())
                rate = record(db, now, epoch, totals, active)
                partial = any(tag not in totals or None in totals[tag] for tag in TAGS)
                info.update(rate=rate, ready=True, partial=partial, **presence(db, now, active))
            except Exception as error:
                print("Sample failed:", type(error).__name__, flush=True)
                info["ready"] = False
            now = int(time.time())
            info.update(report(db, now), ts=now, limit=LIMIT, aliases=aliases, tags=TAGS)
            snapshot = json.dumps(info).encode()
            time.sleep(max(1, STEP-(time.monotonic()-start)))


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return self.send_error(403)
        if self.path == "/":
            body = Path(__file__).with_name("index.html").read_bytes()
            mime = "text/html"
        elif self.path == "/api/status":
            body, mime = snapshot, "application/json"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def setup(self):
        self.request.settimeout(5)
        super().setup()


if __name__ == "__main__":
    names = json.loads((Path(os.environ["CREDENTIALS_DIRECTORY"]) / "aliases.json").read_text())
    aliases = {k: v for k, v in names.items() if ACCOUNT.fullmatch(k) and isinstance(v, str)}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    collect(aliases)
