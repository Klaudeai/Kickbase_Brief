#!/usr/bin/env python3
"""
Kickbase Wochenarchiv.

Haengt einmal pro Spieltag den Stand von Kader, Ligatabelle und dem
GESAMTEN Spielerpool (rund 462 Spieler aller 18 Vereine) an zwei CSV-
Dateien im Daten-Repo an. Schreibt nur an, ueberschreibt nie.

Warum ein eigenes Skript und kein Chat: ein Chat kann nicht ins Repo
schreiben, und ein Memory-Eintrag laeuft ueber eine Saison in sein
Groessenlimit. Der Workflow macht es maschinell, der Montagschat liest
danach nur noch.

Warum die Punkte als Differenz: die Saisonsumme eines Spielers ist die
SAISONSUMME, nicht die Punktzahl des letzten Spieltags. Nach dem ersten
Spieltag sind Summe und Schnittwert zufaellig gleich, ab dem zweiten laufen
sie auseinander. Die Spieltagspunkte ergeben sich deshalb aus der Differenz
zum letzten archivierten Stand. recent_form/ap taugen dafuer nicht: dort
stehen je nach Spieler noch Werte der Vorsaison oder ein Punkteschnitt,
keine Saisonsumme.

Woher die Saisonpunkte kommen:
  - Fuer die eigenen 13 Kaderspieler direkt aus data/squad.json (Feld p).
    Kein Zusatzaufruf noetig, funktioniert auch wenn Kickbase gerade nicht
    erreichbar ist.
  - Fuer den Rest des Pools (data/players.json enthaelt nur Marktwert und
    einen Punkteschnitt, keine Saisonsumme) einzeln live bei Kickbase ueber
    /leagues/{lid}/players/{pid}. Dafuer wird einmal eingeloggt. Schlaegt
    der Login fehl, wird trotzdem archiviert, nur ohne Pool-Punkte fuer
    diese eine Woche - das Kader-Archiv haengt nie von Kickbase-Live ab.

Erzeugt:
  data/history_players.csv  eine Zeile je Spieler und Spieltag (ab Spieltag
                             3 der gesamte Pool, Spieltag 1+2 nur Kader,
                             weil die Pool-Daten von damals nicht
                             rueckwirkend geholt werden koennen)
  data/history_league.csv   eine Zeile je Manager und Spieltag

Secrets: DATA_REPO, DATA_TOKEN
          KICKBASE_EMAIL, KICKBASE_PASSWORD (fuer die Pool-Punkte; fehlen
          sie, wird trotzdem archiviert, nur ohne Pool-Punkte)
Optional: ARCHIVE_FORCE=1  (Zeitfenster ignorieren, fuer manuelle Laeufe)
          DRY_RUN=1        (nichts schreiben, nur zeigen)
          TEST_SKIP_CHANGE_CHECK=1  (Testlauf: Login+Pool-Abfrage wirklich
                             ausfuehren, auch ohne neuen Spieltag - nur
                             zusammen mit DRY_RUN=1 wirksam, sonst ignoriert)
          BACKFILL_NR=<nr>  (Einmalnachtrag: ergaenzt einen BEREITS
                             archivierten Spieltag um die fehlenden oder
                             leeren Pool-Spieler, mit live geholten,
                             aktuellen Saisonpunkten. Geht nur, wenn <nr>
                             der letzte archivierte Spieltag ist und sich
                             seither nachweislich nichts mehr geaendert
                             hat - sonst waeren die Punkte falsch und der
                             Nachtrag wird verweigert.)
"""

import base64
import csv
import io
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter

try:
    from urllib3.util.retry import Retry
except ImportError:  # very old urllib3
    from requests.packages.urllib3.util.retry import Retry

TZ = ZoneInfo("Europe/Berlin")
TIMEOUT = 30
MAX_DATA_AGE_HOURS = 8      # aelter heisst: der Dump laeuft nicht mehr
API = "https://api.github.com"
KB_BASE = "https://api.kickbase.com/v4"
KB_TIMEOUT = 25
POOL_CALL_DELAY = 0.25      # Pause zwischen den Pool-Aufrufen, aus Ruecksicht

