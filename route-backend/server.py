"""Routes tab backend: plans the day's route, records trips and works out the petrol cost.

Two levels of access, both sent as headers over HTTPS:
  X-Team: the board's passcode. Can plan and start a trip, cannot read anyone's location.
  X-Boss: the owner's code (BOSS_HASH in the env file). Can see trips, trails and costs.
A trip's own X-Trip token (given when it starts) lets that phone add to and read only that trip."""
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from planner import plan, walk

DB = os.environ.get("DB", "/data/routes.db")
OSRM = os.environ.get("OSRM", "http://osrm:5000")
TEAM_HASH, BOSS_HASH = os.environ["TEAM_HASH"], os.environ["BOSS_HASH"]
ORIGINS = set(os.environ.get("ORIGINS", "").split(","))
TRAFFIC = 1.45            # the map's times are for empty roads
KEEP_DAYS = 60            # exact trails are deleted after this; totals and visits stay
AVOID = "&exclude=motorway"   # motorbikes are not allowed on Karachi's expressways or the M-9
lock = threading.Lock()
fails = {}

db = sqlite3.connect(DB, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
pragma journal_mode=wal;
create table if not exists trip(id integer primary key, token text, rider text, t0 real, t1 real, seen real, km real default 0, gap_km real default 0,
  kmpl real, price real, plan text, lat real, lng real, acc real, pend text);
create table if not exists pt(trip int, t real, lat real, lng real, gap int);
create index if not exists pt_trip on pt(trip, t);
create table if not exists visit(trip int, lead text, name text, t real, lat real, lng real, off real, status text, note text, primary key(trip, lead));
create table if not exists setting(k text primary key, v real);
insert or ignore into setting values('kmpl', 40), ('price', 305);
""")


class Bad(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def sha(s):
    return hashlib.sha256((s or "").encode()).hexdigest()


def num(v, lo, hi, name, none=False):
    if v is None and none:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise Bad(400, f"bad {name}")
    return float(v)


def text(v, n):
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "", str(v or ""))[:n].strip()


def spot(p, name="place"):
    if not isinstance(p, (list, tuple)) or len(p) != 2:
        raise Bad(400, f"bad {name}")
    lat, lng = num(p[0], -90, 90, name), num(p[1], -180, 180, name)
    if not (24.65 < lat < 25.45 and 66.6 < lng < 67.75):
        raise Bad(400, f"{name} is outside Karachi")
    return lat, lng


def hav(a, b):
    p, q = math.radians(a[0]), math.radians(b[0])
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def osrm(kind, pts, extra=""):
    c = ";".join(f"{b:.6f},{a:.6f}" for a, b in pts)
    try:
        with urllib.request.urlopen(f"{OSRM}/{kind}/v1/driving/{c}?{extra}{AVOID}", timeout=20) as r:
            d = json.load(r)
    except Exception as e:
        raise Bad(502, "the route map is not answering, try again") from e
    if d.get("code") != "Ok":
        raise Bad(422, "no road found between these places")
    return d


def road(a, b):
    """(km, line) by road between two points; a straight line and a bit when the map can't say."""
    try:
        r = osrm("route", [a, b], "overview=full&geometries=geojson")["routes"][0]
        return r["distance"] / 1000, [(y, x) for x, y in r["geometry"]["coordinates"]]
    except (Bad, KeyError, IndexError):
        return hav(a, b) * 1.35, [a, b]


def do_plan(b):
    start = spot(b.get("start"), "start")
    end = spot(b["end"], "finish") if b.get("end") else None
    raw = b.get("stops")
    if not isinstance(raw, list) or not raw:
        raise Bad(400, "no places to plan")
    if len(raw) > 5000:
        raise Bad(400, "too many places")
    stops = []
    for s in raw:
        w = s.get("w")
        if w is not None:
            w = [[num(x[0], 0, 3000, "hours"), num(x[1], 0, 3000, "hours")] for x in w[:6]]
        stops.append({"id": text(s.get("id"), 200), "p": spot([s.get("lat"), s.get("lng")]), "w": w, "keep": bool(s.get("keep"))})
    fixed = bool(b.get("fixed"))                     # keep the order given, only measure it
    max_stops = int(num(b.get("max_stops", 10), 1, 40, "number of places"))
    max_km = num(b.get("max_km"), .5, 1000, "distance", True)
    depart = num(b.get("depart"), 0, 2880, "start time")
    until = num(b.get("until"), 0, 2880, "finish time", True)
    visit = num(b.get("visit", 15), 1, 180, "minutes per visit")
    if fixed:
        if len(stops) > 40:
            raise Bad(400, "too many places")
    elif len(stops) > 220:                           # the nearest ones are the only ones that can matter
        kept = [s for s in stops if s["keep"]]
        rest = sorted((s for s in stops if not s["keep"]), key=lambda s: hav(start, s["p"]))
        stops = kept + rest[:max(0, 220 - len(kept))]
    pts = [start] + [s["p"] for s in stops] + ([end] if end else [])
    t = osrm("table", pts, "annotations=distance,duration")
    far = 1e6
    dist = [[far if x is None else x / 1000 for x in row] for row in t["distances"]]
    mins = [[far if x is None else x / 60 * TRAFFIC for x in row] for row in t["durations"]]
    wins = [None] + [s["w"] for s in stops] + ([None] if end else [])
    e = len(pts) - 1 if end else None
    if fixed:
        order = list(range(1, len(stops) + 1))
        wins = [None] * len(pts)
    else:
        keep = [i + 1 for i, s in enumerate(stops) if s["keep"]]
        order = plan(dist, mins, wins, depart, visit, e, max(max_stops, len(keep)), max_km, until, keep, budget=2.5)
    if not order:
        return {"order": [], "km": 0, "line": [], "finish": depart}
    km, fin, arr = walk(order, dist, mins, wins, depart, visit, e)
    if km >= far:
        raise Bad(422, "one of these places can't be reached by road")
    path = [0] + order + ([e] if e else [])
    r = osrm("route", [pts[i] for i in path], "overview=full&geometries=geojson")["routes"][0]
    out = [{"id": stops[i - 1]["id"], "km": round(dist[a][i], 2), "arrive": round(x)} for a, i, x in zip(path, order, arr)]
    return {"order": out, "km": round(km, 2), "finish": round(fin), "back_km": round(dist[order[-1]][e], 2) if e else None,
            "line": [[round(y, 5), round(x, 5)] for x, y in r["geometry"]["coordinates"]]}


def settings():
    return {r["k"]: r["v"] for r in db.execute("select * from setting")}


def add_points(trip, pts, final=False):
    """Add GPS fixes to a trip and return its distance.

    A phone lying still wobbles by tens of metres, which would add kilometres of fake riding at every stop.
    So from standing still, a move only counts once two fixes in a row are clearly away from the last counted
    spot (`pend` is the first of them). From then on every fix counts, until 30 seconds go by without getting 45 m
    further (`mark` is where those 30 seconds began, and what was added since is taken off again). When the phone was silent (screen off, another app open) the road distance fills the hole."""
    row = db.execute("select t,lat,lng from pt where trip=? order by t desc,rowid desc limit 1", (trip["id"],)).fetchone()
    last = tuple(row) if row else None
    pend, mark = json.loads(trip["pend"]) if trip["pend"] else (None, None)       # mark is only set while riding
    seen, km, gap_km, now, here = trip["seen"] or 0, trip["km"], trip["gap_km"], time.time(), None

    def count(p):
        """Move the last counted spot to fix p = [t, lat, lng, accuracy, seconds of silence before it]."""
        nonlocal last, km, gap_km
        a, b = (last[1], last[2]), (p[1], p[2])
        d = hav(a, b)
        if p[4] > 75 and d > .25:
            k, line = road(a, b)
            if k > 6 * d + 2:
                k, line = d * 1.35, [a, b]
            gap_km += k
            line = line[1:-1][::max(1, len(line) // 200)]
            db.executemany("insert into pt values(?,?,?,?,1)", [(trip["id"], last[0] + (p[0] - last[0]) * (i + 1) / (len(line) + 1), y, x) for i, (y, x) in enumerate(line)])
        else:
            k = d
        db.execute("insert into pt values(?,?,?,?,?)", (trip["id"], p[0], *b, int(k != d)))
        km += k
        last = (p[0], *b)

    def away(p):
        return hav((last[1], last[2]), (p[1], p[2])) > max(.045, min(2.5 * p[3], 150) / 1000)

    for p in sorted(pts, key=lambda p: p[0]):
        if p[0] <= seen or p[0] > now + 120 or p[0] < trip["t0"] - 120 or p[3] > 100:
            continue
        p = [*p[:4], p[0] - seen if seen else 0]
        seen, here = p[0], p
        if p[4] > 75:
            mark = None                              # nobody saw what happened in between
        if last is None:
            db.execute("insert into pt values(?,?,?,?,0)", (trip["id"], p[0], p[1], p[2]))
            last = (p[0], p[1], p[2])
        elif mark and p[4] <= 75 and hav((last[1], last[2]), (p[1], p[2])) <= .03 + (p[0] - last[0]) * 90 / 3600:
            pend = None                              # still on the way, so an odd one before this was a bad fix
            if hav((last[1], last[2]), (p[1], p[2])) > max(.02, min(p[3], 40) / 1000):
                count(p)
            if p[0] - mark[0] >= 30:
                if hav((mark[1], mark[2]), (p[1], p[2])) < .045:
                    db.execute("delete from pt where trip=? and t>?", (trip["id"], mark[0]))
                    last, km, mark = tuple(mark[:3]), mark[3], None
                else:
                    mark = [*last, km]
        elif not away(p):
            pend = None                              # back at the same spot: the one before was a wobble
        elif pend is None:
            pend = p
        elif hav((pend[1], pend[2]), (p[1], p[2])) > .06 + (p[0] - pend[0]) * 130 / 3600 and p[4] <= 75:
            pend = [*p[:4], max(p[4], pend[4])]      # the two don't fit together, so one is a bad fix
        else:
            count(pend)
            pend, mark = None, [*last, km]
            if away(p):
                count(p)
    if final and pend:
        count(pend)
        pend = None
    if here:
        db.execute("update trip set seen=?,lat=?,lng=?,acc=? where id=?", (seen, *here[1:4], trip["id"]))
    db.execute("update trip set km=?,gap_km=?,pend=? where id=?", (km, gap_km, json.dumps([pend, mark]), trip["id"]))
    return km


def summary(t, now=None):
    now = now or time.time()
    v = db.execute("select count(*) from visit where trip=?", (t["id"],)).fetchone()[0]
    lit = t["km"] / t["kmpl"]
    return {"id": t["id"], "rider": t["rider"], "t0": t["t0"], "t1": t["t1"], "seen": t["seen"], "km": round(t["km"], 2), "gap_km": round(t["gap_km"], 2),
            "litres": round(lit, 3), "rs": round(lit * t["price"]), "kmpl": t["kmpl"], "price": t["price"], "visits": v,
            "plan": json.loads(t["plan"] or "null"), "live": t["t1"] is None and now - (t["seen"] or t["t0"]) < 14 * 3600,
            "at": [t["lat"], t["lng"]] if t["lat"] is not None else None}


def full(t):
    s = summary(t)
    s["trail"] = [[round(r["lat"], 5), round(r["lng"], 5), r["gap"], round(r["t"])] for r in db.execute("select * from pt where trip=? order by t,rowid", (t["id"],))]
    s["stops"] = [dict(r) for r in db.execute("select lead,name,t,lat,lng,off,status,note from visit where trip=? order by t", (t["id"],))]
    return s


class H(BaseHTTPRequestHandler):
    server_version, sys_version = "routes", ""

    def log_message(self, *a):
        pass

    def send(self, code, obj=None):
        body = b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        o = self.headers.get("Origin", "")
        if o in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Team, X-Boss, X-Trip")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "3600")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def who(self):
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()

    def code(self, header, want):
        """True when the code is right. Ten wrong tries from one address lock it out for 15 minutes."""
        v = self.headers.get(header)
        if not v:
            return False
        ip, now = self.who(), time.time()
        tries = [t for t in fails.get(ip, []) if now - t < 900]
        if len(tries) >= 10:
            raise Bad(429, "too many wrong codes, wait 15 minutes")
        if hmac.compare_digest(sha(v), want):
            fails.pop(ip, None)
            return True
        fails[ip] = tries + [now]
        raise Bad(401, "wrong code")

    def team(self):
        if not (self.headers.get("X-Boss") and self.code("X-Boss", BOSS_HASH)) and not self.code("X-Team", TEAM_HASH):
            raise Bad(401, "passcode needed")

    def boss(self):
        if not self.code("X-Boss", BOSS_HASH):
            raise Bad(401, "boss code needed")

    def trip(self, id_, read=False):
        t = db.execute("select * from trip where id=?", (int(id_),)).fetchone()
        tok = self.headers.get("X-Trip")
        if t and tok and hmac.compare_digest(sha(tok), t["token"]):
            return t
        if read:
            self.boss()
            if t:
                return t
        raise Bad(404, "trip not found")

    def run(self, fn):
        try:
            path, _, q = self.path.partition("?")
            q = dict(x.split("=", 1) for x in q.split("&") if "=" in x)
            self.send(200, fn(path.rstrip("/"), q))
        except Bad as e:
            self.send(e.code, {"error": str(e)})
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            self.send(400, {"error": "bad request"})
        except BrokenPipeError:
            pass

    def do_OPTIONS(self):
        self.send(204)

    def do_GET(self):
        self.run(self.get)

    def do_POST(self):
        self.run(self.post)

    def get(self, path, q):
        if path == "/health":
            osrm("nearest", [(24.8607, 67.0011)], "number=1") if "map" in q else None
            return {"ok": True}
        if path == "/settings":
            self.team()
            with lock:
                return settings()
        if path == "/trip":
            with lock:
                return full(self.trip(q["id"], read=True))
        if path == "/trips":
            self.boss()
            days = min(max(int(q.get("days", 31)), 1), 400)
            with lock:
                now = time.time()
                rows = db.execute("select * from trip where t0>? order by t0 desc limit 500", (now - days * 86400,)).fetchall()
                return {"now": now, "trips": [summary(t, now) for t in rows], "settings": settings()}
        raise Bad(404, "not found")

    def post(self, path, q):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 3_000_000:
            raise Bad(413, "too big")
        b = json.loads(self.rfile.read(n) or b"{}")
        if path == "/plan":
            self.team()
            return do_plan(b)
        if path == "/start":
            self.team()
            rider = text(b.get("rider"), 40)
            if not rider:
                raise Bad(400, "write your name first")
            tok = secrets.token_urlsafe(24)
            plan_ = b.get("plan") or None
            if plan_:
                plan_ = {"km": num(plan_.get("km"), 0, 5000, "plan"), "stops": int(num(plan_.get("stops"), 0, 100, "plan"))}
            with lock, db:
                s = settings()
                db.execute("delete from pt where trip in (select id from trip where t0<?)", (time.time() - KEEP_DAYS * 86400,))
                c = db.execute("insert into trip(token,rider,t0,kmpl,price,plan) values(?,?,?,?,?,?)", (sha(tok), rider, time.time(), s["kmpl"], s["price"], json.dumps(plan_)))
                return {"id": c.lastrowid, "token": tok, **s}
        if path == "/points":
            pts = [[num(p[0], 1e9, 1e10, "time"), num(p[1], -90, 90, "place"), num(p[2], -180, 180, "place"), num(p[3], 0, 1e7, "accuracy")] for p in b["pts"][:2000]]
            with lock, db:
                t = self.trip(b["id"])
                if t["t1"] is not None:
                    raise Bad(409, "trip already finished")
                return {"km": round(add_points(t, pts), 2)}
        if path == "/visit":
            lead, name = text(b.get("lead"), 200), text(b.get("name"), 200)
            here = [num(b["at"][0], -90, 90, "place"), num(b["at"][1], -180, 180, "place")] if b.get("at") else [None, None]
            when = num(b.get("t"), 1e9, 1e10, "time", True) or time.time()      # sent late when there was no internet
            goal = [num(b["goal"][0], -90, 90, "place"), num(b["goal"][1], -180, 180, "place")]
            with lock, db:
                t = self.trip(b["id"])
                off = round(hav(here, goal), 3) if here[0] is not None else None
                old = db.execute("select t,lat,lng,off from visit where trip=? and lead=?", (t["id"], lead)).fetchone()
                if old:                              # the first tap says when and where; later ones only add the result
                    db.execute("update visit set status=?,note=? where trip=? and lead=?", (text(b.get("status"), 20), text(b.get("note"), 1000), t["id"], lead))
                    off = old["off"]
                else:
                    db.execute("insert into visit values(?,?,?,?,?,?,?,?,?)", (t["id"], lead, name, min(max(when, t["t0"]), time.time()), *here, off, text(b.get("status"), 20), text(b.get("note"), 1000)))
                return {"off": off}
        if path == "/end":
            with lock, db:
                t = self.trip(b["id"])
                if t["t1"] is None:
                    add_points(t, [], final=True)
                db.execute("update trip set t1=coalesce(t1,?) where id=?", (time.time(), t["id"]))
                return summary(db.execute("select * from trip where id=?", (t["id"],)).fetchone())
        if path == "/settings":
            self.boss()
            kmpl, price = num(b.get("kmpl"), 1, 200, "km per litre"), num(b.get("price"), 1, 5000, "petrol price")
            with lock, db:
                db.executemany("update setting set v=? where k=?", [(kmpl, "kmpl"), (price, "price")])
                return settings()
        if path == "/delete":
            self.boss()
            with lock, db:
                i = int(b["id"])
                for tb, c in (("pt", "trip"), ("visit", "trip"), ("trip", "id")):
                    db.execute(f"delete from {tb} where {c}=?", (i,))
                return {"ok": True}
        raise Bad(404, "not found")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8700), H).serve_forever()
