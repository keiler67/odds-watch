#!/usr/bin/env python3
"""odds-watch : repère les cotes 1xBet qui s'écartent du marché sur les championnats de niche.

Source : OddsPapi (https://oddspapi.io), offre gratuite de 250 requêtes/mois.
  - calendrier : 1 requête /fixtures (tous les matchs ayant des cotes 1xBet dans les 36 h), 1 fois par jour ;
  - cotes : chaque match des championnats suivis est relevé à H-60 et H-20 min (réglable), avec la
    méthode la moins chère : /odds par match (1 requête, tous les bookmakers) ou
    /odds-by-tournaments (1 requête par bookmaker pour 5 championnats) ;
  - cote « juste » = cote Pinnacle sans marge, sinon consensus des bookmakers (hors famille 1xBet) ;
  - alerte quand 1xBet est au-dessus de la cote juste (value) ou très en dessous (anomalie).

Aucune dépendance externe (stdlib uniquement).
  python3 server.py          -> mode réel (clé OddsPapi requise)
  python3 server.py --demo   -> données simulées, sans clé ni quota
"""
import argparse
import calendar
import json
import math
import os
import queue
import random
import re
import sqlite3
import statistics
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
DATA = ROOT / "data"
CONFIG_PATH = ROOT / "config.json"
API = "https://api.oddspapi.io/v4"
MARKETS = ("totals", "1x2", "spreads")  # ordre d'affichage
OUTCOMES = {"1x2": ("1", "X", "2"), "totals": ("O", "U"), "spreads": ("H", "A")}
GRACE = 15 * 60  # un match reste affiché 15 min après le coup d'envoi
CONSENSUS = "_consensus"
# 1xBet et ses clones : exclus du consensus (ils copient les cotes 1xBet)
FAMILY_1XBET = {"1xbet", "22bet", "1xbit", "betwinner", "fairpari", "megapari", "melbet", "spelet.lv",
                "paripesa", "linebet", "helabet", "betandyou", "888starz"}
# délai minimal entre deux appels du même endpoint (doc OddsPapi), avec un peu de marge
RATE = {"/odds": 0.6, "/odds-by-tournaments": 1.1, "/fixtures": 2.1}
FREE = {"/account", "/historical-odds"}

DEFAULTS = {
    "tournaments": [], "focus_bookmaker": "1xbet", "sharp_bookmaker": "pinnacle",
    "compare_bookmakers": ["bet365", "sbobet", "singbet", "betfair-ex"],
    "markets": list(MARKETS), "snapshots_minutes": [60, 20], "schedule_hours_ahead": 36,
    "schedule_refresh_hours": 24, "value_threshold_pct": 5, "low_threshold_pct": 15,
    "move_threshold_pct": 8, "max_alert_odds": 10, "budget_reserve": 10,
    "desktop_notify": True, "demo_poll_seconds": 8, "port": 8765,
}


