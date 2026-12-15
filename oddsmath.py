#!/usr/bin/env python3
"""Source Oddsmath (gratuite, sans quota) : drops 1xBet vs drops des autres bookmakers, matchs à moins de N h.

Un passage :
  1. listes « dropping odds » d'Oddsmath pour 1xBet et quelques autres bookmakers (drops des 6 dernières h)
     → matchs candidats dont le coup d'envoi est dans les N prochaines heures ;
  2. pour chaque candidat, cotes actuelles + historique de chaque bookmaker (1 appel par match) ;
  3. comparaison, issue par issue (1X2) :
       - drop 1xBet depuis l'ouverture vs drop médian des autres (écart = « retard » de 1xBet) ;
       - cote 1xBet vs cote juste du consensus des autres (médiane des probabilités sans marge) = edge ;
  4. alertes ntfy (value) + export JSON pour la page.

Usage : python3 oddsmath.py --out page/data --state state-repo/state
"""
import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://www.oddsmath.com"
UA = "Mozilla/5.0 (compatible; odds-watch/1.0; usage personnel)"
FOCUS = 32  # 1XBET chez Oddsmath
# listes de drops interrogées : 1xBet + bookmakers de référence (SBOBET, BetInAsia, Marathonbet, Betway, Dafabet, Bwin)
DROP_PROVIDERS = [32, 8, 87, 38, 16, 13, 20]
# même plateforme que 1xBet : exclus de la référence
FAMILY = ("1xbet", "betwinner", "megapari", "melbet", "22bet", "paripesa", "linebet", "helabet", "betandyou")
OUT = ("1", "X", "2")
LABEL = {"1": "Domicile", "X": "Nul", "2": "Extérieur"}
DEFAULTS = {
    "om_hours_ahead": 6,      # matchs dont le coup d'envoi est dans les N h
    "om_min_drop_pct": 3,     # candidats : au moins une issue a bougé de ce % dans une liste de drops
    "om_value_pct": 5,        # alerte value : cote 1xBet au-dessus de la cote juste des autres de ce %…
    "om_high_odds": 5,        # …mais au-dessus de cette cote 1xBet,
    "om_value_pct_high": 25,  # il faut au moins ce % (5 % sur une cote de 10 ne veut pas dire grand-chose)
    "om_gap_pct": 8,          # écart de drop 1xBet vs autres signalé à partir de ce %
    "om_min_books": 3,        # nombre minimal de bookmakers de référence (doublons de cotes fusionnés)
    "om_max_odds": 10,        # pas d'alerte au-dessus de cette cote
    "om_events_max": 60,      # appels « match » max par passage
    "om_pause_s": 0.6,        # pause entre deux appels (rester discret)
}


def now_ts():
    return time.time()


