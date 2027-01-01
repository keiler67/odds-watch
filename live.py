#!/usr/bin/env python3
"""Détection en direct (API-Football, offre gratuite 100 appels/jour) : cote Over qui baisse alors que le match
avance sans but.

À chaque passage (toutes les 15 min dans la boucle GitHub) :
  1. un appel /odds/live : cotes en direct de tous les matchs en cours, avec minute et score ;
  2. (une fois par jour) un appel /fixtures?date=… pour les noms d'équipes et de championnats ;
  3. pour chaque match, comparaison avec le relevé précédent : même score, minute qui avance, mais cote Over
     de la même ligne qui baisse (normalement elle monte quand le temps passe sans but), ou ligne principale
     qui monte sans but ;
  4. alertes ntfy + export JSON pour la page.

Garde-fous quota : au moins `live_min_gap_min` minutes entre deux relevés et arrêt quand il reste moins de
`live_reserve` appels dans la journée (en-tête x-ratelimit-requests-remaining).

Usage : python3 live.py --out page/data --state state-repo/state   (clé : $APIFOOTBALL_KEY ou trousseau)
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://v3.football.api-sports.io"
DEFAULTS = {
    "live_min_gap_min": 12,     # minutes minimales entre deux relevés /odds/live
    "live_reserve": 3,          # appels gardés en réserve chaque jour
    "live_drop_pct": 8,         # alerte : Over de la même ligne en baisse d'au moins ce %…
    "live_min_elapsed": 15,     # …à partir de cette minute de jeu
    "live_min_step_min": 5,     # …la minute de jeu doit avoir avancé d'au moins ça entre deux relevés
    "live_max_over": 6,         # pas d'alerte si la cote Over dépasse ça
    "live_realert_pts": 5,      # nouvelle alerte sur la même ligne si la baisse s'aggrave de ce nombre de points
}
ALERT_DAYS = 3


def get_key():
    k = os.environ.get("APIFOOTBALL_KEY", "").strip()
    if k:
        return k
    try:
        return subprocess.run(["secret-tool", "lookup", "service", "api-football"], capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


class Api:
    def __init__(self, key):
        self.key, self.remaining, self.calls = key, None, 0

    def get(self, path):
        req = urllib.request.Request(API + path, headers={"x-apisports-key": self.key})
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                rem = r.headers.get("x-ratelimit-requests-remaining")
                if rem is not None and rem.lstrip("-").isdigit():
                    self.remaining = int(rem)
                d = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise OSError(f"HTTP {e.code} {e.read()[:200]!r}") from None
        if d.get("errors"):
            raise OSError(f"erreur API : {d['errors']}")
        return d


def ou_lines(odds):
    """{ligne: {"over": x, "under": y, "main": bool, "susp": bool}} pour le marché « Over/Under Line »."""
    out = {}
    for b in odds or []:
        if b.get("name") != "Over/Under Line":
            continue
        for v in b.get("values") or []:
            try:
                line, odd = str(float(v.get("handicap"))), float(v.get("odd"))
            except (TypeError, ValueError):
                continue
            e = out.setdefault(line, {"main": False, "susp": False})
            e[(v.get("value") or "").lower()] = odd
            e["main"] = e["main"] or bool(v.get("main"))
            e["susp"] = e["susp"] or bool(v.get("suspended"))
    return {k: v for k, v in out.items() if "over" in v and "under" in v}


def main_line(lines):
    m = [k for k, v in lines.items() if v["main"]]
    if m:
        return m[0]
    # sinon la ligne la plus équilibrée
    return min(lines, key=lambda k: abs(lines[k]["over"] - lines[k]["under"])) if lines else None


def fmt_line(l):
    return l[:-2] if l.endswith(".0") else l


def notify(title, text, click):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    url = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/") + "/" + topic
    head = {"Title": title.encode("utf-8"), "Tags": "rotating_light", "Priority": "high"}
    if click:
        head["Click"] = click
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=text.encode("utf-8"), headers=head), timeout=15)
        return True
    except (urllib.error.URLError, OSError):
        return False


def refresh_names(api, st, now):
    """Noms d'équipes / championnats du jour (1 appel par jour UTC, gardés 2 jours)."""
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    names = st.setdefault("names", {})
    if st.get("names_day") == day:
        return
    d = api.get(f"/fixtures?date={day}")
    for f in d.get("response") or []:
        names[str(f["fixture"]["id"])] = {
            "home": f["teams"]["home"]["name"], "away": f["teams"]["away"]["name"],
            "league": f"{f['league'].get('country') or ''} - {f['league'].get('name') or ''}".strip(" -"),
            "ko": f["fixture"].get("timestamp"), "day": day}
    st["names_day"] = day
    keep = {day, time.strftime("%Y-%m-%d", time.gmtime(now - 86400))}
    st["names"] = {k: v for k, v in names.items() if v.get("day") in keep}


