#!/usr/bin/env python3
"""
Kickbase Wochenarchiv.

Haengt einmal pro Spieltag den Stand von Kader und Ligatabelle an zwei CSV-
Dateien im Daten-Repo an. Schreibt nur an, ueberschreibt nie.

Warum ein eigenes Skript und kein Chat: ein Chat kann nicht ins Repo
schreiben, und ein Memory-Eintrag laeuft ueber eine Saison in sein
Groessenlimit. Der Workflow macht es maschinell, der Montagschat liest
danach nur noch.

Warum die Punkte als Differenz: das Feld p in squad.json ist die
SAISONSUMME des Spielers, nicht die Punktzahl des letzten Spieltags. Nach
dem ersten Spieltag sind p und ap zufaellig gleich, ab dem zweiten laufen
sie auseinander. Die Spieltagspunkte ergeben sich deshalb aus der Differenz
zum letzten archivierten Stand. recent_form taugt dafuer nicht: dort stehen
je nach Spieler noch Spieltage der Vorsaison oder einer anderen Liga.

Erzeugt:
  data/history_players.csv  eine Zeile je Spieler und Spieltag
  data/history_league.csv   eine Zeile je Manager und Spieltag

Secrets: DATA_REPO, DATA_TOKEN
Optional: ARCHIVE_FORCE=1  (Zeitfenster ignorieren, fuer manuelle Laeufe)
          DRY_RUN=1        (nichts schreiben, nur zeigen)
"""

import base64
import csv
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

TZ = ZoneInfo("Europe/Berlin")
TIMEOUT = 30
MAX_DATA_AGE_HOURS = 8      # aelter heisst: der Dump laeuft nicht mehr
API = "https://api.github.com"

PLAYER_FIELDS = [
    "nr", "archived_at", "player_id", "player", "position", "team",
    "market_value", "season_points", "matchday_points",
    "matchday_points_per_mio", "prob", "status", "acquired",
    "purchase_price",
]
LEAGUE_FIELDS = [
    "nr", "archived_at", "rank", "manager", "season_points",
    "matchday_points", "team_value", "is_me", "budget",
]


# --------------------------------------------------------------------------
# GitHub
# --------------------------------------------------------------------------

def gh_read(repo, token, path):
    """Dateiinhalt als Text, oder None. Contents-API zuerst, dann raw.

    Die Contents-API ist immer aktuell, verweigert aber Dateien ueber 1 MB.
    raw.githubusercontent kann bis zu fuenf Minuten hinterherhinken, was hier
    egal ist, weil der Dump acht Stunden alt sein darf."""
    headers = {"Authorization": f"Bearer {token}",
               "Accept": "application/vnd.github.raw"}
    try:
        r = requests.get(f"{API}/repos/{repo}/contents/{path}",
                         headers=headers, timeout=TIMEOUT)
        if r.status_code == 200:
            return r.text
        if r.status_code == 404:
            return None
        print(f"  contents-API {path}: {r.status_code} {r.text[:120]}")
    except Exception as e:
        print(f"  contents-API {path} fehlgeschlagen: {e}")

    for branch in ("main", "master"):
        try:
            r = requests.get(
                f"https://raw.githubusercontent.com/{repo}/{branch}/{path}",
                timeout=60,
            )
            if r.status_code == 200:
                print(f"  {path} ueber raw/{branch} gelesen")
                return r.text
        except Exception as e:
            print(f"  raw/{branch} {path} fehlgeschlagen: {e}")
    return None


def gh_put(repo, token, path, content, message):
    headers = {"Authorization": f"Bearer {token}",
               "Accept": "application/vnd.github+json"}
    sha = None
    r = requests.get(f"{API}/repos/{repo}/contents/{path}",
                     headers=headers, timeout=TIMEOUT)
    if r.status_code == 200:
        sha = r.json().get("sha")

    body = {"message": message,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii")}
    if sha:
        body["sha"] = sha
    r = requests.put(f"{API}/repos/{repo}/contents/{path}",
                     headers=headers, json=body, timeout=90)
    if r.status_code in (200, 201):
        return True, None
    return False, f"{r.status_code} {r.text[:200]}"


# --------------------------------------------------------------------------
# CSV
# --------------------------------------------------------------------------

def parse_csv(text, fields):
    if not text or not text.strip():
        return []
    rows = list(csv.DictReader(io.StringIO(text)))
    return [r for r in rows if r.get("nr")]


def render_csv(fields, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in fields})
    return buf.getvalue()


