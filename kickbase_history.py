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
keine Saisonsumme. Vorrang hat inzwischen ohnehin "ph" (Kickbases eigene
Punktzahl je Spieltag), die Differenz ist nur noch Rueckfalloption - und
auch nur dann, wenn der Vergleichsstand GENAU vom Vorspieltag stammt.

Woher die Spieltagsnummer kommt: aus der Laenge von "ph", also Kickbases
eigener Zaehlung, nicht aus dem Hochzaehlen der Archivzeilen. Bis zum
12.10. wurde sie gezaehlt (letzter endgueltiger Spieltag + 1), und das ist
genau einmal ausgefallenen Laeufen zum Opfer gefallen: der endgueltige
Montagslauf fuer Spieltag 4 fiel am 05.10. in einen GitHub-Actions-Ausfall,
Spieltag 4 stand nur vorlaeufig im Archiv, die Filterung auf endgueltige
Zeilen hat ihn uebersehen, der naechste Lauf kam wieder auf 4 - und hat
Spieltag 5 in die Zeilen von Spieltag 4 geschrieben, inklusive einer
Einsatzzeit-Differenz ueber zwei Spieltage. Eine gezaehlte Nummer ist nur
so gut wie die Lueckenlosigkeit der Laeufe, eine gelesene nicht.
Nachtrag 20.10.: "ph" enthaelt nur die letzten FUENF Spieltage, seine Laenge
blieb ab Spieltag 6 bei 5 stehen. Spieltagsnummer und Punkte je Spieltag
kommen deshalb jetzt aus dem performance-Endpunkt (season_ph()), der jeden
Spieltag mit seiner Nummer nennt.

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
          REBUILD_POINTS=4,5  (Reparatur genannter Spieltage: rechnet
                             season_points, matchday_points und den Schnitt
                             dieser Spieltage neu aus "ph", legt fehlende
                             Zeilen an und LEERT die beiden Sekundenspalten
                             dieser Spieltage, weil die aus "sec" nicht
                             rekonstruierbar sind. owner und final bleiben
                             stehen. "all" nimmt alle Spieltage. Gebaut fuer
                             den Schaden vom 12.10., siehe dort.)
          FIX_PH_ORDER=1    (Einmalkorrektur: der erste BACKFILL_ALL-Lauf
                             hat "ph" in der falschen Reihenfolge gelesen
                             und dadurch Spieltag 1 und 2 vertauscht -
                             behoben, aber die schon geschriebenen Zeilen
                             muessen einmalig repariert werden. Reine
                             Rechenkorrektur aus den schon archivierten
                             Zahlen, kein neuer Kickbase-Aufruf. Idempotent,
                             ein zweiter Lauf erkennt selbst, dass schon
                             korrigiert wurde, und tut nichts.)
          FILL_GAPS=1       (traegt rueckwirkend matchday_minutes und
                             lineup_status fuer alle
                             Spieltage aus dem performance-Endpunkt nach und
                             fuellt leere Spieltagspunkte aus "ph", ohne die
                             Sekundenspalten anzufassen. Siehe fill_gaps().
                             Mit DRY_RUN=1 nur Vorschau. Idempotent.)
          REPAIR_1210=1     (Einmalreparatur der Archivschaeden vom 12.10.,
                             die REBUILD_POINTS nicht abdeckt: Managerzeilen
                             Spieltag 4, Manager-Spieltagspunkte Spieltag 5,
                             owner Spieltag 4, final-Markierung 4/5. Siehe
                             run_repair_1210(). Idempotent.)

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
import re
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
    # Seit 13.10.: Einsatzminuten JE SPIELTAG direkt aus Kickbases
    # performance-Endpunkt ("mp"), nicht als Differenz zweier Archivstaende
    # wie matchday_seconds. Damit rueckwirkend fuer jeden Spieltag exakt
    # (auf die Minute), auch wo matchday_seconds fehlt oder nur eine
    # 50/50-Naeherung ist. Siehe fill_minutes().
    "matchday_minutes",
    # Seit 13.10.: Rolle am Spieltag aus "st" im performance-Endpunkt:
    # startelf, eingewechselt, bank, nicht_im_kader (oder eingesetzt, wenn
    # Minuten da sind, aber "st" unbekannt). Siehe lineup_status().
    "lineup_status",
    # Seit 29.10.: Tore und Vorlagen je Spieltag aus "k" im performance-
    # Endpunkt (1 = Tor, 3 = Vorlage, Pruefabruf vom 29.10.), ohne
    # zusaetzliche Abfrage. Trennt Torglueck von stabiler Grundleistung.
    "goals", "assists",
    # Seit 30.10.: Rohpunkte = Spieltagspunkte ohne Tor-, Vorlagen- und
    # Ergebnis-Ereignisse (siehe RAW_EXCLUDE_PREFIXES), nur fuer gespielte
    # Spieltage. Die eigene Leistung ohne Glueck und Mannschaftsergebnis.
    "raw_points",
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

def gh_read(repo, token, path, ref=None):
    """Dateiinhalt als Text, oder None. Contents-API zuerst, dann raw.
    Mit ref eine aeltere Version (Commit-SHA).

    Die Contents-API ist immer aktuell, verweigert aber Dateien ueber 1 MB.
    raw.githubusercontent kann bis zu fuenf Minuten hinterherhinken, was hier
    egal ist, weil der Dump acht Stunden alt sein darf."""
    headers = {"Authorization": f"Bearer {token}",
               "Accept": "application/vnd.github.raw"}
    try:
        r = requests.get(f"{API}/repos/{repo}/contents/{path}",
                         headers=headers, timeout=TIMEOUT,
                         params={"ref": ref} if ref else None)
        if r.status_code == 200:
            return r.text
        if r.status_code == 404:
            return None
        print(f"  contents-API {path}: {r.status_code} {r.text[:120]}")
    except Exception as e:
        print(f"  contents-API {path} fehlgeschlagen: {e}")

    for branch in ((ref,) if ref else ("main", "master")):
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