def analyse(prev, cur, c):
    """Signal entre deux relevés d'un même match, ou None."""
    if not prev or cur["score"] != prev["score"]:
        return None
    step = cur["elapsed"] - prev["elapsed"]
    if step < c["live_min_step_min"] or cur["elapsed"] < c["live_min_elapsed"]:
        return None
    pl, cl = prev["lines"], cur["lines"]
    # 1. même ligne (la ligne principale du relevé précédent si elle est encore proposée)
    line = prev["main"] if prev["main"] in cl else None
    if line and not cl[line]["susp"] and not pl[line]["susp"]:
        a, b = pl[line]["over"], cl[line]["over"]
        drop = (b / a - 1) * 100
        if drop <= -c["live_drop_pct"] and b <= c["live_max_over"]:
            return {"kind": "over_drop", "line": line, "from": a, "to": b, "pct": round(drop, 1), "step": step}
    # 2. ligne principale qui monte sans but
    if prev["main"] and cur["main"] and float(cur["main"]) > float(prev["main"]):
        o = cl[cur["main"]]["over"]
        if o <= c["live_max_over"]:
            return {"kind": "line_up", "line": cur["main"], "from_line": prev["main"], "to": o, "step": step,
                    "pct": None}
    return None


def run(cfg, state_dir, out_dir, force=False):
    c = {**DEFAULTS, **{k: v for k, v in cfg.items() if k.startswith("live_")}}
    now = time.time()
    state_path = state_dir / "live.json"
    st = json.loads(state_path.read_text()) if state_path.exists() else {}
    st.setdefault("matches", {})
    st.setdefault("alerts", [])
    st.setdefault("sent", {})
    info = {"skipped": None, "error": None}

    key = get_key()
    if not key:
        info["skipped"] = "pas de clé API-Football"
    elif not force and now - st.get("last_call", 0) < c["live_min_gap_min"] * 60:
        info["skipped"] = "relevé trop rapproché du précédent (quota)"
    elif st.get("remaining") is not None and st.get("remaining_day") == time.strftime("%Y-%m-%d", time.gmtime(now)) \
            and st["remaining"] <= c["live_reserve"]:
        info["skipped"] = "quota du jour presque épuisé"

    new_alerts = []
    if not info["skipped"]:
        api = Api(key)
        try:
            refresh_names(api, st, now)
            d = api.get("/odds/live")
            st["last_call"] = now
            seen = set()
            for it in d.get("response") or []:
                fx = it.get("fixture") or {}
                fid = str(fx.get("id"))
                stt = it.get("status") or {}
                if stt.get("finished"):
                    continue
                lines = ou_lines(it.get("odds"))
                teams = it.get("teams") or {}
                cur = {"ts": now, "elapsed": (fx.get("status") or {}).get("elapsed") or 0,
                       "period": (fx.get("status") or {}).get("long"),
                       "score": f"{(teams.get('home') or {}).get('goals', 0)}-{(teams.get('away') or {}).get('goals', 0)}",
                       "lines": lines, "main": main_line(lines),
                       "blocked": bool(stt.get("blocked") or stt.get("stopped"))}
                seen.add(fid)
                m = st["matches"].setdefault(fid, {"samples": []})
                prev = m["samples"][-1] if m["samples"] else None
                sig = None if cur["blocked"] else analyse(prev, cur, c)
                cur["signal"] = sig
                m["samples"] = (m["samples"] + [cur])[-12:]
                m["seen"] = now
                if not sig:
                    continue
                key_ = f"{fid}:{sig['kind']}:{sig['line']}"
                score = -(sig["pct"] or 0) if sig["kind"] == "over_drop" else float(sig["line"])
                last = st["sent"].get(key_)
                if last is not None and score < last + (c["live_realert_pts"] if sig["kind"] == "over_drop" else 0.5):
                    continue
                st["sent"][key_] = score
                n = st.get("names", {}).get(fid, {})
                match = f"{n.get('home', '?')} – {n.get('away', '?')}" if n else f"match {fid}"
                if sig["kind"] == "over_drop":
                    title = f"Over {fmt_line(sig['line'])} en baisse {sig['pct']:+.1f} % · {match}"
                    text = (f"{cur['elapsed']}' · score {cur['score']} inchangé\n"
                            f"Over {fmt_line(sig['line'])} : {sig['from']:.2f} → {sig['to']:.2f} en {sig['step']} min de jeu\n"
                            f"{n.get('league', '')}")
                else:
                    title = f"Ligne qui monte sans but ({fmt_line(sig['from_line'])} → {fmt_line(sig['line'])}) · {match}"
                    text = (f"{cur['elapsed']}' · score {cur['score']} inchangé\n"
                            f"Over {fmt_line(sig['line'])} à {sig['to']:.2f}\n{n.get('league', '')}")
                a = {"ts": now, "id": fid, "kind": sig["kind"], "title": title, "text": text,
                     "elapsed": cur["elapsed"], "score": cur["score"]}
                if not cfg.get("live_no_notify"):
                    a["sent"] = notify(title, text, os.environ.get("SITE_URL"))
                new_alerts.append(a)
            # matchs plus vus depuis 3 h : oubliés
            st["matches"] = {k: v for k, v in st["matches"].items() if v.get("seen", 0) > now - 3 * 3600}
            st["sent"] = {k: v for k, v in st["sent"].items() if k.split(":")[0] in st["matches"]}
        except (OSError, ValueError, KeyError) as e:
            info["error"] = str(e)[:300]
        if api.remaining is not None:
            st["remaining"] = api.remaining
            st["remaining_day"] = time.strftime("%Y-%m-%d", time.gmtime(now))
        info["calls"] = api.calls

    st["alerts"] = [a for a in st["alerts"] + new_alerts if a["ts"] > now - ALERT_DAYS * 86400][-300:]
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(st, ensure_ascii=False))

    rows = []
    for fid, m in st["matches"].items():
        s = m["samples"][-1]
        if s["ts"] < st.get("last_call", 0) - 60:  # plus dans le dernier relevé : terminé
            continue
        n = st.get("names", {}).get(fid, {})
        prev = m["samples"][-2] if len(m["samples"]) > 1 else None
        ml = s["main"]
        row = {"id": fid, "home": n.get("home"), "away": n.get("away"), "league": n.get("league"),
               "elapsed": s["elapsed"], "period": s["period"], "score": s["score"], "line": ml,
               "over": s["lines"][ml]["over"] if ml else None, "under": s["lines"][ml]["under"] if ml else None,
               "susp": s["lines"][ml]["susp"] if ml else None, "signal": s.get("signal"),
               "prev": None}
        if prev and ml in prev["lines"]:
            row["prev"] = {"elapsed": prev["elapsed"], "score": prev["score"], "over": prev["lines"][ml]["over"]}
        rows.append(row)
    rows.sort(key=lambda r: (r["signal"] is None, r["league"] or "", -(r["elapsed"] or 0)))
    out = {"generatedAt": now, "lastCall": st.get("last_call"), "remaining": st.get("remaining"),
           "skipped": info["skipped"], "error": info["error"], "params": c, "matches": rows,
           "alerts": st["alerts"][::-1]}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "live.json").write_text(json.dumps(out, ensure_ascii=False))
    print(f"live : {len(rows)} matchs en direct, {len(new_alerts)} nouvelles alertes, "
          f"{info.get('calls', 0)} appels, reste {st.get('remaining')} aujourd'hui"
          + (f" · sauté : {info['skipped']}" if info["skipped"] else "")
          + (f" · erreur : {info['error']}" if info["error"] else ""))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=Path("data/page"))
    ap.add_argument("--state", type=Path, default=Path("data"))
    ap.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.json")
    ap.add_argument("--force", action="store_true", help="ignorer l'écart minimal entre deux relevés")
    args = ap.parse_args()
    cfg = json.loads(args.config.read_text()) if args.config.exists() else {}
    run(cfg, args.state, args.out, args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