def parse_utc(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


class Client:
    def __init__(self, pause):
        self.pause, self.calls = pause, 0

    def get(self, path, **params):
        url = BASE + path + "?" + urllib.parse.urlencode(params)
        time.sleep(self.pause)
        self.calls += 1
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise OSError(f"HTTP {e.code} {e.read()[:160]!r}") from None

    def drops(self, provider, page=1):
        return self.get("/api/v1/dropping-odds.json/", sport_type="soccer", provider_id=provider, cat_id=0,
                        interval=360, sortBy=1, limit=100, page=page, language="en")

    def event(self, eid):
        # mêmes paramètres que la page Oddsmath (country_code = pays du serveur GitHub, comme le mettrait le site)
        return self.get("/api/v1/live-odds.json/", event_id=eid, cat_id=0, include_exchanges=1, language="en",
                        country_code=os.environ.get("OM_COUNTRY", "US"))


def is_family(name):
    n = name.lower().replace(" ", "")
    return any(f in n for f in FAMILY)


def odds_of(d):
    try:
        o = {k: float(d[k]) for k in OUT}
    except (KeyError, TypeError, ValueError):
        return None
    return o if all(v > 1 for v in o.values()) else None


def devig(o):
    inv = {k: 1 / v for k, v in o.items()}
    s = sum(inv.values())
    return {k: v / s for k, v in inv.items()}


def book_series(b):
    """Cotes actuelles et d'ouverture (plus ancienne entrée de l'historique) d'un bookmaker."""
    cur = odds_of(b.get("live") or {})
    hist = sorted((h for h in (b.get("history") or []) if odds_of(h)), key=lambda h: h.get("updated", ""))
    first = odds_of(hist[0]) if hist else None
    opened = hist[0].get("updated") if hist else None
    return cur, first or cur, opened, len(hist)


def analyse(ev, cfg):
    """Retourne la ligne du tableau pour un match, ou None si 1xBet absent / référence trop maigre."""
    books = ev.get("data") or {}
    x = next(((n, b) for n, b in books.items() if b.get("x-id") == FOCUS or n.upper() == "1XBET"), None)
    if not x or not x[1].get("active", True):
        return None
    x_cur, x_open, x_opened, x_n = book_series(x[1])
    if not x_cur:
        return None
    refs, seen = [], set()
    for name, b in books.items():
        if is_family(name) or not b.get("active", True):
            continue
        cur, first, _, _ = book_series(b)
        if not cur:
            continue
        key = tuple(round(cur[k], 2) for k in OUT)
        if key in seen:  # clones (même plateforme, cotes identiques) : comptés une fois
            continue
        seen.add(key)
        refs.append({"name": name, "cur": cur, "open": first})
    row = {"books": [r["name"] for r in refs], "n": len(refs), "x_hist": x_n, "x_opened": x_opened, "out": {}}
    if not refs:
        return row
    probs = {k: statistics.median(devig(r["cur"])[k] for r in refs) for k in OUT}
    s = sum(probs.values())
    for k in OUT:
        p = probs[k] / s
        x_drop = (x_cur[k] / x_open[k] - 1) * 100
        r_drop = statistics.median((r["cur"][k] / r["open"][k] - 1) * 100 for r in refs)
        row["out"][k] = {
            "x_open": x_open[k], "x_now": x_cur[k], "x_drop": round(x_drop, 1),
            "ref_drop": round(r_drop, 1), "gap": round(x_drop - r_drop, 1),
            "ref_best": max(r["cur"][k] for r in refs), "fair": round(1 / p, 3),
            "edge": round((x_cur[k] * p - 1) * 100, 1),
        }
    return row


def value_min(odds, c):
    """Edge minimal pour une alerte value, selon la cote 1xBet."""
    return c["om_value_pct_high"] if odds > c["om_high_odds"] else c["om_value_pct"]


def fmt_left(sec):
    h, m = divmod(int(max(sec, 0)) // 60, 60)
    return f"{h} h {m:02d}" if h else f"{m} min"


def notify(title, text, high, click):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    url = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/") + "/" + topic
    head = {"Title": title.encode("utf-8"), "Tags": "moneybag" if high else "chart_with_downwards_trend",
            "Priority": "high" if high else "default"}
    if click:
        head["Click"] = click
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=text.encode("utf-8"), headers=head), timeout=15)
        return True
    except (urllib.error.URLError, OSError):
        return False