def parse_minutes(v):
    """Einsatzminuten aus "mp" (im performance-Endpunkt Text wie "90'").
    Gleiche Logik wie parse_minutes() in kickbase_dump.py."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    digits = re.findall(r"\d+", str(v))
    return sum(int(d) for d in digits) if digits else None


def current_season_matchdays(payload):
    """Spieltagsliste der laufenden Saison aus einer performance-Antwort:
    die Liste mit dem juengsten Spieldatum ("md"), ersatzweise die mit
    einem "cur"-Eintrag. Gleiche Logik wie in kickbase_dump.py."""
    candidates = []

    def walk(obj, depth=0):
        if depth > 6:
            return
        if isinstance(obj, list):
            entries = [e for e in obj if isinstance(e, dict) and "day" in e]
            if entries:
                candidates.append(entries)
            for item in obj:
                walk(item, depth + 1)
        elif isinstance(obj, dict):
            for v in obj.values():
                walk(v, depth + 1)

    walk(payload)
    if not candidates:
        return []
    return max(candidates, key=lambda es: (
        max((str(e.get("md")) for e in es if e.get("md")), default=""),
        any(e.get("cur") is True for e in es)))


def lineup_status(entry, minutes):
    """Rolle am Spieltag aus "st" im performance-Endpunkt. Am 13.10. an
    echten Daten abgeglichen: st=3 immer mit wenigen Minuten und Ereignis
    k=[8] (eingewechselt), st=4 immer mit 0' (Bank), st=5 mit den hohen
    Punktzahlen (Startelf, Schnitt rund 100 Punkte). st=0/1 ohne Minuten
    ist nicht sauber unterscheidbar (nicht im Kader, verletzt, gesperrt)
    und wird deshalb gemeinsam als nicht_im_kader gefuehrt."""
    st = entry.get("st")
    if st == 5:
        return "startelf"
    if st == 3:
        return "eingewechselt"
    if st == 4:
        return "bank"
    if minutes:
        return "eingesetzt"
    if entry.get("mdst") == 2:
        return "nicht_im_kader"
    return None


def kb_fetch_minutes(session, lid, pid, debug=False):
    """Einsatzminuten {day: minuten} und Rolle {day: lineup_status} je
    Spieltag aus dem performance-Endpunkt, oder ({}, {}) wenn nicht
    abrufbar. Nur abgeschlossene Spieltage (mdst == 2): ohne "mp" heisst
    dort nicht eingesetzt, also 0."""
    try:
        r = session.get(f"{KB_BASE}/leagues/{lid}/players/{pid}/performance",
                        timeout=KB_TIMEOUT)
    except Exception:
        return {}, {}, {}, {}, {}
    if debug:
        print(f"DEBUG performance erster Spieler (id={pid}) status={r.status_code}")
    if r.status_code != 200:
        return {}, {}, {}, {}, {}
    try:
        payload = r.json()
    except Exception:
        return {}, {}, {}, {}, {}
    minutes_by_day, lineup_by_day, points_by_day = {}, {}, {}
    goals_by_day, assists_by_day = {}, {}
    season = current_season_matchdays(payload)
    if debug:
        # Nur die laufende Saison, die ist kurz genug fuer das Log.
        print("DEBUG performance laufende Saison: "
              + json.dumps(season, ensure_ascii=False)[:6000])
    for e in season:
        day = e.get("day")
        if not isinstance(day, int):
            continue
        minutes = parse_minutes(e.get("mp"))
        if minutes is None and e.get("mdst") == 2:
            minutes = 0
        if minutes is not None:
            minutes_by_day[day] = minutes
        status = lineup_status(e, minutes)
        if status:
            lineup_by_day[day] = status
        if e.get("mdst") == 2:
            # Abgepfiffener Spieltag: Punkte, oder None = nicht eingesetzt.
            points_by_day[day] = num(e.get("p"))
            k = e.get("k") if isinstance(e.get("k"), list) else []
            goals_by_day[day] = k.count(1)
            assists_by_day[day] = k.count(3)
    if debug:
        print(f"DEBUG Minuten je Spieltag: {minutes_by_day}")
        print(f"DEBUG Rolle je Spieltag: {lineup_by_day}")
        print(f"DEBUG Punkte je Spieltag: {points_by_day}")
    return minutes_by_day, lineup_by_day, points_by_day, goals_by_day, assists_by_day


def season_ph(info):
    """Punkte je Spieltag der laufenden Saison, chronologisch (Index 0 =
    Spieltag 1), im Format von "ph": {"hp": gespielt, "p": Punkte}.

    Quelle ist der performance-Endpunkt, NICHT mehr "ph" aus dem Detail-
    Endpunkt: "ph" enthaelt nur die LETZTEN FUENF Spieltage. Bis Spieltag 5
    fiel das nicht auf, ab Spieltag 6 hatte jeder Spieler weiterhin genau
    fuenf Eintraege - die Spieltagsnummer blieb bei 5 haengen und Spieltag 6
    wurde am 18.-20.10. nicht archiviert. performance nennt jeden Spieltag
    mit seiner Nummer, das ist eindeutig."""
    pts = info.get("day_points") or {}
    if not pts:
        return []
    return [{"hp": pts[d] is not None, "p": pts[d]} if d in pts else {"hp": False}
            for d in range(1, max(pts) + 1)]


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
                minutes, lineup, day_points, goals, assists = kb_fetch_minutes(
                    session, lid, pid, debug=(idx == 1 and debug_first))
                points[pid] = {"p": season, "ap": d.get("ap"), "ph": d.get("ph") or [],
                               "sec": d.get("sec"), "minutes": minutes, "lineup": lineup,
                               "day_points": day_points, "goals": goals,
                               "assists": assists}
            else:
                failed.append(pid)
        except Exception:
            failed.append(pid)
        if idx % 50 == 0 or idx == total:
            print(f"  Pool-Punkte: {idx}/{total} geholt, {len(failed)} fehlgeschlagen")
        time.sleep(POOL_CALL_DELAY)
    return points, failed


# --------------------------------------------------------------------------
# Rohpunkte
# --------------------------------------------------------------------------
# Rohpunkte = Spieltagspunkte minus alle Ereignisse, die nach Glueck oder
# Mannschaftsergebnis aussehen (Kai, 29.10., gleiche Rechnung wie Kickdash).
# Quelle: /competitions/{cpi}/playercenter/{pid}?dayNumber=N&leagueId=L,
# die Einzelereignisse eines Spielers in einem Spiel mit ihren Punkten.
# Die Namen der Ereignistypen kommen aus /live/eventtypes; die IDs wechseln
# je Saison, deshalb wird ueber den NAMEN zugeordnet, nie ueber die ID.
# Drin bleiben Paesse, Zweikaempfe, Schuesse, Paraden, Karten, Startelf-
# und Minutenbonus.
RAW_EXCLUDE_PREFIXES = (
    "Goal", "Assist", "Secondary Assist", "Rebound Assist", "Deflected Assist",
    "Woodwork Assist", "Intentional Assist", "Own goal", "Penalty scored",
    "Game Won", "Game Lost", "Team Goal", "Goal conceded", "Clean Sheet",
    "Mistake before Goal", "Penalty conceded",
)
RAW_EXCLUDE_KE = (1, 3)        # Schluesselereignis Tor / Vorlage
RAW_MAX_CALLS = 2500           # je Lauf (~13 Min), der Rest folgt im naechsten
_RAW_DEBUG = {"done": False}


def _dict_lists(obj, depth=0):
    """Alle Listen von dicts irgendwo in einer Antwort."""
    if depth > 7:
        return
    if isinstance(obj, list):
        ds = [e for e in obj if isinstance(e, dict)]
        if ds:
            yield ds
        for e in obj:
            yield from _dict_lists(e, depth + 1)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _dict_lists(v, depth + 1)


def _as_id(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int) or (isinstance(v, str) and v.isdigit()):
        return str(v)
    return None


def kb_event_types(session):
    """{Typ-ID (Text): Name} aus /live/eventtypes. Der Aufbau der Antwort
    ist nicht dokumentiert: gesucht wird die laengste Liste, deren Eintraege
    eine ID und einen Namen tragen."""
    try:
        r = session.get(f"{KB_BASE}/live/eventtypes", timeout=KB_TIMEOUT)
        payload = r.json() if r.status_code == 200 else None
    except Exception:
        payload = None
    if not payload:
        print("  Rohpunkte: /live/eventtypes nicht lesbar.")
        return {}
    best = {}
    for ds in _dict_lists(payload):
        for id_key in ("i", "id", "eti", "ty", "t"):
            for name_key in ("ti", "n", "name", "tn", "d"):
                m = {_as_id(e.get(id_key)): e.get(name_key) for e in ds
                     if _as_id(e.get(id_key)) and isinstance(e.get(name_key), str)}
                if len(m) > len(best):
                    best = m
    print(f"  Rohpunkte: {len(best)} Ereignistypen, z. B. "
          + ", ".join(f"{k}={v}" for k, v in list(best.items())[:8]))
    if not best:
        print(f"  Rohpunkte: eventtypes-Antwort: {json.dumps(payload)[:1500]}")
    return best


def parse_playercenter(payload, type_names):
    """Ereignisse [(name, punkte, ke)] aus einer playercenter-Antwort. Die
    Ereignisliste ist die Liste, deren Eintraege am haeufigsten eine
    bekannte Typ-ID tragen; Punkte stehen bevorzugt in "p"."""
    # Auch Minuten oder laufende Nummern sehen wie Typ-IDs aus. Deshalb
    # zuerst nach Abdeckung (mind. 80 %), dann nach typischem Schluesselnamen,
    # Minuten-/Nummernfelder nie.
    # Bestaetigter Aufbau (Lauf vom 29.10., 1584/1584 Summen ok): "events"
    # auf oberster Ebene, Typ in "eti", Punkte in "p", Schluessel in "ke".
    # Direkt lesen, ohne Abdeckungsregel - bei Einwechselspielern mit
    # wenigen Ereignissen fiel die Liste sonst durch (386 Einsaetze).
    ev = payload.get("events") if isinstance(payload, dict) else None
    if isinstance(ev, list) and all(isinstance(e, dict) for e in ev) \
            and (not ev or any("eti" in e for e in ev)):
        return [(type_names.get(_as_id(e.get("eti")) or "", ""), e["p"], e.get("ke"))
                for e in ev
                if isinstance(e.get("p"), (int, float)) and not isinstance(e.get("p"), bool)]
    bevorzugt = ("eti", "et", "ty", "t", "e", "ti", "i")
    nie = {"mt", "m", "min", "mi", "ei", "id", "p", "pt", "ke", "k"}
    kandidaten = []
    for ds in _dict_lists(payload):
        for k in {k for e in ds for k in e} - nie:
            hits = sum(1 for e in ds if _as_id(e.get(k)) in type_names)
            if hits and hits >= 0.8 * len(ds):
                rang = bevorzugt.index(k) if k in bevorzugt else len(bevorzugt)
                kandidaten.append((-len(ds), rang, k, ds))
    if not kandidaten:
        return None
    _, _, best_key, best = min(kandidaten, key=lambda x: (x[0], x[1]))
    if not _RAW_DEBUG.get("key"):
        _RAW_DEBUG["key"] = best_key
        print(f"  Rohpunkte: Ereignisliste mit {len(best)} Eintraegen, Typ-Feld "
              f"'{best_key}', Felder {sorted({k for e in best for k in e})}")
    pkeys = [k for k in ("p", "pt", "pts", "points", "po")
             if any(isinstance(e.get(k), (int, float)) and not isinstance(e.get(k), bool)
                    for e in best)]
    if not pkeys:
        return None
    pk = pkeys[0]
    out = []
    for e in best:
        name = type_names.get(_as_id(e.get(best_key)) or "", "")
        pts = e.get(pk)
        if isinstance(pts, (int, float)) and not isinstance(pts, bool):
            out.append((name, pts, e.get("ke")))
    return out


def raw_from_events(events, matchday_points):
    excl = sum(p for name, p, ke in events
               if name.startswith(RAW_EXCLUDE_PREFIXES) or ke in RAW_EXCLUDE_KE)
    return matchday_points - excl


def fill_raw_points(session, lid, cpi, rows, max_calls=RAW_MAX_CALLS):
    """Traegt raw_points in Zeilen mit Einsatzminuten nach, in denen sie
    fehlen. Eine Abfrage je Spieler und Spieltag. Kontrolle beim Einlesen:
    alle Ereignisse zusammen sollten die Spieltagspunkte ergeben. Klappt das
    bei weniger als der Haelfte, ist die Antwort falsch verstanden - dann
    wird nichts geschrieben und der Aufbau ausgegeben. Gibt die Zahl der
    gefuellten Zeilen zurueck."""
    todo = [r for r in rows
            if str(r.get("raw_points", "")) == ""
            and (_numf(r.get("matchday_minutes")) or 0) > 0
            and _numf(r.get("matchday_points")) is not None
            and r.get("player_id") and _nr_of(r)]
    if not todo:
        return 0
    types = kb_event_types(session)
    if not types:
        return 0
    todo = todo[:max_calls]
    results, stimmt, ohne = [], 0, 0
    for idx, r in enumerate(todo, 1):
        url = (f"{KB_BASE}/competitions/{cpi}/playercenter/{r['player_id']}"
               f"?dayNumber={_nr_of(r)}&leagueId={lid}")
        try:
            resp = session.get(url, timeout=KB_TIMEOUT)
            payload = resp.json() if resp.status_code == 200 else None
        except Exception:
            payload = None
        if payload is not None and not _RAW_DEBUG["done"]:
            _RAW_DEBUG["done"] = True
            print(f"  Rohpunkte: Beispielantwort (Spieler {r['player_id']}, "
                  f"Spieltag {_nr_of(r)}): {json.dumps(payload)[:2000]}")
        events = parse_playercenter(payload, types) if payload is not None else None
        if events and not _RAW_DEBUG.get("events"):
            _RAW_DEBUG["events"] = True
            print(f"  Rohpunkte: Ereignisse Spieler {r['player_id']} ST{_nr_of(r)} "
                  f"({r.get('matchday_points')} Pkt): {events[:12]}")
        if events is None:
            ohne += 1
        else:
            md = _numf(r["matchday_points"])
            if abs(sum(p for _, p, _ in events) - md) <= 2:
                stimmt += 1
            results.append((r, int(round(raw_from_events(events, md)))))
        if idx % 100 == 0 or idx == len(todo):
            print(f"  Rohpunkte: {idx}/{len(todo)} abgefragt, {len(results)} gelesen, "
                  f"{stimmt} mit Summenkontrolle ok, {ohne} ohne Ereignisse")
        time.sleep(POOL_CALL_DELAY)
    if not results or stimmt * 2 < len(results):
        print("  Rohpunkte NICHT geschrieben: Summenkontrolle bei "
              f"{stimmt}/{len(results)} ok, Antwortaufbau falsch verstanden.")
        return 0
    for r, raw in results:
        r["raw_points"] = raw
    return len(results)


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


def _nr_of(row):
    nr = str(row.get("nr", ""))
    return int(nr) if nr.isdigit() else 0


def last_value_by_id(rows, field, before_nr=None):
    """Letzter archivierter Wert einer Spalte je player_id, ZUSAMMEN MIT der
    Spieltagsnummer, aus der er stammt. Die Nummer ist der eigentliche Punkt:
    eine Differenz darf nur gegen den direkten Vorspieltag gebildet werden,
    sonst steckt mehr als ein Spieltag in der Zahl (siehe build_row). Mit
    before_nr zaehlen nur Spieltage echt davor.

    Vorlaeufige Zeilen zaehlen hier bewusst mit: eine vorlaeufige Zeile fuer
    nr-1 ist ein besserer Vergleichsstand als eine endgueltige von vor drei
    Wochen. Genau diese Filterung (only_final) war die Ursache des
    Spieltag-4/5-Fehlers vom 12.10."""
    out = {}
    for r in sorted(rows, key=_nr_of):
        nr_r = _nr_of(r)
        if before_nr is not None and nr_r >= before_nr:
            continue
        pid = r.get("player_id")
        if not pid:
            continue
        v = _numf(r.get(field))
        if v is not None:
            out[pid] = (v, nr_r)
    return out


def matchday_number_from_ph(pool_points):
    """Kickbases eigene Spieltagszaehlung, abgelesen statt hochgezaehlt.

    Laenge der Saisonliste aus season_ph(), also der hoechste abgepfiffene
    Spieltag laut performance-Endpunkt. (Bis 20.10. die Laenge von "ph" aus
    dem Detail-Endpunkt - die ist aber auf fuenf Eintraege begrenzt, siehe
    season_ph.) Genommen wird das Maximum ueber alle abgefragten Spieler.
    Gibt (nummer, wie viele Spieler diese Laenge haben, wie viele Spieler
    ueberhaupt eine Historie geliefert haben) zurueck, oder (None, 0, 0)
    wenn nichts abrufbar war."""
    lengths = [len(season_ph(info)) for info in pool_points.values()]
    lengths = [n for n in lengths if n > 0]
    if not lengths:
        return None, 0, 0
    best = max(lengths)
    return best, sum(1 for n in lengths if n == best), len(lengths)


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
        ph = season_ph(info)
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


def parse_rebuild_targets(raw):
    """REBUILD_POINTS liest eine ausdrueckliche Spieltagsliste ("4,5") oder
    "all". Bewusst keine Automatik: dieser Modus ueberschreibt vorhandene
    Zahlen, da soll dastehen, welche."""
    raw = (raw or "").strip().lower()
    if not raw:
        return None
    if raw in ("all", "alle"):
        return "all"
    out = sorted({int(x) for x in raw.replace(" ", "").split(",") if x.isdigit()})
    return out or None


def rebuild_points_matchdays(repo, token, league, squad_players, hist_p,
                             kb_email, kb_password, targets, dry):
    """Rechnet Punkte und Schnitt genannter Spieltage neu aus Kickbases
    eigener Punktehistorie ("ph") und raeumt dabei die Einsatzsekunden
    dieser Spieltage weg.

    Gebaut fuer den Schaden vom 12.10.: dort stand in den Zeilen von
    Spieltag 4 die Saisonsumme NACH Spieltag 5, eine Sekunden-Differenz
    ueber zwei Spieltage, und Spieltag 5 fehlte komplett. Aus "ph" lassen
    sich season_points, matchday_points und der Schnitt fuer jeden Spieltag
    exakt wiederherstellen, auch rueckwirkend.

    Was NICHT wiederherstellbar ist: die Einsatzsekunden je Spieltag.
    Kickbase gibt "sec" nur als Saisonsumme heraus, die Aufteilung lebte
    allein von der Differenz zweier Archivstaende - und der Stand vom Ende
    des betroffenen Spieltags wurde ueberschrieben. Beide Sekundenspalten
    werden fuer die genannten Spieltage deshalb geleert, statt eine falsche
    Zahl stehen zu lassen.

    Owner und final bleiben, wie sie sind. Fehlende Zeilen werden angelegt
    (Besitzer aus dem aktuellen Stand, final = endgueltig)."""
    if not targets:
        print("REBUILD_POINTS: keine Spieltage angegeben (z.B. REBUILD_POINTS=4,5).")
        return

    players_raw = gh_read(repo, token, "data/players.json")
    pool = json.loads(players_raw).get("players") or [] if players_raw else []
    pool_by_id = {str(p.get("i")): p for p in pool if p.get("i")}
    squad_by_id = {str(p.get("i")): p for p in squad_players}
    base_by_id = {**pool_by_id, **squad_by_id}
    all_ids = sorted(set(base_by_id) | {r.get("player_id") for r in hist_p if r.get("player_id")})

    lid = str((league.get("league") or {}).get("i") or "")
    if not (lid and kb_email and kb_password):
        print("Liga-ID oder Kickbase-Zugangsdaten fehlen, Reparatur nicht moeglich.")
        return

    print(f"REBUILD_POINTS {targets}: {len(all_ids)} Spieler, Login bei Kickbase...")
    kb_session = kb_login(kb_email, kb_password)
    if not kb_session:
        print("Login fehlgeschlagen, Reparatur abgebrochen.")
        return
    detail, failed = kb_fetch_pool_points(kb_session, lid, all_ids)
    if failed:
        print(f"  {len(failed)} Spieler ohne Antwort, deren Zeilen bleiben unveraendert.")

    my_manager_name = ((league.get("my_identity") or {}).get("manager_name") or "ich")
    stamp_by_nr, final_by_nr = {}, {}
    for r in hist_p:
        nr_r = str(r.get("nr"))
        if nr_r not in stamp_by_nr and r.get("archived_at"):
            stamp_by_nr[nr_r] = r["archived_at"]
        if nr_r not in final_by_nr and r.get("final"):
            final_by_nr[nr_r] = r["final"]
    now_stamp = datetime.now(TZ).isoformat(timespec="seconds")

    rows_by_key = {(str(r.get("nr")), r.get("player_id")): r for r in hist_p}
    wanted = (sorted({_nr_of(r) for r in hist_p if _nr_of(r)}
                     | {i + 1 for info in detail.values()
                        for i in range(len(season_ph(info)))})
              if targets == "all" else list(targets))

    updated = created = 0
    new_rows = []
    for pid in all_ids:
        info = detail.get(pid)
        if not info:
            continue
        # "ph" kommt neuester Spieltag zuerst, umgedreht ist Index 0 der
        # erste Spieltag (siehe backfill_all_matchdays).
        ph = season_ph(info)
        if not ph:
            continue
        base = base_by_id.get(pid) or {}
        for nr_i in wanted:
            if nr_i < 1 or nr_i > len(ph):
                continue  # dieser Spieler hat fuer den Spieltag keine Historie
            cum = 0.0
            for entry in ph[:nr_i]:
                if entry.get("hp") and entry.get("p") is not None:
                    cum += entry["p"]
            last_entry = ph[nr_i - 1]
            md_pts = (last_entry["p"] if last_entry.get("hp")
                      and last_entry.get("p") is not None else 0)
            row = rows_by_key.get((str(nr_i), pid))
            if row is None:
                mv = num(base.get("mv"))
                sq = squad_by_id.get(pid)
                row = {
                    "nr": nr_i,
                    "archived_at": stamp_by_nr.get(str(nr_i), now_stamp),
                    "player_id": pid,
                    "player": base.get("name") or base.get("n"),
                    "position": base.get("position_text"),
                    "team": base.get("team") or base.get("tn"),
                    "market_value": int(mv) if mv is not None else "",
                    "prob": base.get("prob", ""),
                    "status": base.get("status_text", ""),
                    "acquired": (sq or {}).get("acquired", ""),
                    "purchase_price": int(sq["purchase_price"])
                    if sq and num(sq.get("purchase_price")) is not None else "",
                    "owner": (my_manager_name if pid in squad_by_id
                              else (base.get("owner_name") or "")),
                    "final": final_by_nr.get(str(nr_i), FINAL_MARK),
                }
                new_rows.append(row)
                created += 1
            else:
                updated += 1
            mv_row = _numf(row.get("market_value"))
            if mv_row is None:
                mv_row = num(base.get("mv"))
            row["season_points"] = int(cum)
            row["matchday_points"] = int(md_pts)
            row["avg_matchday_points"] = round(cum / nr_i, 1)
            row["matchday_points_per_mio"] = (round(md_pts / (mv_row / 1_000_000), 1)
                                              if mv_row else "")
            # Einsatzsekunden: fuer den AKTUELLSTEN Spieltag beschreibt die
            # heutige Saisonsumme "sec" genau diesen Stand, die darf also
            # gesetzt werden - und rettet damit die Minuten des NAECHSTEN
            # Spieltags, der sonst wieder ohne Vergleichsstand dastuende.
            # Fuer aeltere reparierte Spieltage gibt es keine Quelle (siehe
            # Docstring), da bleibt beides leer statt falsch.
            sec_now = num(info.get("sec"))
            row["season_seconds"] = (int(sec_now) if nr_i == len(ph)
                                     and sec_now is not None else "")
            row["matchday_seconds"] = ""

    if not updated and not created:
        print("Nichts zu tun, keine passenden Zeilen gefunden.")
        return

    all_rows = sorted(hist_p + new_rows, key=lambda r: (_nr_of(r), str(r.get("player_id"))))
    csv_p = render_csv(PLAYER_FIELDS, all_rows)
    print(f"\nSpieltage {wanted}: {updated} Zeilen neu berechnet, {created} neu angelegt, "
          f"CSV jetzt {len(all_rows)} Zeilen / {len(csv_p)} Zeichen")
    print("  Die Einsatzsekunden dieser Spieltage sind geleert, sie sind aus "
          "'sec' nicht rekonstruierbar.")

    if dry:
        print("\nDRY_RUN, nichts geschrieben. Vorschau:")
        probe = [r for r in all_rows if _nr_of(r) in (wanted if wanted else [])][:5]
        print(render_csv(PLAYER_FIELDS, probe))
        return

    good, err = gh_put(repo, token, "data/history_players.csv", csv_p,
                       f"Reparatur: Spieltage {wanted} aus ph neu berechnet")
    print(f"  {'OK  ' if good else 'FAIL'} data/history_players.csv" +
          (f" - {err}" if err else ""))
    if not good:
        sys.exit("Reparatur nicht geschrieben.")


# Spieltagspunkte Spieltag 4 je Manager, von Kai am 13.10. aus der Tabelle
# der Kickbase-App abgelesen ("Tabelle #4"). Gegenprobe: Saisonpunkte nach
# Spieltag 3 + diese Werte ergeben fuer alle 11 Manager exakt die
# Spieltag-5-Punkte, die Kickbase selbst als "mdp" meldet.
LIGA_MD4 = {
    "nico": 1814, "Kai": 1180, "Paul Block": 1065, "Felix": 891,
    "Clainsman": 836, "Jonnhji": 831, "MicheleFerra": 819,
    "schwungzent": 788, "Aaron": 683, "1. FC Infantino": 631, "Maurice": 589,
}


def run_liga_nachtrag(repo, token, dry):
    """Fuellt die Luecken in history_league.csv:
      - Spieltag 1: matchday_points = season_points (erster Spieltag)
      - Spieltag 4: komplette Zeilen aus LIGA_MD4 (season_points = Spieltag 3
        + Spieltagspunkte, Platz daraus; Teamwert und Budget unbekannt, leer)
      - Spieltag 5: matchday_points = season_points 5 - season_points 4
    Idempotent: vorhandene Werte bleiben, ein zweiter Lauf aendert nichts."""
    hist_l = parse_csv(gh_read(repo, token, "data/history_league.csv"), LEAGUE_FIELDS)
    if not hist_l:
        sys.exit("history_league.csv nicht lesbar, Abbruch.")
    by_nr = {}
    for r in hist_l:
        by_nr.setdefault(str(r.get("nr")), []).append(r)
    changed = 0

    for r in by_nr.get("1", []):
        if r.get("matchday_points", "") == "" and r.get("season_points", "") != "":
            r["matchday_points"] = r["season_points"]
            changed += 1

    sp3 = {r["manager"]: int(r["season_points"]) for r in by_nr.get("3", [])
           if r.get("season_points", "") != ""}
    me3 = {r["manager"]: r.get("is_me", "") for r in by_nr.get("3", [])}
    if not by_nr.get("4"):
        missing = [m for m in LIGA_MD4 if m not in sp3]
        if missing:
            sys.exit(f"Manager ohne Spieltag-3-Zeile: {missing}, Abbruch.")
        sp4 = {m: sp3[m] + LIGA_MD4[m] for m in LIGA_MD4}
        stamp = datetime.now(TZ).isoformat(timespec="seconds")
        ordered = sorted(sp4, key=lambda m: -sp4[m])
        for rank, m in enumerate(ordered, 1):
            hist_l.append({
                "nr": "4", "archived_at": stamp, "rank": rank, "manager": m,
                "season_points": sp4[m], "matchday_points": LIGA_MD4[m],
                "team_value": "", "is_me": me3.get(m, ""), "budget": "",
                "final": FINAL_MARK,
            })
            changed += 1
        by_nr["4"] = [r for r in hist_l if str(r.get("nr")) == "4"]

    sp4 = {r["manager"]: int(r["season_points"]) for r in by_nr.get("4", [])
           if r.get("season_points", "") != ""}
    for r in by_nr.get("5", []):
        if r.get("matchday_points", "") == "" and r["manager"] in sp4 \
                and r.get("season_points", "") != "":
            r["matchday_points"] = int(r["season_points"]) - sp4[r["manager"]]
            changed += 1

    hist_l.sort(key=lambda r: (_nr_of(r), int(r.get("rank") or 99)))
    print(f"LIGA_NACHTRAG: {changed} Werte ergaenzt")
    for r in hist_l:
        if str(r.get("nr")) in ("4", "5"):
            print(f"  Spieltag {r['nr']}: {r['rank']:>2}. {r['manager']:16} "
                  f"{r['season_points']:>5} gesamt, {r['matchday_points']:>5} am Spieltag")
    if not changed:
        print("Nichts zu tun, schon nachgetragen.")
        return
    if dry:
        print("DRY_RUN, nichts geschrieben.")
        return
    good, err = gh_put(repo, token, "data/history_league.csv",
                       render_csv(LEAGUE_FIELDS, hist_l),
                       "Liga-Historie: Spieltag 4 und Spieltagspunkte 1/5 nachgetragen")
    print(f"  {'OK  ' if good else 'FAIL'} data/history_league.csv" + (f" - {err}" if err else ""))
    if not good:
        sys.exit("Nachtrag nicht geschrieben.")


def run_repair_1210(repo, token, dry):
    """Einmalreparatur der Archivschaeden rund um den 12.10.

    REBUILD_POINTS hat am 12.10. nur history_players.csv korrigiert. Uebrig:
      - history_league.csv, Spieltag 4: die Zeilen zeigen den Stand NACH
        Spieltag 5 (geschrieben vom alten, gezaehlten nr), die
        Spieltagspunkte darin sind die Summe aus zwei Spieltagen. Nicht
        rekonstruierbar, Kickbase liefert keine Managerpunkte je Spieltag,
        deshalb geloescht.
      - history_league.csv, Spieltag 5: matchday_points sind die Differenz
        zur kaputten Spieltag-4-Zeile, also nur Punktekorrekturen (15, -30,
        -77), deshalb geleert. season_points/rank/team_value stimmen.
      - history_players.csv, Spieltag 4: owner ist unbrauchbar (Kai mit 30
        Spielern, ein "ich"), deshalb geleert, lieber leer als falsch.
      - Spieltag 4 und 5 standen nur vorlaeufig. Die Punkte stammen exakt
        aus "ph" und liegen mehr als eine Woche zurueck, also final = ja.
    Idempotent: ein zweiter Lauf findet nichts mehr zu tun."""
    hist_p = parse_csv(gh_read(repo, token, "data/history_players.csv"), PLAYER_FIELDS)
    hist_l = parse_csv(gh_read(repo, token, "data/history_league.csv"), LEAGUE_FIELDS)
    if not hist_p or not hist_l:
        sys.exit("Archiv nicht lesbar, Reparatur abgebrochen.")

    new_l = [r for r in hist_l if str(r.get("nr")) != "4"]
    deleted_l = len(hist_l) - len(new_l)
    cleared_md = cleared_owner = finalized = 0
    for r in new_l:
        if str(r.get("nr")) == "5":
            if r.get("matchday_points") not in ("", None):
                r["matchday_points"] = ""
                cleared_md += 1
            if is_provisional(r):
                r["final"] = FINAL_MARK
                finalized += 1
    for r in hist_p:
        nr_r = str(r.get("nr"))
        if nr_r == "4" and r.get("owner"):
            r["owner"] = ""
            cleared_owner += 1
        if nr_r in ("4", "5") and is_provisional(r):
            r["final"] = FINAL_MARK
            finalized += 1

    print(f"REPAIR_1210: {deleted_l} Managerzeilen Spieltag 4 geloescht, "
          f"{cleared_md} Spieltagspunkte Spieltag 5 geleert, "
          f"{cleared_owner} owner Spieltag 4 geleert, "
          f"{finalized} Zeilen auf final gesetzt")
    if not (deleted_l or cleared_md or cleared_owner or finalized):
        print("Nichts zu tun, schon repariert.")
        return
    if dry:
        print("DRY_RUN, nichts geschrieben.")
        return
    ok = True
    for path, content in (("data/history_players.csv", render_csv(PLAYER_FIELDS, hist_p)),
                          ("data/history_league.csv", render_csv(LEAGUE_FIELDS, new_l))):
        good, err = gh_put(repo, token, path, content,
                           "Reparatur Archiv Spieltag 4/5 (12.10.)")
        print(f"  {'OK  ' if good else 'FAIL'} {path}" + (f" - {err}" if err else ""))
        ok = ok and good
    if not ok:
        sys.exit("Reparatur nicht vollstaendig geschrieben.")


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


# Stand von history_players.csv vor dem versehentlichen BACKFILL_ALL-Lauf
# vom 13.10. (Commit "Reparatur Archiv Spieltag 4/5 (12.10.)" im Daten-Repo).
RESTORE_1310_REF = "d0c5bb9bf0c322a39d4b2ca68a72fe4f838dfc91"
RESTORE_1310_FIELDS = ("market_value", "prob", "status", "owner", "final")


def restore_1310(repo, token):
    """Macht den versehentlichen BACKFILL_ALL-Lauf vom 13.10. rueckgaengig,
    soweit er Schaden angerichtet hat: er hat 199 Zeilen (Spieltag 3 und 5)
    komplett neu geschrieben und dabei Marktwert, Status, prob, owner und
    final mit dem Stand von HEUTE ueberschrieben. Diese fuenf Spalten kommen
    aus der Version davor zurueck. Die dabei nachgetragenen Punkte bleiben,
    die stimmen. Gibt (Zeilen, Anzahl zurueckgesetzter Zellen) zurueck."""
    current = parse_csv(gh_read(repo, token, "data/history_players.csv"), PLAYER_FIELDS)
    before = parse_csv(gh_read(repo, token, "data/history_players.csv",
                               ref=RESTORE_1310_REF), PLAYER_FIELDS)
    if not current or not before:
        sys.exit("Archiv oder Vorversion nicht lesbar, Reparatur abgebrochen.")
    by_key = {(r.get("nr"), r.get("player_id")): r for r in before}
    restored = 0
    for r in current:
        old = by_key.get((r.get("nr"), r.get("player_id")))
        if not old:
            continue
        for f in RESTORE_1310_FIELDS:
            if (old.get(f) or "") != "" and r.get(f) != old.get(f):
                r[f] = old[f]
                restored += 1
    print(f"REPAIR_1310: {restored} Zellen (Marktwert, Status, prob, owner, final) "
          "auf den Stand vor dem Fehllauf zurueckgesetzt.")
    return current, restored


FINAL_DELAY_HOURS = 26   # Anstoss letztes Spiel + 2h Spiel + 24h fuer Kickbase-Korrekturen


def final_gate(league, now_utc, window_ok):
    """Darf der endgueltige Lauf jetzt schreiben? -> (ok, Begruendung, Spieltag).

    Grundlage ist league["schedule"]["current_matchday"] aus kickbase_dump.py
    (echte Anstosszeiten und Spielstatus aller 9 Spiele). Endgueltig wird ein
    Spieltag, sobald alle 9 Spiele abgepfiffen sind UND seit dem letzten
    Anstoss FINAL_DELAY_HOURS vergangen sind. Die Wartezeit ist Absicht:
    Kickbase korrigiert Punkte noch Tage spaeter (am 13.10. gesehen: 15, -30,
    -77 Punkte zwei Tage nach dem Spieltag). Damit ist es egal, ob ein
    Spieltag Fr-So, mit Montagsspiel oder als englische Woche laeuft, und
    egal, wann GitHub den Lauf startet - der Nachholer nach jedem Volllauf
    trifft das Fenster bis zum naechsten Spieltag sicher.

    Fehlt der Spielplan (aeltere league.json, oder weniger als 9 Spiele
    bekannt), gilt wie bisher das feste Fenster Mo 23 Uhr bis Di 18 Uhr."""
    cur = ((league.get("schedule") or {}).get("current_matchday")) or {}
    if (cur.get("matches_known") or 0) < 9 or not cur.get("last_kickoff"):
        return (window_ok,
                "kein vollstaendiger Spielplan in league.json, festes Fenster "
                f"Mo 23 bis Di 18 Uhr: {'offen' if window_ok else 'zu'}", None)
    day = cur.get("day")
    if not cur.get("all_finished"):
        return False, f"Spieltag {day} ist noch nicht komplett abgepfiffen", day
    try:
        last = datetime.fromisoformat(str(cur["last_kickoff"]).replace("Z", "+00:00"))
    except Exception:
        return window_ok, "Anstosszeit nicht lesbar, festes Fenster", None
    ready = last + timedelta(hours=FINAL_DELAY_HOURS)
    if now_utc < ready:
        return (False, f"Spieltag {day} abgepfiffen, endgueltig erst ab "
                f"{ready.astimezone(TZ):%d.%m. %H:%M} Uhr (Korrekturen abwarten)", day)
    return True, f"Spieltag {day} komplett abgepfiffen, wird endgueltig", day


def fill_gaps(repo, token, league, kb_email, kb_password, dry,
              hist_p=None, pending_changes=0):
    """FILL_GAPS: fuellt im ganzen Archiv rueckwirkend, ohne Vorhandenes
    zu zerstoeren:
      - matchday_minutes fuer jede Zeile aus dem performance-Endpunkt
        (exakte Einsatzminuten je Spieltag, auch fuer Spieltag 4, wo die
        Sekunden verloren sind, und fuer Spieltag 1/2, wo matchday_seconds
        nur eine 50/50-Naeherung ist)
      - leere matchday_points/season_points/avg_matchday_points aus "ph"
        (betrifft v.a. 113 Zeilen von Spieltag 3 aus der Zeit vor dem
        15.09.-Fix). Anders als REBUILD_POINTS bleiben die Sekundenspalten
        dabei unangetastet.
    Idempotent, ein zweiter Lauf aendert nichts mehr.

    hist_p und pending_changes kommen von restore_1310(): dann werden die
    schon reparierten Zeilen weiterverarbeitet und alles in einem Commit
    geschrieben."""
    if hist_p is None:
        hist_p = parse_csv(gh_read(repo, token, "data/history_players.csv"), PLAYER_FIELDS)
    if not hist_p:
        sys.exit("history_players.csv nicht lesbar, Abbruch.")
    lid = str((league.get("league") or {}).get("i") or "")
    if not (lid and kb_email and kb_password):
        sys.exit("Liga-ID oder Kickbase-Zugangsdaten fehlen, FILL_GAPS nicht moeglich.")
    ids = sorted({r["player_id"] for r in hist_p if r.get("player_id")})
    print(f"FILL_GAPS: {len(ids)} Spieler, Login bei Kickbase...")
    kb_session = kb_login(kb_email, kb_password)
    if not kb_session:
        sys.exit("Login fehlgeschlagen, FILL_GAPS abgebrochen.")
    detail, failed = kb_fetch_pool_points(kb_session, lid, ids)
    if failed:
        print(f"  {len(failed)} Spieler ohne Antwort, deren Zeilen bleiben unveraendert.")

    filled_min = filled_pts = filled_lineup = 0
    no_minutes = set()
    for r in hist_p:
        info = detail.get(r.get("player_id"))
        nr_r = _nr_of(r)
        if not info or not nr_r:
            continue
        minutes = (info.get("minutes") or {})
        if not minutes:
            no_minutes.add(r["player_id"])
        if nr_r in minutes and str(r.get("matchday_minutes", "")) != str(minutes[nr_r]):
            r["matchday_minutes"] = minutes[nr_r]
            filled_min += 1
        lineup = (info.get("lineup") or {})
        if nr_r in lineup and r.get("lineup_status", "") != lineup[nr_r]:
            r["lineup_status"] = lineup[nr_r]
            filled_lineup += 1
        for col in ("goals", "assists"):
            vals = info.get(col) or {}
            if nr_r in vals and str(r.get(col, "")) != str(vals[nr_r]):
                r[col] = vals[nr_r]
                filled_lineup += 1
        ph = season_ph(info)
        if r.get("matchday_points", "") == "" and 0 < nr_r <= len(ph):
            entry = ph[nr_r - 1]
            md = entry["p"] if entry.get("hp") and entry.get("p") is not None else 0
            cum = sum(e["p"] for e in ph[:nr_r] if e.get("hp") and e.get("p") is not None)
            r["matchday_points"] = int(md)
            if r.get("season_points", "") == "":
                r["season_points"] = int(cum)
            if r.get("avg_matchday_points", "") == "":
                r["avg_matchday_points"] = round(cum / nr_r, 1)
            mv = _numf(r.get("market_value"))
            if mv and r.get("matchday_points_per_mio", "") == "":
                r["matchday_points_per_mio"] = round(md / (mv / 1_000_000), 1)
            filled_pts += 1

    cpi = str((league.get("overview") or {}).get("cpi") or "1")
    filled_raw = fill_raw_points(kb_session, lid, cpi, hist_p)
    rest_raw = sum(1 for r in hist_p if str(r.get("raw_points", "")) == ""
                   and (_numf(r.get("matchday_minutes")) or 0) > 0)
    print(f"FILL_GAPS: {filled_raw} Zeilen mit Rohpunkten gefuellt"
          + (f", {rest_raw} noch offen (naechster Lauf)" if rest_raw else ""))
    print(f"FILL_GAPS: {filled_min} Zeilen mit Einsatzminuten gefuellt/korrigiert, "
          f"{filled_lineup} Zeilen mit Startelf/Einwechslung gefuellt, "
          f"{filled_pts} Zeilen mit fehlenden Spieltagspunkten gefuellt, "
          f"{len(no_minutes)} Spieler ohne Minutendaten aus 'performance'.")
    counts = {}
    for r in hist_p:
        if r.get("lineup_status"):
            counts[r["lineup_status"]] = counts.get(r["lineup_status"], 0) + 1
    print(f"  Verteilung lineup_status: {counts}")
    if not (filled_min or filled_pts or filled_lineup or filled_raw or pending_changes):
        print("Nichts zu tun.")
        return
    if dry:
        print("DRY_RUN, nichts geschrieben. Vorschau:")
        sample = [r for r in hist_p if r.get("matchday_minutes") not in ("", None)][:5]
        print(render_csv(PLAYER_FIELDS, sample))
        return
    good, err = gh_put(repo, token, "data/history_players.csv",
                       render_csv(PLAYER_FIELDS, hist_p),
                       "Archiv: Einsatzminuten je Spieltag und fehlende Punkte nachgetragen")
    print(f"  {'OK  ' if good else 'FAIL'} data/history_players.csv" + (f" - {err}" if err else ""))
    if not good:
        sys.exit("FILL_GAPS nicht geschrieben.")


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
    rebuild_points = parse_rebuild_targets(os.environ.get("REBUILD_POINTS"))
    provisional = os.environ.get("PROVISIONAL") == "1"
    repair_1210 = os.environ.get("REPAIR_1210") == "1"
    fill_gaps_mode = os.environ.get("FILL_GAPS") == "1"
    repair_1310 = os.environ.get("REPAIR_1310") == "1"
    if repair_1310:
        fill_gaps_mode = True   # Reparatur laeuft immer zusammen mit dem Nachtrag
    if not (repo and token):
        sys.exit("DATA_REPO und DATA_TOKEN muessen gesetzt sein.")

    if fix_ph:
        # Reine CSV-Korrektur, kein Zeitfenster, kein Kickbase-Login noetig.
        hist_p = parse_csv(gh_read(repo, token, "data/history_players.csv"), PLAYER_FIELDS)
        run_fix_ph_order(repo, token, hist_p, dry)
        return

    if repair_1210:
        # Ebenfalls reine CSV-Korrektur, siehe run_repair_1210().
        run_repair_1210(repo, token, dry)
        return

    if os.environ.get("LIGA_NACHTRAG") == "1":
        run_liga_nachtrag(repo, token, dry)
        return

    now_local = datetime.now(TZ)
    check_final_gate, window_ok = False, False
    if not force and not backfill_all and not rebuild_points and not fill_gaps_mode:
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
            # Fenster Montag 23 Uhr bis Dienstag 18 Uhr statt nur Montag
            # 23 Uhr: GitHub startet geplante Laeufe oft Stunden zu spaet oder
            # gar nicht (der Mo-22:00-Lauf am 12.10. kam erst Di 03:41). Mit
            # dem starren Fenster wurde seit Spieltag 3 kein Spieltag mehr
            # endgueltig, das war die Ursache des Spieltag-4/5-Schadens.
            # Zusaetzlich startet jeder Volllauf diesen Lauf als Nachholer
            # (Job "archiv-nachholen" in kickbase-full.yml), es reicht also,
            # wenn IRGENDEIN Lauf ins Fenster faellt. Ende 18 Uhr, weil
            # Dienstagsspiele einer englischen Woche fruehestens 18:30
            # anstossen. Mehrfache Laeufe im Fenster sind harmlos: nach dem
            # ersten findet die Aenderungspruefung unten nichts Neues mehr.
            #
            # Seit 13.10. ist dieses Fenster nur noch der Rueckfall: liegt
            # in league.json ein Spielplan (schedule, aus kickbase_dump.py),
            # entscheidet final_gate() anhand der echten Abpfiffe, siehe dort.
            wd, h = now_local.weekday(), now_local.hour
            window_ok = (wd == 0 and h >= 23) or (wd == 1 and h < 18)
            check_final_gate = True
    print(f"Ortszeit {now_local:%A, %d.%m.%Y %H:%M}"
          + (" (PROVISIONAL)" if provisional else ""))

    league = gh_read(repo, token, "data/league.json")
    squad = gh_read(repo, token, "data/squad.json")
    if not (league and squad):
        sys.exit("league.json oder squad.json nicht lesbar.")
    league = json.loads(league)
    squad = json.loads(squad)

    expected_day = None
    if check_final_gate:
        ok, reason, expected_day = final_gate(league, datetime.now(timezone.utc), window_ok)
        print(f"Endgueltiger Lauf: {reason}")
        if not ok:
            print("Nichts zu tun.")
            return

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
    # Drei verschiedene Fragen, drei verschiedene Staende - genau das war
    # vorher in einem Topf und die Ursache des Fehlers vom 12.10.:
    #
    #   1. "Gibt es ueberhaupt etwas Neues zu schreiben?" -> gegen den
    #      letzten ENDGUELTIGEN Stand. Nur so wird eine vorlaeufige Zeile am
    #      Montag noch auf endgueltig hochgestuft, auch wenn sich seit dem
    #      vorlaeufigen Lauf keine Punktzahl mehr geaendert hat.
    #   2. "Welcher Spieltag ist das?" -> aus "ph" gelesen, weiter unten.
    #   3. "Wogegen wird die Differenz gebildet?" -> gegen den direkten
    #      Vorspieltag, vorlaeufige Zeilen eingeschlossen, ebenfalls unten.
    last_archived_nr = last_nr(hist_p)      # inkl. vorlaeufig, fuer die Lueckenwarnung
    final_p = only_final(hist_p)
    final_l = only_final(hist_l)
    prev_final_nr = last_nr(final_p)
    final_pts_by_id, _ = last_points_by_id(final_p)
    final_mgr = snapshot(final_l, last_nr(final_l), "manager", "season_points")
    _, archived_count = last_points_by_id(hist_p)
    provisional_pending = [r for r in hist_p if is_provisional(r)]
    print(f"Bisher archiviert: bis Spieltag {last_archived_nr} "
          f"(endgueltig bis {prev_final_nr}), "
          f"{len(hist_p)} Spielerzeilen, {len(hist_l)} Managerzeilen"
          + (f", davon {len(provisional_pending)} noch vorlaeufig fuer "
             f"Spieltag {provisional_pending[0]['nr']}" if provisional_pending else ""))

    if fill_gaps_mode:
        rows, restored = restore_1310(repo, token) if repair_1310 else (None, 0)
        fill_gaps(repo, token, league, kb_email, kb_password, dry,
                  hist_p=rows, pending_changes=restored)
        return

    if backfill_all:
        backfill_all_matchdays(repo, token, league, squad_players, hist_p,
                               kb_email, kb_password, dry)
        return

    if rebuild_points:
        rebuild_points_matchdays(repo, token, league, squad_players, hist_p,
                                 kb_email, kb_password, rebuild_points, dry)
        return

    # Kein neuer Spieltag? Dann nicht anhaengen, und schon gar nicht bei
    # Kickbase einloggen und 449 Spieler abfragen. Waehrend einer
    # Laenderspielpause aendert sich keine einzige Saisonpunktzahl, und ein
    # Archiv mit Leerzeilen waere schlimmer als eine Luecke. Die Pruefung
    # laeuft bewusst nur auf dem Kader (schon geladen, kostenlos).
    #
    # Vorlaeufige Laeufe vergleichen gegen den letzten archivierten Stand
    # INKLUSIVE vorlaeufiger Zeilen. Vorher sah jeder Wochenendlauf eine
    # "Aenderung" gegen den alten endgueltigen Stand, loggte sich ein, fragte
    # 465 Spieler ab und schrieb neu, auch in der Laenderspielpause (so
    # entstand am 13.10. die Spieltag-5-Zeile aus reinen Punktekorrekturen).
    # Der endgueltige Lauf vergleicht weiter gegen den letzten endgueltigen
    # Stand, nur so wird eine vorlaeufige Zeile noch hochgestuft.
    if provisional:
        base_pts_by_id, _ = last_points_by_id(hist_p)
        base_mgr = snapshot(hist_l, last_nr(hist_l), "manager", "season_points")
    else:
        base_pts_by_id, base_mgr = final_pts_by_id, final_mgr
    if prev_final_nr and not skip_change_check:
        squad_prev = {str(p.get("i")): base_pts_by_id[str(p.get("i"))]
                      for p in squad_players if str(p.get("i")) in base_pts_by_id}
        changed = [p for p in squad_players
                   if num(p.get("p")) is not None
                   and str(p.get("i")) in squad_prev
                   and abs(num(p["p"]) - squad_prev[str(p.get("i"))]) > 0.001]
        # Nur STEIGENDE Saisonpunkte zaehlen als neuer Spieltag. Beim
        # Liga-Reset zur Saisonhaelfte fallen sie auf (fast) 0 - das ist kein
        # neuer Spieltag und darf den letzten nicht mit 0 Punkten
        # ueberschreiben.
        mgr_changed = any(
            num(u.get("sp")) is not None and u.get("n") in base_mgr
            and num(u["sp"]) - base_mgr[u["n"]] > 0.001
            for u in ranking
        )
        if not changed and not mgr_changed:
            print("Keine einzige Punktzahl hat sich seit dem letzten "
                  + ("archivierten" if provisional else "endgueltigen")
                  + " Stand geaendert. Nichts angehaengt.")
            return
        print(f"{len(changed)} Kaderspieler mit veraenderter Punktzahl seit "
              f"Spieltag {prev_final_nr}")
    elif skip_change_check:
        print("TESTLAUF: Spieltag-Pruefung uebersprungen (kein echter Spieltag). "
              "Login und Pool-Abfrage laufen live, DRY_RUN verhindert das Schreiben.")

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
    kb_session = None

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

    # ---- Spieltagsnummer: gelesen, nicht gezaehlt ----
    # Frueher stand hier nr = (letzter ENDGUELTIGER Spieltag) + 1. Das ist am
    # 12.10. krachend schiefgegangen: der endgueltige Montagslauf fuer
    # Spieltag 4 fiel am 05.10. in den GitHub-Actions-Ausfall, im Archiv
    # stand Spieltag 4 also nur vorlaeufig. only_final() hat diese Zeilen
    # weggefiltert, der Lauf kam auf 3+1=4 und hat Spieltag 5 in die Zeilen
    # von Spieltag 4 geschrieben - mit einer Sekunden-Differenz ueber zwei
    # Spieltage (Vidovic 167 Minuten, Hansen 161). Eine gezaehlte Nummer ist
    # nur so verlaesslich wie die Lueckenlosigkeit der Laeufe, und die ist
    # nicht garantiert. "ph" dagegen hat genau einen Eintrag je bisher
    # gespieltem Spieltag, das IST Kickbases eigene Zaehlung.
    nr, agree, seen = matchday_number_from_ph(pool_points)
    if nr is None:
        sys.exit(
            "Spieltagsnummer nicht bestimmbar: keine Punktehistorie ('ph') "
            "abrufbar, weil Login oder Spielerabfrage fehlgeschlagen sind. "
            "Es wird nichts archiviert - eine geratene Nummer wuerde einen "
            "fremden Spieltag ueberschreiben, und genau das war der Fehler "
            "vom 12.10. Der naechste Lauf holt es nach, die Punkte liefert "
            "'ph' ohnehin rueckwirkend exakt.")
    print(f"Spieltag laut Kickbase-Punktehistorie: {nr} "
          f"({agree} von {seen} abgefragten Spielern mit dieser Laenge)")
    if expected_day is not None and nr != expected_day:
        sys.exit(f"Punktehistorie sagt Spieltag {nr}, der Spielplan sagt "
                 f"{expected_day}. Bei so einem Widerspruch wird nichts "
                 "endgueltig geschrieben, der naechste Lauf versucht es erneut.")

    if last_archived_nr and nr > last_archived_nr + 1:
        fehlend = ",".join(str(x) for x in range(last_archived_nr + 1, nr))
        print(f"  ACHTUNG: Spieltag {fehlend} fehlt im Archiv (Lauf ausgefallen). "
              f"Dieser Lauf schreibt NUR Spieltag {nr} und verschmilzt nichts: "
              "die Punkte kommen exakt aus 'ph', die Einsatzsekunden bleiben "
              "leer, weil der Vergleichsstand vom direkten Vorspieltag fehlt. "
              f"Das Fehlende danach mit REBUILD_POINTS={fehlend} nachziehen.")
    elif nr <= last_archived_nr:
        print(f"  Spieltag {nr} ist schon archiviert, die vorhandene Zeile "
              "wird ersetzt (normal bei einem zweiten Lauf am selben Spieltag).")

    # ---- Vergleichsstand fuer die Differenzen ----
    # Nur Zeilen von ECHT frueheren Spieltagen, und gebildet wird eine
    # Differenz nur, wenn der Vergleichsstand genau von nr-1 stammt (siehe
    # build_row). Sonst bleibt die Spalte leer, statt die Summe mehrerer
    # Spieltage vorzutaeuschen - lieber leer als falsch, wie beim Rest des
    # Archivs auch.
    prev_pts_by_id = last_value_by_id(hist_p, "season_points", before_nr=nr)
    prev_secs_by_id = last_value_by_id(hist_p, "season_seconds", before_nr=nr)
    prev_mgr = snapshot(hist_l, nr - 1, "manager", "season_points")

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
            # Punkte je Spieltag aus dem performance-Endpunkt, Index 0 =
            # Spieltag 1 (siehe season_ph, "ph" reicht nur fuenf Spieltage).
            for i, entry in enumerate(season_ph(live)):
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
            prev = prev_pts_by_id.get(pid)
            if prev and prev[1] == nr - 1:
                # Differenz NUR gegen den direkten Vorspieltag. Liegt der
                # letzte archivierte Stand weiter zurueck (ausgefallener
                # Lauf), steckten frueher mehrere Spieltage in dieser einen
                # Zahl - jetzt bleibt sie lieber leer.
                md = season - prev[0]
            elif pid not in archived_count and ap is not None and abs(season - ap) < 0.001:
                # p == ap heisst: genau ein Spieltag gespielt (fuer diesen
                # Spieler die allererste Archivzeile), die Saisonsumme IST
                # der Spieltagswert. Kein Schaetzen, sondern ablesbar.
                md = season
        # Schnitt gegen die Spieltagsnummer, nicht gegen die Anzahl
        # vorhandener Archivzeilen: nach Spieltag nr sind nr Spieltage
        # gespielt, egal wie oft dieser Spieler archiviert wurde. So rechnet
        # es backfill_all_matchdays auch, vorher liefen die beiden
        # auseinander, sobald ein Lauf fehlte.
        avg = round(season / nr, 1) if season is not None and nr else ""
        # Einsatzsekunden: exakte Differenz zum direkten Vorspieltag. Fehlt
        # der (erste Zeile des Spielers, oder ein Spieltag dazwischen fehlt
        # im Archiv), bleibt die Spalte leer. Ein ph-Aequivalent gibt es
        # hier nicht, "sec" liefert Kickbase nur als Saisonsumme, deshalb
        # ist eine Differenz ueber mehrere Spieltage nicht reparierbar und
        # darf gar nicht erst entstehen.
        prev_sec = prev_secs_by_id.get(pid)
        md_sec = (sec - prev_sec[0]
                  if (sec is not None and prev_sec and prev_sec[1] == nr - 1)
                  else None)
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
            "matchday_minutes": ((live or {}).get("minutes") or {}).get(nr, ""),
            "lineup_status": ((live or {}).get("lineup") or {}).get(nr, ""),
            "goals": ((live or {}).get("goals") or {}).get(nr, ""),
            "assists": ((live or {}).get("assists") or {}).get(nr, ""),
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
    if kb_session and lid:
        cpi = str((league.get("overview") or {}).get("cpi") or "1")
        n_raw = fill_raw_points(kb_session, lid, cpi, new_p)
        print(f"  Rohpunkte fuer {n_raw} Zeilen von Spieltag {nr}")

    if pool_failed:
        print(f"  {len(pool_failed)} Pool-Spieler ohne Saisonpunkte diese Woche "
              f"(einzelne Abfrage fehlgeschlagen), Basisdaten trotzdem archiviert.")

    my_place = (league.get("league") or {}).get("pl")
    my_uid = str((league.get("my_identity") or {}).get("user_id") or "")
    budget = num((league.get("me") or {}).get("b"))
    new_l = []
    for u in sorted(ranking, key=lambda x: x.get("spl") or 99):
        sp = num(u.get("sp"))
        # Bevorzugt ueber die feste user_id (Feld i), wie im Dump seit 24.09.;
        # spl == league.pl kann bei einem Platzwechsel auf den falschen
        # Manager zeigen. Der Platzvergleich bleibt nur Rueckfall.
        is_me = (str(u.get("i")) == my_uid) if my_uid else (u.get("spl") == my_place)
        # "mdp" in der Tabelle sind Kickbases eigene Spieltagspunkte des
        # aktuellen Spieltags (am 13.10. fuer alle 11 Manager gegen das
        # Archiv geprueft, exakt). Vorrang vor der Differenz zum Vortag, die
        # bei einer Archivluecke mehrere Spieltage zusammenzaehlt oder bei
        # Punktkorrekturen nur das Korrekturrauschen zeigt.
        if num(u.get("mdp")) is not None:
            md = num(u["mdp"])
        else:
            md = (sp - prev_mgr[u["n"]]) if (sp is not None and u.get("n") in prev_mgr) else ""
            # Negative Differenz = Liga-Reset dazwischen, nicht berechenbar
            if md != "" and md < 0:
                md = ""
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
    if provisional and any(not is_provisional(r) for r in replaced_p + replaced_l):
        # Ein verspaeteter Wochenendlauf (z.B. erst Di 03 Uhr) darf einen
        # schon endgueltig archivierten Spieltag nicht auf vorlaeufig
        # zurueckstufen.
        print(f"  Spieltag {nr} ist bereits endgueltig archiviert, ein "
              "vorlaeufiger Lauf ueberschreibt das nicht. Nichts geschrieben.")
        return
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