# --------------------------------------------------------------------------- config / clé
def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return cfg


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def get_api_key():
    """Clé lue dans $ODDSPAPI_KEY, sinon dans le trousseau GNOME (service=oddspapi)."""
    key = os.environ.get("ODDSPAPI_KEY", "").strip()
    if key:
        return key
    try:
        out = subprocess.run(["secret-tool", "lookup", "service", "oddspapi"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


def iso(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s):
    if not s:
        return None
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def devig(book):
    """{(mk, line, oc): (price, main)} -> {(mk, line, oc): cote juste} (marge retirée, méthode proportionnelle)."""
    groups = {}
    for (mk, line, oc), (price, _main) in book.items():
        groups.setdefault((mk, line), {})[oc] = price
    fair = {}
    for (mk, line), ocs in groups.items():
        need = OUTCOMES.get(mk, ())
        if not need or any(o not in ocs or ocs[o] <= 1 for o in need):
            continue
        s = sum(1 / ocs[o] for o in need)
        for o in need:
            fair[(mk, line, o)] = ocs[o] * s
    return fair


def outcome_label(mk, line, oc):
    if mk == "1x2":
        return {"1": "1", "X": "Nul", "2": "2"}[oc]
    if mk == "totals":
        return f"{'Over' if oc == 'O' else 'Under'} {line:g}"
    pt = (line if oc == "H" else -line) + 0.0  # + 0.0 : pas de « -0 »
    return f"Handicap {'dom.' if oc == 'H' else 'ext.'} {'0' if pt == 0 else f'{pt:+g}'}"


class QuotaError(RuntimeError):
    pass


# --------------------------------------------------------------------------- source réelle
class OddsPapi:
    def __init__(self, key):
        self.key = key
        self.last = {}
        self.lock = threading.Lock()
        self.on_call = None  # rappel à chaque requête décomptée du quota
        self.mk = None
        self.books = None

    def _get(self, path, **params):
        with self.lock:
            wait = self.last.get(path, 0) + RATE.get(path, 1.1) - time.time()
            if wait > 0:
                time.sleep(wait)
            url = f"{API}{path}?{urllib.parse.urlencode(dict(params, apiKey=self.key))}"
            req = urllib.request.Request(url, headers={"User-Agent": "odds-watch"})
            counted = False
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    counted = True
                    return json.load(r)
            except urllib.error.HTTPError as e:
                counted = True  # les erreurs sont aussi décomptées par OddsPapi
                try:
                    err = json.loads(e.read().decode()).get("error", {})
                except Exception:  # noqa: BLE001
                    err = {}
                code = err.get("code", "") if isinstance(err, dict) else ""
                msg = err.get("message", "") if isinstance(err, dict) else ""
                if code == "REQUEST_LIMIT_EXCEEDED":
                    raise QuotaError("Quota OddsPapi épuisé pour ce mois") from None
                raise RuntimeError(f"OddsPapi HTTP {e.code} {code} {msg}".strip()) from None
            finally:
                self.last[path] = time.time()
                if counted and path not in FREE and self.on_call:
                    self.on_call(path)

    def _cached(self, name, path, **params):
        f = DATA / f"oddspapi_{name}.json"
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
        data = self._get(path, **params)
        DATA.mkdir(exist_ok=True)
        f.write_text(json.dumps(data), encoding="utf-8")
        return data

    def _catalogues(self):
        if self.mk is None:
            mk = {}
            for m in self._cached("markets", "/markets", sportId=10):
                t = m.get("marketType")
                if (m.get("period") != "fulltime" or m.get("statType") != "score" or m.get("playerProp")
                        or t not in OUTCOMES):
                    continue
                names = {"Over": "O", "Under": "U"} if t == "totals" else \
                        {"1": "H", "2": "A"} if t == "spreads" else {"1": "1", "X": "X", "2": "2"}
                ocs = {o["outcomeId"]: names[o["outcomeName"]] for o in m["outcomes"] if o["outcomeName"] in names}
                mk[int(m["marketId"])] = (t, None if t == "1x2" else float(m.get("handicap") or 0), ocs)
            self.mk = mk
        if self.books is None:
            self.books = {b["slug"]: b for b in self._cached("bookmakers", "/bookmakers")}
        return self.mk, self.books

    def book_titles(self):
        return {k: v.get("bookmakerName", k) for k, v in self._catalogues()[1].items()}

    def family(self):
        books = self._catalogues()[1]
        return FAMILY_1XBET | {k for k, v in books.items() if v.get("cloneOf") in FAMILY_1XBET}

    def account(self):
        a = self._get("/account")
        subs = [s for s in a.get("subscriptions", []) if s.get("is_active")] or a.get("subscriptions", [])
        if not subs:
            return None
        return {"used": int(subs[0].get("request_count") or 0), "limit": int(subs[0].get("request_limit") or 0)}

    def tournaments(self, refresh=False):
        if refresh:
            (DATA / "oddspapi_tournaments.json").unlink(missing_ok=True)
        data = self._cached("tournaments", "/tournaments", sportId=10)
        return [{"id": t["tournamentId"], "name": t["tournamentName"], "category": t.get("categoryName", "")}
                for t in data]

    @staticmethod
    def _fx(e):
        return {"id": e["fixtureId"], "tournament_id": e.get("tournamentId"), "tournament": e.get("tournamentName"),
                "category": e.get("categoryName"), "start": parse_ts(e.get("startTime")),
                "home": e.get("participant1Name"), "away": e.get("participant2Name")}

    def fixtures(self, frm, to, focus):
        data = self._get("/fixtures", sportId=10, statusId=0, hasOdds="true", bookmakers=focus,
                         **{"from": iso(frm), "to": iso(to)})
        return [self._fx(e) for e in data]

    def _parse(self, bookmaker_odds):
        mkcat, _ = self._catalogues()
        out = {}
        for bk, b in (bookmaker_odds or {}).items():
            if b.get("bookmakerIsActive") is False or b.get("suspended"):
                continue
            rows = {}
            for mid, m in (b.get("markets") or {}).items():
                info = mkcat.get(int(mid))
                if not info or m.get("marketActive") is False:
                    continue
                t, line, ocs = info
                for oid, o in (m.get("outcomes") or {}).items():
                    p = (o.get("players") or {}).get("0") or {}
                    code = ocs.get(int(oid))
                    if not code or p.get("active") is False or not p.get("price"):
                        continue
                    rows[(t, line, code)] = (float(p["price"]), bool(p.get("mainLine")))
            if rows:
                out[bk] = rows
        return out

    def odds_fixture(self, fid):
        d = self._get("/odds", fixtureId=fid, oddsFormat="decimal")
        return {"fixture": self._fx(d), "books": self._parse(d.get("bookmakerOdds"))}

    def odds_tournaments(self, tids, bk):
        d = self._get("/odds-by-tournaments", tournamentIds=",".join(map(str, tids)), bookmaker=bk,
                      oddsFormat="decimal")
        items = d if isinstance(d, list) else [d]
        return [{"fixture": self._fx(e), "books": self._parse(e.get("bookmakerOdds"))}
                for e in items if e and e.get("fixtureId")]


def ntfy(a):
    """Notification téléphone via ntfy.sh si $NTFY_TOPIC est défini (secret GitHub en mode hébergé)."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    url = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/") + "/" + topic
    head = {"Title": a["title"].encode("utf-8"), "Tags": "moneybag" if a["kind"] == "value" else "warning",
            "Priority": "high" if a["kind"] == "value" else "default"}
    site = os.environ.get("SITE_URL")
    if site:
        head["Click"] = site
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=a["text"].encode("utf-8"), headers=head), timeout=15)
    except (urllib.error.URLError, OSError):
        pass


# --------------------------------------------------------------------------- source démo
class DemoSource:
    LEAGUES = [(48741, "Turkiye", "Super Lig, Women", [("Fenerbahçe W", "Galatasaray W", 6), ("Beşiktaş W", "Trabzonspor W", 40)]),
               (32313, "Belarus", "Vysshaya League, Women", [("Dinamo Minsk W", "FK Minsk W", 15), ("Neman W", "Gomel W", 300)]),
               (1970, "Israel", "Liga Alef", [("Hapoel Herzliya", "Hapoel Hadera", 25), ("FC Tira", "Nordia Jerusalem", 25),
                                              ("Ironi Arraba", "Nof Hagalil", 95)]),
               (50516, "Ethiopia", "Higher League", [("Yirga Chefe", "Batu Ketema", 55), ("Shire Endaselassie", "Hadiya", 600)])]
    BOOKS = {"1xbet": 1.065, "pinnacle": 1.025, "bet365": 1.06, "sbobet": 1.04, "betano": 1.07,
             "unibet": 1.065, "22bet": 1.065}
    TITLES = {"1xbet": "1xBet", "pinnacle": "Pinnacle", "bet365": "bet365", "sbobet": "SBOBet", "betano": "Betano",
              "unibet": "Unibet", "22bet": "22Bet", "singbet": "Singbet", "betfair-ex": "Betfair Exchange"}

    def __init__(self):
        self.start = int(time.time())
        self.state = {}
        self.on_call = None
        self.calls = 0

    def _call(self):
        self.calls += 1

    def book_titles(self):
        return self.TITLES

    def family(self):
        return FAMILY_1XBET

    def account(self):
        return {"used": self.calls, "limit": 250}

    def tournaments(self, refresh=False):
        return [{"id": t, "name": n, "category": c} for t, c, n, _ in self.LEAGUES]

    def _all(self):
        for tid, cat, name, games in self.LEAGUES:
            for i, (h, a, minutes) in enumerate(games):
                yield {"id": f"demo-{tid}-{i}", "tournament_id": tid, "tournament": name, "category": cat,
                       "start": self.start + minutes * 60, "home": h, "away": a}

    def fixtures(self, frm, to, focus):
        self._call()
        return [f for f in self._all() if frm <= f["start"] <= to]

    def _walk(self, fid):
        s = self.state.get(fid)
        if s is None:
            s = {"lam": random.uniform(2.1, 3.3), "sup": random.uniform(-0.8, 0.8), "bias": {}}
        s["lam"] = min(max(s["lam"] + random.gauss(0, .04), 1.4), 4.2)
        s["sup"] = min(max(s["sup"] + random.gauss(0, .03), -1.6), 1.6)
        self.state[fid] = s
        return s

    @staticmethod
    def _probs(s):
        """Probabilités vraies (Poisson) : 1X2, totals et handicaps."""
        lh, la = max(.2, (s["lam"] + s["sup"]) / 2), max(.2, (s["lam"] - s["sup"]) / 2)
        pg = lambda lam, k: math.exp(-lam) * lam ** k / math.factorial(k)  # noqa: E731
        grid = {(i, j): pg(lh, i) * pg(la, j) for i in range(11) for j in range(11)}
        out = {("1x2", None, "1"): sum(p for (i, j), p in grid.items() if i > j),
               ("1x2", None, "X"): sum(p for (i, j), p in grid.items() if i == j),
               ("1x2", None, "2"): sum(p for (i, j), p in grid.items() if i < j)}
        for line in (1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5):
            q = [line - .25, line + .25] if line % .5 else [line]
            ov = sum(sum(p for (i, j), p in grid.items() if i + j > x) /
                     max(1e-9, 1 - sum(p for (i, j), p in grid.items() if i + j == x)) for x in q) / len(q)
            out[("totals", line, "O")], out[("totals", line, "U")] = ov, 1 - ov
        for line in (-1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5):
            q = [line - .25, line + .25] if line % .5 else [line]
            h = sum(sum(p for (i, j), p in grid.items() if i - j + x > 0) /
                    max(1e-9, 1 - sum(p for (i, j), p in grid.items() if i - j + x == 0)) for x in q) / len(q)
            out[("spreads", line, "H")], out[("spreads", line, "A")] = h, 1 - h
        return out

    def _book_odds(self, fid, bk, probs, s):
        m = self.BOOKS[bk]
        rows = {}
        main_tot = min((abs(probs[("totals", ln, "O")] - .5), ln) for (mk, ln, oc) in probs if mk == "totals")[1]
        main_ah = min((abs(probs[("spreads", ln, "H")] - .5), ln) for (mk, ln, oc) in probs if mk == "spreads")[1]
        for (mk, line, oc), p in probs.items():
            if bk == "pinnacle" and fid.endswith("-1") and mk == "spreads":
                continue  # Pinnacle n'a pas toujours tous les marchés
            noise = random.uniform(.985, 1.015)
            if bk in ("1xbet", "22bet"):  # 1xBet : parfois franchement à côté sur un marché de niche
                key = (mk, line, oc)
                if key not in s["bias"] and random.random() < .01:
                    s["bias"][key] = random.choice([1.08, 1.12, .82])
                noise *= s["bias"].get(key, 1)
            price = round(max(1.01, 1 / (p * m) * noise), 2)
            main = (mk == "totals" and line == main_tot) or (mk == "spreads" and line == main_ah) or mk == "1x2"
            rows[(mk, line, oc)] = (price, main)
        return rows

    def odds_fixture(self, fid):
        self._call()
        f = next(x for x in self._all() if x["id"] == fid)
        s = self._walk(fid)
        probs = self._probs(s)
        return {"fixture": f, "books": {bk: self._book_odds(fid, bk, probs, s) for bk in self.BOOKS}}

    def odds_tournaments(self, tids, bk):
        self._call()
        out = []
        for f in self._all():
            if f["tournament_id"] in tids and f["start"] > time.time():
                s = self.state.get(f["id"]) or self._walk(f["id"])
                out.append({"fixture": f, "books": {bk: self._book_odds(f["id"], bk, self._probs(s), s)}})
        return out


# --------------------------------------------------------------------------- moteur
SCHEMA = """
CREATE TABLE IF NOT EXISTS fixtures(id TEXT PRIMARY KEY, tournament_id INTEGER, tournament TEXT, category TEXT,
  start INTEGER, home TEXT, away TEXT, seen INTEGER);
CREATE INDEX IF NOT EXISTS ix_fix ON fixtures(tournament_id, start);
CREATE TABLE IF NOT EXISTS quotes(fixture_id TEXT, bookmaker TEXT, market TEXT, line REAL, outcome TEXT,
  price REAL, main INTEGER, ts INTEGER);
CREATE INDEX IF NOT EXISTS ix_quotes ON quotes(fixture_id, ts);
CREATE TABLE IF NOT EXISTS snaps(fixture_id TEXT, offset INTEGER, ts INTEGER, PRIMARY KEY(fixture_id, offset));
CREATE TABLE IF NOT EXISTS requests(ts INTEGER, endpoint TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, fixture_id TEXT, kind TEXT,
  market TEXT, line REAL, outcome TEXT, price REAL, ref REAL, src TEXT, pct REAL);
"""


class Watcher:
    def __init__(self, cfg, source, db_path, demo):
        self.cfg = cfg
        self.source = source
        self.demo = demo
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()
        self.subs = []
        self.wake = threading.Event()
        self.want_sched = False
        self.manual = set()
        self.force_all = False  # « Relever tout » : tous les matchs suivis à venir, méthode la moins chère
        self.last_account = 0
        self.titles = {}
        self.status = {"demo": demo, "used": None, "limit": None, "today": 0, "allow": None,
                       "last_sched": self.meta("last_sched"), "last_poll": None, "next_poll": None,
                       "mode": None, "error": None, "warn": None, "polling": False}
        source.on_call = self._count

    # -- petites aides SQL
    def meta(self, k, v=None):
        with self.lock:
            if v is None:
                r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
                return float(r[0]) if r else None
            self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
            self.db.commit()

    def _count(self, path):
        with self.lock:
            self.db.execute("INSERT INTO requests VALUES(?,?)", (int(time.time()), path))
            self.db.commit()
        if self.status["used"] is not None:
            self.status["used"] += 1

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
    def followed(self):
        return [int(t) for t in self.cfg.get("tournaments", [])]

    def markets(self):
        return [m for m in MARKETS if m in self.cfg.get("markets", MARKETS)] or ["totals"]

    def offsets(self):
        return sorted({int(x) for x in self.cfg.get("snapshots_minutes", [60, 20]) if int(x) > 0}, reverse=True) or [60]

    def keep_books(self):
        c = self.cfg
        return {c["focus_bookmaker"], c["sharp_bookmaker"], *c.get("compare_bookmakers", [])}

    # -- budget : on lisse le quota restant sur les jours restants du mois (remise à zéro le 1er, UTC)
    def budget(self):
        if self.demo or self.status["limit"] is None:
            return None
        d = datetime.now(timezone.utc)
        day0 = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
        with self.lock:
            today = self.db.execute("SELECT COUNT(*) FROM requests WHERE ts>=?", (day0,)).fetchone()[0]
        left_days = calendar.monthrange(d.year, d.month)[1] - d.day + 1
        remaining = self.status["limit"] - self.status["used"]
        reserve = int(self.cfg.get("budget_reserve", 10))
        allow = max(0, remaining + today - reserve) // left_days
        self.status.update(today=today, allow=allow)
        return {"today": today, "allow": allow, "remaining": remaining, "reserve": reserve}

    # -- boucle
    def run(self):
        tick = 2 if self.demo else 15
        while True:
            self.wake.clear()
            try:
                self.cycle()
                self.status["error"] = None
            except Exception as e:  # noqa: BLE001
                self.status["error"] = str(e)
            self.status["polling"] = False
            self.budget()
            self.broadcast("status", self.status)
            self.wake.wait(tick)

    def cycle(self):
        now = time.time()
        if now - self.last_account > (30 if self.demo else 900):
            try:
                acc = self.source.account()  # gratuit
                if acc:
                    self.status.update(acc)
                self.last_account = now
            except QuotaError:
                raise
            except Exception:  # noqa: BLE001
                pass
        if not self.titles:
            self.titles = self.source.book_titles()
        changed = False
        last = self.meta("last_sched") or 0
        if self.want_sched or now - last >= float(self.cfg.get("schedule_refresh_hours", 24)) * 3600 or \
                (self.demo and now - last >= 60):
            self.want_sched = False
            self.refresh_schedule(now)
            changed = True
        due = self.due(now)
        if due:
            changed = self.snapshot(due, now) or changed
        self.status["next_poll"] = self.next_due(now)
        if changed:
            self.broadcast("update", {})

    def refresh_schedule(self, now):
        b = self.budget()
        if b and b["remaining"] <= 0:
            raise QuotaError("Quota OddsPapi épuisé pour ce mois")
        fx = self.source.fixtures(int(now), int(now + float(self.cfg.get("schedule_hours_ahead", 36)) * 3600),
                                  self.cfg["focus_bookmaker"])
        self.upsert(fx, int(now))
        self.meta("last_sched", int(now))
        self.status["last_sched"] = int(now)

    def upsert(self, fixtures, now):
        with self.lock:
            for f in fixtures:
                self.db.execute(
                    "INSERT INTO fixtures VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                    "tournament_id=COALESCE(excluded.tournament_id,tournament_id), "
                    "tournament=COALESCE(excluded.tournament,tournament), category=COALESCE(excluded.category,category), "
                    "start=COALESCE(excluded.start,start), home=COALESCE(excluded.home,home), "
                    "away=COALESCE(excluded.away,away), seen=excluded.seen",
                    (f["id"], f.get("tournament_id"), f.get("tournament"), f.get("category"), f.get("start"),
                     f.get("home"), f.get("away"), now))
            self.db.commit()

    def _followed_rows(self, frm, to):
        tids = self.followed()
        if not tids:
            return []
        ph = ",".join("?" * len(tids))
        with self.lock:
            return self.db.execute(f"SELECT id,tournament_id,tournament,category,start,home,away FROM fixtures "
                                   f"WHERE tournament_id IN ({ph}) AND start>? AND start<=? ORDER BY start",
                                   (*tids, int(frm), int(to))).fetchall()

    def due(self, now):
        """[(fixture_row, offsets à marquer, manuel)] : relevés à faire maintenant."""
        offs = self.offsets()
        out = []
        with self.lock:
            done = set(self.db.execute("SELECT fixture_id, offset FROM snaps").fetchall())
            last = dict(self.db.execute("SELECT fixture_id, MAX(ts) FROM snaps GROUP BY fixture_id").fetchall())
        for row in self._followed_rows(now, now + max(offs) * 60 + 60):
            fid, start = row[0], row[4]
            if self.demo:  # en démo : relevé toutes les quelques secondes pendant l'heure avant le match
                if start - now <= 3600 and now - last.get(fid, 0) >= float(self.cfg.get("demo_poll_seconds", 8)):
                    out.append((row, [], False))
                continue
            pending = [o for o in offs if now >= start - o * 60 and (fid, o) not in done]
            if pending or fid in self.manual:
                out.append((row, pending, fid in self.manual))
        if self.force_all:
            seen = {r[0][0] for r in out}
            out += [(r, [], False) for r in self._followed_rows(now, now + self.hours_ahead()) if r[0] not in seen]
        missing = self.manual - {r[0][0] for r in out}
        if missing:  # relevé manuel d'un match hors de la fenêtre des relevés programmés
            ph = ",".join("?" * len(missing))
            with self.lock:
                rows = self.db.execute(f"SELECT id,tournament_id,tournament,category,start,home,away FROM fixtures "
                                       f"WHERE id IN ({ph})", tuple(missing)).fetchall()
            out += [(r, [], True) for r in rows]
        return out

    def hours_ahead(self):
        return float(self.cfg.get("schedule_hours_ahead", 36)) * 3600

    def force_plan(self, now):
        """Coût d'un relevé immédiat de tous les matchs suivis à venir."""
        rows = self._followed_rows(now, now + self.hours_ahead())
        tids = {r[1] for r in rows}
        tour = 2 * math.ceil(len(tids) / 5)
        return {"matches": len(rows), "leagues": len(tids), "cost": min(len(rows), tour) if rows else 0,
                "mode": "tournaments" if tour < len(rows) else "fixtures"}

    def next_due(self, now):
        if self.demo:
            return None
        offs = self.offsets()
        with self.lock:
            done = set(self.db.execute("SELECT fixture_id, offset FROM snaps").fetchall())
        times = [r[4] - o * 60 for r in self._followed_rows(now, now + 48 * 3600) for o in offs
                 if (r[0], o) not in done and r[4] - o * 60 > now]
        return int(min(times)) if times else None

    def snapshot(self, due, now):
        now = int(now)
        c = self.cfg
        manual = [d for d in due if d[2]]
        forced, self.force_all = self.force_all, False  # demandé et chiffré par l'utilisateur : hors budget du jour
        auto = sorted([d for d in due if not d[2]], key=lambda d: d[0][4])
        tour_books = [c["focus_bookmaker"], c["sharp_bookmaker"]]
        b = self.budget()
        warn = None
        if b:
            if b["remaining"] - b["reserve"] <= 0 and not manual and not forced:
                self.status["warn"] = "Réserve de quota atteinte : relevés automatiques suspendus"
                return False
            free_today = max(0, b["allow"] - b["today"]) if not forced else max(0, b["remaining"])
        else:
            free_today = 10 ** 9
        # méthode la moins chère pour les relevés automatiques
        tids = sorted({d[0][1] for d in auto})
        cost_tour = len(tour_books) * math.ceil(len(tids) / 5)
        mode = "tournaments" if auto and cost_tour < len(auto) else "fixtures"
        if mode == "tournaments" and cost_tour > free_today:
            mode = "fixtures"
        if mode == "fixtures" and len(auto) > free_today:
            warn = f"Budget du jour atteint ({b['today']}/{b['allow']}) : {len(auto) - free_today} relevé(s) reporté(s)"
            auto = auto[:free_today]
        self.status["warn"] = warn
        if not auto and not manual:
            return False
        self.status.update(polling=True, mode=mode)
        self.broadcast("status", self.status)
        results = {}
        for d in manual + (auto if mode == "fixtures" else []):
            r = self.source.odds_fixture(d[0][0])
            results[d[0][0]] = (r["fixture"], r["books"], True)
        if mode == "tournaments" and auto:
            want = {d[0][0] for d in auto}
            for i in range(0, len(tids), 5):
                for bk in tour_books:
                    for r in self.source.odds_tournaments(tids[i:i + 5], bk):
                        fid = r["fixture"]["id"]
                        if fid in want:
                            _, books, _ = results.setdefault(fid, (r["fixture"], {}, False))
                            books.update(r["books"])
        for fid, (fx, books, full) in results.items():
            self.upsert([fx], now)
            self.ingest(fid, books, now, full)
        with self.lock:
            for d in manual + auto:
                for o in d[1] or [0]:
                    self.db.execute("INSERT OR REPLACE INTO snaps VALUES(?,?,?)", (d[0][0], o, now))
            self.db.commit()
        self.manual -= {d[0][0] for d in manual}
        self.status["last_poll"] = now
        return True

    def ingest(self, fid, books, ts, full):
        keep = self.keep_books()
        mks = set(MARKETS)
        rows = [(fid, bk, mk, line, oc, price, int(main), ts)
                for bk, q in books.items() if bk in keep
                for (mk, line, oc), (price, main) in q.items() if mk in mks]
        if full:  # consensus : médiane des probabilités sans marge, hors famille 1xBet
            fam = self.source.family()
            probs = {}
            for bk, q in books.items():
                if bk in fam:
                    continue
                for k, fair in devig(q).items():
                    probs.setdefault(k[:2], {}).setdefault(k[2], []).append(1 / fair)
            for (mk, line), ocs in probs.items():
                need = OUTCOMES[mk]
                if any(len(ocs.get(o, [])) < 3 for o in need):
                    continue
                med = {o: statistics.median(ocs[o]) for o in need}
                s = sum(med.values())
                rows += [(fid, CONSENSUS, mk, line, o, round(s / med[o], 3), 0, ts) for o in need]
        with self.lock:
            self.db.executemany("INSERT INTO quotes VALUES(?,?,?,?,?,?,?,?)", rows)
            self.db.commit()
        self.check_alerts(fid, ts)

    # -- analyse
    def snapshots(self, fids, depth=2):
        """{fid: [ {bk: {(mk,line,oc): (price, main)}} du plus récent au plus ancien ]} + horodatages."""
        if not fids:
            return {}, {}
        ph = ",".join("?" * len(fids))
        with self.lock:
            rows = self.db.execute(
                f"WITH t AS (SELECT fixture_id, ts, DENSE_RANK() OVER (PARTITION BY fixture_id ORDER BY ts DESC) r "
                f"FROM (SELECT DISTINCT fixture_id, ts FROM quotes WHERE fixture_id IN ({ph}))) "
                f"SELECT q.fixture_id, t.r, q.ts, q.bookmaker, q.market, q.line, q.outcome, q.price, q.main "
                f"FROM quotes q JOIN t ON q.fixture_id=t.fixture_id AND q.ts=t.ts WHERE t.r<=?",
                (*fids, depth)).fetchall()
            times = {}
            for fid, ts in self.db.execute(f"SELECT DISTINCT fixture_id, ts FROM quotes WHERE fixture_id IN ({ph}) "
                                           f"ORDER BY ts", tuple(fids)).fetchall():
                times.setdefault(fid, []).append(ts)
        out = {}
        for fid, r, ts, bk, mk, line, oc, price, main in rows:
            snaps = out.setdefault(fid, [{} for _ in range(depth)])
            snaps[r - 1].setdefault(bk, {})[(mk, line, oc)] = (price, bool(main))
        return out, times

    def analyse(self, cur, prev):
        c = self.cfg
        focus, sharp = c["focus_bookmaker"], c["sharp_bookmaker"]
        f = cur.get(focus, {})
        fair_sh = devig(cur.get(sharp, {}))
        cons = {k: v[0] for k, v in cur.get(CONSENSUS, {}).items()}
        others = [bk for bk in cur if bk not in (focus, CONSENSUS)]
        pf = prev.get(focus, {}) if prev else {}
        lines = []
        for k, (price, main) in f.items():
            mk, line, oc = k
            fair, src = (fair_sh[k], "Pinnacle") if k in fair_sh else (cons[k], "consensus") if k in cons else (None, None)
            best = max(((cur[bk][k][0], bk) for bk in others if k in cur[bk]), default=None)
            lines.append({"mk": mk, "line": line, "oc": oc, "label": outcome_label(mk, line, oc), "price": price,
                          "main": main, "fair": round(fair, 3) if fair else None, "src": src,
                          "edge": round((price / fair - 1) * 100, 2) if fair else None,
                          "sharp": cur.get(sharp, {}).get(k, (None,))[0],
                          "best": {"price": best[0], "bk": self.titles.get(best[1], best[1])} if best else None,
                          "prev": pf.get(k, (None,))[0]})
        return lines

    def check_alerts(self, fid, ts):
        snaps, _ = self.snapshots([fid])
        cur, prev = (snaps.get(fid) or [{}, {}])[:2]
        lines = self.analyse(cur, prev)
        c = self.cfg
        vt, lt = float(c.get("value_threshold_pct", 5)), float(c.get("low_threshold_pct", 15))
        mt, mx = float(c.get("move_threshold_pct", 8)), float(c.get("max_alert_odds", 10))
        new = []
        with self.lock:
            past = {}
            for kind, mk, line, oc, pct in self.db.execute(
                    "SELECT kind, market, line, outcome, pct FROM alerts WHERE fixture_id=?", (fid,)):
                past[(kind, mk, line, oc)] = pct
            for ln in lines:
                if ln["mk"] not in self.markets():
                    continue
                key = (ln["mk"], ln["line"], ln["oc"])
                e = ln["edge"]
                if e is not None and ln["price"] <= mx:
                    if e >= vt and (("value",) + key not in past or e > past[("value",) + key] + 2):
                        new.append(("value", *key, ln["price"], ln["fair"], ln["src"], e))
                    elif e <= -lt and ("low",) + key not in past:
                        new.append(("low", *key, ln["price"], ln["fair"], ln["src"], e))
                p = ln["prev"]
                if p and ln["main"] and abs(ln["price"] / p - 1) * 100 >= mt:
                    new.append(("move", *key, ln["price"], p, None, round((ln["price"] / p - 1) * 100, 2)))
            # changement de ligne principale 1xBet (Over/Under, handicap)
            focus = c["focus_bookmaker"]
            for mk, oc in (("totals", "O"), ("spreads", "H")):
                mains = [[k[1] for k, v in s.get(focus, {}).items() if k[0] == mk and k[2] == oc and v[1]]
                         for s in (cur, prev or {})]
                if mk in self.markets() and mains[0] and mains[1] and mains[0][0] != mains[1][0]:
                    new.append(("line", mk, mains[0][0], oc, None, mains[1][0], None, None))
            ids = []
            for a in new:
                cur_ = self.db.execute("INSERT INTO alerts(ts,fixture_id,kind,market,line,outcome,price,ref,src,pct) "
                                       "VALUES(?,?,?,?,?,?,?,?,?,?)", (ts, fid, *a))
                ids.append(cur_.lastrowid)
            self.db.commit()
        if ids:
            for a in self.alerts(ids):
                self.broadcast("alert", a)
                if a["kind"] in ("value", "low") and not self.demo:
                    ntfy(a)
                if self.cfg.get("desktop_notify") and not self.demo and a["kind"] in ("value", "low"):
                    try:
                        subprocess.Popen(["notify-send", "-a", "odds-watch", a["title"], a["text"]],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except FileNotFoundError:
                        pass

    def alerts(self, ids=None, limit=80):
        sql = ("SELECT a.id,a.ts,a.fixture_id,a.kind,a.market,a.line,a.outcome,a.price,a.ref,a.src,a.pct,"
               "f.home,f.away,f.tournament,f.category,f.start FROM alerts a LEFT JOIN fixtures f ON f.id=a.fixture_id ")
        with self.lock:
            if ids:
                rows = self.db.execute(sql + f"WHERE a.id IN ({','.join('?' * len(ids))}) ORDER BY a.id", ids).fetchall()
            else:
                rows = self.db.execute(sql + "ORDER BY a.id DESC LIMIT ?", (limit,)).fetchall()
        focus = self.titles.get(self.cfg["focus_bookmaker"], self.cfg["focus_bookmaker"])
        out = []
        for (aid, ts, fid, kind, mk, line, oc, price, ref, src, pct, home, away, tn, cat, start) in rows:
            a = {"id": aid, "ts": ts, "fixture_id": fid, "kind": kind, "market": mk, "pct": pct, "start": start,
                 "match": f"{home} – {away}", "league": f"{cat} · {tn}" if cat else (tn or "")}
            label = outcome_label(mk, line, oc)
            if kind == "value":
                a["title"] = f"Value {pct:+.1f} % · {label}"
                a["text"] = f"{a['match']} : {focus} {price:.2f}, cote juste {ref:.2f} ({src})"
            elif kind == "low":
                a["title"] = f"Anomalie {pct:+.1f} % · {label}"
                a["text"] = f"{a['match']} : {focus} {price:.2f} très sous la cote juste {ref:.2f} ({src})"
            elif kind == "move":
                a["title"] = f"{focus} {'▲' if pct > 0 else '▼'} {pct:+.1f} % · {label}"
                a["text"] = f"{a['match']} : {ref:.2f} → {price:.2f}"
            else:
                name = "Over/Under" if mk == "totals" else "Handicap"
                a["title"] = f"{name} {focus} : ligne {ref:g} → {line:g}"
                a["text"] = a["match"]
            a["text"] += f" · {a['league']}" if a["league"] else ""
            out.append(a)
        return out

    # -- lecture pour l'UI
    def state(self):
        c = self.cfg
        now = int(time.time())
        rows = self._followed_rows(now - GRACE, now + float(c.get("schedule_hours_ahead", 36)) * 3600)
        snaps, times = self.snapshots([r[0] for r in rows])
        offs = self.offsets()
        mx = float(c.get("max_alert_odds", 10))
        with self.lock:
            done = set(self.db.execute("SELECT fixture_id, offset FROM snaps").fetchall())
        fixtures = []
        for fid, tid, tn, cat, start, home, away in rows:
            s = snaps.get(fid)
            lines = self.analyse(*s[:2]) if s else []
            lines = [ln for ln in lines if ln["mk"] in self.markets()]
            cand = [ln for ln in lines if ln["edge"] is not None and ln["price"] <= mx]
            planned = [start - o * 60 for o in offs if (fid, o) not in done and start - o * 60 > now]
            fixtures.append({
                "id": fid, "league": f"{cat} · {tn}" if cat else tn, "tournament_id": tid, "start": start,
                "home": home, "away": away, "snaps": times.get(fid, []), "planned": planned,
                "best": max(cand, key=lambda ln: ln["edge"]) if cand else None,
                "worst": min(cand, key=lambda ln: ln["edge"]) if cand else None,
                "main": [ln for ln in lines if ln["main"]],
                "has_sharp": any(ln["src"] == "Pinnacle" for ln in lines),
                "has_ref": any(ln["src"] for ln in lines)})
        return {"status": self.status, "now": now, "fixtures": fixtures, "alerts": self.alerts(),
                "focus_title": self.titles.get(c["focus_bookmaker"], c["focus_bookmaker"]),
                "sharp_title": self.titles.get(c["sharp_bookmaker"], c["sharp_bookmaker"]),
                "config": {k: c.get(k) for k in DEFAULTS if k not in ("port",)},
                "markets": self.markets()}

    def detail(self, fid):
        snaps, times = self.snapshots([fid])
        s = snaps.get(fid)
        lines = self.analyse(*s[:2]) if s else []
        order = {m: i for i, m in enumerate(MARKETS)}
        lines.sort(key=lambda ln: (order[ln["mk"]], ln["line"] if ln["line"] is not None else 0, ln["oc"]))
        books = sorted(self.titles.get(bk, bk) for bk in (s[0] if s else {}) if bk != CONSENSUS)
        return {"lines": lines, "snaps": times.get(fid, []), "books": books}

    def prune(self, days=3):
        """Mode hébergé : oublie les cotes des matchs finis depuis plus de `days` jours (base légère)."""
        old = int(time.time()) - days * 86400
        with self.lock:
            ids = "SELECT id FROM fixtures WHERE start<?"
            for t in ("quotes", "snaps"):
                self.db.execute(f"DELETE FROM {t} WHERE fixture_id IN ({ids})", (old,))
            self.db.execute("DELETE FROM alerts WHERE ts<?", (old - 7 * 86400,))
            self.db.execute("DELETE FROM fixtures WHERE start<?", (old,))
            self.db.execute("DELETE FROM requests WHERE ts<?", (old - 40 * 86400,))
            self.db.commit()
            self.db.execute("VACUUM")

    def export(self, out):
        """Écrit la page statique (GitHub Pages) : state.json, detail/<id>.json, tournaments.json."""
        out.mkdir(parents=True, exist_ok=True)
        (out / "detail").mkdir(exist_ok=True)
        st = self.state()
        st["static"] = True
        st["plan"] = self.force_plan(time.time())
        dump = lambda f, o: f.write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")  # noqa: E731
        dump(out / "state.json", st)
        keep = set()
        for f in st["fixtures"]:
            if f["snaps"] and re.fullmatch(r"[\w-]+", f["id"]):
                dump(out / "detail" / f"{f['id']}.json", self.detail(f["id"]))
                keep.add(f"{f['id']}.json")
        for f in (out / "detail").glob("*.json"):
            if f.name not in keep:
                f.unlink()
        try:
            dump(out / "tournaments.json", self.tournaments())
        except Exception as e:  # noqa: BLE001
            dump(out / "tournaments.json", {"error": str(e)})

    def tournaments(self, refresh=False):
        ts = self.source.tournaments(refresh)
        now = int(time.time())
        with self.lock:
            counts = dict(self.db.execute("SELECT tournament_id, COUNT(*) FROM fixtures WHERE start>? AND start<=? "
                                          "GROUP BY tournament_id", (now, now + self.hours_ahead())).fetchall())
        fol = set(self.followed())
        return [classify(dict(t, upcoming=counts.get(t["id"], 0), followed=t["id"] in fol)) for t in ts]


# --------------------------------------------------------------------------- classement des championnats
WOMEN_RE = re.compile(r"women|damallsvenskan|femenin|feminin|frauen|ladies|(^|\s)W(\s|$)", re.I)
EUROPE = {  # membres UEFA (Israël, Turquie, Kazakhstan… compris)
    "Albania", "Andorra", "Armenia", "Austria", "Azerbaijan", "Belarus", "Belgium", "Bosnia and Herzegovina",
    "Bulgaria", "Croatia", "Cyprus", "Czechia", "Denmark", "England", "Estonia", "Faroe Islands", "Finland",
    "France", "Georgia", "Germany", "Gibraltar", "Greece", "Hungary", "Iceland", "Ireland", "Israel", "Italy",
    "Kazakhstan", "Kosovo", "Latvia", "Liechtenstein", "Lithuania", "Luxembourg", "Malta", "Moldova",
    "Montenegro", "Netherlands", "North Macedonia", "Northern Ireland", "Norway", "Poland", "Portugal",
    "Romania", "Russia", "San Marino", "Scotland", "Serbia", "Slovakia", "Slovenia", "Spain", "Sweden",
    "Switzerland", "Turkiye", "Ukraine", "Wales"}


def classify(t):
    """Ajoute women (bool) et region ('europe', 'intl' ou 'other') à un championnat."""
    cat = (t.get("category") or "").removesuffix(" Amateur")
    name = t.get("name") or ""
    if cat in EUROPE or (cat.startswith("International") and re.search(r"UEFA|Euro", name)):
        region = "europe"
    elif cat.startswith("International"):
        region = "intl"
    else:
        region = "other"
    return dict(t, women=bool(WOMEN_RE.search(name)), region=region)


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

        def _body(self):
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            try:
                if u.path == "/api/state":
                    return self._json(w.state())
                if u.path == "/api/detail":
                    return self._json(w.detail(qs.get("fixture", [""])[0]))
                if u.path == "/api/tournaments":
                    return self._json(w.tournaments())
                if u.path == "/api/snapall":  # coût estimé, sans requête
                    return self._json(w.force_plan(time.time()))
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
            if u.path == "/api/refresh":  # recharge le calendrier (1 requête)
                w.want_sched = True
                w.wake.set()
                return self._json({"ok": True})
            if u.path == "/api/snap":  # relevé manuel d'un match (1 requête)
                fid = str(self._body().get("fixture", ""))
                with w.lock:
                    row = w.db.execute("SELECT start FROM fixtures WHERE id=?", (fid,)).fetchone()
                if row and row[0] and row[0] <= time.time():  # le direct est refusé (403) mais décompté
                    return self._json({"ok": False, "error": "Match commencé : pas de cotes en direct avec l'offre "
                                                             "gratuite OddsPapi (requête non envoyée)."})
                if fid:
                    w.manual.add(fid)
                    w.wake.set()
                return self._json({"ok": bool(fid)})
            if u.path == "/api/snapall":  # relève tout de suite tous les matchs suivis à venir
                w.force_all = True
                w.wake.set()
                return self._json(w.force_plan(time.time()))
            if u.path == "/api/tournaments/refresh":  # liste des championnats (1 requête)
                try:
                    return self._json(w.tournaments(refresh=True))
                except Exception as e:  # noqa: BLE001
                    return self._json({"error": str(e)}, 502)
            if u.path == "/api/config":
                data = self._body()
                if isinstance(data.get("tournaments"), list):
                    w.cfg["tournaments"] = [int(x) for x in data["tournaments"]]
                if isinstance(data.get("markets"), list):
                    w.cfg["markets"] = [m for m in MARKETS if m in data["markets"]] or ["totals"]
                if isinstance(data.get("snapshots_minutes"), list):
                    w.cfg["snapshots_minutes"] = sorted({max(1, int(x)) for x in data["snapshots_minutes"]},
                                                        reverse=True)[:6] or [60]
                for k, lo in (("value_threshold_pct", 0.5), ("low_threshold_pct", 1), ("move_threshold_pct", 1),
                              ("max_alert_odds", 1.1), ("schedule_refresh_hours", 6), ("budget_reserve", 0)):
                    if k in data:
                        w.cfg[k] = max(lo, float(data[k]))
                save_config(w.cfg)
                w.wake.set()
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
    ap = argparse.ArgumentParser(description="Écarts de cotes 1xBet vs marché, football")
    ap.add_argument("--demo", action="store_true", help="données simulées (sans clé API)")
    ap.add_argument("--port", type=int, help="port HTTP (défaut : config.json)")
    ap.add_argument("--once", metavar="DIR", type=Path,
                    help="mode hébergé (GitHub Actions) : un seul passage puis export de la page dans DIR")
    ap.add_argument("--data", metavar="DIR", type=Path, help="dossier de la base et des catalogues (défaut : data/)")
    ap.add_argument("--action", choices=["auto", "refresh", "snapall", "snap", "tournaments"], default="auto",
                    help="avec --once : action demandée depuis la page")
    ap.add_argument("--fixture", help="avec --action snap : id du match")
    args = ap.parse_args()
    if args.data:
        globals()["DATA"] = args.data.resolve()
    cfg = load_config()
    if args.demo:
        source, db = DemoSource(), DATA / "demo.db"
        db.unlink(missing_ok=True)  # données simulées : repartir de zéro à chaque lancement
        cfg = dict(cfg, tournaments=[t[0] for t in DemoSource.LEAGUES])
        globals()["save_config"] = lambda c: None  # ne pas écrire les championnats fictifs
    else:
        key = get_api_key()
        if not key:
            raise SystemExit("Clé OddsPapi introuvable. Stocke-la avec :\n"
                             "  secret-tool store --label='OddsPapi' service oddspapi\n"
                             "ou exporte ODDSPAPI_KEY. Pour tester sans clé : python3 server.py --demo")
        source, db = OddsPapi(key), DATA / "oddspapi.db"
        if args.once:
            cfg["desktop_notify"] = False
    w = Watcher(cfg, source, db, args.demo)
    if args.once:
        return run_once(w, args)
    threading.Thread(target=w.run, daemon=True).start()
    port = args.port or cfg.get("port", 8765)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(w))
    srv.daemon_threads = True
    print(f"odds-watch {'(démo) ' if args.demo else ''}→ http://127.0.0.1:{port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def run_once(w, args):
    """Un passage (GitHub Actions) : action éventuelle, calendrier et relevés dus, alertes, export statique."""
    now = time.time()
    if args.action == "refresh":
        w.want_sched = True
    elif args.action == "snapall":
        w.force_all = True
    elif args.action == "snap" and args.fixture:
        with w.lock:
            row = w.db.execute("SELECT start FROM fixtures WHERE id=?", (args.fixture,)).fetchone()
        if row and row[0] and row[0] > now:  # pas de direct avec l'offre gratuite
            w.manual.add(args.fixture)
    try:
        if args.action == "tournaments":
            w.source.tournaments(refresh=True)
        w.cycle()
    except Exception as e:  # noqa: BLE001
        w.status["error"] = str(e)
        print("erreur :", e)
    w.status["polling"] = False
    w.budget()
    w.prune()
    w.export(args.once)
    s = w.status
    print(f"requêtes {s['used']}/{s['limit']} · aujourd'hui {s['today']}/{s['allow']} · prochain relevé "
          f"{iso(s['next_poll']) if s['next_poll'] else '—'}")


if __name__ == "__main__":
    main()