def run(cfg, state_dir, out_dir, debug=False):
    c = {**DEFAULTS, **{k: v for k, v in cfg.items() if k.startswith("om_")}}
    cli = Client(c["om_pause_s"])
    now = now_ts()
    horizon = now + c["om_hours_ahead"] * 3600
    state_path = state_dir / "oddsmath.json"
    st = json.loads(state_path.read_text()) if state_path.exists() else {"sent": {}, "alerts": []}
    errors = []

    # 1. candidats
    cand = {}
    for prov in DROP_PROVIDERS:
        for page in (1, 2, 3):
            try:
                d = cli.drops(prov, page)
            except (urllib.error.URLError, OSError, ValueError) as e:
                errors.append(f"drops {prov} p{page}: {e}")
                break
            for r in (d.get("data") or {}).values():
                try:
                    t = parse_utc(r["time"])
                except (KeyError, ValueError):
                    continue
                if not (now < t <= horizon):
                    continue
                mx = max((abs(v) for v in (r.get("dropping%") or {}).values() if isinstance(v, (int, float))), default=0)
                eid = r["x-id"].split("-")[0]
                e = cand.setdefault(eid, {"id": eid, "time": t, "home": r["hometeam"], "away": r["awayteam"],
                                          "league": r["league"], "url": BASE + r["url"], "maxdrop": 0, "seen_in": []})
                e["maxdrop"] = max(e["maxdrop"], mx)
                e["seen_in"].append(prov)
            pager = d.get("pager") or {}
            if page >= (pager.get("pages_available") or 1):
                break
    picks = sorted((e for e in cand.values() if e["maxdrop"] >= c["om_min_drop_pct"]),
                   key=lambda e: -e["maxdrop"])[: c["om_events_max"]]
    if debug:
        print(f"candidats {len(cand)} · retenus {len(picks)} · appels listes {cli.calls}")

    # 2-3. analyse match par match
    rows = []
    for e in picks:
        try:
            ev = cli.event(e["id"])
        except (urllib.error.URLError, OSError, ValueError) as ex:
            errors.append(f"event {e['id']}: {ex}")
            continue
        if debug and not rows:
            x = next((b for n, b in (ev.get("data") or {}).items() if b.get("x-id") == FOCUS), None)
            if x:
                h = x.get("history") or []
                print("debug historique 1xBet :", len(h), "entrées ; premières/dernières dates :",
                      [z.get("updated") for z in h[:2]], [z.get("updated") for z in h[-2:]])
        a = analyse(ev, c)
        if a is None:
            continue
        rows.append({**e, **a})

    # 4. alertes
    new_alerts = []
    for r in rows:
        if r["n"] < c["om_min_books"]:
            continue
        for k, o in r["out"].items():
            if o["x_now"] > c["om_max_odds"]:
                continue
            kind = None
            if o["edge"] >= value_min(o["x_now"], c):
                kind = "value"
            elif o["gap"] <= -c["om_gap_pct"] and abs(o["ref_drop"]) < c["om_gap_pct"] / 2:
                kind = "move"  # 1xBet a chuté seul : info, pas de notification
            if not kind:
                continue
            key = f"{r['id']}:{k}:{kind}"
            score = o["edge"] if kind == "value" else -o["gap"]
            last = st["sent"].get(key)
            if last is not None and score < last + 2:  # déjà signalé (renvoyé si +2 points)
                continue
            st["sent"][key] = score
            match = f"{r['home']} – {r['away']}"
            if kind == "value":
                title = f"+{o['edge']:.1f} % 1xBet · {match}"
                text = (f"{LABEL[k]} @ {o['x_now']:.2f} (juste {o['fair']:.2f}, max autres {o['ref_best']:.2f})\n"
                        f"Drop autres {o['ref_drop']:+.1f} % · 1xBet {o['x_drop']:+.1f} %\n"
                        f"{r['league']} · dans {fmt_left(r['time'] - now)} · {r['n']} bookmakers")
            else:
                title = f"1xBet chute seul {o['x_drop']:+.1f} % · {match}"
                text = (f"{LABEL[k]} : {o['x_open']:.2f} → {o['x_now']:.2f}, autres {o['ref_drop']:+.1f} %\n"
                        f"{r['league']} · dans {fmt_left(r['time'] - now)}")
            a = {"ts": now, "kind": kind, "id": r["id"], "out": k, "title": title, "text": text,
                 "start": r["time"], "url": r["url"]}
            if kind == "value" and not cfg.get("om_no_notify"):
                a["sent"] = notify(title, text, True, os.environ.get("SITE_URL"))
            new_alerts.append(a)

    st["alerts"] = [a for a in st["alerts"] + new_alerts if a["ts"] > now - 3 * 86400][-300:]
    live = {r["id"] for r in rows} | {e for e in cand}
    st["sent"] = {k: v for k, v in st["sent"].items() if k.split(":")[0] in live}
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(st, ensure_ascii=False))

    rows.sort(key=lambda r: -max((o["edge"] for o in r["out"].values()), default=-99))
    out = {"generatedAt": now, "hours_ahead": c["om_hours_ahead"], "candidates": len(cand), "analysed": len(rows),
           "calls": cli.calls, "errors": errors[:10], "params": c, "matches": rows, "alerts": st["alerts"][::-1]}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "oddsmath.json").write_text(json.dumps(out, ensure_ascii=False))
    print(f"oddsmath : {len(cand)} candidats < {c['om_hours_ahead']} h, {len(rows)} analysés, "
          f"{len(new_alerts)} nouvelles alertes, {cli.calls} appels, {len(errors)} erreurs")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=Path("data/page"), help="dossier de sortie (oddsmath.json)")
    ap.add_argument("--state", type=Path, default=Path("data"), help="dossier d'état (alertes déjà envoyées)")
    ap.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.json")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    cfg = json.loads(args.config.read_text()) if args.config.exists() else {}
    out = run(cfg, args.state, args.out, args.debug)
    if args.debug:
        for r in out["matches"][:8]:
            best = max(r["out"].items(), key=lambda kv: kv[1]["edge"]) if r["out"] else None
            print(" ", datetime.fromtimestamp(r["time"], timezone.utc).strftime("%H:%M"), r["league"][:30], "|",
                  r["home"], "-", r["away"], "| n", r["n"], "|", best)
        for e in out["errors"]:
            print("  erreur", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
