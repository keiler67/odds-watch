#!/usr/bin/env python3
"""odds-watch : surveillance des cotes de football via The Odds API.

Principe : le calendrier des matchs est lu avec l'endpoint /events (gratuit) ;
les cotes (/odds, payant) ne sont demandées que pour les championnats ayant
un match qui commence dans la fenêtre (60 min par défaut), à intervalle serré.

Aucune dépendance externe (stdlib uniquement).
  python3 server.py          -> mode réel (clé API requise)
  python3 server.py --demo   -> données simulées, sans clé ni quota
"""
import argparse
import json
import os
import queue
import random
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
CONFIG_PATH = ROOT / "config.json"
API = "https://api.the-odds-api.com/v4"
MARKETS = ("totals", "h2h", "spreads")  # ordre d'affichage
GRACE = 15 * 60  # un match reste affiché 15 min après le coup d'envoi


# --------------------------------------------------------------------------- config / clé
def load_config():
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def get_api_key():
    """Clé lue dans $ODDS_API_KEY, sinon dans le trousseau GNOME (service=odds-api)."""
    key = os.environ.get("ODDS_API_KEY", "").strip()
    if key:
        return key
    try:
        out = subprocess.run(["secret-tool", "lookup", "service", "odds-api"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


def iso(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- source démo
class DemoSource:
    LEAGUES = {
        "soccer_sweden_superettan": ("Superettan - Sweden",
                                     [("Örgryte", "Sundsvall", 8), ("Helsingborg", "Varberg", 70)]),
        "soccer_germany_liga3": ("3. Liga - Germany",
                                 [("Rostock", "Ingolstadt", 25), ("Aue", "Dresden", 25), ("Essen", "Verl", 150)]),
        "soccer_japan_j_league": ("J League", [("Kashima", "Urawa", 50), ("Gamba Osaka", "Kobe", 110)]),
        "soccer_poland_ekstraklasa": ("Ekstraklasa - Poland", [("Lech Poznań", "Legia", 200)]),
    }
    BOOKS = [("onexbet", "1xBet"), ("pinnacle", "Pinnacle"), ("unibet_eu", "Unibet"),
             ("betclic", "Betclic"), ("marathonbet", "Marathon Bet")]

    def __init__(self):
        self.state = {}
        self.start = int(time.time())

    def leagues(self):
        return [{"key": k, "title": v[0], "active": True} for k, v in self.LEAGUES.items()]

    def _base(self, league):
        title, games = self.LEAGUES.get(league, ("?", []))
        for i, (home, away, minutes) in enumerate(games):
            yield {"id": f"demo-{league}-{i}", "sport_key": league, "sport_title": title,
                   "commence_time": self.start + minutes * 60, "home_team": home, "away_team": away}

    def events(self, league):
        return list(self._base(league)), None

    def _walk(self, eid):
        s = self.state.get(eid)
        if s is None:
            ph = random.uniform(.3, .55)
            s = {"p": [ph, .27, 1 - ph - .27], "tot": random.choice([2.25, 2.5, 2.75]), "tb": 0.0,
                 "ah": random.choice([-0.5, -0.25, 0.0]), "ab": 0.0}
        p = s["p"]
        p[0] = min(max(p[0] + random.gauss(0, .01), .15), .75)
        p[2] = max(1 - p[0] - p[1], .08)
        t = sum(p)
        s["p"] = [x / t for x in p]
        for line, bias in (("tot", "tb"), ("ah", "ab")):
            s[bias] += random.gauss(0, .035)
            if abs(s[bias]) > .2:  # la ligne bouge
                s[line] += .25 if (s[bias] > 0) == (line == "tot") else -.25
                s[bias] = 0.0
        self.state[eid] = s
        return s

    def odds(self, league, frm, to, markets):
        out = []
        for ev in self._base(league):
            if not frm <= ev["commence_time"] <= to:
                continue
            s = self._walk(ev["id"])
            home, away = ev["home_team"], ev["away_team"]
            books = []
            for key, btitle in self.BOOKS:
                m = 1.025 if key == "pinnacle" else random.uniform(1.04, 1.07)
                n = lambda v: round(v * random.uniform(.985, 1.015), 2)  # noqa: E731
                mk = []
                if "totals" in markets:
                    line = s["tot"] + (.25 if random.random() < .08 else 0)
                    mk.append({"key": "totals", "outcomes": [
                        {"name": "Over", "price": n((1.95 - s["tb"]) / m * 1.03), "point": line},
                        {"name": "Under", "price": n((1.95 + s["tb"]) / m * 1.03), "point": line}]})
                if "h2h" in markets:
                    pr = [n(1 / (x * m)) for x in s["p"]]
                    mk.append({"key": "h2h", "outcomes": [{"name": home, "price": pr[0]},
                               {"name": "Draw", "price": pr[1]}, {"name": away, "price": pr[2]}]})
                if "spreads" in markets:
                    mk.append({"key": "spreads", "outcomes": [
                        {"name": home, "price": n((1.95 + s["ab"]) / m * 1.03), "point": s["ah"]},
                        {"name": away, "price": n((1.95 - s["ab"]) / m * 1.03), "point": -s["ah"]}]})
                books.append({"key": key, "title": btitle, "markets": mk})
            out.append(dict(ev, bookmakers=books))
        return out, None


# --------------------------------------------------------------------------- source réelle
class ApiSource:
    def __init__(self, key, cfg):
        self.key = key
        self.cfg = cfg

    def _get(self, path, params):
        params = dict(params, apiKey=self.key)
        req = urllib.request.Request(f"{API}{path}?{urllib.parse.urlencode(params)}",
                                     headers={"User-Agent": "odds-watch"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                quota = {"remaining": r.headers.get("x-requests-remaining"),
                         "used": r.headers.get("x-requests-used"),
                         "last_cost": r.headers.get("x-requests-last")}
                return json.load(r), quota
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode()).get("message", "")
            except Exception:
                msg = ""
            raise RuntimeError(f"API HTTP {e.code} {msg}".strip()) from None

    def leagues(self):
        data, _ = self._get("/sports", {})  # gratuit
        return [{"key": s["key"], "title": s["title"], "active": s.get("active", True)}
                for s in data if s.get("group") == "Soccer" and not s.get("has_outrights")]

    def events(self, league):  # gratuit : calendrier sans cotes
        return self._get(f"/sports/{league}/events", {"dateFormat": "unix"})

    def odds(self, league, frm, to, markets):  # coût : nb de marchés x nb de régions
        params = {"markets": ",".join(markets), "oddsFormat": "decimal", "dateFormat": "unix",
                  "commenceTimeFrom": iso(frm), "commenceTimeTo": iso(to)}
        if self.cfg.get("bookmakers"):
            params["bookmakers"] = ",".join(self.cfg["bookmakers"])
        else:
            params["regions"] = self.cfg.get("regions", "eu")
        return self._get(f"/sports/{league}/odds", params)


# --------------------------------------------------------------------------- moteur
SCHEMA = """
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, sport_key TEXT, sport_title TEXT,
  commence_time INTEGER, home TEXT, away TEXT, last_seen INTEGER);
CREATE TABLE IF NOT EXISTS bookmakers(key TEXT PRIMARY KEY, title TEXT);
CREATE TABLE IF NOT EXISTS quotes(event_id TEXT, bookmaker TEXT, market TEXT, outcome TEXT,
  point REAL, price REAL, ts INTEGER);
CREATE INDEX IF NOT EXISTS ix_quotes ON quotes(event_id, bookmaker, market, outcome, ts);
CREATE TABLE IF NOT EXISTS alerts2(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, event_id TEXT,
  bookmaker TEXT, market TEXT, outcome TEXT, kind TEXT, old_point REAL, new_point REAL,
  old REAL, new REAL, pct REAL);
"""


def outcome_code(market, name, home, away):
    if market == "totals":
        return "O" if name.lower() == "over" else "U"
    if name == home:
        return "1" if market == "h2h" else "H"
    if name == away:
        return "2" if market == "h2h" else "A"
    return "X"


class Watcher:
    def __init__(self, cfg, source, db_path, demo):
        self.cfg = cfg
        self.source = source
        self.demo = demo
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()
        self.subs = []
        self.wake = threading.Event()
        self.leagues_cache = None
        self.last_sched = 0
        self.last_odds = {}
        self.status = {"demo": demo, "last_poll": None, "next_poll": None, "remaining": None,
                       "used": None, "last_cost": None, "error": None, "polling": False,
                       "hot": [], "league_errors": {}}

    # -- SSE
    def subscribe(self):
        q = queue.Queue(maxsize=100)
        with self.lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)

    def broadcast(self, event, data):
        with self.lock:
            subs = list(self.subs)
        for q in subs:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                pass

    # -- réglages
    def markets(self):
        return [m for m in MARKETS if m in self.cfg.get("markets", ["totals"])] or ["totals"]

    def poll_seconds(self):
        if self.demo:
            return self.cfg.get("demo_poll_seconds", 8)
        return max(1, float(self.cfg.get("poll_minutes", 5))) * 60

    def window_seconds(self):
        return max(5, float(self.cfg.get("window_minutes", 60))) * 60

    def sched_seconds(self):
        return 20 if self.demo else max(5, float(self.cfg.get("schedule_refresh_minutes", 30))) * 60

    # -- boucle
    def run(self):
        tick = 2 if self.demo else 20
        while True:
            force = self.wake.is_set()
            self.wake.clear()
            try:
                self.cycle(force)
                self.status["error"] = None
            except Exception as e:  # noqa: BLE001
                self.status["error"] = str(e)
            self.status["polling"] = False
            self.broadcast("status", self.status)
            self.wake.wait(tick)

    def cycle(self, force):
        now = time.time()
        changed = False
        if force or now - self.last_sched >= self.sched_seconds():
            self.refresh_schedule()
            self.last_sched = now
            changed = True
        win = self.window_seconds()
        hot = self.hot_leagues(now, win)
        self.status["hot"] = hot
        poll = self.poll_seconds()
        due = [lg for lg in hot if force or now - self.last_odds.get(lg, 0) >= poll]
        if due:
            cost = len(self.markets()) * len(due)
            rem = self.status.get("remaining")
            if rem is not None and float(rem) < cost:
                raise RuntimeError("Quota API quasi épuisé : relevés suspendus jusqu'au renouvellement")
            self.status["polling"] = True
            self.broadcast("status", self.status)
            for lg in due:
                events, quota = self.source.odds(lg, int(now), int(now + win), self.markets())
                if quota:
                    self.status.update(quota)
                self.ingest(events)
                self.last_odds[lg] = now
            self.status["last_poll"] = int(now)
            changed = True
        self.status["next_poll"] = (int(min(self.last_odds.get(lg, now) + poll for lg in hot))
                                    if hot else None)
        if changed:
            self.broadcast("update", {})

    def refresh_schedule(self):
        errors = {}
        now = int(time.time())
        for lg in self.cfg.get("leagues", []):
            try:
                events, _ = self.source.events(lg)
            except Exception as e:  # noqa: BLE001
                errors[lg] = str(e)
                continue
            with self.lock:
                for ev in events:
                    self.db.execute(
                        "INSERT INTO events VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                        "commence_time=excluded.commence_time, last_seen=excluded.last_seen",
                        (ev["id"], ev["sport_key"], ev.get("sport_title"), int(ev["commence_time"]),
                         ev["home_team"], ev["away_team"], now))
                self.db.commit()
        self.status["league_errors"] = errors

    def hot_leagues(self, now, win):
        leagues = self.cfg.get("leagues", [])
        if not leagues:
            return []
        ph = ",".join("?" * len(leagues))
        with self.lock:
            rows = self.db.execute(f"SELECT DISTINCT sport_key FROM events WHERE sport_key IN ({ph}) "
                                   f"AND commence_time>? AND commence_time<=?",
                                   (*leagues, int(now), int(now + win))).fetchall()
        return [r[0] for r in rows]

    def ingest(self, events):
        now = int(time.time())
        focus = self.cfg.get("focus_bookmaker", "onexbet")
        threshold = float(self.cfg.get("alert_threshold_pct", 5))
        new_alerts = []
        with self.lock:
            cur = self.db.cursor()
            for ev in events:
                home, away = ev["home_team"], ev["away_team"]
                cur.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                            "commence_time=excluded.commence_time, last_seen=excluded.last_seen",
                            (ev["id"], ev["sport_key"], ev.get("sport_title"), int(ev["commence_time"]),
                             home, away, now))
                for bm in ev.get("bookmakers", []):
                    cur.execute("INSERT OR REPLACE INTO bookmakers VALUES(?,?)", (bm["key"], bm["title"]))
                    for mk in bm.get("markets", []):
                        market = mk["key"]
                        if market not in MARKETS:
                            continue
                        for oc in mk["outcomes"]:
                            code = outcome_code(market, oc["name"], home, away)
                            price, point = float(oc["price"]), oc.get("point")
                            row = cur.execute("SELECT price, point FROM quotes WHERE event_id=? AND bookmaker=? "
                                              "AND market=? AND outcome=? ORDER BY ts DESC LIMIT 1",
                                              (ev["id"], bm["key"], market, code)).fetchone()
                            if row and abs(row[0] - price) < 1e-9 and row[1] == point:
                                continue
                            cur.execute("INSERT INTO quotes VALUES(?,?,?,?,?,?,?)",
                                        (ev["id"], bm["key"], market, code, point, price, now))
                            if not row or bm["key"] != focus:
                                continue
                            if row[1] != point:
                                kind, pct = "line", None
                            else:
                                kind, pct = "price", (price - row[0]) / row[0] * 100
                                if abs(pct) < threshold:
                                    continue
                            # une seule alerte de ligne par marché (pas une par côté)
                            if kind == "line" and code in ("U", "A"):
                                continue
                            cur.execute("INSERT INTO alerts2(ts,event_id,bookmaker,market,outcome,kind,"
                                        "old_point,new_point,old,new,pct) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                        (now, ev["id"], bm["key"], market, code, kind, row[1], point,
                                         row[0], price, pct))
                            new_alerts.append(self._alert_dict(
                                (cur.lastrowid, now, ev["id"], f"{home} - {away}", bm["title"], market, code,
                                 kind, row[1], point, row[0], price, pct)))
            self.db.commit()
        for a in new_alerts:
            self.broadcast("alert", a)
            if self.cfg.get("desktop_notify") and not self.demo:
                try:
                    subprocess.Popen(["notify-send", "-a", "odds-watch", a["title"], a["text"]],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except FileNotFoundError:
                    pass

    @staticmethod
    def _alert_dict(r):
        keys = ("id", "ts", "event_id", "match", "bookmaker", "market", "outcome", "kind",
                "old_point", "new_point", "old", "new", "pct")
        a = dict(zip(keys, r))
        label = {"O": "Over", "U": "Under", "H": "Handicap dom.", "A": "Handicap ext."}.get(a["outcome"], a["outcome"])
        if a["kind"] == "line":
            name = "Over/Under" if a["market"] == "totals" else "Handicap"
            a["title"] = f"{name} : ligne {a['old_point']:g} → {a['new_point']:g}"
        else:
            pt = f" {a['new_point']:g}" if a["new_point"] is not None else ""
            a["title"] = f"{label}{pt} {'▲' if a['pct'] > 0 else '▼'} {a['pct']:+.1f} %"
        a["text"] = f"{a['match']} ({a['bookmaker']}) : {a['old']:.2f} → {a['new']:.2f}"
        return a

    # -- lecture pour l'UI
    def state(self):
        focus = self.cfg.get("focus_bookmaker", "onexbet")
        leagues = self.cfg.get("leagues", [])
        now = int(time.time())
        win = self.window_seconds()
        ph = ",".join("?" * len(leagues)) or "''"
        with self.lock:
            cur = self.db.cursor()
            evs = cur.execute(f"SELECT id,sport_key,sport_title,commence_time,home,away FROM events "
                              f"WHERE sport_key IN ({ph}) AND commence_time>? AND commence_time<=? "
                              f"ORDER BY commence_time", (*leagues, now - GRACE, now + 24 * 3600)).fetchall()
            ids = [e[0] for e in evs if e[3] <= now + win]
            rows = []
            if ids:
                ph2 = ",".join("?" * len(ids))
                rows = cur.execute(f"SELECT event_id,bookmaker,market,outcome,point,price,rn FROM ("
                                   f"SELECT *, ROW_NUMBER() OVER (PARTITION BY event_id,bookmaker,market,outcome "
                                   f"ORDER BY ts DESC) rn FROM quotes WHERE event_id IN ({ph2})) WHERE rn<=2",
                                   ids).fetchall()
            books = dict(cur.execute("SELECT key,title FROM bookmakers").fetchall())
            alerts = cur.execute("SELECT a.id,a.ts,a.event_id,e.home||' - '||e.away,COALESCE(b.title,a.bookmaker),"
                                 "a.market,a.outcome,a.kind,a.old_point,a.new_point,a.old,a.new,a.pct FROM alerts2 a "
                                 "LEFT JOIN events e ON e.id=a.event_id LEFT JOIN bookmakers b ON b.key=a.bookmaker "
                                 "ORDER BY a.id DESC LIMIT 60").fetchall()
        quotes = {}  # eid -> bk -> market -> outcome -> {...}
        for eid, bk, mk, oc, point, price, rn in rows:
            slot = quotes.setdefault(eid, {}).setdefault(bk, {}).setdefault(mk, {}).setdefault(oc, {})
            if rn == 1:
                slot.update(price=price, point=point)
            else:
                slot.update(prev=price, prev_point=point)
        window, later = [], []
        with_data, with_focus = set(), set()
        for eid, sk, st, ct, home, away in evs:
            base = {"id": eid, "league": sk, "league_title": st, "commence": ct, "home": home, "away": away}
            if ct > now + win:
                later.append(base)
                continue
            bks = quotes.get(eid, {})
            if bks:
                with_data.add(st or sk)
                if focus in bks:
                    with_focus.add(st or sk)
            f = bks.get(focus, {})
            best = {}
            for mk in MARKETS:
                for oc in ("O", "U", "1", "X", "2", "H", "A"):
                    ref = f.get(mk, {}).get(oc)
                    cands = [(v[mk][oc]["price"], k) for k, v in bks.items()
                             if oc in v.get(mk, {}) and (ref is None or v[mk][oc]["point"] == ref["point"])]
                    if cands:
                        p, k = max(cands)
                        best.setdefault(mk, {})[oc] = {"price": p, "bookmaker": books.get(k, k)}
            window.append(dict(base, focus=f, best=best,
                               books={books.get(k, k): {m: {o: {"price": d["price"], "point": d.get("point")}
                                                             for o, d in om.items()} for m, om in v.items()}
                                      for k, v in bks.items()}))
        return {"status": self.status, "now": now, "window": window, "later": later,
                "missing_focus": sorted(with_data - with_focus),
                "config": {k: self.cfg.get(k) for k in ("leagues", "poll_minutes", "window_minutes",
                                                         "alert_threshold_pct", "focus_bookmaker", "markets")},
                "markets": self.markets(), "focus_title": books.get(focus, "1xBet"),
                "alerts": [self._alert_dict(a) for a in alerts]}

    def history(self, eid):
        focus = self.cfg.get("focus_bookmaker", "onexbet")
        with self.lock:
            rows = self.db.execute("SELECT market,outcome,ts,price,point FROM quotes WHERE event_id=? "
                                   "AND bookmaker=? ORDER BY ts", (eid, focus)).fetchall()
        out = {}
        for mk, oc, ts, p, pt in rows:
            out.setdefault(mk, {}).setdefault(oc, []).append([ts, p, pt])
        return out

    def leagues(self):
        if self.leagues_cache is None:
            self.leagues_cache = self.source.leagues()
        return self.leagues_cache


# --------------------------------------------------------------------------- HTTP
def make_handler(w: Watcher):
    mime = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8"}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if u.path == "/api/state":
                return self._json(w.state())
            if u.path == "/api/history":
                return self._json(w.history(urllib.parse.parse_qs(u.query).get("event", [""])[0]))
            if u.path == "/api/leagues":
                try:
                    return self._json(w.leagues())
                except Exception as e:  # noqa: BLE001
                    return self._json({"error": str(e)}, 502)
            if u.path == "/api/stream":
                return self._sse()
            name = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
            f = (STATIC / name).resolve()
            if f.parent != STATIC or not f.is_file():
                return self.send_error(404)
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime.get(f.suffix, "application/octet-stream"))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            if u.path == "/api/refresh":
                w.wake.set()
                return self._json({"ok": True})
            if u.path == "/api/config":
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if isinstance(data.get("leagues"), list):
                    w.cfg["leagues"] = [str(x) for x in data["leagues"]]
                if isinstance(data.get("markets"), list):
                    w.cfg["markets"] = [m for m in MARKETS if m in data["markets"]] or ["totals"]
                for k, lo in (("poll_minutes", 1), ("window_minutes", 5), ("alert_threshold_pct", 0.1)):
                    if k in data:
                        w.cfg[k] = max(lo, float(data[k]))
                save_config(w.cfg)
                w.wake.set()  # recharge le calendrier tout de suite
                return self._json({"ok": True})
            self.send_error(404)

        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            q = w.subscribe()
            try:
                self.wfile.write(f"event: status\ndata: {json.dumps(w.status)}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        ev, data = q.get(timeout=15)
                        msg = f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                    except queue.Empty:
                        msg = ": ping\n\n"
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                w.unsubscribe(q)

    return H


def main():
    ap = argparse.ArgumentParser(description="Surveillance des cotes football")
    ap.add_argument("--demo", action="store_true", help="données simulées (sans clé API)")
    ap.add_argument("--port", type=int, help="port HTTP (défaut : config.json)")
    args = ap.parse_args()
    cfg = load_config()
    if args.demo:
        source, db = DemoSource(), ROOT / "data" / "demo.db"
        db.unlink(missing_ok=True)  # données simulées : repartir de zéro à chaque lancement
        cfg = dict(cfg, leagues=list(DemoSource.LEAGUES))
    else:
        key = get_api_key()
        if not key:
            raise SystemExit("Clé API introuvable. Stocke-la avec :\n"
                             "  secret-tool store --label='The Odds API' service odds-api\n"
                             "ou exporte ODDS_API_KEY. Pour tester sans clé : python3 server.py --demo")
        source, db = ApiSource(key, cfg), ROOT / "data" / "odds.db"
    w = Watcher(cfg, source, db, args.demo)
    if args.demo:  # en démo, ne pas écrire les championnats fictifs dans config.json
        globals()["save_config"] = lambda c: None
    threading.Thread(target=w.run, daemon=True).start()
    port = args.port or cfg.get("port", 8765)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(w))
    srv.daemon_threads = True
    print(f"odds-watch {'(démo) ' if args.demo else ''}→ http://127.0.0.1:{port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
