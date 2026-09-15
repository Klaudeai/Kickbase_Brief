#!/usr/bin/env python3
"""
Kickbase Wochenarchiv.

Haengt einmal pro Spieltag den Stand von Kader, Ligatabelle und dem
GESAMTEN Spielerpool (rund 462 Spieler aller 18 Vereine) an drei... nein,
an zwei CSV-Dateien im Daten-Repo an. Schreibt nur an, ueberschreibt nie.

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
                             rueckwirkend geholt werden koennen). Enthaelt
                             seit dem 08.09. auch season_seconds/
                             matchday_seconds (Einsatzsekunden, fuer eine
                             spaetere Punkte-pro-Minute-Auswertung) - Quelle
                             ist "sec", genauso wie die Punkte per Differenz
                             zur letzten archivierten Summe, siehe unten bei
                             BACKFILL_ALL fuer Spieltag 1+2.
  data/history_league.csv   eine Zeile je Manager und Spieltag

Vorlaeufig vs. final: der normale Lauf (Montag 23:15) schreibt eine
ENDGUELTIGE Zeile je Spieltag (Spalte "final" = "ja"). Zusaetzlich gibt es
PROVISIONAL-Laeufe direkt nach dem mutmasslichen Abpfiff eines Spieltags
(mehrere Zeitfenster uebers Wochenende, siehe kickbase-archiv.yml), die
denselben Spieltag mit "final" = "vorlaeufig" schreiben, sobald sich die
Kaderpunkte gegenueber dem letzten ENDGUELTIGEN Stand veraendert haben -
noch nicht Kickbases endgueltig abgerechnete Zahlen, aber schon nutzbar,
statt bis Montagabend zu warten. Ein weiterer PROVISIONAL-Lauf (z.B. wenn
am selben Spieltag spaeter noch ein Spiel folgt) ERSETZT die vorlaeufige
Zeile, statt eine zweite anzuhaengen. Der Montag-Lauf ersetzt sie am Ende
durch die endgueltige Version. Eine fehlende oder leere "final"-Zelle (alle
Zeilen von vor dieser Erweiterung) zaehlt als endgueltig.

Secrets: DATA_REPO, DATA_TOKEN
          KICKBASE_EMAIL, KICKBASE_PASSWORD (fuer die Pool-Punkte; fehlen
          sie, wird trotzdem archiviert, nur ohne Pool-Punkte)
Optional: ARCHIVE_FORCE=1  (Zeitfenster ignorieren, fuer manuelle Laeufe)
          PROVISIONAL=1    (vorlaeufiger Lauf statt des endgueltigen
                             Montagslaufs, siehe oben. Nutzt ein breiteres
                             Zeitfenster (Fr 18 Uhr bis Di 4 Uhr), tut aber
                             trotzdem nichts, wenn sich noch keine
                             Punktzahl veraendert hat - siehe
                             skip_change_check unten, der Mechanismus ist
                             derselbe.)
          DRY_RUN=1        (nichts schreiben, nur zeigen)
          TEST_SKIP_CHANGE_CHECK=1  (Testlauf: Login+Pool-Abfrage wirklich
                             ausfuehren, auch ohne neuen Spieltag - nur
                             zusammen mit DRY_RUN=1 wirksam, sonst ignoriert)
          BACKFILL_ALL=1    (Einmalnachtrag: ergaenzt ALLE bisherigen
                             Spieltage fuer den kompletten Pool, mit den
                             EXAKTEN Punkten je Spieltag aus Kickbases
                             eigener Punktehistorie (Feld "ph" im
                             Detailaufruf) - keine Differenz, keine
                             Naeherung, auch Spieltag 1 ist damit
                             rekonstruierbar. Laesst bereits vorhandene
                             echte Werte in Ruhe, ersetzt nur leere oder
                             fehlende Zellen. Geht nur, wenn sich seit dem
                             letzten Archiv nachweislich nichts mehr
                             geaendert hat - sonst wird verweigert.

                             Ergaenzt dabei auch die Einsatzsekunden fuer
                             Spieltag 1+2, wo noch leer - per Hybrid: wer
                             einen der beiden Spieltage komplett verpasst
                             hat (aus "hp" in "ph" ablesbar), bekommt die
                             exakte 100/0-Aufteilung, wer beide gespielt
                             hat 50/50 als akzeptierte Naeherung, weil
                             Kickbase "sec" nur als Gesamtsumme herausgibt,
                             nicht pro Spieltag. Ab Spieltag 3 ist es ueber
                             den normalen Wochenlauf wieder exakt.)
          FIX_PH_ORDER=1    (Einmalkorrektur: der erste BACKFILL_ALL-Lauf
                             hat "ph" in der falschen Reihenfolge gelesen
                             und dadurch Spieltag 1 und 2 vertauscht -
                             behoben, aber die schon geschriebenen Zeilen
                             muessen einmalig repariert werden. Reine
                             Rechenkorrektur aus den schon archivierten
                             Zahlen, kein neuer Kickbase-Aufruf. Idempotent,
                             ein zweiter Lauf erkennt selbst, dass schon
                             korrigiert wurde, und tut nichts.)

          Mit TEST_SKIP_CHANGE_CHECK=1 + DRY_RUN=1 (die "Testlauf"-Checkbox
          im Workflow) gibt der allererste abgefragte Pool-Spieler zusaetzlich
          seine komplette Rohantwort aus - fuer die Diagnose neuer Felder,
          ohne extra Option und ohne den ganzen Pool ein zweites Mal
          anzufassen.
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
    "matchday_points_per_mio", "season_seconds", "matchday_seconds",
    "prob", "status", "acquired", "purchase_price", "owner", "final",
]
LEAGUE_FIELDS = [
    "nr", "archived_at", "rank", "manager", "season_points",
    "matchday_points", "team_value", "is_me", "budget", "final",
]

# "final" ist "ja" fuer eine endgueltige Zeile (der normale Montag-23-Uhr-Lauf,
# ebenso jede Zeile von vor dieser Erweiterung - eine fehlende oder leere
# Zelle zaehlt bewusst als final, das haelt bestehende Archive kompatibel),
# und "vorlaeufig" fuer eine Zeile aus einem PROVISIONAL-Lauf direkt nach
# Abpfiff, die beim naechsten Lauf fuer denselben Spieltag noch ersetzt
# werden kann. Siehe merge_matchday_rows() weiter unten.
FINAL_MARK, PROVISIONAL_MARK = "ja", "vorlaeufig"


def is_provisional(row):
    return row.get("final") == PROVISIONAL_MARK


def only_final(rows):
    """Zeilen, die als Basis fuer den naechsten Spieltagsvergleich zaehlen -
    alles ausser einer noch offenen vorlaeufigen Zeile fuer den aktuell
    laufenden Spieltag."""
    return [r for r in rows if not is_provisional(r)]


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
    """Saisonpunkte, Punkteschnitt und Spieltag-Punktehistorie je Spieler-ID,
    live geholt.

    Der Detail-Endpunkt nennt die Saisonsumme "tp", nicht "p" wie die
    Kader-/Marktliste (per Debug-Ausgabe am 08.09. verifiziert, "p" ist bei
    diesem Endpunkt schlicht nicht vorhanden). Zusaetzlich liefert er "ph":
    eine Liste mit einem Eintrag pro bisherigem Spieltag dieser Saison,
    {"hp": true, "p": <Punkte>} wenn gespielt, sonst {"hp": false} - das
    sind die ECHTEN Punkte pro einzelnem Spieltag, kein Naeherungswert.

    Ein einzelner fehlgeschlagener Spieler killt den Rest nicht - die ID
    wird uebersprungen und faellt am Ende der Ausgabe auf.

    Mit TEST_SKIP_CHANGE_CHECK=1 gibt der allererste Spieler zusaetzlich
    seine komplette Rohantwort aus - fuer die Diagnose neuer Felder (z.B.
    "sec" fuer Einsatzsekunden), ohne den Pool zweimal anzufassen."""
    debug_first = os.environ.get("TEST_SKIP_CHANGE_CHECK") == "1"
    points, failed = {}, []
    total = len(player_ids)
    for idx, pid in enumerate(player_ids, 1):
        try:
            r = session.get(f"{KB_BASE}/leagues/{lid}/players/{pid}",
                            timeout=KB_TIMEOUT)
            if idx == 1 and debug_first:
                print(f"DEBUG erster Pool-Spieler (id={pid}) status={r.status_code}")
                print(f"DEBUG raw: {r.text}")
            if r.status_code == 200:
                d = r.json() or {}
                season = d.get("tp")
                if season is None:
                    season = d.get("p")
                points[pid] = {"p": season, "ap": d.get("ap"), "ph": d.get("ph") or [],
                               "sec": d.get("sec")}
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


def last_seconds_by_id(rows):
    """Letzte bekannte season_seconds je player_id, unabhaengig von nr -
    dasselbe Prinzip wie last_points_by_id, nur fuer die Einsatzsekunden."""
    last = {}
    for r in sorted(rows, key=lambda r: int(r["nr"]) if str(r.get("nr", "")).isdigit() else 0):
        pid = r.get("player_id")
        if not pid:
            continue
        try:
            sec = float(r["season_seconds"])
        except (KeyError, TypeError, ValueError):
            sec = None
        if sec is not None:
            last[pid] = sec
    return last


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# --------------------------------------------------------------------------
# Einmalnachtrag: exakte Punkte je Spieltag ueber die Live-Punktehistorie
# --------------------------------------------------------------------------

def _seconds_split(ph, sec_total):
    """Teilt die Gesamt-Einsatzsekunden (aus "sec", die ausserhalb von "ph"
    steht und nur als Summe existiert) auf Spieltag 1 und 2 auf, anhand der
    "hp"-Flags in ph (chronologisch, Index 0 = Spieltag 1, siehe Kommentar
    bei backfill_all_matchdays):
      - genau ein Spieltag gespielt: alle Sekunden auf diesen Spieltag, der
        andere bekommt 0 - das ist exakt, kein Naeherungswert.
      - beide Spieltage gespielt: 50/50 aufgeteilt, weil Kickbase die
        Sekunden nicht einzeln pro Spieltag herausgibt, nur als Summe. Auf
        Wunsch akzeptierte Naeherung, ab Spieltag 3 ist es wieder exakt.
      - keiner der beiden Spieltage gespielt: 0/0.
    Gibt (sekunden_spieltag1, sekunden_spieltag2) zurueck."""
    hp1 = bool(ph[0].get("hp")) if len(ph) > 0 else False
    hp2 = bool(ph[1].get("hp")) if len(ph) > 1 else False
    sec_total = int(sec_total or 0)
    if hp1 and hp2:
        md1 = sec_total // 2
        return md1, sec_total - md1
    if hp1 and not hp2:
        return sec_total, 0
    if hp2 and not hp1:
        return 0, sec_total
    return 0, 0


def backfill_all_matchdays(repo, token, league, squad_players, hist_p,
                           kb_email, kb_password, dry):
    """Traegt fuer ALLE bisherigen Spieltage und den KOMPLETTEN Pool (Kader
    + alle 462 Spieler) die echten Punkte nach, ueber das Feld "ph" aus dem
    Live-Detailaufruf (Liste mit einem Eintrag pro Spieltag dieser Saison,
    {"hp": true, "p": <Punkte>} wenn gespielt). Das ist keine Differenz und
    keine Naeherung, sondern der exakte, von Kickbase selbst gefuehrte Wert
    fuer jeden einzelnen Spieltag - deshalb kann damit auch Spieltag 1
    nachtraeglich vollstaendig ergaenzt werden, nicht nur der letzte.

    Zeilen mit einer bereits vorhandenen echten Punktzahl werden nicht
    angefasst. Nur fehlende oder leere Zellen (nie gespielter Pool, oder
    ein vorheriger Versuch ohne Ergebnis) werden ergaenzt bzw. ersetzt.

    Ergaenzt ausserdem, wo noch leer, die Einsatzsekunden (season_seconds/
    matchday_seconds) fuer Spieltag 1+2 - per Hybrid: wer einen der beiden
    Spieltage komplett verpasst hat, bekommt die exakte Aufteilung (100/0),
    wer beide gespielt hat, 50/50 als akzeptierte Naeherung (Kickbase gibt
    "sec" nur als Gesamtsumme heraus, nicht pro Spieltag). Ab Spieltag 3
    laeuft das ganz normal ueber main() und ist wieder exakt (Differenz aus
    der laufenden Summe).

    Sicherheitscheck: nur sinnvoll, wenn sich seit dem letzten Archiv
    nichts mehr geaendert hat, sonst wuerde "ph" schon einen weiteren
    Spieltag enthalten, der noch gar nicht archiviert wurde."""
    last = last_nr(hist_p)
    if last == 0:
        print("Noch kein Spieltag archiviert, kein Nachtrag moeglich.")
        return

    last_pts = {r.get("player_id"): num(float(r["season_points"]))
               for r in hist_p if str(r.get("nr")) == str(last) and r.get("season_points")}
    squad_unchanged = all(
        abs(num(p.get("p")) - last_pts[str(p.get("i"))]) < 0.001
        for p in squad_players
        if num(p.get("p")) is not None and str(p.get("i")) in last_pts
    )
    if not squad_unchanged:
        print(f"Seit Spieltag {last} hat sich beim Kader etwas geaendert. "
              "Die Live-Punktehistorie wuerde dann schon einen weiteren, "
              "noch nicht archivierten Spieltag enthalten. Abgebrochen.")
        return

    players_raw = gh_read(repo, token, "data/players.json")
    if not players_raw:
        print("players.json nicht erreichbar, Nachtrag nicht moeglich.")
        return
    pool = json.loads(players_raw).get("players") or []
    pool_by_id = {str(p.get("i")): p for p in pool if p.get("i")}
    squad_by_id = {str(p.get("i")): p for p in squad_players}
    base_by_id = {**pool_by_id, **squad_by_id}
    all_ids = sorted(base_by_id)

    lid = str((league.get("league") or {}).get("i") or "")
    if not (lid and kb_email and kb_password):
        print("Liga-ID oder Kickbase-Zugangsdaten fehlen, Nachtrag nicht moeglich.")
        return

    # Zeitstempel je Spieltag aus den schon vorhandenen Kader-Zeilen
    # uebernehmen, damit nachgetragene Zeilen denselben Stand tragen.
    stamp_by_nr = {}
    for r in hist_p:
        nr_r = r.get("nr")
        if nr_r and nr_r not in stamp_by_nr and r.get("archived_at"):
            stamp_by_nr[nr_r] = r["archived_at"]

    print(f"Nachtrag alle Spieltage: {len(all_ids)} Spieler, Login bei Kickbase...")
    kb_session = kb_login(kb_email, kb_password)
    if not kb_session:
        print("Login fehlgeschlagen, Nachtrag abgebrochen.")
        return
    detail, failed = kb_fetch_pool_points(kb_session, lid, all_ids)

    existing_good = {(str(r.get("nr")), r.get("player_id"))
                     for r in hist_p if r.get("season_points")}
    existing_any = {(str(r.get("nr")), r.get("player_id")) for r in hist_p}
    stale_keys = set()

    new_rows = []
    sec_split_by_pid = {}   # pid -> {1: (season_sec, md_sec), 2: (season_sec, md_sec)}
    for pid in all_ids:
        info = detail.get(pid)
        if not info:
            continue
        # "ph" liefert Kickbase NEUESTER SPIELTAG ZUERST (Index 0 = aktueller
        # Spieltag), nicht chronologisch. Umgedreht entspricht Index 0 dann
        # Spieltag 1.
        ph = list(reversed(info.get("ph") or []))
        base = base_by_id.get(pid) or {}
        mv = num(base.get("mv"))

        md_sec1, md_sec2 = _seconds_split(ph, info.get("sec"))
        sec_split_by_pid[pid] = {1: (md_sec1, md_sec1), 2: (md_sec1 + md_sec2, md_sec2)}

        cum = 0.0
        for i, entry in enumerate(ph):
            nr_i = i + 1
            played = bool(entry.get("hp")) and entry.get("p") is not None
            md_pts = entry.get("p", 0) if played else 0
            cum += md_pts
            key = (str(nr_i), pid)
            if key in existing_good:
                continue  # echter Wert schon da, nicht anfassen
            if key in existing_any:
                stale_keys.add(key)  # leere Zeile von einem frueheren Versuch
            season_sec, md_sec = sec_split_by_pid[pid].get(nr_i, ("", ""))
            new_rows.append({
                "nr": nr_i,
                "archived_at": stamp_by_nr.get(str(nr_i), ""),
                "player_id": pid,
                "player": base.get("name") or base.get("n"),
                "position": base.get("position_text"),
                "team": base.get("team") or base.get("tn"),
                "market_value": int(mv) if mv is not None else "",
                "season_points": int(cum),
                "matchday_points": int(md_pts),
                "avg_matchday_points": round(cum / nr_i, 1),
                "matchday_points_per_mio": (round(md_pts / (mv / 1_000_000), 1)
                                            if mv else ""),
                "season_seconds": season_sec,
                "matchday_seconds": md_sec,
                "prob": base.get("prob", ""),
                "status": base.get("status_text", ""),
                "acquired": (squad_by_id.get(pid) or {}).get("acquired", ""),
                "purchase_price": int(squad_by_id[pid]["purchase_price"])
                if pid in squad_by_id and num(squad_by_id[pid].get("purchase_price")) is not None
                else "",
            })

    # Bereits vorhandene Zeilen (echte Kaderarchive oder vorheriger
    # Punkte-Nachtrag), denen nur noch die Einsatzsekunden fehlen, werden
    # in-place ergaenzt statt dupliziert.
    sec_filled = 0
    for r in hist_p:
        if str(r.get("nr")) not in ("1", "2"):
            continue
        if r.get("season_seconds") not in (None, ""):
            continue
        split = sec_split_by_pid.get(r.get("player_id"))
        if not split:
            continue
        season_sec, md_sec = split.get(int(r["nr"]), ("", ""))
        if season_sec == "":
            continue
        r["season_seconds"] = season_sec
        r["matchday_seconds"] = md_sec
        sec_filled += 1

    if failed:
        print(f"  {len(failed)} Spieler ohne Antwort (Abfrage fehlgeschlagen), "
              "bleiben unveraendert, koennen spaeter nochmal nachgetragen werden.")

    if not new_rows and not sec_filled:
        print("Nichts zu tun, alle Zeilen mit echten Punkten und Einsatzsekunden "
              "schon vorhanden.")
        return

    if stale_keys:
        print(f"  {len(stale_keys)} leere Zeilen von einem frueheren Versuch "
              "gefunden, werden ersetzt statt verdoppelt.")
        hist_p = [r for r in hist_p
                  if (str(r.get("nr")), r.get("player_id")) not in stale_keys]

    csv_p = render_csv(PLAYER_FIELDS, hist_p + new_rows)
    by_nr = {}
    for r in new_rows:
        by_nr[r["nr"]] = by_nr.get(r["nr"], 0) + 1
    if new_rows:
        print(f"\n{len(new_rows)} Zeilen nachgetragen ({', '.join(f'Spieltag {k}: {v}' for k, v in sorted(by_nr.items()))}), "
              f"CSV jetzt {len(csv_p)} Zeichen")
    if sec_filled:
        print(f"{sec_filled} bestehende Zeilen um Einsatzsekunden ergaenzt.")

    if dry:
        print("\nDRY_RUN, nichts geschrieben. Vorschau:")
        print(render_csv(PLAYER_FIELDS, new_rows[:5]))
        return

    good, err = gh_put(repo, token, "data/history_players.csv", csv_p,
                       "Nachtrag: exakte Spieltagspunkte fuer den Pool ergaenzt")
    print(f"  {'OK  ' if good else 'FAIL'} data/history_players.csv" +
          (f" - {err}" if err else ""))
    if not good:
        sys.exit("Nachtrag nicht geschrieben.")


# --------------------------------------------------------------------------
# Einmalkorrektur: der erste BACKFILL_ALL-Lauf hat "ph" in der falschen
# Reihenfolge gelesen (Index 0 ist der aktuellste Spieltag, nicht Spieltag
# 1 - siehe Kommentar oben bei backfill_all_matchdays). Dadurch wurden bei
# allen vom Nachtrag geschriebenen Zeilen Spieltag 1 und 2 vertauscht. Die
# Summe bei Spieltag 2 (season_points) ist davon NICHT betroffen, eine
# Summe ist unabhaengig von der Additionsreihenfolge richtig - nur die
# Aufteilung auf die einzelnen Spieltage war falsch. Deshalb reicht eine
# rein rechnerische Korrektur aus den schon archivierten Zahlen, ohne
# nochmal bei Kickbase nachzufragen.
#
# TRUST sind die Originalwerte der beiden echten woechentlichen
# Kader-Laeufe (vor jedem Nachtrag geschrieben, "ph" kommt darin gar nicht
# vor, also niemals von diesem Bug betroffen) - der Ankerpunkt, an dem
# sich die Korrektur fuer den Rest des Pools ausrichtet.
# --------------------------------------------------------------------------

TRUST_PH_FIX = {
    ("1", "3102"): (78, "78"),      # Rothe
    ("1", "1580"): (176, "176"),    # Schwäbe
    ("1", "4199"): (98, "98"),      # García
    ("1", "2522"): (149, "149"),    # Raum
    ("1", "608"): (-46, "-46"),     # Füllkrug
    ("1", "2560"): (12, "12"),      # Sander
    ("1", "3470"): (124, "124"),    # Caci
    ("1", "3183"): (273, "273"),    # Kade
    ("1", "4596"): (128, "128"),    # Gruda
    ("1", "10106"): (23, "23"),     # Ljubicic
    ("1", "11958"): (63, "63"),     # Castro-Montes
    ("1", "2302"): (61, "61"),      # Jeong
    ("2", "4199"): (329, "231"),    # García
    ("2", "2522"): (255, "106"),    # Raum
    ("2", "608"): (91, "137"),      # Füllkrug
    ("2", "3470"): (216, "92"),     # Caci
    ("2", "3183"): (273, "0"),      # Kade
    ("2", "4596"): (128, "0"),      # Gruda
    ("2", "3019"): (166, ""),       # Atubolu
    ("2", "17288"): (130, ""),      # Regeer
    ("2", "2232"): (373, ""),       # Mwene
    ("2", "2141"): (471, ""),       # Baku
    ("2", "8292"): (171, ""),       # Castañeda
    ("2", "6209"): (172, ""),       # Treu
    ("2", "78"): (43, ""),          # Hofmann
}


def _numf(v):
    """Wie num(), aber liest auch aus dem CSV kommende Strings."""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fix_ph_order(hist_p):
    """Korrigiert die vertauschten Spieltag-1/2-Werte aus dem ersten
    BACKFILL_ALL-Lauf, rein rechnerisch anhand von TRUST_PH_FIX. Gibt die
    (in-place veraenderte) Zeilenliste und die Anzahl korrigierter Spieler
    zurueck. Idempotent: ein zweiter Lauf erkennt an einer Referenzzeile,
    dass schon korrigiert wurde, und tut nichts."""
    by_pid = {}
    for r in hist_p:
        by_pid.setdefault(r.get("player_id"), {})[str(r.get("nr"))] = r

    ref = by_pid.get("3102", {})   # Rothe: garantiert Spieltag-1-Kader (Fall B)
    ref1, ref2 = ref.get("1"), ref.get("2")
    if ref1 and ref2:
        sp1 = _numf(ref1.get("season_points"))
        sp2 = _numf(ref2.get("season_points"))
        cur_md2 = _numf(ref2.get("matchday_points"))
        if sp1 is not None and sp2 is not None:
            expect_fixed = round(sp2 - sp1, 1)
            if cur_md2 is not None and abs(cur_md2 - expect_fixed) < 0.5:
                print("Korrektur war schon angewendet, nichts zu tun.")
                return hist_p, 0
            if cur_md2 is None or abs(cur_md2 - sp1) > 0.5:
                print("Unerwarteter Zustand bei der Referenzpruefung, "
                      "Korrektur sicherheitshalber abgebrochen.")
                return hist_p, 0

    changed = 0
    for pid, d in by_pid.items():
        r1, r2 = d.get("1"), d.get("2")
        if not r1 or not r2:
            continue
        t1, t2 = TRUST_PH_FIX.get(("1", pid)), TRUST_PH_FIX.get(("2", pid))
        sp1 = _numf(r1.get("season_points"))
        sp2 = _numf(r2.get("season_points"))
        if sp1 is None or sp2 is None:
            continue
        if t1 is not None and t2 is not None:
            continue  # beide Wochen echtes Kaderarchiv, nie von "ph" beruehrt
        if t1 is not None:
            # Spieltag 1 bleibt (echt), Spieltag 2 neu aus der (richtigen) Summe
            r2["matchday_points"] = int(round(sp2 - t1[0]))
        elif t2 is not None:
            # Spieltag 2 bleibt (echt), Spieltag 1 neu aus der (richtigen) Summe
            new_val = int(round(t2[0] - sp1))
            r1["season_points"] = new_val
            r1["matchday_points"] = new_val
            if r2.get("matchday_points") in (None, ""):
                r2["matchday_points"] = int(round(sp1))
        else:
            # ganz normaler Poolspieler, nie im Kader: beide Werte vertauschen
            old_md2 = _numf(r2.get("matchday_points"))
            new_val = int(round(old_md2)) if old_md2 is not None else old_md2
            r1["season_points"] = new_val
            r1["matchday_points"] = new_val
            r2["matchday_points"] = int(round(sp1))
        for r, nr_i in ((r1, 1), (r2, 2)):
            sp = _numf(r.get("season_points"))
            if sp is not None:
                r["avg_matchday_points"] = round(sp / nr_i, 1)
            mv = _numf(r.get("market_value"))
            md = _numf(r.get("matchday_points"))
            r["matchday_points_per_mio"] = (round(md / (mv / 1_000_000), 1)
                                            if mv and md is not None else "")
        changed += 1
    return hist_p, changed


def run_fix_ph_order(repo, token, hist_p, dry):
    fixed, changed = fix_ph_order(hist_p)
    if not changed:
        return
    csv_p = render_csv(PLAYER_FIELDS, fixed)
    print(f"{changed} Spieler korrigiert (vertauschte Spieltag-1/2-Werte "
          "repariert), CSV jetzt " + f"{len(csv_p)} Zeichen")
    if dry:
        print("DRY_RUN, nichts geschrieben.")
        return
    good, err = gh_put(repo, token, "data/history_players.csv", csv_p,
                       "Korrektur: vertauschte Spieltag-1/2-Werte aus dem "
                       "ph-Nachtrag repariert")
    print(f"  {'OK  ' if good else 'FAIL'} data/history_players.csv" +
          (f" - {err}" if err else ""))
    if not good:
        sys.exit("Korrektur nicht geschrieben.")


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
    backfill_all = os.environ.get("BACKFILL_ALL") == "1"
    fix_ph = os.environ.get("FIX_PH_ORDER") == "1"
    provisional = os.environ.get("PROVISIONAL") == "1"
    if not (repo and token):
        sys.exit("DATA_REPO und DATA_TOKEN muessen gesetzt sein.")

    if fix_ph:
        # Reine CSV-Korrektur, kein Zeitfenster, kein Kickbase-Login noetig.
        hist_p = parse_csv(gh_read(repo, token, "data/history_players.csv"), PLAYER_FIELDS)
        run_fix_ph_order(repo, token, hist_p, dry)
        return

    now_local = datetime.now(TZ)
    if not force and not backfill_all:
        if provisional:
            # Deckt das ganze moegliche Spieltag-Fenster ab (Fr 18 Uhr bis
            # Di 4 Uhr), weil Anstosszeiten von Spieltag zu Spieltag
            # verschieden liegen. Die eigentliche Absicherung gegen einen
            # zu frueh/zu oft feuernden Lauf ist die Punkte-Aenderungspruefung
            # weiter unten: ausserhalb eines abgeschlossenen Spiels aendert
            # sich keine einzige Punktzahl, dann wird trotzdem nichts
            # geschrieben und kein Kickbase-Login gebraucht.
            wd, h = now_local.weekday(), now_local.hour
            in_window = (
                (wd == 4 and h >= 18) or wd in (5, 6)
                or (wd == 0 and h < 23) or (wd == 1 and h < 4)
            )
            if not in_window:
                print(f"Ortszeit {now_local:%A %H:%M}, ausserhalb des "
                      f"Spieltag-Fensters (Fr 18 Uhr bis Di 4 Uhr). Nichts zu tun.")
                return
        else:
            # Der Workflow feuert wegen der Zeitumstellung zweimal; nur die
            # Variante, die in Deutschland auf Montag 23 Uhr faellt, arbeitet.
            if now_local.weekday() != 0 or now_local.hour != 23:
                print(f"Ortszeit {now_local:%A %H:%M}, ausserhalb des Fensters "
                      f"(Montag 23 Uhr). Nichts zu tun.")
                return
    print(f"Ortszeit {now_local:%A, %d.%m.%Y %H:%M}"
          + (" (PROVISIONAL)" if provisional else ""))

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
    # Baseline fuer den Punkte-Diff ist IMMER der letzte ENDGUELTIGE Stand,
    # nie eine vorlaeufige Zeile - sonst wuerde ein zweiter PROVISIONAL-Lauf
    # am selben Spieltag (weiteres Spiel gefolgt) faelschlich "kein neuer
    # Spieltag" sagen, sobald die vorlaeufigen Zahlen zufaellig schon
    # stimmten, und der Montag-Lauf wuerde die eigene vorlaeufige Zeile nie
    # gegen sich selbst diffen.
    final_p = only_final(hist_p)
    final_l = only_final(hist_l)
    prev_nr = last_nr(final_p)
    prev_pts_by_id, archived_count = last_points_by_id(final_p)
    prev_secs_by_id = last_seconds_by_id(final_p)
    prev_mgr = snapshot(final_l, last_nr(final_l), "manager", "season_points")
    provisional_pending = [r for r in hist_p if is_provisional(r)]
    print(f"Bisher archiviert: {prev_nr} endgueltige Spieltage, "
          f"{len(hist_p)} Spielerzeilen, {len(hist_l)} Managerzeilen"
          + (f", davon {len(provisional_pending)} noch vorlaeufig fuer "
             f"Spieltag {provisional_pending[0]['nr']}" if provisional_pending else ""))

    if backfill_all:
        backfill_all_matchdays(repo, token, league, squad_players, hist_p,
                               kb_email, kb_password, dry)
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
    # Frueher bekam nur der Pool (448 fremde Spieler) diesen Live-Aufruf,
    # der eigene Kader nahm p/ap/sec direkt aus squad.json, weil die Daten
    # da ja "schon da" waren. Genau das war die Fehlerquelle fuer den
    # sec-Bug (leerer carry_over()-Eintrag beim Light-Lauf) und fuer neu
    # gekaufte Kaderspieler, die noch nie einen Volllauf gesehen haben: bei
    # denen steht in squad.json schlicht nichts drin. Der Live-Aufruf ist
    # derselbe Endpunkt, den auch enrich_player() im Volllauf nutzt, kostet
    # pro Spieler nur POOL_CALL_DELAY (aktuell 0.25s) und der Kader hat
    # ueblicherweise 14-17 Spieler - also ein paar Sekunden Mehrlaufzeit,
    # dafuer ist die Archivzeile fuer den Kader jetzt genauso frisch und
    # unabhaengig vom Dump-Zustand wie fuer den Rest des Pools. squad.json
    # bleibt nur noch Fallback, falls der Live-Aufruf fuer einen Kaderspieler
    # ausnahmsweise fehlschlaegt.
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

    pool_ids_needed = sorted({str(p.get("i")) for p in pool if p.get("i")}
                             | set(squad_by_id.keys()))

    # Besitzer je Spieler: fuer den eigenen Kader trivial Kai selbst, fuer
    # den Rest des Pools steht "owner_name" schon in players.json, dort
    # zusammengetragen aus Marktlistings, den vollstaendigen Rivalenkadern
    # (rivals.json) und dem eigenen Kader - siehe kickbase_dump.py. Das ist
    # der Stand vom letzten Volllauf, nicht taggenau, reicht aber fuer "wem
    # gehoerte der Spieler an diesem Spieltag" locker aus. Fehlt der Wert,
    # gehoert der Spieler niemandem (Kickbase-eigen, aktuell nicht verliehen).
    my_manager_name = ((league.get("my_identity") or {}).get("manager_name")
                       or "ich")

    lid = str((league.get("league") or {}).get("i") or "")
    if pool_ids_needed and lid and kb_email and kb_password:
        print(f"Logge bei Kickbase ein, um Saisonpunkte fuer "
              f"{len(pool_ids_needed)} Spieler (Kader + Pool) live zu holen...")
        kb_session = kb_login(kb_email, kb_password)
        if kb_session:
            pool_points, pool_failed = kb_fetch_pool_points(kb_session, lid, pool_ids_needed)
        else:
            print("  Kein Login moeglich, Kader und Pool bleiben diese Woche ohne "
                  "live geholte Saisonpunkte (Kader faellt auf squad.json zurueck).")
    elif pool_ids_needed:
        print("  KICKBASE_EMAIL/KICKBASE_PASSWORD fehlen oder keine Liga-ID, "
              "Kader und Pool bleiben diese Woche ohne live geholte Saisonpunkte "
              "(Kader faellt auf squad.json zurueck).")

    def build_row(pid, base, is_squad):
        # squad.json (base) ist nur noch der Fallback: der Live-Aufruf oben
        # deckt jetzt Kader und Pool gleich ab, dieselbe Quelle fuer alle.
        season = num(base.get("p"))
        ap = num(base.get("ap"))
        sec = num(base.get("sec"))
        live = pool_points.get(pid)
        ph_by_nr = {}
        if live:
            season = num(live.get("p"))
            ap = num(live.get("ap"))
            sec = num(live.get("sec"))
            # "ph" kommt neuester Spieltag zuerst, umgedreht entspricht
            # Index 0 dann Spieltag 1 (siehe backfill_all_matchdays).
            for i, entry in enumerate(reversed(live.get("ph") or [])):
                ph_by_nr[i + 1] = entry
        mv = num(base.get("mv"))
        md = None
        exact = ph_by_nr.get(nr)
        if exact is not None:
            # "ph" nennt die ECHTEN Punkte je Spieltag, exakt statt Diff
            # gegen die letzte archivierte Zeile. Deckt vor allem den Fall,
            # dass fuer diesen Spieler noch nie eine Vorspieltag-Zeile
            # existiert (z.B. gerade erst gekauft, oder erst jetzt im Pool
            # gelistet obwohl er den Spieltag laengst gespielt hat) - sonst
            # bliebe matchday_points dann dauerhaft leer statt exakt.
            if exact.get("hp") and exact.get("p") is not None:
                md = num(exact.get("p"))
            elif exact.get("hp") is False:
                md = 0
        if md is None and season is not None:
            if pid in prev_pts_by_id:
                md = season - prev_pts_by_id[pid]
            elif pid not in archived_count and ap is not None and abs(season - ap) < 0.001:
                # p == ap heisst: genau ein Spieltag gespielt (fuer diesen
                # Spieler die allererste Archivzeile), die Saisonsumme IST
                # der Spieltagswert. Kein Schaetzen, sondern ablesbar.
                md = season
        cnt = archived_count.get(pid, 0) + (1 if season is not None else 0)
        avg = round(season / cnt, 1) if season is not None and cnt else ""
        # Einsatzsekunden: exakte Differenz zur letzten bekannten Summe, wie
        # bei den Punkten frueher auch (bevor "ph" gefunden wurde). Fuer die
        # allererste Archivzeile eines Spielers gibt es keinen Kurzschluss
        # wie bei den Punkten (kein "ap"-Aequivalent fuer Sekunden), die
        # bleibt also leer statt geschaetzt.
        md_sec = sec - prev_secs_by_id[pid] if (sec is not None and pid in prev_secs_by_id) else None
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
            "season_seconds": int(sec) if sec is not None else "",
            "matchday_seconds": int(md_sec) if md_sec is not None else "",
            "prob": base.get("prob", ""),
            "status": base.get("status_text", ""),
            "acquired": (sq or {}).get("acquired", ""),
            "purchase_price": int(sq["purchase_price"])
            if sq and num(sq.get("purchase_price")) is not None else "",
            "owner": my_manager_name if is_squad else (base.get("owner_name") or ""),
            "final": PROVISIONAL_MARK if provisional else FINAL_MARK,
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
            "final": PROVISIONAL_MARK if provisional else FINAL_MARK,
        })

    # Upsert statt Anhaengen: eine bereits vorhandene Zeile fuer denselben
    # Spieltag (egal ob eine fruehere vorlaeufige Fassung oder, im
    # Ausnahmefall eines doppelten Laufs, schon eine endgueltige) wird
    # ersetzt, nie verdoppelt. So bleibt fuer jeden Spieltag/Spieler immer
    # genau eine Zeile stehen.
    replaced_p = [r for r in hist_p if str(r.get("nr")) == str(nr)]
    replaced_l = [r for r in hist_l if str(r.get("nr")) == str(nr)]
    hist_p = [r for r in hist_p if str(r.get("nr")) != str(nr)]
    hist_l = [r for r in hist_l if str(r.get("nr")) != str(nr)]
    if replaced_p or replaced_l:
        was = "vorlaeufige" if any(is_provisional(r) for r in replaced_p + replaced_l) else "endgueltige"
        print(f"  Ersetzt eine bereits vorhandene {was} Zeile fuer Spieltag {nr} "
              f"({len(replaced_p)} Spieler-, {len(replaced_l)} Managerzeilen).")

    # Besitzer einer schon archivierten Zeile fuer DIESEN Spieltag bleibt
    # stehen, statt bei jedem weiteren Lauf (Sonntag 22 Uhr, Montag 22 Uhr,
    # Montag endgueltig...) neu aus dem gerade aktuellen Kader berechnet zu
    # werden. Sonst wuerde ein Transfer, der zeitlich nach dem eigentlichen
    # Spieltag passiert - Kickbase erlaubt Kaeufe/Verkaeufe jederzeit, nicht
    # nur zwischen den Spieltagen -, rueckwirkend den fuer diesen Spieltag
    # archivierten Kader verfaelschen. Nur beim allerersten Lauf fuer einen
    # neuen Spieltag gibt es noch keine alte Zeile, dann gilt der Kader von
    # jetzt als bester verfuegbarer Stand.
    old_owner_by_pid = {r.get("player_id"): r.get("owner")
                        for r in replaced_p if r.get("owner")}
    if old_owner_by_pid:
        for row in new_p:
            old_owner = old_owner_by_pid.get(row["player_id"])
            if old_owner and row.get("owner") != old_owner:
                row["owner"] = old_owner

    csv_p = render_csv(PLAYER_FIELDS, hist_p + new_p)
    csv_l = render_csv(LEAGUE_FIELDS, hist_l + new_l)

    print(f"\n=== SPIELTAG {nr}{' (VORLAEUFIG)' if provisional else ' (final)'} ===")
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
        good, err = gh_put(repo, token, path, content,
                          f"Archiv Spieltag {nr}" + (" (vorlaeufig)" if provisional else ""))
        print(f"  {'OK  ' if good else 'FAIL'} {path}" + (f" - {err}" if err else ""))
        ok = ok and good
    if not ok:
        sys.exit("Nicht alle Archivdateien geschrieben.")


if __name__ == "__main__":
    main()