def last_nr(rows):
    nums = [int(r["nr"]) for r in rows if str(r.get("nr", "")).isdigit()]
    return max(nums) if nums else 0


def snapshot(rows, nr, key, value_field):
    """Werte des Snapshots nr als dict key -> float."""
    out = {}
    for r in rows:
        if str(r.get("nr")) != str(nr):
            continue
        try:
            out[r[key]] = float(r[value_field])
        except (KeyError, TypeError, ValueError):
            pass
    return out


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    repo = os.environ.get("DATA_REPO")
    token = os.environ.get("DATA_TOKEN")
    force = os.environ.get("ARCHIVE_FORCE") == "1"
    dry = os.environ.get("DRY_RUN") == "1"
    if not (repo and token):
        sys.exit("DATA_REPO und DATA_TOKEN muessen gesetzt sein.")

    now_local = datetime.now(TZ)
    if not force:
        # Der Workflow feuert wegen der Zeitumstellung zweimal; nur die
        # Variante, die in Deutschland auf Montag 23 Uhr faellt, arbeitet.
        if now_local.weekday() != 0 or now_local.hour != 23:
            print(f"Ortszeit {now_local:%A %H:%M}, ausserhalb des Fensters "
                  f"(Montag 23 Uhr). Nichts zu tun.")
            return
    print(f"Ortszeit {now_local:%A, %d.%m.%Y %H:%M}")

    league = gh_read(repo, token, "data/league.json")
    squad = gh_read(repo, token, "data/squad.json")
    if not (league and squad):
        sys.exit("league.json oder squad.json nicht lesbar.")
    league = json.loads(league)
    squad = json.loads(squad)

    fetched = league.get("fetched_at")
    age_h = None
    try:
        age_h = (datetime.now(timezone.utc)
                 - datetime.fromisoformat(fetched)).total_seconds() / 3600
    except Exception:
        pass
    print(f"Datenstand: {fetched} ({age_h:.1f}h alt)" if age_h is not None
          else f"Datenstand: {fetched}")
    if age_h is not None and age_h > MAX_DATA_AGE_HOURS:
        sys.exit(f"Daten sind {age_h:.1f}h alt, Grenze ist {MAX_DATA_AGE_HOURS}h. "
                 "Der Dump laeuft offenbar nicht. Es wird nichts archiviert, "
                 "damit kein falscher Spieltag ins Archiv wandert.")

    players = squad.get("players") or []
    ranking = league.get("ranking") or []
    if not players or not ranking:
        sys.exit("Kader oder Tabelle leer, Abbruch.")

    hist_p = parse_csv(gh_read(repo, token, "data/history_players.csv"), PLAYER_FIELDS)
    hist_l = parse_csv(gh_read(repo, token, "data/history_league.csv"), LEAGUE_FIELDS)
    prev_nr = last_nr(hist_p)
    prev_pts = snapshot(hist_p, prev_nr, "player_id", "season_points")
    prev_mgr = snapshot(hist_l, last_nr(hist_l), "manager", "season_points")
    print(f"Bisher archiviert: {prev_nr} Spieltage, "
          f"{len(hist_p)} Spielerzeilen, {len(hist_l)} Managerzeilen")

    # Kein neuer Spieltag? Dann nicht anhaengen. Waehrend einer Laenderspiel-
    # pause aendert sich keine einzige Saisonpunktzahl, und ein Archiv mit
    # Leerzeilen waere schlimmer als eine Luecke.
    if prev_nr:
        changed = [p for p in players
                   if num(p.get("p")) is not None
                   and str(p.get("i")) in prev_pts
                   and abs(num(p["p"]) - prev_pts[str(p.get("i"))]) > 0.001]
        mgr_changed = any(
            num(u.get("sp")) is not None and u.get("n") in prev_mgr
            and abs(num(u["sp"]) - prev_mgr[u["n"]]) > 0.001
            for u in ranking
        )
        if not changed and not mgr_changed:
            print("Keine einzige Punktzahl hat sich seit dem letzten Archiv "
                  "geaendert. Es wurde kein Spieltag gespielt, nichts angehaengt.")
            return
        print(f"{len(changed)} Spieler mit veraenderter Punktzahl seit Spieltag {prev_nr}")

    nr = prev_nr + 1
    stamp = now_local.isoformat(timespec="seconds")
    first = prev_nr == 0

    new_p = []
    for p in players:
        pid = str(p.get("i"))
        season = num(p.get("p"))
        mv = num(p.get("mv"))
        md = None
        if season is not None:
            if pid in prev_pts:
                md = season - prev_pts[pid]
            elif first and num(p.get("ap")) is not None and abs(season - p["ap"]) < 0.001:
                # p == ap heisst: genau ein Spieltag gespielt, die Saisonsumme
                # IST der Spieltagswert. Kein Schaetzen, sondern ablesbar.
                md = season
        new_p.append({
            "nr": nr,
            "archived_at": stamp,
            "player_id": pid,
            "player": p.get("name") or p.get("n"),
            "position": p.get("position_text"),
            "team": p.get("team") or p.get("tn"),
            "market_value": int(mv) if mv is not None else "",
            "season_points": int(season) if season is not None else "",
            "matchday_points": int(md) if md is not None else "",
            "matchday_points_per_mio": (round(md / (mv / 1_000_000), 1)
                                        if md is not None and mv else ""),
            "prob": p.get("prob", ""),
            "status": p.get("status_text", ""),
            "acquired": p.get("acquired", ""),
            "purchase_price": int(p["purchase_price"])
            if num(p.get("purchase_price")) is not None else "",
        })

    my_place = (league.get("league") or {}).get("pl")
    budget = num((league.get("me") or {}).get("b"))
    new_l = []
    for u in sorted(ranking, key=lambda x: x.get("spl") or 99):
        sp = num(u.get("sp"))
        is_me = u.get("spl") == my_place
        md = (sp - prev_mgr[u["n"]]) if (sp is not None and u.get("n") in prev_mgr) else ""
        new_l.append({
            "nr": nr,
            "archived_at": stamp,
            "rank": u.get("spl"),
            "manager": u.get("n"),
            "season_points": int(sp) if sp is not None else "",
            "matchday_points": int(md) if md != "" else "",
            "team_value": int(u["tv"]) if num(u.get("tv")) is not None else "",
            "is_me": "ja" if is_me else "",
            "budget": int(budget) if (is_me and budget is not None) else "",
        })

    csv_p = render_csv(PLAYER_FIELDS, hist_p + new_p)
    csv_l = render_csv(LEAGUE_FIELDS, hist_l + new_l)

    print(f"\n=== SPIELTAG {nr} ===")
    me = next((r for r in new_l if r["is_me"]), None)
    if me:
        print(f"  Platz {me['rank']}, {me['season_points']} Punkte gesamt, "
              f"Spieltag {me['matchday_points'] or 'unbekannt'}, "
              f"Teamwert {me['team_value']}, Budget {me['budget']}")
    scored = [r for r in new_p if r["matchday_points_per_mio"] != ""]
    for r in sorted(scored, key=lambda x: -x["matchday_points_per_mio"])[:3]:
        print(f"  + {r['player']:22} {r['matchday_points']:>4} Pkt  "
              f"{r['matchday_points_per_mio']:>6} Pkt/Mio")
    for r in sorted(scored, key=lambda x: x["matchday_points_per_mio"])[:2]:
        print(f"  - {r['player']:22} {r['matchday_points']:>4} Pkt  "
              f"{r['matchday_points_per_mio']:>6} Pkt/Mio")
    if not scored:
        print("  Erster Lauf: Basiszeile gesetzt, Spieltagspunkte gibt es ab "
              "dem naechsten Montag als Differenz.")

    print(f"\n{len(new_p)} Spielerzeilen und {len(new_l)} Managerzeilen neu, "
          f"CSV jetzt {len(csv_p)} und {len(csv_l)} Zeichen")

    if dry:
        print("\nDRY_RUN, nichts geschrieben. Vorschau:")
        print(render_csv(PLAYER_FIELDS, new_p[:3]))
        print(render_csv(LEAGUE_FIELDS, new_l[:3]))
        return

    ok = True
    for path, content in (("data/history_players.csv", csv_p),
                          ("data/history_league.csv", csv_l)):
        good, err = gh_put(repo, token, path, content, f"Archiv Spieltag {nr}")
        print(f"  {'OK  ' if good else 'FAIL'} {path}" + (f" - {err}" if err else ""))
        ok = ok and good
    if not ok:
        sys.exit("Nicht alle Archivdateien geschrieben.")


if __name__ == "__main__":
    main()