PLAYER_FIELDS = [
    "nr", "archived_at", "player_id", "player", "position", "team",
    "market_value", "season_points", "matchday_points", "avg_matchday_points",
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
# Kickbase live (nur fuer die Pool-Punkte)
# --------------------------------------------------------------------------

def _build_retry():
    """Retry policy that survives Kickbase rate limits and GitHub hiccups.

    urllib3 renamed method_whitelist to allowed_methods in 1.26, and the
    runner image is not something we control, so both spellings are tried."""
    methods = frozenset(["GET", "POST", "PUT", "PATCH"])
    common = dict(
        total=4,
        connect=3,
        read=3,
        status=4,
        backoff_factor=1.5,                     # 0s, 1.5s, 3s, 6s
        status_forcelist=(429, 500, 502, 503, 504),
        raise_on_status=False,
        respect_retry_after_header=True,
    )
    try:
        return Retry(allowed_methods=methods, **common)
    except TypeError:
        return Retry(method_whitelist=methods, **common)


def _new_kb_session():
    s = requests.Session()
    adapter = HTTPAdapter(max_retries=_build_retry(), pool_maxsize=20)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


def kb_login(email, password, attempts=3):
    """Login bei Kickbase. Gibt bei Erfolg die eingeloggte Session zurueck,
    sonst None - kein sys.exit, denn ein gescheiterter Login soll das
    Kader-Archiv nicht mitreissen."""
    s = _new_kb_session()
    last = None
    for attempt in range(1, attempts + 1):
        try:
            r = s.post(
                f"{KB_BASE}/user/login",
                json={"em": email, "pass": password, "loy": False, "rep": {}},
                headers={"Content-Type": "application/json"},
                timeout=KB_TIMEOUT,
            )
        except Exception as e:
            last = f"Verbindungsfehler: {e}"
            print(f"  Login-Versuch {attempt}/{attempts} fehlgeschlagen: {last}")
            time.sleep(5 * attempt)
            continue

        if r.status_code == 200:
            token = (r.json() or {}).get("tkn") or (r.json() or {}).get("token")
            if token:
                s.headers.update({"Authorization": f"Bearer {token}"})
                return s
            last = "Kein Token in der Login-Antwort"
        else:
            last = f"status {r.status_code}: {r.text[:200]}"

        print(f"  Login-Versuch {attempt}/{attempts} fehlgeschlagen: {last}")
        if attempt < attempts:
            time.sleep(5 * attempt)

    print(f"  Login bei Kickbase endgueltig fehlgeschlagen: {last}")
    return None


def kb_fetch_pool_points(session, lid, player_ids):
    """Saisonpunkte (p) und Punkteschnitt (ap) je Spieler-ID, live geholt.

    Ein einzelner fehlgeschlagener Spieler killt den Rest nicht - die ID
    wird uebersprungen und faellt am Ende der Ausgabe auf."""
    points, failed = {}, []
    total = len(player_ids)
    debug_shown = False
    for idx, pid in enumerate(player_ids, 1):
        try:
            r = session.get(f"{KB_BASE}/leagues/{lid}/players/{pid}",
                            timeout=KB_TIMEOUT)
            if r.status_code == 200:
                d = r.json() or {}
                if not debug_shown:
                    print(f"  DEBUG rohe Antwort fuer Spieler {pid}: {json.dumps(d)[:1500]}")
                    debug_shown = True
                points[pid] = {"p": d.get("p"), "ap": d.get("ap")}
            else:
                failed.append(pid)
        except Exception:
            failed.append(pid)
        if idx % 50 == 0 or idx == total:
            print(f"  Pool-Punkte: {idx}/{total} geholt, {len(failed)} fehlgeschlagen")
        time.sleep(POOL_CALL_DELAY)
    return points, failed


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


def last_points_by_id(rows):
    """Letzte bekannte season_points je player_id, unabhaengig von nr -
    damit ein Spieler, der mal eine Woche aussetzt, seine Historie nicht
    verliert. Zusaetzlich die Anzahl bisheriger Archivzeilen je Spieler,
    fuer den Durchschnitt."""
    last, count = {}, {}
    for r in sorted(rows, key=lambda r: int(r["nr"]) if str(r.get("nr", "")).isdigit() else 0):
        pid = r.get("player_id")
        if not pid:
            continue
        try:
            sp = float(r["season_points"])
        except (KeyError, TypeError, ValueError):
            sp = None
        if sp is not None:
            last[pid] = sp
            count[pid] = count.get(pid, 0) + 1
    return last, count


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# --------------------------------------------------------------------------
# Einmalnachtrag fuer einen bereits archivierten Spieltag
# --------------------------------------------------------------------------

def backfill_pool(repo, token, league, squad_players, ranking, hist_p, hist_l,
                  target_nr, kb_email, kb_password, dry):
    """Ergaenzt einen BEREITS archivierten Spieltag um die fehlenden oder
    leeren Pool-Spieler, mit live geholten, aktuellen Saisonpunkten.

    Das geht nur korrekt, wenn target_nr der letzte archivierte Spieltag
    ist UND sich seither nachweislich nichts mehr geaendert hat - sonst
    waeren die JETZT geholten Punkte nicht mehr die von damals, sondern
    schon die eines spaeteren Spieltags. Beide Bedingungen werden geprueft,
    sonst wird der Nachtrag verweigert statt falsche Zahlen zu schreiben."""
    try:
        target_nr = int(target_nr)
    except ValueError:
        print(f"BACKFILL_NR={target_nr!r} ist keine Zahl, abgebrochen.")
        return

    last = last_nr(hist_p)
    if target_nr != last:
        print(f"BACKFILL_NR={target_nr} ist nicht der letzte archivierte "
              f"Spieltag ({last}). Ein Nachtrag ist nur fuer den letzten "
              "Spieltag sicher, sonst waeren die live geholten Punkte "
              "nicht mehr die von damals. Abgebrochen.")
        return

    target_pts = {r.get("player_id"): num(float(r["season_points"]))
                  for r in hist_p
                  if str(r.get("nr")) == str(target_nr) and r.get("season_points")}
    squad_unchanged = all(
        abs(num(p.get("p")) - target_pts[str(p.get("i"))]) < 0.001
        for p in squad_players
        if num(p.get("p")) is not None and str(p.get("i")) in target_pts
    )
    mgr_snapshot = snapshot(hist_l, target_nr, "manager", "season_points")
    mgr_unchanged = all(
        abs(num(u.get("sp")) - mgr_snapshot[u["n"]]) < 0.001
        for u in ranking
        if num(u.get("sp")) is not None and u.get("n") in mgr_snapshot
    )
    if not (squad_unchanged and mgr_unchanged):
        print(f"Seit Spieltag {target_nr} hat sich etwas geaendert (Kader "
              "oder Tabelle). Ein Nachtrag waere nicht mehr korrekt, "
              "abgebrochen.")
        return

    # Zeilen mit einer echten Punktzahl bleiben unangetastet. Zeilen OHNE
    # Punktzahl (z.B. von einem vorherigen Nachtrag, bei dem der Live-Abruf
    # nichts geliefert hat) gelten als nicht erledigt und werden ersetzt,
    # nicht verdoppelt.
    good_ids = {r.get("player_id") for r in hist_p
                if str(r.get("nr")) == str(target_nr) and r.get("season_points")}
    blank_row_count = sum(1 for r in hist_p
                          if str(r.get("nr")) == str(target_nr)
                          and r.get("player_id") not in good_ids)
    stamp = next((r.get("archived_at") for r in hist_p
                  if str(r.get("nr")) == str(target_nr)), None)
    if not stamp:
        print("Kein archived_at fuer diesen Spieltag gefunden, abgebrochen.")
        return

    players_raw = gh_read(repo, token, "data/players.json")
    if not players_raw:
        print("players.json nicht erreichbar, Nachtrag nicht moeglich.")
        return
    pool = json.loads(players_raw).get("players") or []
    pool_by_id = {str(p.get("i")): p for p in pool if p.get("i")}
    missing_ids = [pid for pid in pool_by_id if pid not in good_ids]
    if not missing_ids:
        print(f"Spieltag {target_nr} hat schon alle Pool-Spieler mit echten "
              "Punkten, nichts zu tun.")
        return
    if blank_row_count:
        print(f"  {blank_row_count} leere Zeilen von einem frueheren Versuch "
              "gefunden, werden ersetzt statt verdoppelt.")
        hist_p = [r for r in hist_p
                  if not (str(r.get("nr")) == str(target_nr)
                          and r.get("player_id") in missing_ids)]

    lid = str((league.get("league") or {}).get("i") or "")
    if not (lid and kb_email and kb_password):
        print("Liga-ID oder Kickbase-Zugangsdaten fehlen, Nachtrag nicht moeglich.")
        return

    print(f"Nachtrag Spieltag {target_nr}: {len(missing_ids)} fehlende "
          f"Pool-Spieler, Login bei Kickbase...")
    kb_session = kb_login(kb_email, kb_password)
    if not kb_session:
        print("Login fehlgeschlagen, Nachtrag abgebrochen.")
        return
    pool_points, pool_failed = kb_fetch_pool_points(kb_session, lid, missing_ids)

    # Fuer Differenz und Durchschnitt zaehlt nur, was VOR diesem Spieltag
    # schon archiviert war (bei Spieltag 2 also nur Spieltag 1, und da war
    # der Pool noch nicht drin - die meisten Nachtragszeilen sind also die
    # persoenliche erste Archivzeile des jeweiligen Spielers).
    prior_rows = [r for r in hist_p
                  if str(r.get("nr", "")).isdigit() and int(r["nr"]) < target_nr]
    prior_pts, prior_count = last_points_by_id(prior_rows)

    new_rows = []
    for pid in missing_ids:
        base = pool_by_id.get(pid) or {}
        live = pool_points.get(pid)
        season = num(live.get("p")) if live else None
        ap = num(live.get("ap")) if live else None
        mv = num(base.get("mv"))
        md = None
        if season is not None:
            if pid in prior_pts:
                md = season - prior_pts[pid]
            elif ap is not None and abs(season - ap) < 0.001:
                md = season
        cnt = prior_count.get(pid, 0) + (1 if season is not None else 0)
        avg = round(season / cnt, 1) if season is not None and cnt else ""
        new_rows.append({
            "nr": target_nr,
            "archived_at": stamp,
            "player_id": pid,
            "player": base.get("name") or base.get("n"),
            "position": base.get("position_text"),
            "team": base.get("team") or base.get("tn"),
            "market_value": int(mv) if mv is not None else "",
            "season_points": int(season) if season is not None else "",
            "matchday_points": int(md) if md is not None else "",
            "avg_matchday_points": avg,
            "matchday_points_per_mio": (round(md / (mv / 1_000_000), 1)
                                        if md is not None and mv else ""),
            "prob": base.get("prob", ""),
            "status": base.get("status_text", ""),
            "acquired": "",
            "purchase_price": "",
        })

    if pool_failed:
        print(f"  {len(pool_failed)} Spieler ohne Punkte (Abfrage "
              "fehlgeschlagen), Basisdaten trotzdem ergaenzt.")

    csv_p = render_csv(PLAYER_FIELDS, hist_p + new_rows)
    print(f"\n{len(new_rows)} Zeilen fuer Spieltag {target_nr} nachgetragen, "
          f"CSV jetzt {len(csv_p)} Zeichen")

    if dry:
        print("\nDRY_RUN, nichts geschrieben. Vorschau:")
        print(render_csv(PLAYER_FIELDS, new_rows[:5]))
        return

    good, err = gh_put(repo, token, "data/history_players.csv", csv_p,
                       f"Nachtrag Spieltag {target_nr}: Pool ergaenzt")
    print(f"  {'OK  ' if good else 'FAIL'} data/history_players.csv" +
          (f" - {err}" if err else ""))
    if not good:
        sys.exit("Nachtrag nicht geschrieben.")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    repo = os.environ.get("DATA_REPO")
    token = os.environ.get("DATA_TOKEN")
    kb_email = os.environ.get("KICKBASE_EMAIL")
    kb_password = os.environ.get("KICKBASE_PASSWORD")
    force = os.environ.get("ARCHIVE_FORCE") == "1"
    dry = os.environ.get("DRY_RUN") == "1"
    # Testlauf: fuehrt Login und Pool-Abfrage wirklich aus, auch wenn sich
    # noch nichts geaendert hat - fuer den Beweis, dass der Mechanismus
    # funktioniert, ohne auf den naechsten echten Spieltag zu warten. Nur
    # zusammen mit DRY_RUN wirksam, sonst koennte eine Phantomzeile (0
    # Punkte Differenz fuer alle) den naechsten echten Spieltag verfaelschen.
    skip_change_check = os.environ.get("TEST_SKIP_CHANGE_CHECK") == "1"
    if skip_change_check and not dry:
        print("TEST_SKIP_CHANGE_CHECK ignoriert: nur zusammen mit DRY_RUN=1 "
              "erlaubt, sonst koennte eine Phantomzeile ins Archiv wandern.")
        skip_change_check = False
    backfill_nr = os.environ.get("BACKFILL_NR")
    if not (repo and token):
        sys.exit("DATA_REPO und DATA_TOKEN muessen gesetzt sein.")

    now_local = datetime.now(TZ)
    if not force and not backfill_nr:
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

    squad_players = squad.get("players") or []
    ranking = league.get("ranking") or []
    if not squad_players or not ranking:
        sys.exit("Kader oder Tabelle leer, Abbruch.")

    hist_p = parse_csv(gh_read(repo, token, "data/history_players.csv"), PLAYER_FIELDS)
    hist_l = parse_csv(gh_read(repo, token, "data/history_league.csv"), LEAGUE_FIELDS)
    prev_nr = last_nr(hist_p)
    prev_pts_by_id, archived_count = last_points_by_id(hist_p)
    prev_mgr = snapshot(hist_l, last_nr(hist_l), "manager", "season_points")
    print(f"Bisher archiviert: {prev_nr} Spieltage, "
          f"{len(hist_p)} Spielerzeilen, {len(hist_l)} Managerzeilen")

    if backfill_nr:
        backfill_pool(repo, token, league, squad_players, ranking, hist_p, hist_l,
                      backfill_nr, kb_email, kb_password, dry)
        return

    # Kein neuer Spieltag? Dann nicht anhaengen, und schon gar nicht bei
    # Kickbase einloggen und 449 Spieler abfragen. Waehrend einer
    # Laenderspielpause aendert sich keine einzige Saisonpunktzahl, und ein
    # Archiv mit Leerzeilen waere schlimmer als eine Luecke. Die Pruefung
    # laeuft bewusst nur auf dem Kader (schon geladen, kostenlos).
    if prev_nr and not skip_change_check:
        squad_prev = {str(p.get("i")): prev_pts_by_id[str(p.get("i"))]
                      for p in squad_players if str(p.get("i")) in prev_pts_by_id}
        changed = [p for p in squad_players
                   if num(p.get("p")) is not None
                   and str(p.get("i")) in squad_prev
                   and abs(num(p["p"]) - squad_prev[str(p.get("i"))]) > 0.001]
        mgr_changed = any(
            num(u.get("sp")) is not None and u.get("n") in prev_mgr
            and abs(num(u["sp"]) - prev_mgr[u["n"]]) > 0.001
            for u in ranking
        )
        if not changed and not mgr_changed:
            print("Keine einzige Punktzahl hat sich seit dem letzten Archiv "
                  "geaendert. Es wurde kein Spieltag gespielt, nichts angehaengt.")
            return
        print(f"{len(changed)} Kaderspieler mit veraenderter Punktzahl seit Spieltag {prev_nr}")
    elif skip_change_check:
        print("TESTLAUF: Spieltag-Pruefung uebersprungen (kein echter Spieltag). "
              "Login und Pool-Abfrage laufen live, DRY_RUN verhindert das Schreiben.")

    nr = prev_nr + 1
    stamp = now_local.isoformat(timespec="seconds")

    # ---- Punktequelle je Spieler zusammenstellen ----
    # Kader: p direkt aus squad.json, kein Zusatzaufruf.
    squad_by_id = {str(p.get("i")): p for p in squad_players}
    pool_points = {}
    pool_failed = []

    players_raw = gh_read(repo, token, "data/players.json")
    pool = []
    if players_raw:
        try:
            pool = json.loads(players_raw).get("players") or []
        except Exception as e:
            print(f"  players.json nicht lesbar: {e}")
    else:
        print("  players.json nicht erreichbar, Archiv bleibt diese Woche kaderweit.")

    pool_ids_needed = [str(p.get("i")) for p in pool
                       if p.get("i") and str(p.get("i")) not in squad_by_id]

    lid = str((league.get("league") or {}).get("i") or "")
    if pool_ids_needed and lid and kb_email and kb_password:
        print(f"Logge bei Kickbase ein, um Saisonpunkte fuer "
              f"{len(pool_ids_needed)} Pool-Spieler zu holen...")
        kb_session = kb_login(kb_email, kb_password)
        if kb_session:
            pool_points, pool_failed = kb_fetch_pool_points(kb_session, lid, pool_ids_needed)
        else:
            print("  Kein Login moeglich, Pool bleibt diese Woche ohne Saisonpunkte.")
    elif pool_ids_needed:
        print("  KICKBASE_EMAIL/KICKBASE_PASSWORD fehlen oder keine Liga-ID, "
              "Pool bleibt diese Woche ohne Saisonpunkte.")

    def build_row(pid, base, is_squad):
        season = num(base.get("p"))
        ap = num(base.get("ap"))
        if not is_squad:
            live = pool_points.get(pid)
            if live:
                season = num(live.get("p"))
                ap = num(live.get("ap"))
        mv = num(base.get("mv"))
        md = None
        if season is not None:
            if pid in prev_pts_by_id:
                md = season - prev_pts_by_id[pid]
            elif pid not in archived_count and ap is not None and abs(season - ap) < 0.001:
                # p == ap heisst: genau ein Spieltag gespielt (fuer diesen
                # Spieler die allererste Archivzeile), die Saisonsumme IST
                # der Spieltagswert. Kein Schaetzen, sondern ablesbar.
                md = season
        cnt = archived_count.get(pid, 0) + (1 if season is not None else 0)
        avg = round(season / cnt, 1) if season is not None and cnt else ""
        sq = squad_by_id.get(pid)
        return {
            "nr": nr,
            "archived_at": stamp,
            "player_id": pid,
            "player": base.get("name") or base.get("n"),
            "position": base.get("position_text"),
            "team": base.get("team") or base.get("tn"),
            "market_value": int(mv) if mv is not None else "",
            "season_points": int(season) if season is not None else "",
            "matchday_points": int(md) if md is not None else "",
            "avg_matchday_points": avg,
            "matchday_points_per_mio": (round(md / (mv / 1_000_000), 1)
                                        if md is not None and mv else ""),
            "prob": base.get("prob", ""),
            "status": base.get("status_text", ""),
            "acquired": (sq or {}).get("acquired", ""),
            "purchase_price": int(sq["purchase_price"])
            if sq and num(sq.get("purchase_price")) is not None else "",
        }

    new_p = []
    seen_ids = set()
    for p in squad_players:
        pid = str(p.get("i"))
        seen_ids.add(pid)
        new_p.append(build_row(pid, p, is_squad=True))
    for p in pool:
        pid = str(p.get("i") or "")
        if not pid or pid in seen_ids:
            continue
        seen_ids.add(pid)
        new_p.append(build_row(pid, p, is_squad=False))

    if pool_failed:
        print(f"  {len(pool_failed)} Pool-Spieler ohne Saisonpunkte diese Woche "
              f"(einzelne Abfrage fehlgeschlagen), Basisdaten trotzdem archiviert.")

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

    print(f"\n{len(new_p)} Spielerzeilen ({len(squad_players)} Kader, "
          f"{len(new_p) - len(squad_players)} Pool) und {len(new_l)} "
          f"Managerzeilen neu, CSV jetzt {len(csv_p)} und {len(csv_l)} Zeichen")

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
