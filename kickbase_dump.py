#!/usr/bin/env python3
"""
Kickbase RAW DATA DUMP.

Philosophy: this script does NOT analyse anything. It logs into Kickbase,
pulls every endpoint that carries useful signal, strips the noise, and
publishes compact JSON to a public data repo. All interpretation happens later,
in the Cowork briefing session.

"Raw" here means un-interpreted, not un-filtered: image URLs, duplicate
nesting and long historical tails get dropped so the files stay small
enough to actually be read back. Every number that could inform a decision
is kept.

Reliability notes (why this version exists):
  * Every HTTP call now retries on 429/5xx and connection resets with
    exponential backoff. A single flaky response used to silently produce
    a hole in the data or kill the run outright.
  * A light run REQUIRES the previous full dump to carry history forward.
    Previously, if that read failed, the run happily overwrote market.json
    and squad.json with history-free records - the data got poorer with
    every failed read. It now aborts instead, leaving the good files alone.
  * Previous data is read from the repo first, from the gist second.
  * The process exits non-zero when nothing was published, so a red run in
    the Actions log actually means something.

Required secrets:
  KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
Published to two places on purpose:
  GIST_ID/GIST_TOKEN   - secret gist, the private primary source
  DATA_REPO/DATA_TOKEN - public repo, the always-readable fallback
The briefing tries the gist first and only falls back if that route is
blocked, so the data stays private whenever possible without ever leaving
the daily run without data.
"""

import base64
import csv
import hashlib
import io
import json
import os
import re
import statistics
import sys
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter

try:
    from urllib3.util.retry import Retry
except ImportError:  # very old urllib3
    from requests.packages.urllib3.util.retry import Retry

BASE = "https://api.kickbase.com/v4"
TIMEOUT = 25

# Image/asset fields - pure bytes, zero decision value.
NOISE_KEYS = {
    "pim", "uim", "tim", "lim", "cpim", "f", "im", "fb",
    "profile", "profileBig", "teamCover", "cover",
}

MV_HISTORY_DAYS = 21      # enough to see a trend, not a novel
PERF_MATCHDAYS = 5        # recent form

# Kalibriert von Kai (Feature-Request 24.09.): Startbudget aller Manager zu
# Saisonbeginn, bevor irgendein Transfer stattfand.

# Marktwert-Segmente fuer bid_profiles (Kai, 24.09., Feature-Request), (von,
# bis) in Euro, bis=None heisst nach oben offen.
BID_PROFILE_SEGMENTS = [
    (0, 3_000_000),
    (3_000_000, 10_000_000),
    (10_000_000, 20_000_000),
    (20_000_000, None),
]
FORM_KEYS_MAX = 6         # numeric fields kept per matchday
ACTIVITY_WINDOW_DAYS = 30 # how far back the transfer history should reach
ACTIVITY_MAX_PAGES = 6    # hard stop so a chatty league cannot run away
MANAGER_TRANSFER_MAX_PAGES = 60   # /managers/{uid}/transfer, Abbruch spaetestens hier

# Archive seit 29.10. (siehe main, Abschnitt LIGA-ARCHIVE)
EVENT_TYPES = {17: "spieltagssieger", 22: "login_bonus", 26: "erfolg",
               32: "mvp_auto_verkauf"}
EVENT_FIELDS = ["event_id", "at", "type", "type_name", "manager", "player",
                "player_id", "amount", "matchday", "detail"]
MANAGER_TRANSFER_FIELDS = ["manager", "user_id", "at", "kind", "player",
                           "player_id", "price"]
LINEUP_FIELDS = ["nr", "manager", "user_id", "matchday_points", "player_ids"]

# TRANSFER_BACKFILL=1 raises both of these for one manual run, so the
# persistent history_transfers.csv can be seeded as far back as Kickbase's
# activitiesFeed still goes. Normal runs use the small numbers above -
# they only need to catch whatever is NEW since the last run (light: 30
# min ago, full: a few hours ago), the persistent CSV carries the rest.
TRANSFER_BACKFILL_WINDOW_DAYS = 365
TRANSFER_BACKFILL_MAX_PAGES = 250   # 250*200 = 50000 events, still a hard stop

TRANSFER_FIELDS = [
    "event_id", "at", "kind", "player", "player_id", "team", "buyer",
    "seller", "price", "market_value_at_transfer", "overpay", "overpay_pct",
    "mv_source",
]

# history_my_bids.csv: jedes eigene Gebot, auch die verlorenen, damit sich
# das Bietverhalten kalibrieren laesst (siehe merge_my_bids_archive). Ein
# Gebot ist so lange "dieselbe Zeile", wie player_id+expires_at gleich
# bleiben - ein hoeheres Nachgebot auf dieselbe Auktion aktualisiert die
# Zeile, statt eine zweite anzulegen. BID_RESOLVE_MAX_DAYS begrenzt, wie
# lange nach Ablauf noch nach dem Ausgang gesucht wird, damit ein Spieler,
# der Wochen spaeter nochmal den Besitzer wechselt, nicht faelschlich als
# Ausgang dieses laengst vergangenen Gebots gilt.
MY_BID_FIELDS = [
    "player_id", "player", "team", "position", "bid_amount",
    "market_value_at_bid", "bid_vs_mv_pct", "competing_offers", "expires_at",
    "first_seen", "last_seen_open", "status", "resolved_at",
    "resolved_price", "resolved_buyer", "resolved_note",
]
BID_RESOLVE_MAX_DAYS = 14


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


def _new_session():
    s = requests.Session()
    adapter = HTTPAdapter(max_retries=_build_retry(), pool_maxsize=20)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


session = _new_session()
github = _new_session()
_probe_log = []


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def scalars(d):
    """Keep only flat, meaningful values from a dict."""
    if not isinstance(d, dict):
        return {}
    return {
        k: v for k, v in d.items()
        if not isinstance(v, (dict, list)) and k not in NOISE_KEYS
    }


def prune_deep(obj, _depth=0):
    """Drop noise keys but KEEP nested structure.

    scalars() is wrong for things like the activity feed, where the payload
    that matters (which player, what price, who bought) sits in a nested
    object - flattening leaves nothing but timestamps."""
    if _depth > 6:
        return None
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in NOISE_KEYS:
                continue
            if isinstance(v, (dict, list)):
                sub = prune_deep(v, _depth + 1)
                if sub:
                    out[k] = sub
            else:
                out[k] = v
        return out
    if isinstance(obj, list):
        return [x for x in (prune_deep(i, _depth + 1) for i in obj) if x]
    return obj


def find_longest_list(obj, _depth=0):
    """Locate the main data array in a response of unknown shape."""
    if _depth > 6:
        return None
    best = None
    if isinstance(obj, list):
        best = obj
        # A list can still wrap a longer series (e.g. seasons -> matchdays).
        for item in obj:
            cand = find_longest_list(item, _depth + 1)
            if cand is not None and len(cand) > len(best):
                best = cand
    elif isinstance(obj, dict):
        for v in obj.values():
            cand = find_longest_list(v, _depth + 1)
            if cand is not None and (best is None or len(cand) > len(best)):
                best = cand
    return best


def tail_series(payload, n):
    """Last n entries of whatever time series this response carries,
    reduced to flat values."""
    series = find_longest_list(payload)
    if not series:
        return None
    out = []
    for item in series[-n:]:
        if isinstance(item, dict):
            out.append(scalars(item))
        elif not isinstance(item, list):
            out.append(item)
    return out or None


def compact_mv_history(payload, n):
    """Market value history as a bare number sequence.

    Writing out 21 {date, value} objects per player costs ~1 KB each and
    blows up the file; the trend only needs the ordered values plus the
    first date, which the reader can index by day."""
    series = tail_series(payload, n)
    if not series:
        return None
    values, first_date = [], None
    for entry in series:
        if not isinstance(entry, dict):
            continue
        val = entry.get("mv")
        if val is None:
            val = next((v for v in entry.values() if isinstance(v, (int, float))), None)
        if val is None:
            continue
        values.append(val)
        if first_date is None:
            first_date = entry.get("dt") or entry.get("d") or next(
                (v for v in entry.values() if isinstance(v, str)), None
            )
    if not values:
        return None
    return {"from": first_date, "days": len(values), "values": values}


def parse_minutes(v):
    """Einsatzminuten aus "mp". Kickbase liefert sie im performance-Endpunkt
    als Text wie "90'" statt als Zahl - genau deshalb fielen sie bis 13.10.
    beim reinen Zahlenfilter in compact_form() heraus. Nachspielzeit-
    Schreibweisen wie "45+2'" werden zusammengezaehlt."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    digits = re.findall(r"\d+", str(v))
    return sum(int(d) for d in digits) if digits else None


def current_season_matchdays(payload):
    """Die Spieltagsliste der LAUFENDEN Saison aus einer performance-Antwort.

    Die Antwort enthaelt eine Liste je Saison (und je Liga, bei Zugaengen
    aus dem Ausland). Bis 13.10. nahm tail_series() einfach die LAENGSTE
    Liste - das ist zu Saisonbeginn immer die abgeschlossene Vorsaison mit
    34 Spieltagen, recent_form zeigte deshalb bei jedem Spieler die
    Spieltage 30-34 der Vorsaison. Jetzt gewinnt die Liste mit dem
    juengsten Spieldatum ("md"), ersatzweise die mit einem "cur"-Eintrag."""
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

    def rank(entries):
        dates = [str(e.get("md")) for e in entries if e.get("md")]
        has_cur = any(e.get("cur") is True for e in entries)
        return (max(dates) if dates else "", has_cur)

    return max(candidates, key=rank)


def lineup_status(entry, minutes):
    """Rolle am Spieltag aus "st" im performance-Endpunkt, gleiche Logik
    wie lineup_status() in kickbase_history.py: st=5 Startelf, st=3
    eingewechselt (immer mit Ereignis k=[8]), st=4 Bank (immer 0'), st=0/1
    ohne Minuten gemeinsam als nicht_im_kader (nicht unterscheidbar)."""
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


# Spaetester Anstoss je Spieltag der laufenden Bundesliga-Saison, gesammelt
# aus den performance-Abfragen des Volllaufs (jeder Spieler bringt alle 34
# Termine seines Clubs mit, "md"). Daraus ergibt sich, wann Kickbase einen
# Spieltag abrechnet, und welche Spieltage vor einem Liga-Reset lagen.
MATCHDAY_KICKOFFS = {}


def _iso_utc(v):
    """Zeitstempel als vergleichbarer UTC-ISO-Text ("Z" -> "+00:00")."""
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(
            timezone.utc).isoformat()
    except Exception:
        return str(v)


def note_kickoffs(payload):
    for e in current_season_matchdays(payload):
        day, md = e.get("day"), e.get("md")
        if isinstance(day, int) and md:
            if str(md) > MATCHDAY_KICKOFFS.get(day, ""):
                MATCHDAY_KICKOFFS[day] = str(md)


def compact_form(payload, n):
    """Letzte n GESPIELTE Spieltage der laufenden Saison, flach. "mp" wird
    zu ganzen Minuten umgerechnet (siehe parse_minutes).

    Die Saisonliste enthaelt auch alle kommenden Spieltage bis Saisonende
    (mdst = 0, Termine bis Mai). Ohne Filter landeten am 13.10. die
    ungespielten Spieltage 30-34 in recent_form. Gezaehlt wird deshalb nur,
    was abgepfiffen ist (mdst = 2) oder schon Einsatzminuten hat."""
    season = current_season_matchdays(payload)
    played = [e for e in season
              if e.get("mdst") == 2 or parse_minutes(e.get("mp"))]
    series = played[-n:]
    out = []
    for entry in series:
        rec = {
            k: v for k, v in entry.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        rec = dict(list(rec.items())[:FORM_KEYS_MAX])
        rec["day"] = entry.get("day")
        if entry.get("p") is not None:
            rec["p"] = entry.get("p")
        minutes = parse_minutes(entry.get("mp"))
        if minutes is not None:
            rec["mp"] = minutes
        status = lineup_status(entry, minutes)
        if status:
            rec["lineup_status"] = status
        # "k" = Schluesselereignisse des Spiels (1 Tor, 3 Vorlage). Listen
        # fielen bis 29.10. beim Zahlenfilter oben heraus.
        k = entry.get("k") if isinstance(entry.get("k"), list) else []
        if entry.get("mdst") == 2 or k:
            rec["g"] = k.count(1)
            rec["a"] = k.count(3)
        if entry.get("md"):
            rec["md"] = entry.get("md")
        out.append(rec)
    return out or None


# --------------------------------------------------------------------------
# api
# --------------------------------------------------------------------------

def login(email, password, attempts=3):
    """Log in, retrying a few times before giving up.

    The adapter already retries 429/5xx; this loop covers the rest (a reset
    connection mid-handshake, an occasional 401 while Kickbase rotates
    tokens). Only after every attempt has failed does the run die."""
    last = None
    for attempt in range(1, attempts + 1):
        try:
            r = session.post(
                f"{BASE}/user/login",
                json={"em": email, "pass": password, "loy": False, "rep": {}},
                headers={"Content-Type": "application/json"},
                timeout=TIMEOUT,
            )
        except Exception as e:
            last = f"Verbindungsfehler: {e}"
            print(f"  Login-Versuch {attempt}/{attempts} fehlgeschlagen: {last}")
            time.sleep(5 * attempt)
            continue

        if r.status_code == 200:
            data = r.json()
            token = data.get("tkn") or data.get("token")
            if token:
                session.headers.update({"Authorization": f"Bearer {token}"})
                return scalars(data.get("user") or {})
            last = f"Kein Token, Keys: {list(data.keys())}"
        else:
            last = f"status {r.status_code}: {r.text[:200]}"

        print(f"  Login-Versuch {attempt}/{attempts} fehlgeschlagen: {last}")
        if attempt < attempts:
            time.sleep(5 * attempt)

    sys.exit(f"Login endgueltig fehlgeschlagen. Letzter Fehler: {last}")


def try_get(path, note=""):
    """GET without raising. Records the outcome so we learn what exists."""
    try:
        r = session.get(f"{BASE}{path}", timeout=TIMEOUT)
    except Exception as e:
        _probe_log.append({"path": path, "status": "EXC", "ok": False,
                           "note": f"{note}: {type(e).__name__}"})
        return None
    ok = r.status_code == 200
    entry = {"path": path, "status": r.status_code, "ok": ok, "note": note}
    _probe_log.append(entry)
    if not ok:
        return None
    try:
        return r.json()
    except Exception:
        entry["ok"] = False
        return None


def find_league(name_query):
    data = try_get("/leagues/selection", "league list")
    if not data:
        sys.exit("Liga-Liste nicht abrufbar.")
    for entry in data.get("it", []):
        if name_query.lower() in (entry.get("n") or "").lower():
            return entry
    avail = ", ".join(e.get("n", "?") for e in data.get("it", []))
    sys.exit(f"Keine Liga passend zu '{name_query}'. Verfuegbar: {avail}")


# --------------------------------------------------------------------------
# per-player enrichment
# --------------------------------------------------------------------------

STATUS_TEXT = {
    0: "fit", 1: "verletzt", 2: "angeschlagen", 4: "Aufbautraining",
    8: "gesperrt (Rot)", 16: "gesperrt (Gelb-Rot)", 32: "gesperrt (5. Gelbe)",
    64: "nicht im Kader", 128: "nicht in der Liga", 256: "fehlt",
}
POSITION_TEXT = {1: "TW", 2: "ABW", 3: "MF", 4: "ST"}


def derive_metrics(rec):
    """Pre-compute the arithmetic the briefing would otherwise redo by hand.

    These are facts, not judgements - the interpretation still happens in
    the briefing. Computing them here removes a whole class of silent
    arithmetic and field-mix-up errors."""
    # Unambiguous display name so first/last names can't be recombined wrongly.
    full = " ".join(
        p for p in [str(rec.get("fn") or "").strip(), str(rec.get("n") or "").strip()] if p
    )
    if full:
        rec["name"] = full
    rec["position_text"] = POSITION_TEXT.get(rec.get("pos"), "?")
    rec["status_text"] = STATUS_TEXT.get(rec.get("st"), f"unbekannt({rec.get('st')})")

    ap, mv = rec.get("ap"), rec.get("mv")
    if isinstance(ap, (int, float)) and isinstance(mv, (int, float)) and mv:
        rec["eff_points_per_mio"] = round(ap / (mv / 1_000_000), 1)

    hist = (rec.get("mv_history") or {}).get("values") or []
    if len(hist) >= 2 and hist[-2]:
        rec["mv_change_24h"] = hist[-1] - hist[-2]
        rec["mv_change_24h_pct"] = round((hist[-1] / hist[-2] - 1) * 100, 2)
    if len(hist) >= 8 and hist[-8]:
        rec["mv_change_7d"] = hist[-1] - hist[-8]
        rec["mv_change_7d_pct"] = round((hist[-1] / hist[-8] - 1) * 100, 2)
    if len(hist) >= 3 and hist[0]:
        rec["mv_change_period"] = hist[-1] - hist[0]
        rec["mv_change_period_pct"] = round((hist[-1] / hist[0] - 1) * 100, 2)

    form = rec.get("recent_form") or []
    if form:
        # Abgeschlossene Spieltage (mdst == 2) ohne "mp" heissen: nicht
        # eingesetzt, also 0 Minuten. Ohne mdst-Angabe zaehlt nur, was ein
        # "mp" hat, statt einen noch laufenden Spieltag als 0 zu werten.
        mins = [f["mp"] if isinstance(f.get("mp"), (int, float)) else 0
                for f in form
                if isinstance(f.get("mp"), (int, float)) or f.get("mdst") == 2]
        pts = [f.get("p") for f in form if isinstance(f.get("p"), (int, float))]
        if mins:
            rec["minutes_last_matchdays"] = sum(mins)
            rec["appearances_last_matchdays"] = sum(1 for m in mins if m > 0)
            rec["matchdays_counted"] = len(mins)
        if pts:
            rec["points_recent_avg"] = round(sum(pts) / len(pts), 1)
        if any("g" in f for f in form):
            rec["goals_last_matchdays"] = sum(f.get("g") or 0 for f in form)
            rec["assists_last_matchdays"] = sum(f.get("a") or 0 for f in form)
        roles = [f.get("lineup_status") for f in form if f.get("lineup_status")]
        if roles:
            rec["starts_last_matchdays"] = roles.count("startelf")
            rec["subs_last_matchdays"] = roles.count("eingewechselt")
            rec["bench_last_matchdays"] = roles.count("bank")

    # A player with zero minutes across every recorded matchday is not
    # buyable regardless of what his status flag claims.
    if rec.get("matchdays_counted") and rec.get("appearances_last_matchdays") == 0:
        rec["no_recent_appearances"] = True

    return rec


def enrich_player(lid, pid, base_fields):
    """Base entry + detail + recent market value trend + recent form."""
    rec = dict(base_fields)

    detail = try_get(f"/leagues/{lid}/players/{pid}", "detail")
    if detail:
        for k, v in scalars(detail).items():
            rec.setdefault(k, v)

    hist = try_get(f"/leagues/{lid}/players/{pid}/marketvalue/92", "mv history")
    if hist:
        compact = compact_mv_history(hist, MV_HISTORY_DAYS)
        if compact:
            rec["mv_history"] = compact

    perf = try_get(f"/leagues/{lid}/players/{pid}/performance", "performance")
    if perf:
        note_kickoffs(perf)
        compact = compact_form(perf, PERF_MATCHDAYS)
        if compact:
            rec["recent_form"] = compact

    return derive_metrics(rec)


def player_base(p, include_market_fields=False):
    """Flatten a market/squad entry, keeping the owner and any bids.

    scalars() drops every nested value, which is right for image blobs and
    wrong for the offers array - the one place where existing bids live.
    Anything nested that is not pure noise is preserved here explicitly."""
    out = scalars(p)
    owner = p.get("u")
    if isinstance(owner, dict):
        out["owner_id"] = owner.get("i")
        out["owner_name"] = owner.get("n")

    # Bids live in "ofs". The API also personalises each listing: uop/uoid
    # carry MY standing offer, which is how the third-party tools show open
    # bids. Both were being deleted as "nested noise".
    offers = p.get("ofs")
    if isinstance(offers, list) and offers:
        out["offers"] = [prune_deep(o) for o in offers]
    if p.get("uop") is not None:
        out["my_bid"] = p.get("uop")
        out["my_bid_user_id"] = p.get("uoid")

    # Keep any other nested payload we have not classified, so a future
    # field cannot vanish silently the way offers did.
    leftovers = {
        k: prune_deep(v) for k, v in p.items()
        if isinstance(v, (dict, list)) and k not in NOISE_KEYS
        and k not in ("u", "offers", "ofs", "of", "bids", "o")
    }
    if leftovers:
        out["_nested"] = leftovers
    return out


# --------------------------------------------------------------------------
# collection
# --------------------------------------------------------------------------

def carry_over(prev_players, rec):
    """Reuse expensive fields from the last full run.

    A light run skips the per-player detail/history/performance calls (three
    requests per player), so those values are lifted from the previous dump.
    They change slowly; the volatile numbers come fresh from the listing."""
    old = prev_players.get(str(rec.get("i")))
    if not old:
        return rec
    for key in ("mv_history", "recent_form", "ap", "p", "sec", "points_recent_avg",
                "minutes_last_matchdays", "appearances_last_matchdays",
                "matchdays_counted", "no_recent_appearances",
                "purchase_price", "purchased_at", "acquired",
                "owner_history_count"):
        if key not in rec and key in old:
            rec[key] = old[key]
    return rec


def _has_details(prev_players, pid):
    """Hat der letzte Stand fuer diesen Spieler schon die teuren Felder?
    Nicht nur "war schon da": ein Spieler, der zwischen zwei Volllaeufen
    gekauft oder gelistet wurde, steht auch im naechsten Schnelllauf-Stand
    noch ohne Details drin und muss trotzdem nachgeladen werden."""
    old = prev_players.get(str(pid))
    if not (old and old.get("mv_history")):
        return False
    # recent_form vom 13.10. mit ungespielten Spieltagen (mdst = 0, siehe
    # compact_form) gilt als veraltet und wird einmal neu geholt.
    return not any(f.get("mdst") == 0 for f in (old.get("recent_form") or []))


def index_by_id(payload):
    return {
        str(p.get("i")): p
        for p in ((payload or {}).get("players") or [])
        if p.get("i")
    }


def _match_own_ranking_row(ranking_rows, my_uid, my_place):
    """Finds Kai's own row in the ranking list. Prefers the stable user_id
    (Feld i) once known; only falls back to spl == league.pl, which can be
    briefly stale mid-run during a rank change (observed 21.09.: matched
    "nico" instead of Kai) - see the my_identity note in collect() for the
    full story. Returns (row_or_None, match_note)."""
    if my_uid:
        row = next((r for r in ranking_rows if r.get("i") == my_uid), None)
        if row:
            return row, "user_id (Feld i in der ranking-Zeile) == my_identity.user_id"
    row = next((r for r in ranking_rows if r.get("spl") == my_place), None)
    return row, ("spl == league.pl (user_id noch nicht bekannt oder "
                "ranking-Zeile nicht gefunden)")


WEEKDAYS_DE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
BERLIN = ZoneInfo("Europe/Berlin")


def _local_label(iso):
    """'2026-10-16T18:30:00Z' -> 'Fr 16.10. 20:30' (Ortszeit Berlin)."""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(BERLIN)
    except Exception:
        return None
    return f"{WEEKDAYS_DE[dt.weekday()]} {dt:%d.%m. %H:%M}"


def build_schedule(lid, probes, team_names, now):
    """Spielplan aus dem Detail-Endpunkt je eines Spielers pro Verein.

    /leagues/{lid}/players/{pid} liefert in "mdsum" fuer den Verein des
    Spielers den aktuellen Spieltag ("cur": true) und die zwei folgenden,
    je mit Gegner (t1 = Heim, t2 = Gast), Anstoss ("md", UTC) und Status
    ("mdst": 0 = nicht begonnen, 2 = abgepfiffen, dazwischen laeuft). Am
    13.10. in einer echten Antwort gesehen. Ein Spieler je Verein reicht
    also fuer den kompletten Spielplan rund um jetzt: hoechstens 18
    Abfragen.

    Gibt (schedule fuer league.json, {tid: naechste Spiele}, genutzte
    Probe-IDs) zurueck, oder (None, {}, {}) wenn nichts abrufbar war."""
    matches, used = {}, {}
    for tid, pid in sorted(probes.items()):
        if team_names and tid not in team_names:
            continue
        d = try_get(f"/leagues/{lid}/players/{pid}", "schedule probe")
        entries = (d or {}).get("mdsum") or []
        if not entries:
            continue
        used[tid] = pid
        for e in entries:
            day, t1, t2 = e.get("day"), str(e.get("t1") or ""), str(e.get("t2") or "")
            if not isinstance(day, int) or not t1 or not t2:
                continue
            matches[(day, t1, t2)] = {
                "day": day, "home_tid": t1, "away_tid": t2,
                "home": team_names.get(t1, t1), "away": team_names.get(t2, t2),
                "kickoff": e.get("md"), "kickoff_local": _local_label(e.get("md")),
                "status": e.get("mdst"), "cur": e.get("cur") is True,
                "score": (f"{e.get('t1g')}:{e.get('t2g')}"
                          if e.get("mdst") in (1, 2) else None),
            }
    if not matches:
        return None, {}, {}

    by_day = {}
    for m in matches.values():
        by_day.setdefault(m["day"], []).append(m)

    def summary(day):
        ms = sorted(by_day.get(day) or [], key=lambda m: str(m["kickoff"]))
        if not ms:
            return None
        kicks = [str(m["kickoff"]) for m in ms if m["kickoff"]]
        return {
            "day": day,
            "matches_known": len(ms),
            "first_kickoff": kicks[0] if kicks else None,
            "first_kickoff_local": _local_label(kicks[0]) if kicks else None,
            "last_kickoff": kicks[-1] if kicks else None,
            "last_kickoff_local": _local_label(kicks[-1]) if kicks else None,
            "started": any(m["status"] not in (0, None) for m in ms),
            "all_finished": len(ms) >= 9 and all(m["status"] == 2 for m in ms),
            "matches": [{k: m[k] for k in ("home", "away", "kickoff_local",
                                           "status", "score")} for m in ms],
        }

    cur_days = [m["day"] for m in matches.values() if m["cur"]]
    current = max(cur_days) if cur_days else min(by_day)
    upcoming = sorted(d for d, ms in by_day.items()
                      if all(m["status"] == 0 for m in ms)
                      and all(str(m["kickoff"] or "9") > now.isoformat()[:19]
                              for m in ms))
    nxt = upcoming[0] if upcoming else None
    schedule = {
        "fetched_at": now.isoformat(),
        "teams_covered": len(used),
        "current_matchday": summary(current),
        "next_matchday": summary(nxt) if nxt is not None else None,
        "zero_point_deadline": summary(nxt)["first_kickoff"] if nxt is not None else None,
        "zero_point_deadline_local": (summary(nxt)["first_kickoff_local"]
                                      if nxt is not None else None),
        "note": (
            "Aus dem Detail-Endpunkt je eines Spielers pro Verein (mdsum). "
            "current_matchday = laufender bzw. zuletzt gespielter Spieltag, "
            "all_finished = alle 9 Spiele abgepfiffen (status 2). "
            "next_matchday = naechster noch nicht begonnener Spieltag. "
            "zero_point_deadline = dessen erster Anstoss: bis dahin muss das "
            "Budget im Plus sein (0-Punkte-Regel). status: 0 nicht begonnen, "
            "2 abgepfiffen, sonst laufend. Zeiten *_local in Ortszeit Berlin."
        ),
    }

    team_next = {}
    for m in sorted(matches.values(), key=lambda m: (m["day"], str(m["kickoff"]))):
        if m["status"] == 2:
            continue
        for tid, opp, home in ((m["home_tid"], m["away"], True),
                               (m["away_tid"], m["home"], False)):
            team_next.setdefault(tid, []).append({
                "day": m["day"], "opponent": opp, "home": home,
                "kickoff_local": m["kickoff_local"],
            })
    return schedule, team_next, used


def collect(league_entry, me_user, state=None, mode="full", prev=None,
           backfill_transfers=False):
    lid = league_entry["i"]
    cpi = league_entry.get("cpi", "1")
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    state = state if isinstance(state, dict) else {}
    listing_state = state.get("listings") or {}
    new_listing_state = {}
    light = mode == "light"
    prev = prev or {}
    prev_market = index_by_id(prev.get("market"))
    prev_squad = index_by_id(prev.get("squad"))

    # ---- league level ----
    league = {
        "fetched_at": stamp,
        "league": scalars(league_entry),
        "me_user": me_user,
        "me": scalars(try_get(f"/leagues/{lid}/me", "own status") or {}),
        "overview": scalars(try_get(f"/leagues/{lid}/overview", "overview") or {}),
    }

    # Fetched first: the tid -> club name map is needed by the activity feed
    # and by every player row further down.
    team_names = {}
    comp_rank = try_get(f"/competitions/{cpi}/ranking", "competition ranking")
    if comp_rank and isinstance(comp_rank.get("it"), list):
        table_rows = [scalars(t) for t in comp_rank["it"]]
        league["bundesliga_table"] = table_rows
        for t in table_rows:
            if t.get("tid") and t.get("tn"):
                team_names[str(t["tid"])] = t["tn"]
        league["team_names"] = team_names

    # League rules were being guessed by the analysis side. They are right
    # there in the API: mppu = squad limit, mpst = players per club.
    me_raw = league.get("me") or {}
    ov = league.get("overview") or {}
    rules = {
        "max_squad_size": me_raw.get("mppu") or ov.get("mppu"),
        "max_players_per_club": me_raw.get("mpst") or ov.get("mpst"),
        "start_budget": ov.get("b"),
        "matchdays_total": ov.get("mgm"),
        "current_matchday": ov.get("mgc"),
        "credit_line_share_of_team_value": 0.33,
        "note": (
            "max_squad_size/max_players_per_club/start_budget stammen direkt aus "
            "der API (Felder mppu, mpst, b). credit_line_share_of_team_value ist "
            "eine Kickbase-Standardregel (33 % des Teamwerts als Kreditrahmen) "
            "und nicht aus der API bestaetigt. Verkaufsbonus greift nur bei "
            "selbst gekauften Spielern mit Gewinn - siehe purchase_price_est "
            "und acquired in squad.json. WARNUNG zu matchdays_total/"
            "current_matchday (Felder mgm/mgc aus dem overview-Endpunkt): "
            "nachweislich falsch (zeigten 18 bzw. 11, waehrend die Bundesliga "
            "34 Spieltage hat und tatsaechlich erst Spieltag 4 gespielt war), "
            "vermutlich ein anderer Kickbase-interner Zaehler als der "
            "Bundesliga-Spieltag. NIEMALS als Spieltagsnummer verwenden. Die "
            "verlaessliche Zaehlung ist die Spalte nr in history_players.csv/"
            "history_league.csv."
        ),
    }
    league["rules"] = rules

    # Budget breakdown. Individual bids are not readable (the offers endpoint
    # is write-only, 405 on GET), but the committed amount is.
    budget = try_get(f"/leagues/{lid}/me/budget", "budget detail")
    if budget:
        league["budget_detail"] = {
            **scalars(budget),
            "note": (
                "b = freies Budget. pbaa = b minus die Summe aller offenen "
                "eigenen Gebote, also das Budget, das uebrig bleibt, WENN "
                "alle offenen Gebote zuschlagen (am 24.09. exakt nachgemessen: "
                "b - Summe offener Gebote = pbaa, auf den Cent genau). Kein "
                "\"gebundenes Kapital\" im Sinne einer Reservierung, sondern "
                "eine Worst-Case-Vorschau. pbas = b plus Verkaufswert aller "
                "selbst gelisteten Spieler (je Spieler das hoehere von "
                "Marktwert und echtem Mitspieler-Angebot, am 25.09. "
                "nachgemessen), kommt 1:1 aus der API. Ohne eigene Listings "
                "ist pbas gleich b. Kein Kreditrahmen enthalten. Einzelne Gebote gibt "
                "die API nicht heraus (offers-Endpoint nur schreibend); die "
                "Zahl offener EIGENER Gebote je Listing steht als ofc in "
                "market.json (siehe Note dort, das ist keine Konkurrenzzahl)."
            ),
        }

    ranking = try_get(f"/leagues/{lid}/ranking", "table")
    if ranking:
        rows = []
        for u in (ranking.get("us") or []):
            row = scalars(u)
            # lp ist die Liste der elf aufgestellten Spieler-IDs, KEINE
            # Punktzahl. Als eigenes Feld fuehren, und matchday_points nur
            # setzen, wenn der Wert tatsaechlich numerisch ist (er ist es in
            # der Praxis nie, aber die API-Form ist nicht dokumentiert).
            lp = u.get("lp")
            row["lineup_player_ids"] = lp
            if isinstance(lp, (int, float)) and not isinstance(lp, bool):
                row["matchday_points"] = lp
            rows.append(row)
        league["ranking"] = rows

        # Before the first matchday every season score is zero. Every points
        # figure in this dump then describes LAST season, not current form -
        # a distinction that silently turns "efficiency" into nostalgia.
        season_points = [
            r.get("sp") for r in rows if isinstance(r.get("sp"), (int, float))
        ]
        started = any(sp > 0 for sp in season_points) if season_points else None
        league["season_started"] = started
        if started is False:
            league["season_warning"] = (
                "Der erste Spieltag dieser Saison wurde noch nicht gespielt. "
                "Alle Punktwerte (p, ap, points_recent_avg, recent_form, "
                "top_players_reference) stammen aus der VORSAISON und sagen "
                "nichts ueber die aktuelle Form oder Rolle im Team. "
                "Vereinswechsel, neue Trainer und Kaderrollen sind darin nicht "
                "abgebildet - Effizienzwerte deshalb nur als grober Anhaltspunkt "
                "verwenden und Einsatzchancen ueber aktuelle News pruefen."
            )

    # Feed shape is known from the endpoint probe: {"af": [ {..,"data":{..}} ]}.
    # Access it explicitly - the "longest list" heuristic silently returned
    # the wrong list here and stripped every entry down to its timestamp.
    # Type 15 carries the actual transfers: {"byr": buyer, "pn": player,
    # "trp": price paid}. Pull a deep page so the buying patterns of every
    # rival become visible, then separate the streams.
    # One page covered barely two days, which left the bidding profiles
    # resting on a handful of events. Page back until the window is covered.
    # TRANSFER_BACKFILL=1 (full run only, see main()) widens both limits for
    # one manual pull, to seed history_transfers.csv as far back as
    # Kickbase's feed still goes. A light run always stays at one page
    # regardless, it only has to catch what changed in the last 30 minutes.
    window_days = TRANSFER_BACKFILL_WINDOW_DAYS if backfill_transfers else ACTIVITY_WINDOW_DAYS
    max_pages = TRANSFER_BACKFILL_MAX_PAGES if backfill_transfers else ACTIVITY_MAX_PAGES
    items = []
    seen_ids = set()
    cutoff = now - timedelta(days=window_days)
    for page in range(1 if light else max_pages):
        chunk = try_get(
            f"/leagues/{lid}/activitiesFeed?start={page * 200}&max=200",
            f"activity feed p{page}",
        )
        rows_ = (chunk or {}).get("af")
        if not isinstance(rows_, list):
            rows_ = find_longest_list(chunk or {}) or []
        rows_ = [r for r in rows_ if isinstance(r, dict) and r.get("i") not in seen_ids]
        if not rows_:
            break
        for r in rows_:
            seen_ids.add(r.get("i"))
        items.extend(rows_)
        oldest = rows_[-1].get("dt")
        if oldest:
            try:
                if datetime.fromisoformat(oldest.replace("Z", "+00:00")) < cutoff:
                    break
            except Exception:
                pass
    league["activity_pages_fetched"] = len(items) // 200 + 1
    league["activity_window_days"] = window_days
    if items:

        transfers, mv_moves, other = [], [], []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            etype = entry.get("t")
            payload = entry.get("data") if isinstance(entry.get("data"), dict) else {}
            clean = {
                k: v for k, v in payload.items()
                if k not in NOISE_KEYS and not isinstance(v, (dict, list))
            }
            player = payload.get("pn") or " ".join(
                p for p in [str(payload.get("fn") or "").strip(),
                            str(payload.get("ln") or "").strip()] if p
            ) or None

            if etype == 15:
                buyer = payload.get("byr")
                seller = payload.get("slr") or payload.get("sen")
                # A type-15 event without a buyer is a sale back to Kickbase,
                # not a purchase by nobody. Labelling it wrong produced
                # "None kauft Malatini" in the log.
                if buyer:
                    kind = "kauf"
                elif seller:
                    kind = "verkauf"
                else:
                    kind = "verkauf_an_kickbase"
                transfers.append({
                    "event_id": entry.get("i"),
                    "at": entry.get("dt"),
                    "kind": kind,
                    "player": player,
                    "player_id": payload.get("pi"),
                    "team": team_names.get(str(payload.get("tid"))),
                    "buyer": buyer,
                    "seller": seller,
                    "price": payload.get("trp"),
                    "raw": clean,
                })
            elif etype == 32:
                # MVP-Auto-Verkauf: Kickbase verkauft den besten Spieler des
                # Spieltags automatisch zum Marktwert, das Geld bekommt der
                # Besitzer (slr). Steht in KEINER Transferliste der Manager,
                # nur hier im Feed, und der Feed reicht nur ~30 Tage - darum
                # landet er als eigene Art im dauerhaften Transferarchiv
                # (Pruefabruf vom 29.10.: nico +65,05 Mio fuer Olise).
                transfers.append({
                    "event_id": entry.get("i"),
                    "at": entry.get("dt"),
                    "kind": "auto_verkauf_mvp",
                    "player": player,
                    "player_id": payload.get("pi"),
                    "team": team_names.get(str(payload.get("tid"))),
                    "buyer": None,
                    "seller": payload.get("slr"),
                    "price": payload.get("trp"),
                    "raw": clean,
                })
                other.append({"at": entry.get("dt"), "type": etype, "data": clean,
                              "event_id": entry.get("i")})
            elif etype == 3:
                mv_moves.append({
                    "at": entry.get("dt"),
                    "player": player,
                    "player_id": payload.get("pi"),
                    "market_value": payload.get("mv"),
                })
            else:
                other.append({"at": entry.get("dt"), "type": etype, "data": clean,
                              "event_id": entry.get("i")})

        league["activity_transfers"] = transfers[:80]
        # Ungekuerzt fuer history_league_events.csv (main), wird vor dem
        # Schreiben von league.json wieder entfernt.
        league["_events_full"] = other
        # Uncapped, kept only long enough for main() to build/merge
        # history_transfers.csv from it, then popped back out before
        # league.json is written - the published file stays at 80 entries,
        # the persistent CSV gets everything this run actually saw.
        league["_transfers_full"] = transfers
        league["activity_market_moves"] = mv_moves[:30]
        league["activity_other"] = other[:15]

        # Deterministic buying profile per manager - who spends, how much,
        # how often. Facts only; the reading of them belongs in the briefing.
        profiles = {}
        for t in transfers:
            if t.get("kind") != "kauf":
                continue
            buyer, price = t.get("buyer"), t.get("price")
            if not buyer:
                continue
            prof = profiles.setdefault(buyer, {
                "purchases": 0, "total_spent": 0, "prices": [], "players": [],
            })
            prof["purchases"] += 1
            if isinstance(price, (int, float)):
                prof["total_spent"] += price
                prof["prices"].append(price)
            if t.get("player"):
                prof["players"].append(t["player"])
        for buyer, prof in profiles.items():
            prices = prof.pop("prices")
            prof["players"] = prof["players"][:12]
            if prices:
                prof["avg_price"] = round(sum(prices) / len(prices))
                prof["max_price"] = max(prices)
                prof["min_price"] = min(prices)
        league["transfers_by_buyer"] = profiles

        league["activity_types_seen"] = sorted(
            {e.get("t") for e in items if isinstance(e, dict) and e.get("t") is not None}
        )
        league["activity_note"] = (
            "activity_transfers = Transferereignisse (type 15) mit Feld kind: "
            "'kauf' (Kaeufer in buyer), 'verkauf' (Verkaeufer in seller) oder "
            "'verkauf_an_kickbase' (kein Gegenueber). price = gezahlter Betrag. "
            "activity_market_moves = reine Marktwert-Aenderungen (type 3). "
            "activity_other = Sonstiges, z.B. type 22 = Tagesbonus (bn = Betrag). "
            "transfers_by_buyer zaehlt nur echte Kaeufe."
        )

    lineup = try_get(f"/leagues/{lid}/lineup", "lineup")
    if lineup:
        league["lineup"] = scalars(lineup)
        lu_players = find_longest_list(lineup) or []
        league["lineup_players"] = [scalars(p) for p in lu_players[:20]]

    # Frueher stand hier /competitions/{cpi}/matchdays -> league["matchdays"].
    # Das lieferte nach scalars() nur {"day": 1..3, "mdln": ...}, ohne
    # Spiele und immer die ersten drei Spieltage der Saison - wertlos. Der
    # Spielplan kommt jetzt aus build_schedule() am Ende von collect().

    # Top scorers of the competition - shape is {"it":[{pi,n,tid,p,pos,...}]}.
    pool = try_get(f"/competitions/{cpi}/players", "top players")
    if pool:
        entries = pool.get("it")
        if not isinstance(entries, list):
            entries = find_longest_list(pool) or []
        flat = []
        for p in entries:
            rec = scalars(p)
            if team_names.get(str(rec.get("tid"))):
                rec["team"] = team_names[str(rec["tid"])]
            rec["position_text"] = POSITION_TEXT.get(rec.get("pos"), "?")
            flat.append(rec)
        flat.sort(key=lambda p: p.get("p") if isinstance(p.get("p"), (int, float)) else 0,
                  reverse=True)
        league["top_players_reference"] = flat[:30]
        league["top_players_note"] = (
            "Beste Spieler des Wettbewerbs nach Gesamtpunkten (p) als Vergleichsmassstab."
        )

    # ---- market (with per-player enrichment) ----
    market_raw = try_get(f"/leagues/{lid}/market", "market") or {}
    market_players = []
    light_enriched = []
    for p in (market_raw.get("it") or []):
        pid = p.get("i")
        base = player_base(p, include_market_fields=True)
        if light and _has_details(prev_market, pid):
            rec = derive_metrics(carry_over(prev_market, base))
        elif light and _has_details(prev_squad, pid):
            # Eigenes, frisch gelistetes Kaderspieler-Listing: die teuren
            # Felder liegen schon in squad.json.
            rec = derive_metrics(carry_over(prev_squad, base))
        elif pid:
            # Volllauf, oder im Schnelllauf ein seit dem letzten Volllauf NEU
            # gelisteter Spieler. Bis 13.10. blieb der im Schnelllauf bis zum
            # naechsten Volllauf (bis zu 9 Stunden) ohne Marktwertverlauf,
            # Form und Minuten - am 13.10. 15 von 56 Marktspielern, genau
            # die frischen Kaufkandidaten. Drei Abfragen je neuem Spieler.
            rec = enrich_player(lid, pid, base)
            if light:
                light_enriched.append(rec.get("name") or str(pid))
        else:
            rec = base
        if team_names.get(str(rec.get("tid"))):
            rec["team"] = team_names[str(rec["tid"])]

        # The raw countdown field was static across rebuilds and unusable.
        # Persist when a listing was first seen and derive an absolute
        # expiry, so the analysis side can reason about deadlines.
        key = f"{pid}|{rec.get('dt') or ''}"
        first_seen = listing_state.get(key) or stamp
        new_listing_state[key] = first_seen
        rec["first_seen_at"] = first_seen
        try:
            fs = datetime.fromisoformat(first_seen)
            rec["listing_age_hours"] = round(
                (now - fs).total_seconds() / 3600, 1
            )
        except Exception:
            fs = None

        # Nur Kickbase-eigene Listings haben ueberhaupt eine Restlaufzeit (das
        # Feld exs). Angebote von Mitspielern laufen nicht ab, dafuer gibt es
        # keinen Countdown in der API - eine Schaetzung ueber die Zeit seit
        # erster Sichtung war hier schlicht falsch, nicht nur ungenau.
        remaining = rec.get("exs") if isinstance(rec.get("exs"), (int, float)) else None
        if rec.get("owner_id"):
            rec["expires_at"] = None
            rec["expires_at_source"] = "Angebot eines Mitspielers, laeuft nicht ab"
        elif remaining and 0 < remaining < 7 * 86400:
            # Auf die volle Minute gerundet statt auf die Sekunde/Mikrosekunde
            # genau: "now" lag bei jedem Lauf ein paar Sekunden anders, und
            # dieselbe, weiterhin offene Auktion bekam dadurch bei jedem
            # erneuten Sehen ein neues expires_at - das brach den
            # Upsert-Schluessel (player_id, expires_at) in
            # history_my_bids.csv und erzeugte pro Lauf eine neue Zeile statt
            # die bestehende zu aktualisieren (Kai, 24.09., Bug 4: 98 Zeilen
            # im Archiv fuer nur 24 tatsaechlich verschiedene Gebote,
            # 17 Zeilen allein fuer einen einzigen Spieler mit
            # Sekunden-auseinanderliegenden expires_at-Werten). Minutenraster
            # reicht als Praezision voellig, ein Countdown in Sekunden ist
            # ohnehin nicht sinnvoll unterscheidbar.
            expiry = (now + timedelta(seconds=remaining)).replace(
                second=0, microsecond=0)
            rec["expires_at"] = expiry.isoformat()
            rec["expires_at_source"] = "api_restlaufzeit"
        else:
            rec["expires_at"] = None
            rec["expires_at_source"] = "kein Restlaufzeit-Feld von der API erhalten"
        rec.pop("sec", None)   # static, misleading, replaced by expires_at

        market_players.append(rec)
    market = {
        "fetched_at": stamp,
        "market_closed": market_raw.get("c"),
        "players": market_players,
        "offers_note": (
            "WICHTIG: ofc und offers zeigen NUR die eigenen Gebote. Kickbase ist "
            "eine VERDECKTE Auktion - fremde Gebote sind nicht sichtbar und "
            "stehen nirgends in diesen Daten. ofc=1 heisst 'ich habe ein Gebot "
            "abgegeben', NICHT 'ein Konkurrent bietet mit'. ofc=0 heisst nur, "
            "dass ich selbst kein Gebot habe. Die Konkurrenz laesst sich "
            "ausschliesslich indirekt schaetzen (Marktwerttrend, Attraktivitaet "
            "des Spielers, Bietverhalten der Mitspieler in transfers_by_buyer). "
            "In my_open_bids heisst genau dieser Wert zusaetzlich own_bid_count "
            "- der Name competing_offers dort ist irrefuehrend und bleibt nur "
            "aus Kompatibilitaet stehen, own_bid_count ist derselbe Wert "
            "unmissverstaendlich benannt."
        ),
    }

    # ---- own squad (with per-player enrichment) ----
    # Players I listed for sale myself show up on the market owned by me.
    # Identity-free approach: the squad endpoint returns MY players by
    # definition, so any market listing for a player I own is mine. The login
    # response carries no user id at all, which is why every id/name based
    # attempt silently matched nothing.
    squad_raw = try_get(f"/leagues/{lid}/squad", "own squad") or {}
    squad_entries = squad_raw.get("it") or []
    my_player_ids = {str(p.get("i")) for p in squad_entries if p.get("i")}

    my_listings = {}
    owner_names_seen = set()
    for p in market_players:
        if str(p.get("i")) in my_player_ids:
            my_listings[str(p.get("i"))] = p.get("prc")
            if p.get("owner_name"):
                owner_names_seen.add(p["owner_name"])

    # Whatever name those listings carry is my manager name - useful for
    # telling my own transfers apart from the rivals' in the feed.
    my_name = next(iter(owner_names_seen), None)
    my_uid = next(
        (p.get("my_bid_user_id") for p in market_players if p.get("my_bid_user_id")),
        None,
    )

    # Beides ist nur zufaellig da: my_name braucht ein eigenes Markt-Listing,
    # my_uid ein eigenes offenes Gebot, in dem Moment als der Dump lief. Ohne
    # beides bleibt my_identity leer, obwohl die Identitaet sich nicht
    # geaendert hat - nur gerade nichts davon sichtbar war. state["identity"]
    # merkt sich den zuletzt sicher ermittelten Wert ueber Laeufe hinweg
    # (gleiches Prinzip wie state["listings"] fuer first_seen_at), ein
    # frischer Fund ueberschreibt ihn, ein leerer Fund faellt einfach darauf
    # zurueck (Kai, 24.09., Bug 13).
    prev_identity = (state or {}).get("identity") or {}
    my_name = my_name or prev_identity.get("manager_name")
    my_uid = my_uid or prev_identity.get("user_id")

    # league.tv (Teamwert im league-Objekt) hinkt der echten Tabelle spuerbar
    # hinterher, teils um zweistellige Millionenbetraege. Die ranking-Zeile
    # ist tagesaktuell, darum place/season_points/team_value von dort holen.
    # Budget steht in der ranking-Zeile NICHT (dort existiert kein
    # entsprechendes Feld); me.b ist die einzige verlaessliche Quelle dafuer
    # und wird schon in kickbase_history.py so verwendet.
    #
    # Abgleich bevorzugt user_id (Feld i in jeder ranking-Zeile) statt
    # spl == league.pl: league.pl kann bei einem Tabellenplatzwechsel exakt
    # zwischen zwei fast gleichzeitigen Abfragen innerhalb desselben Laufs
    # kurz veraltet sein, dann matcht spl auf die Zeile eines anderen
    # Managers (am 21.09. beobachtet: Treffer auf "nico" statt Kai). Die
    # user_id aendert sich nie, ist also der robustere Schluessel, sobald sie
    # bekannt ist.
    my_place = (league.get("league") or {}).get("pl")
    ranking_rows = league.get("ranking") or []
    me_row, match_note = _match_own_ranking_row(ranking_rows, my_uid, my_place)
    league["my_identity"] = {
        "manager_name": my_name,
        "user_id": my_uid,
        "squad_size": len(my_player_ids),
        "place": me_row.get("spl") if me_row else my_place,
        "season_points": me_row.get("sp") if me_row else None,
        "team_value": me_row.get("tv") if me_row else None,
        "budget": (league.get("me") or {}).get("b"),
        "derived_from": (
            "Kader-IDs gegen Marktlistings; user_id aus uoid der eigenen "
            "Gebote, sonst aus state.json vom letzten Lauf uebernommen "
            f"(dieser Lauf: {match_note}); manager_name genauso mit "
            "state.json-Fallback; budget aus me.b (nicht aus ranking, dort "
            "gibt es kein Budget-Feld)."
        ),
    }

    # Open bids: every listing the API returned a personal offer price for.
    open_bids = [
        {
            "player": p.get("name"),
            "player_id": p.get("i"),
            "team": p.get("team"),
            "position": p.get("position_text"),
            "my_bid": p.get("my_bid"),
            "market_value": p.get("mv"),
            "bid_vs_mv_pct": round((p["my_bid"] / p["mv"] - 1) * 100, 1)
            if p.get("mv") else None,
            # "competing_offers" bleibt aus Kompatibilitaetsgruenden stehen
            # (Feldname wird vermutlich schon ausgelesen), ist aber trotz
            # offers_note oben ein irrefuehrender Name: der Wert zaehlt NUR
            # Kais eigene Gebote (0 oder 1), keine Konkurrenz. own_bid_count
            # ist derselbe Wert unter einem Namen, der nicht erst die Note
            # braucht, um richtig verstanden zu werden (Kai, 24.09., Bug 9).
            "competing_offers": p.get("ofc"),
            "own_bid_count": p.get("ofc"),
            "expires_at": p.get("expires_at"),
            "owner_name": p.get("owner_name"),
        }
        for p in market_players if p.get("my_bid") is not None
    ]
    league["my_open_bids"] = open_bids
    league["my_open_bids_total"] = sum(
        b["my_bid"] for b in open_bids if isinstance(b.get("my_bid"), (int, float))
    )

    squad_players = []
    for p in squad_entries:
        pid = p.get("i")
        base = player_base(p)
        is_new_in_squad = light and not _has_details(prev_squad, pid)
        if light and not is_new_in_squad:
            rec = derive_metrics(carry_over(prev_squad, base))
        elif pid:
            # Wie beim Markt: ein frisch gekaufter Spieler bekommt im
            # Schnelllauf sofort Details statt erst beim naechsten Volllauf.
            rec = enrich_player(lid, pid, base)
            if light:
                light_enriched.append(rec.get("name") or str(pid))
        else:
            rec = base
        if team_names.get(str(rec.get("tid"))):
            rec["team"] = team_names[str(rec["tid"])]
        rec["listed_by_me"] = str(pid) in my_listings
        if rec["listed_by_me"]:
            rec["my_asking_price"] = my_listings[str(pid)]

        # Sale bonuses only apply to players actually bought at a profit, so
        # the entry price matters. mvgl is the gain since purchase, which
        # makes the purchase price recoverable.
        gain = rec.get("mvgl")
        mv = rec.get("mv")
        if isinstance(gain, (int, float)) and isinstance(mv, (int, float)):
            rec["purchase_price_est"] = mv - gain
            rec["profit_vs_purchase"] = gain

        # The transfer history is authoritative: it names every owner and the
        # price paid, so "bought" vs "assigned at draft" stops being a guess.
        hist = None if (light and not is_new_in_squad) else try_get(
            f"/leagues/{lid}/players/{pid}/transferhistory", "transfer history"
        )
        entries = (hist or {}).get("it") or []
        mine = [e for e in entries if str(e.get("unm") or "") == str(my_name or "_")]
        if mine:
            last = mine[-1]
            rec["purchase_price"] = last.get("trp")
            rec["purchased_at"] = last.get("dt")
            rec["acquired"] = "gekauft"
            if isinstance(last.get("trp"), (int, float)) and isinstance(mv, (int, float)):
                rec["profit_vs_purchase_actual"] = mv - last["trp"]
        elif entries:
            rec["acquired"] = "zugelost_oder_uebernommen"
        elif not light or is_new_in_squad:
            rec["acquired"] = "unbekannt"

        if not light or is_new_in_squad:
            rec["owner_history_count"] = len(entries)

        squad_players.append(rec)
    squad = {
        "fetched_at": stamp,
        "players": squad_players,
        "listed_by_me_count": len(my_listings),
        "note": "listed_by_me=true bedeutet: von Kai selbst zum Verkauf gestellt.",
    }

    # ---- rivals (squad composition only, no deep history) ----
    rivals = []
    for u in ([] if light else ((ranking or {}).get("us", []) or [])):
        uid = u.get("i")
        if not uid:
            continue
        rec = {"user_id": uid, "name": u.get("n"), "ranking": scalars(u)}
        rsquad = try_get(f"/leagues/{lid}/managers/{uid}/squad", "rival squad")
        if rsquad:
            # derive_metrics() ergaenzt bei eigenem Kader/Markt ein volles
            # "name"-Feld (Vor- + Nachname) - das fehlte hier bislang, sodass
            # rivals[].squad als einzige Kaderliste beim knappen "n" (nur
            # Nachname) blieb. Gleicher Aufbau wie squad.json/market.json,
            # damit ueberall dasselbe Namensfeld in derselben Schreibweise
            # steht (Kai, 24.09., Bug 6).
            rec["squad"] = [derive_metrics(scalars(p)) for p in (find_longest_list(rsquad) or [])]
        dash = try_get(f"/leagues/{lid}/managers/{uid}/dashboard", "rival dashboard")
        if dash:
            rec["dashboard"] = scalars(dash)
        rivals.append(rec)

    # ranking[].tv ist der Teamwert-Snapshot vom letzten gewerteten Spieltag,
    # kein Live-Wert - Kaeufe/Verkaeufe seit Spieltagsende tauchen dort nicht
    # auf. squad_value ist die Summe der AKTUELLEN Marktwerte (aus squad.json
    # bzw. rivals[].squad, beides frisch von diesem Lauf) und zeigt den
    # wirklich heutigen Kaderwert (Kai, 24.09., Bug 8). Nur in Volllaeufen
    # berechenbar, weil rivals[].squad im Schnelllauf leer bleibt.
    def _sum_mv(players):
        return sum(
            p.get("mv") for p in players
            if isinstance(p.get("mv"), (int, float)) and not isinstance(p.get("mv"), bool)
        )

    if not light:
        squad_value_by_uid = {}
        if my_uid:
            squad_value_by_uid[my_uid] = _sum_mv(squad_players)
        for r in rivals:
            squad_value_by_uid[r.get("user_id")] = _sum_mv(r.get("squad") or [])
        for row in (league.get("ranking") or []):
            uid_ = row.get("i")
            if uid_ in squad_value_by_uid:
                row["squad_value"] = squad_value_by_uid[uid_]
        league["ranking_note"] = (
            "tv ist der Teamwert-Snapshot vom letzten gewerteten Spieltag "
            "(kann seither veraltet sein durch Transfers). squad_value ist "
            "die Summe der aktuellen Marktwerte aus squad.json/rivals[].squad "
            "von diesem Lauf, also der tagesaktuelle Kaderwert - nur in "
            "Volllaeufen berechnet, der Schnellabruf uebernimmt den Wert des "
            "letzten Volllaufs (Stand: full_fields_fetched_at)."
        )

    # ---- Transfers je Manager und Aufstellungen je Spieltag (nur Volllauf) ----
    # Pruefabruf vom 29.10.: /managers/{uid}/transfer liefert ALLE Transfers
    # eines Managers, auch frueherer Saisons (bei nico ueber 1.000), absteigend
    # nach Datum. Gezaehlt wird nur ab Saisonstart (overview.dt). Das ist die
    # vollstaendige Quelle fuer die Budgetschaetzung - das bisherige
    # Transferarchiv kommt aus dem Aktivitaetsfeed und beginnt erst am 13.08.
    # (Saisonstart 07.08.), dadurch lag die Schaetzung fuer schwungzent rund
    # 30-40 Mio daneben.
    if not light:
        season_start = (league.get("overview") or {}).get("dt")
        mgr_rows = []
        for u in ((ranking or {}).get("us") or []):
            uid, uname = u.get("i"), u.get("n")
            if not uid:
                continue
            start = 0
            for _page in range(MANAGER_TRANSFER_MAX_PAGES):
                chunk = try_get(f"/leagues/{lid}/managers/{uid}/transfer?start={start}",
                                "manager transfers")
                its = [x for x in ((chunk or {}).get("it") or []) if isinstance(x, dict)]
                if not its:
                    break
                for x in its:
                    if season_start and str(x.get("dt") or "") < season_start:
                        continue
                    tty = x.get("tty")
                    mgr_rows.append({
                        "manager": uname, "user_id": uid, "at": x.get("dt"),
                        "kind": "kauf" if tty == 1 else "verkauf" if tty == 2 else f"tty{tty}",
                        "player": x.get("pn"), "player_id": x.get("pi"),
                        "price": x.get("trp"),
                    })
                start += len(its)
                # absteigend sortiert: sobald die Seite vor dem Saisonstart
                # endet, kommt nichts Relevantes mehr
                if season_start and str(its[-1].get("dt") or "") < season_start:
                    break
        league["_manager_transfers"] = mgr_rows

        # Aufstellung (lp) und Spieltagspunkte (mdp) aller Manager je Spieltag.
        # Eine Abfrage pro Spieltag, Spieltag 1 bis zum aktuellen werden jedes
        # Mal komplett geholt (rund 10 Abfragen) - so trägt sich jede Luecke
        # von selbst nach und Punktkorrekturen landen auch rueckwirkend.
        # Die Tabelle nennt keine Spieltagsnummer: hochzaehlen, bis ein
        # Spieltag noch keine Punkte hat (der erste ungespielte).
        # Nach einem Liga-Reset zur Saisonhaelfte koennten die Spieltage davor
        # leer zurueckkommen. Deshalb nicht beim ersten leeren Spieltag
        # aufhoeren, sondern alle schon angepfiffenen abfragen (Termine aus
        # den performance-Abfragen von Markt und Kader, die schon gelaufen
        # sind); nur ohne Termine gilt weiter "erster leerer = Ende".
        now_iso = datetime.now(timezone.utc).isoformat()
        started_days = [d for d, md in MATCHDAY_KICKOFFS.items()
                        if _iso_utc(md) <= now_iso]
        last_started = max(started_days) if started_days else None
        lineup_rows = []
        for day in range(1, 35):
            if last_started is not None and day > last_started:
                break
            rk = try_get(f"/leagues/{lid}/ranking?dayNumber={day}", "ranking per day")
            us = [u for u in ((rk or {}).get("us") or []) if isinstance(u, dict)]
            if not any(isinstance(u.get("mdp"), (int, float)) and u.get("mdp")
                       for u in us):
                if last_started is None:
                    break
                continue
            for u in us:
                lp = u.get("lp") if isinstance(u.get("lp"), list) else []
                lineup_rows.append({
                    "nr": day, "manager": u.get("n"), "user_id": u.get("i"),
                    "matchday_points": u.get("mdp"),
                    "player_ids": " ".join(str(x) for x in lp),
                })
        league["_lineups"] = lineup_rows

    # ---- full player pool ----
    # There is no "all players" endpoint, but every club's squad is readable
    # via teamprofile - 18 calls cover the entire Bundesliga. This replaces
    # the earlier guesswork of stitching a pool together from sightings.
    pool = []
    owner_by_pid = {}
    if light:
        league["player_pool_note"] = "Schnelllauf - Spielerpool unveraendert vom letzten Volllauf."

    for p in market_players:
        if p.get("owner_name"):
            owner_by_pid[str(p.get("i"))] = p["owner_name"]
    for r in rivals:
        for p in (r.get("squad") or []):
            pid_ = str(p.get("i") or p.get("pi") or "")
            if pid_:
                owner_by_pid[pid_] = r.get("name")
    for p in squad_players:
        owner_by_pid[str(p.get("i"))] = my_name or "ich"

    covered = {str(p.get("i")) for p in market_players} | {
        str(p.get("i")) for p in squad_players
    }
    covered_recs = {str(p.get("i")): p for p in market_players + squad_players}
    for tid, tname in ({} if light else team_names).items():
        prof = try_get(f"/competitions/{cpi}/teams/{tid}/teamprofile", "team squad")
        for p in ((prof or {}).get("it") or []):
            rec = derive_metrics(scalars(p))
            rec["team"] = tname
            pid_ = str(rec.get("i") or "")
            if owner_by_pid.get(pid_):
                rec["owner_name"] = owner_by_pid[pid_]
            rec["on_market"] = pid_ in {str(x.get("i")) for x in market_players}
            # Markt- und Kaderspieler haben ihren Verlauf in market/squad.json;
            # die Aenderungswerte hier mitfuehren, damit players.json fuer
            # jeden Spieler vollstaendig ist
            src = covered_recs.get(pid_) or {}
            for k in ("mv_change_24h", "mv_change_24h_pct", "mv_change_7d",
                      "mv_change_7d_pct", "mv_change_period", "mv_change_period_pct"):
                if k in src:
                    rec[k] = src[k]
            pool.append(rec)

    # Marktwertverlauf fuer ALLE Spieler im Pool (bis 10.11. nur die 120
    # teuersten, alle anderen hatten keine Tagesaenderung). Kickbase aendert
    # Marktwerte nur einmal taeglich gegen 22 Uhr, deshalb wird ein Verlauf
    # aus dem letzten players.json uebernommen - aber nur, wenn er
    # nachweislich noch aktuell ist, unabhaengig von der Uhrzeit:
    #   1. sein letzter Wert = aktueller Marktwert (teamprofile, jeder Lauf
    #      frisch); nach einem Update weicht der fast immer ab
    #   2. sein letzter Tag ist nicht aelter als der neueste Tag in den
    #      Verlaeufen von Markt und Kader, die jeder Volllauf frisch holt
    #      (faengt Spieler ab, deren Wert sich beim Update nicht aenderte)
    # Sonst frisch holen. Laeuft ein Volllauf vor dem Kickbase-Update, holt
    # der naechste danach also automatisch alles neu (~350 Abfragen, ~2 Min).
    prev_pool = index_by_id(prev.get("players"))
    ref_tag = max(filter(None, (_mv_end_day(p.get("mv_history") or {})
                                for p in market_players + squad_players)),
                  default=None)
    need = [] if light else [p for p in pool if str(p.get("i")) not in covered]
    need.sort(key=lambda p: p.get("mv") or 0, reverse=True)
    histories, uebernommen = {}, 0
    for p in need:
        pid_ = str(p.get("i"))
        alt = (prev_pool.get(pid_) or {}).get("mv_history")
        alt_werte = (alt or {}).get("values") or []
        aktuell = (alt_werte and isinstance(p.get("mv"), (int, float))
                   and abs(alt_werte[-1] - p["mv"]) < 1
                   and (ref_tag is None or (_mv_end_day(alt) or 0) >= ref_tag))
        if aktuell:
            histories[pid_] = alt
            p["mv_history"] = alt
            derive_metrics(p)
            uebernommen += 1
            continue
        h = try_get(f"/leagues/{lid}/players/{pid_}/marketvalue/92", "pool mv")
        compact = compact_mv_history(h, MV_HISTORY_DAYS) if h else None
        if compact:
            histories[pid_] = compact
            p["mv_history"] = compact
            derive_metrics(p)

    if not light:
        league["player_pool_note"] = (
            f"{len(pool)} Spieler aus allen {len(team_names)} Vereinskadern "
            f"(teamprofile). mv_history liegt fuer Markt- und Kaderspieler in den "
            f"jeweiligen Dateien und fuer alle {len(histories)} uebrigen "
            f"Spieler hier ({len(histories) - uebernommen} heute frisch, "
            f"{uebernommen} nachweislich aktuell aus dem letzten Lauf "
            f"uebernommen). Damit hat jeder Spieler mv_change_24h und "
            f"mv_change_7d. sdmvt ist die 7-Tage-Aenderung laut Kickbase."
        )

    league["rivals_budget_note"] = (
        "Falls die API das Budget der Mitspieler liefert, steht es in "
        "rivals[].dashboard bzw. rivals[].ranking."
    )
    # ---- Spielplan: aktueller und naechster Spieltag, je Verein ----
    probes = dict((state or {}).get("team_probe_ids") or {})
    for p in pool + squad_players + market_players:
        tid_, pid_ = str(p.get("tid") or ""), str(p.get("i") or "")
        if tid_ and pid_ and tid_ not in probes:
            probes[tid_] = pid_
    schedule, team_next, used_probes = build_schedule(lid, probes, team_names, now)
    if schedule:
        league["schedule"] = schedule
        for p in market_players + squad_players + pool:
            nxt = team_next.get(str(p.get("tid") or ""))
            if nxt:
                p["next_matches"] = nxt[:2]
    if light_enriched:
        print(f"  Schnelllauf: {len(light_enriched)} neue Spieler nachgeladen "
              f"({', '.join(light_enriched[:8])}{' ...' if len(light_enriched) > 8 else ''})")

    new_state = {
        "listings": new_listing_state,
        "identity": {"manager_name": my_name, "user_id": my_uid},
        "team_probe_ids": used_probes or probes,
        "updated_at": stamp,
    }
    players_file = {"fetched_at": stamp, "players": pool,
                    "note": league["player_pool_note"]}
    if not light:
        league["_kickoffs"] = dict(MATCHDAY_KICKOFFS)
    return (league, market, squad, {"fetched_at": stamp, "rivals": rivals},
            players_file, new_state)


# --------------------------------------------------------------------------
# reading previous data back
# --------------------------------------------------------------------------

def get_repo_file(repo, token, path):
    """Read a JSON file back out of the data repo (for persisted state).

    The contents API rejects files over 1 MB with a 403 - players.json gets
    there once the pool is large enough. raw.githubusercontent.com has no
    such limit, so any non-2xx/404 response falls back to it."""
    if not (repo and token):
        return {}
    try:
        r = github.get(
            f"https://api.github.com/repos/{repo}/contents/{path}",
            headers={"Authorization": f"Bearer {token}",
                     "Accept": "application/vnd.github.raw"},
            timeout=TIMEOUT,
        )
        if r.status_code == 200 and r.text.strip().startswith("{"):
            return r.json()
        if r.status_code == 404:
            return {}
        print(f"  Repo-Lesen {path}: status {r.status_code}, "
              "versuche raw.githubusercontent.com")
    except Exception as e:
        print(f"  Repo-Lesen {path} fehlgeschlagen: {e}, "
              "versuche raw.githubusercontent.com")

    for branch in ("main", "master"):
        try:
            r = github.get(
                f"https://raw.githubusercontent.com/{repo}/{branch}/{path}",
                timeout=60,
            )
            if r.status_code == 200 and r.text.strip().startswith("{"):
                print(f"  {path} ueber raw/{branch} gelesen")
                return r.json()
        except Exception as e:
            print(f"  raw/{branch} {path} fehlgeschlagen: {e}")
    return {}


def get_gist_file(gist_id, token, filename):
    """Second source for previous data.

    The light run depends on the last full dump. If the repo read fails,
    falling back to the gist is the difference between a normal run and one
    that silently throws away every history field."""
    if not (gist_id and token):
        return {}
    try:
        r = github.get(
            f"https://api.github.com/gists/{gist_id}",
            headers={"Authorization": f"Bearer {token}",
                     "Accept": "application/vnd.github+json"},
            timeout=TIMEOUT,
        )
        if r.status_code != 200:
            print(f"  Gist-Lesen {filename}: status {r.status_code}")
            return {}
        entry = (r.json().get("files") or {}).get(filename) or {}
        content = entry.get("content")
        if entry.get("truncated") and entry.get("raw_url"):
            raw = github.get(entry["raw_url"], timeout=60)
            content = raw.text if raw.status_code == 200 else None
        if content and content.strip().startswith("{"):
            return json.loads(content)
    except Exception as e:
        print(f"  Gist-Lesen {filename} fehlgeschlagen: {e}")
    return {}


# Felder in league.json, die nur der Volllauf berechnen kann (brauchen
# rivals[].squad). Bis 13.10. hat jeder Schnellabruf league.json ohne sie
# geschrieben, sie fehlten damit die meiste Zeit komplett.
FULL_ONLY_LEAGUE_KEYS = (
    "manager_budgets", "manager_budgets_note", "budget_epoche",
    "bid_profiles", "bid_profiles_note", "ranking_note",
)


def carry_full_league_fields(league, repo, repo_token, gist_id, gist_token):
    """Schnellabruf: Volllauf-Felder aus dem letzten league.json uebernehmen,
    mit full_fields_fetched_at als ehrlichem Zeitstempel ihres Stands."""
    prev_league, src = load_prev("league.json", repo, repo_token, gist_id, gist_token)
    if not prev_league:
        return
    carried = []
    for key in FULL_ONLY_LEAGUE_KEYS:
        if key in prev_league and key not in league:
            league[key] = prev_league[key]
            carried.append(key)
    prev_sv = {str(r.get("i")): r.get("squad_value")
               for r in (prev_league.get("ranking") or [])
               if r.get("squad_value") is not None}
    for row in (league.get("ranking") or []):
        if "squad_value" not in row and str(row.get("i")) in prev_sv:
            row["squad_value"] = prev_sv[str(row.get("i"))]
    if carried or prev_sv:
        league["full_fields_fetched_at"] = (prev_league.get("full_fields_fetched_at")
                                            or prev_league.get("fetched_at"))
        print(f"  Volllauf-Felder aus letztem league.json ({src}) uebernommen, "
              f"Stand {league['full_fields_fetched_at']}")


# Spieltagsarchive, die nur nach Spieltagsnummer (nr) gefuehrt werden. Zu
# einer neuen BUNDESLIGA-Saison beginnt nr wieder bei 1 - ohne Umstellung
# wuerde die neue Saison die alten Zeilen ueberschreiben. Ein Liga-Reset zur
# Saisonhaelfte aendert die Bundesliga-Spieltage nicht (nach Spieltag 17
# kommt 18), deshalb wird dort NICHT rotiert: die Archive laufen weiter, nur
# die Kontostand-Schaetzung beginnt neu (siehe Liga-Epoche unten).
# Erkennungsmerkmal fuer eine neue Bundesliga-Saison ist das Datum des
# 1. Spieltags aus den performance-Terminen.
SEASON_SCOPED_ARCHIVES = ("history_players.csv", "history_league.csv",
                          "history_lineups.csv")
SEASON_MARKER = "data/_season.json"


def rotate_season_archives(repo, token, kickoffs):
    """Verschiebt die Spieltagsarchive der alten Bundesliga-Saison nach
    data/saison_<alter 1. Spieltag>/, wenn sich der Termin des 1. Spieltags
    aendert. Idempotent: ohne Wechsel passiert nichts, beim allerersten Lauf
    wird nur die Marke gesetzt. Ohne Termine (performance fehlgeschlagen)
    passiert ebenfalls nichts."""
    first = str((kickoffs or {}).get(1) or "")[:10]
    if not first:
        return
    marker = get_repo_file(repo, token, SEASON_MARKER) or {}
    old = marker.get("bundesliga_spieltag1")
    if old == first:
        return
    if not old:
        marker["bundesliga_spieltag1"] = first
        put_file(repo, token, SEASON_MARKER, json.dumps(marker, indent=1))
        print(f"  Saisonmarke gesetzt: 1. Spieltag {first}")
        return
    if first < old:
        print(f"  1. Spieltag {first} aelter als Marke {old}, ignoriert.")
        return
    folder = f"data/saison_{old}"
    print(f"\n=== NEUE BUNDESLIGA-SAISON: {old} -> {first}, Archive nach {folder}/ ===")
    for name in SEASON_SCOPED_ARCHIVES:
        text = get_repo_text(repo, token, f"data/{name}")
        if not text.strip():
            continue
        ok, err = put_file(repo, token, f"{folder}/{name}", text)
        if not ok:
            sys.exit(f"Saisonwechsel abgebrochen: {name} nicht gesichert ({err}). "
                     "Nichts geleert, der naechste Lauf versucht es erneut.")
        header = text.splitlines()[0] + "\n"
        put_file(repo, token, f"data/{name}", header)
        print(f"  {name} gesichert und geleert")
    put_file(repo, token, SEASON_MARKER,
             json.dumps({"bundesliga_spieltag1": first, "previous": old}, indent=1))


# --------------------------------------------------------------------------
# Liga-Epoche: ab wann zaehlt das Geld?
# --------------------------------------------------------------------------
# Die Liga "Saunaclub" hat zur Saisonhaelfte einen SOFT-Reset (Kai, 29.10.;
# overview zeigt isr=true, rsn=1): die Kader werden neu gemischt, Punkte und
# fast alles andere bleiben. Ob dabei Geld verrechnet wird, ist nicht
# bekannt. Deshalb gilt: das Geld laeuft ueber jeden erkannten Reset hinweg
# WEITER, ausser Kais echter Kontostand belegt eindeutig einen Neustart.
#
# Ein Reset-Ereignis gilt als erkannt, sobald EINES davon eintritt:
#   1. overview.dt (Ligastart laut Kickbase) springt nach vorn
#   2. overview.rsn (vermutlich Rundenzaehler) aendert sich
#   3. die Saisonpunkte der meisten Manager fallen gegenueber dem Archiv
# Dann werden zwei Rechnungen fuer Kai verglichen: "alles laeuft weiter"
# und "Neustart ab Reset" (Zeitpunkt bei 2./3. im Fenster zwischen letzter
# Abrechnung und jetzt an Kais Kontostand geeicht). Nur wenn der Neustart
# Kais Kontostand um mehr als 1 Mio besser trifft, beginnt eine neue
# Epoche. Ohne Kais Kontostand bleibt es beim Weiterlaufen.
# Epochen und Ereignisse stehen in data/_epoche.json, damit spaetere Laeufe
# nicht neu entscheiden.
EPOCH_MARKER = "data/_epoche.json"


def _payout_of_day(kickoffs, day):
    k = _ts((kickoffs or {}).get(day))
    return _payout_time(k) if k else None


def _days_paid_before(kickoffs, t):
    """Hoechster Spieltag, der vor Zeitpunkt t schon abgerechnet war."""
    best = 0
    for d in (kickoffs or {}):
        pt = _payout_of_day(kickoffs, d)
        if pt and pt <= t:
            best = max(best, d)
    return best


def detect_epoch(repo, token, overview, ranking_users, hist_league, kickoffs,
                 now, kai_zeiten=(), kai_abweichung=None):
    """Liefert die laufende Epoche {"start", "nach_spieltag", ...} und haelt
    sie in data/_epoche.json fest. kai_zeiten = Zeitpunkte von Kais
    Transaktionen, kai_abweichung(start, nach_spieltag) = geschaetzter minus
    echter Kontostand (oder None) - damit wird entschieden, ob ein Reset das
    Geld wirklich neu startet."""
    ov = overview or {}
    dt = ov.get("dt")
    rsn = ov.get("rsn")
    alt_marker = (get_repo_file(repo, token, EPOCH_MARKER) if repo and token else None) or {}
    epochs = [dict(x) for x in (alt_marker.get("epochen") or [])]
    ereignisse = list(alt_marker.get("ereignisse") or [])
    if not epochs and not dt:
        return None
    if not epochs:
        epochs = [{"start": dt, "nach_spieltag": 0, "rsn": rsn, "dt": dt,
                   "quelle": "overview.dt (Saisonstart)"}]
    cur = epochs[-1]
    zuletzt_dt = cur.get("dt") or cur.get("start")

    last_nr = max((int(r["nr"]) for r in hist_league
                   if str(r.get("nr", "")).isdigit()), default=None)
    grund = None
    if dt and _ts(dt) and _ts(zuletzt_dt) and _ts(dt) > _ts(zuletzt_dt) + timedelta(hours=1):
        grund = "overview.dt"
    elif rsn is not None and cur.get("rsn") is not None and rsn != cur.get("rsn"):
        grund = "overview.rsn"
    elif last_nr is not None and last_nr != cur.get("punkte_geprueft_nr"):
        prev_sp = {r.get("manager"): _f(r.get("season_points"))
                   for r in hist_league if str(r.get("nr")) == str(last_nr)}
        vergleich = [(prev_sp.get(u.get("n")), _f(u.get("sp")))
                     for u in (ranking_users or [])
                     if prev_sp.get(u.get("n")) is not None and _f(u.get("sp")) is not None]
        gefallen = sum(1 for a, b in vergleich if b < a - 50)
        if vergleich and gefallen * 2 > len(vergleich):
            grund = f"Saisonpunkte gefallen ({gefallen}/{len(vergleich)} Manager)"

    if grund:
        # Variante "Neustart": Zeitpunkt und erster zaehlender Spieltag
        if grund == "overview.dt":
            start = _ts(dt)
            nach = _days_paid_before(kickoffs, start)
            quelle = "overview.dt (exakt)"
        else:
            nach = _days_paid_before(kickoffs, now)
            lo = max(filter(None, [_payout_of_day(kickoffs, nach), _ts(cur.get("start"))]),
                     default=now)
            # Kandidat k heisst: alles ab k zaehlt. Jeder Tagesbeginn (der
            # Login-Bonus zaehlt tageweise) und eine Sekunde vor jeder
            # Transaktion Kais. Gewaehlt wird der FRUEHESTE Kandidat, der
            # praktisch so gut passt wie der beste - ein zu spaeter Beginn
            # wuerfe Transfers der Rivalen direkt nach dem Reset heraus.
            kandidaten = {lo}
            tag = datetime(lo.year, lo.month, lo.day, tzinfo=timezone.utc) + timedelta(days=1)
            while tag <= now:
                kandidaten.add(tag)
                tag += timedelta(days=1)
            kandidaten |= {z - timedelta(seconds=1) for z in kai_zeiten if z and lo < z <= now}
            start, quelle = lo, f"{grund}, Zeitpunkt = Abrechnung Spieltag {nach}"
            if kai_abweichung:
                bewertet = [(abs(a), k) for k in sorted(kandidaten)
                            if (a := kai_abweichung(k, nach)) is not None]
                if bewertet:
                    best = min(a for a, _ in bewertet)
                    start = min(k for a, k in bewertet if a <= best + 150_000)
                    quelle = f"{grund}, Zeitpunkt an Kais Kontostand geeicht"
        # Weiterlaufen oder Neustart? Kais echter Kontostand entscheidet.
        weiter = kai_abweichung(_ts(cur["start"]), int(cur.get("nach_spieltag") or 0)) \
            if kai_abweichung else None
        neu_abw = kai_abweichung(start, nach) if kai_abweichung else None
        neustart = (weiter is not None and neu_abw is not None
                    and abs(neu_abw) + 1_000_000 < abs(weiter))
        ereignis = {"erkannt_am": now.isoformat(), "grund": grund, "rsn": rsn, "dt": dt,
                    "abweichung_weiterlaufen": None if weiter is None else round(weiter),
                    "abweichung_neustart": None if neu_abw is None else round(neu_abw),
                    "entscheidung": "Neustart" if neustart else "Geld laeuft weiter"}
        ereignisse.append(ereignis)
        if neustart:
            cur = {"start": start.isoformat(), "nach_spieltag": nach, "rsn": rsn, "dt": dt,
                   "quelle": quelle, "erkannt_am": now.isoformat()}
            epochs.append(cur)
            print(f"\n=== LIGA-RESET MIT GELD-NEUSTART ({quelle}): Geld zaehlt ab "
                  f"{cur['start']}, Spieltage bis {nach} nicht mehr ===")
        else:
            print(f"\n=== LIGA-RESET erkannt ({grund}), Soft-Reset: Geld laeuft weiter "
                  f"(Kai: weiter {ereignis['abweichung_weiterlaufen']}, "
                  f"Neustart {ereignis['abweichung_neustart']}) ===")
    # Gesehene Werte festhalten, damit dasselbe Ereignis nicht jeden Lauf
    # erneut ausloest.
    cur["rsn"] = rsn if rsn is not None else cur.get("rsn")
    if dt and (not cur.get("dt") or str(dt) > str(cur.get("dt"))):
        cur["dt"] = dt
    if grund and grund.startswith("Saisonpunkte"):
        cur["punkte_geprueft_nr"] = last_nr

    marker = {"epochen": epochs, "ereignisse": ereignisse}
    if repo and token and marker != alt_marker:
        put_file(repo, token, EPOCH_MARKER, json.dumps(marker, indent=1))
    return cur


def _mv_end_day(hist):
    """Letzter Tag eines kompakten Verlaufs (Kickbase-Tageszahl) oder None."""
    try:
        return int(hist["from"]) + int(hist["days"]) - 1
    except (KeyError, TypeError, ValueError):
        return None


def load_prev(name, repo, repo_token, gist_id, gist_token):
    """Repo first, gist second."""
    data = get_repo_file(repo, repo_token, f"data/{name}")
    if data:
        return data, "repo"
    data = get_gist_file(gist_id, gist_token, name)
    if data:
        return data, "gist"
    return {}, "keine"


def get_repo_text(repo, token, path):
    """Like get_repo_file, but for a plain-text file (history_transfers.csv
    is CSV, not JSON, so the '{' sniff in get_repo_file would always miss).
    Returns "" (not None) when nothing exists yet, so callers can treat a
    brand-new archive the same as an empty one."""
    if not (repo and token):
        return ""
    try:
        r = github.get(
            f"https://api.github.com/repos/{repo}/contents/{path}",
            headers={"Authorization": f"Bearer {token}",
                     "Accept": "application/vnd.github.raw"},
            timeout=TIMEOUT,
        )
        if r.status_code == 200:
            return r.text
        if r.status_code == 404:
            return ""
        print(f"  Repo-Lesen {path}: status {r.status_code}, "
              "versuche raw.githubusercontent.com")
    except Exception as e:
        print(f"  Repo-Lesen {path} fehlgeschlagen: {e}, "
              "versuche raw.githubusercontent.com")

    for branch in ("main", "master"):
        try:
            r = github.get(
                f"https://raw.githubusercontent.com/{repo}/{branch}/{path}",
                timeout=60,
            )
            if r.status_code == 200:
                print(f"  {path} ueber raw/{branch} gelesen")
                return r.text
        except Exception as e:
            print(f"  raw/{branch} {path} fehlgeschlagen: {e}")
    return ""


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------

def push_gist(gist_id, token, files_dict):
    """Write all data files into the secret gist in one PATCH."""
    try:
        r = github.patch(
            f"https://api.github.com/gists/{gist_id}",
            json={"files": {n: {"content": c} for n, c in files_dict.items()}},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=90,
        )
    except Exception as e:
        return False, f"Verbindungsfehler: {e}"
    if r.status_code == 200:
        return True, None
    return False, f"status={r.status_code} {r.text[:200]}"


def blob_sha(content_str):
    """Git's own hash for a blob - lets us prove a write actually landed."""
    data = content_str.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def put_file(repo, token, path, content_str, attempts=3):
    """Create or update one file in the public data repo, and VERIFY it.

    A 200 from the contents API is not proof: a run once reported "5/5
    files written" while only the smallest file actually changed. So the
    blob hash GitHub reports back is compared against the hash of what we
    sent, and a stale-sha conflict is retried with a freshly read sha."""
    api = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    want = blob_sha(content_str)
    encoded = base64.b64encode(content_str.encode("utf-8")).decode("ascii")
    last_err = None

    for attempt in range(1, attempts + 1):
        sha = None
        try:
            r = github.get(api, headers=headers, timeout=TIMEOUT)
        except Exception as e:
            last_err = f"GET Verbindungsfehler: {e}"
            time.sleep(1.5 * attempt)
            continue
        if r.status_code == 200:
            current = r.json()
            if current.get("sha") == want:
                return True, None          # already identical, nothing to do
            sha = current.get("sha")
        elif r.status_code not in (404,):
            last_err = f"GET {r.status_code} {r.text[:120]}"

        body = {
            "message": f"update {datetime.now(timezone.utc).isoformat()}",
            "content": encoded,
        }
        if sha:
            body["sha"] = sha

        try:
            r = github.put(api, headers=headers, json=body, timeout=90)
        except Exception as e:
            last_err = f"PUT Verbindungsfehler: {e}"
            time.sleep(1.5 * attempt)
            continue

        if r.status_code in (200, 201):
            got = (r.json().get("content") or {}).get("sha")
            if got == want:
                return True, None
            last_err = f"geschrieben, aber Hash weicht ab (erwartet {want[:8]}, bekam {str(got)[:8]})"
        elif r.status_code == 409:
            last_err = "409 Konflikt (sha veraltet), neuer Versuch"
            continue
        else:
            last_err = f"PUT {r.status_code} {r.text[:150]}"

        if attempt < attempts:
            time.sleep(1.5 * attempt)

    return False, last_err or "unbekannter Fehler"


# --------------------------------------------------------------------------
# transfer archive (history_transfers.csv)
# --------------------------------------------------------------------------
#
# activity_transfers in league.json is deliberately small (80 events, see
# above) and gets recomputed fresh every run, so it is a snapshot of "what's
# recent", never a season ledger - an older transfer just drops off once 80
# newer events (of ANY type, market-value ticks included) have happened.
# This builds the ledger Kai actually asked for: every transfer this run
# has ever seen, appended once and kept forever, with the market value at
# the time of the transfer where that is still knowable, so overpay can be
# computed instead of guessed.

def parse_transfer_csv(text):
    if not text or not text.strip():
        return []
    return list(csv.DictReader(io.StringIO(text)))


def render_transfer_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=TRANSFER_FIELDS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in TRANSFER_FIELDS})
    return buf.getvalue()


def _mv_history_index(*player_lists):
    """player_id -> {"from": date, "values": [...]} for every player this
    run actually fetched a market-value trend for (squad, market, pool).
    Whichever list saw the player most recently wins if more than one has
    an entry - they should agree anyway, mv_history comes from the same
    endpoint everywhere."""
    idx = {}
    for players in player_lists:
        for p in players or []:
            pid = str(p.get("i") or "")
            hist = p.get("mv_history")
            if pid and isinstance(hist, dict) and hist.get("values"):
                idx[pid] = hist
    return idx


def _mv_at_date(hist, day):
    """Exact market value on a calendar date, from a player's own rolling
    mv_history (index 0 = hist['from'], one point per day, last = today).
    None if that date falls outside the window this run happened to have.

    hist['from'] looks like a date field but isn't one: compact_mv_history()
    takes it straight from Kickbase's "dt", and that value turns out to be a
    plain integer, not a timestamp string - cross-checked against a live
    pull, where "from" + 20 landed exactly on today's Unix epoch-day count
    (days since 1970-01-01). No other code reads mv_history['from'], so
    fixing the interpretation here is safe; the isoformat branch stays as a
    fallback in case Kickbase ever does start sending a real date string."""
    from_raw = hist.get("from")
    values = hist.get("values") or []
    if from_raw is None or not values:
        return None
    from_date = None
    if isinstance(from_raw, (int, float)):
        try:
            from_date = date(1970, 1, 1) + timedelta(days=int(from_raw))
        except (OverflowError, OSError, ValueError):
            return None
    else:
        try:
            from_date = datetime.fromisoformat(str(from_raw).replace("Z", "+00:00")).date()
        except Exception:
            return None
    offset = (day - from_date).days
    if 0 <= offset < len(values) and isinstance(values[offset], (int, float)):
        return values[offset]
    return None


def _mv_from_history_players(hist_players_rows, pid, day):
    """Fallback for transfers older than the 21-day mv_history window: the
    nearest archived Spieltag on or before the transfer date, from
    data/history_players.csv (weekly resolution, so this is an
    approximation, never sold as exact - see mv_source in the output)."""
    best = None
    for r in hist_players_rows:
        if str(r.get("player_id")) != pid:
            continue
        at = r.get("archived_at")
        mv = r.get("market_value")
        if not at or mv in (None, ""):
            continue
        try:
            r_date = datetime.fromisoformat(str(at).replace("Z", "+00:00")).date()
            r_mv = float(mv)
        except (ValueError, TypeError):
            continue
        if r_date > day:
            continue
        if best is None or r_date > best[0]:
            best = (r_date, r_mv)
    return best[1] if best else None


# --------------------------------------------------------------------------
# Kontostand-Schaetzung je Manager (seit 29.10., ersetzt die alte Formel)
# --------------------------------------------------------------------------
#
# Regeln aus dem Pruefabruf vom 29.10., nachgemessen an 189 echten
# Kontostaenden von Kai:
#   Startbudget overview.b (50 Mio, fuer alle gleich)
#   + Verkaeufe - Kaeufe dieser Saison (/managers/{uid}/transfer ab overview.dt)
#   + MVP-Auto-Verkaeufe (nur im Aktivitaetsfeed, Typ 32)
#   + Login-Bonus bis 100 Tsd pro Tag
#   + Spieltagspunkte x 1.000 EUR je abgerechnetem Spieltag (montags ~17:30 UTC)
#   + Erfolge (Tabellen unten)
# Unsicher bleiben nur: ob ein Mitspieler sich taeglich einloggt (Bonus baut
# sich nach Pausen langsam wieder auf), Teamwert- und "Haendchen"-Erfolge
# (meist schon aus frueheren Saisons geholt) und Kleinkram. Dadurch liegt die
# Schaetzung eher leicht zu hoch beim Login-Bonus und leicht zu niedrig bei
# den Erfolgen.

LOGIN_BONUS_PRO_TAG = 100_000
PUNKTE_EURO = 1_000
PAYOUT_UTC_HOUR, PAYOUT_UTC_MINUTE = 17, 45   # Abrechnung montags 17:20-17:40 UTC
# (Schwelle, Praemie), jeweils nur die hoechste erreichte Stufe pro Spieltag
ERFOLG_SPIELTAGSPUNKTE = [(2000, 2_000_000), (1500, 1_000_000), (1000, 250_000)]
ERFOLG_BESTER_STARTER = [(500, 2_000_000), (400, 1_000_000), (300, 500_000), (200, 100_000)]
ERFOLG_SPIELTAGSSIEG = 1_000_000
ERFOLG_MVP_AUFGESTELLT = 1_000_000
ERFOLG_TORMASCHINE = 250_000
# einmal je Saison, jede erreichte Stufe zaehlt
ERFOLG_SAISONSIEGE = [(3, 500_000), (5, 1_000_000), (10, 1_500_000), (25, 2_000_000)]
ERFOLG_SAISONPUNKTE = [(1000, 100_000), (5000, 250_000), (15000, 500_000),
                       (30000, 1_000_000), (40000, 2_000_000)]
ERFOLG_TRANSFERKOENIG = [(1, 100_000), (50, 250_000), (250, 500_000),
                         (500, 1_000_000), (1000, 2_000_000)]


def _ts(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except Exception:
        return None


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _payout_time(last_kickoff):
    """Abrechnung der Spieltagspunkte: der Montag nach dem letzten Anstoss,
    ~17:45 UTC. Bei einem Montagsspiel fruehestens 2,5 h nach dessen Anstoss."""
    d = last_kickoff.date()
    while d.weekday() != 0:
        d += timedelta(days=1)
    t = datetime(d.year, d.month, d.day, PAYOUT_UTC_HOUR, PAYOUT_UTC_MINUTE,
                 tzinfo=timezone.utc)
    return max(t, last_kickoff + timedelta(hours=2, minutes=30))


def _stufe(wert, tabelle):
    """Hoechste erreichte Stufe (Tabelle absteigend sortiert)."""
    for schwelle, betrag in tabelle:
        if wert is not None and wert >= schwelle:
            return betrag
    return 0


def build_manager_budgets_v2(managers, overview, mgr_transfers, hist_transfers,
                             hist_league, hist_players, lineups, schedule,
                             now, max_squad_size, max_players_per_club,
                             own_name=None, own_budget=None, epoch=None,
                             kickoffs=None):
    # Gerechnet wird ab Beginn der laufenden Epoche (Saisonstart oder
    # letzter Liga-Reset, siehe detect_epoch); Spieltage bis nach_spieltag
    # gehoeren zur alten Epoche und zaehlen nicht.
    season_start = _ts((epoch or {}).get("start") or (overview or {}).get("dt"))
    nach = int((epoch or {}).get("nach_spieltag") or 0)
    start_budget = _f((overview or {}).get("b")) or 50_000_000
    if not season_start:
        return []

    # ---- welche Spieltage sind abgerechnet? ----
    # Bevorzugt ueber den spaetesten Anstoss je Spieltag (performance-
    # Termine): abgerechnet ist ein Spieltag ab dem Montag danach ~17:45 UTC.
    # Ohne Termin der alte Weg ueber den laufenden Spieltag.
    cur = (schedule or {}).get("current_matchday") or {}
    cur_day = cur.get("day")
    paid_days = set()
    days_known = {int(r["nr"]) for r in hist_league if str(r.get("nr", "")).isdigit()}
    days_known |= {int(r["nr"]) for r in lineups if str(r.get("nr", "")).isdigit()}
    for d in days_known:
        if d <= nach:
            continue
        pt = _payout_of_day(kickoffs, d)
        if pt is not None:
            if pt <= now:
                paid_days.add(d)
        elif cur_day is None or d < cur_day:
            paid_days.add(d)
    if cur_day and cur_day > nach and _payout_of_day(kickoffs, cur_day) is None \
            and cur.get("all_finished") and _ts(cur.get("last_kickoff")):
        if now >= _payout_time(_ts(cur["last_kickoff"])):
            paid_days.add(cur_day)

    # ---- Spieltagspunkte je Manager und Spieltag ----
    mdp = {}
    for r in hist_league:
        if str(r.get("nr", "")).isdigit() and _f(r.get("matchday_points")) is not None:
            mdp[(r.get("manager"), int(r["nr"]))] = _f(r["matchday_points"])
    for r in lineups:   # frischer und vollstaendig (ranking?dayNumber)
        if _f(r.get("matchday_points")) is not None:
            mdp[(r.get("manager"), int(r["nr"]))] = _f(r["matchday_points"])

    # ---- Spielerpunkte, Tore, Besitzer, Marktwert je Spieltag ----
    pp, goals, owner_at, mv_at = {}, {}, {}, {}
    for r in hist_players:
        if not str(r.get("nr", "")).isdigit():
            continue
        key = (int(r["nr"]), str(r.get("player_id")))
        if _f(r.get("matchday_points")) is not None:
            pp[key] = _f(r["matchday_points"])
        if _f(r.get("goals")) is not None:
            goals[key] = _f(r["goals"])
        if r.get("owner"):
            owner_at[key] = r["owner"]
        if _f(r.get("market_value")) is not None:
            mv_at[key] = _f(r["market_value"])
    mvp_of = {}
    for (nr, pid), pts in pp.items():
        if nr not in mvp_of or pts > pp[(nr, mvp_of[nr])]:
            mvp_of[nr] = pid
    lineup_of = {(r.get("manager"), int(r["nr"])): set((r.get("player_ids") or "").split())
                 for r in lineups if str(r.get("nr", "")).isdigit()}

    # ---- Erfolge je Spieltag (alle Manager zusammen, wegen Vergleichen) ----
    names = [m.get("name") for m in managers if m.get("name")]
    erfolge = {n: 0.0 for n in names}
    erfolge_detail = {n: [] for n in names}
    siege = {n: 0 for n in names}
    for nr in sorted(paid_days):
        punkte = {n: mdp.get((n, nr)) for n in names}
        valid = [v for v in punkte.values() if v is not None]
        best = max(valid) if valid else None
        tore = {}
        for n in names:
            lp = lineup_of.get((n, nr), set())
            tore[n] = sum(goals.get((nr, pid), 0) for pid in lp)
            v = punkte[n]
            b = _stufe(v, ERFOLG_SPIELTAGSPUNKTE)
            if b:
                erfolge[n] += b; erfolge_detail[n].append(f"ST{nr} {int(v)} Pkt +{b:,}")
            if best is not None and v == best:
                erfolge[n] += ERFOLG_SPIELTAGSSIEG; siege[n] += 1
                erfolge_detail[n].append(f"ST{nr} Spieltagssieg +{ERFOLG_SPIELTAGSSIEG:,}")
            if lp:
                top = max((pp.get((nr, pid), 0) for pid in lp), default=0)
                b = _stufe(top, ERFOLG_BESTER_STARTER)
                if b:
                    erfolge[n] += b; erfolge_detail[n].append(f"ST{nr} bester Starter {int(top)} +{b:,}")
                if mvp_of.get(nr) in lp:
                    erfolge[n] += ERFOLG_MVP_AUFGESTELLT
                    erfolge_detail[n].append(f"ST{nr} MVP aufgestellt +{ERFOLG_MVP_AUFGESTELLT:,}")
        maxtore = max(tore.values(), default=0)
        if maxtore > 0:
            for n in names:
                if tore[n] == maxtore:
                    erfolge[n] += ERFOLG_TORMASCHINE
                    erfolge_detail[n].append(f"ST{nr} Tormaschine +{ERFOLG_TORMASCHINE:,}")

    # ---- MVP-Auto-Verkaeufe: Feed-Archiv, aeltere Spieltage rekonstruiert ----
    autos = [t for t in hist_transfers if t.get("kind") == "auto_verkauf_mvp"
             and _ts(t.get("at")) and _ts(t["at"]) >= season_start]
    # Welche MVP-Verkaeufe stehen schon im Feed-Archiv? Je Spieler zaehlen:
    # der Feed deckt die JUENGSTEN Spieltage ab (er reicht ~30 Tage zurueck
    # und waechst ab da nach vorn). Ist Olise zweimal MVP gewesen, aber nur
    # ein Feed-Verkauf archiviert, ist der juengere abgedeckt und der aeltere
    # wird rekonstruiert.
    feed_count = {}
    for t in autos:
        pid_ = str(t.get("player_id") or "")
        feed_count[pid_] = feed_count.get(pid_, 0) + 1
    mvp_days = {}
    for nr in sorted(paid_days):
        if mvp_of.get(nr):
            mvp_days.setdefault(mvp_of[nr], []).append(nr)
    uncovered = set()
    for pid_, days_ in mvp_days.items():
        k = feed_count.get(pid_, 0)
        uncovered |= set(days_[:max(len(days_) - k, 0)])
    # Zeitpunkt je Spieltag nur fuer die Besitzersuche ueber Transfers
    archived_at = {}
    for r in hist_league:
        if str(r.get("nr", "")).isdigit() and _ts(r.get("archived_at")):
            archived_at.setdefault(int(r["nr"]), _ts(r["archived_at"]))
    recon = {n: 0.0 for n in names}
    recon_detail = {n: [] for n in names}
    for nr in sorted(uncovered):
        pid = mvp_of.get(nr)
        # Zeitpunkt des Autoverkaufs = Abrechnung des Spieltags (Feed: montags
        # ~17:20 UTC), ersatzweise der Archivzeitpunkt
        when = _payout_of_day(kickoffs, nr) or archived_at.get(nr)
        owner, wie = owner_at.get((nr, pid)), "Archiv"
        if not owner:
            # Aufgestellt heisst besessen
            owner = next((m for (m, d), lp in lineup_of.items() if d == nr and pid in lp), None)
            wie = "Aufstellung"
        if not owner and when:
            recs = sorted((t for t in mgr_transfers if str(t.get("player_id")) == pid
                           and _ts(t.get("at"))), key=lambda t: t["at"])
            vorher = [t for t in recs if _ts(t["at"]) < when]
            if vorher:
                # Letzter Eintrag davor entscheidet: Kauf = Besitzer,
                # Verkauf = lag auf dem Markt, dann gab es kein Geld
                owner = vorher[-1].get("manager") if vorher[-1].get("kind") == "kauf" else None
                wie = "Transferkette"
            else:
                # Kein Eintrag davor: Startkader-Spieler. Der Autoverkauf
                # taucht in keiner Transferliste auf; wer ihn als Erster
                # wieder kauft, ist meist der alte Besitzer (so bei nico/Olise
                # am 11.10. nachweisbar). Nur eine Vermutung, so markiert.
                nachher = [t for t in recs if t.get("kind") == "kauf"]
                owner = nachher[0].get("manager") if nachher else None
                wie = "vermutet: Startkader, erster Rueckkauf"
        if owner in recon and mv_at.get((nr, pid)):
            recon[owner] += mv_at[(nr, pid)]
            recon_detail[owner].append(
                f"ST{nr} MVP {pid} ~{int(mv_at[(nr, pid)]):,} (rekonstruiert, {wie})")

    login_tage = max((now.date() - season_start.date()).days + 1, 0)
    rows = []
    for m in managers:
        n = m.get("name")
        mine = [t for t in mgr_transfers if t.get("manager") == n
                and _ts(t.get("at")) and _ts(t["at"]) >= season_start]
        kaeufe = sum(_f(t.get("price")) or 0 for t in mine if t.get("kind") == "kauf")
        verkaeufe = sum(_f(t.get("price")) or 0 for t in mine if t.get("kind") == "verkauf")
        mvp_feed = sum(_f(t.get("price")) or 0 for t in autos if t.get("seller") == n)
        punkte_summe = sum(mdp.get((n, d)) or 0 for d in paid_days)
        einmal = (sum(b for s_, b in ERFOLG_SAISONPUNKTE if punkte_summe >= s_)
                  + sum(b for s_, b in ERFOLG_SAISONSIEGE if siege.get(n, 0) >= s_)
                  + sum(b for s_, b in ERFOLG_TRANSFERKOENIG if len(mine) >= s_))
        teile = {
            "startbudget": start_budget,
            "verkaeufe": verkaeufe,
            "kaeufe": -kaeufe,
            "mvp_auto_verkaeufe": mvp_feed + recon.get(n, 0),
            "login_bonus": LOGIN_BONUS_PRO_TAG * login_tage,
            "spieltagspunkte": punkte_summe * PUNKTE_EURO,
            "erfolge_spieltage": erfolge.get(n, 0),
            "erfolge_saison": einmal,
        }
        budget_est = sum(teile.values())
        tv = m.get("team_value")
        kreditrahmen = round(0.33 * tv) if isinstance(tv, (int, float)) else 0
        squad = m.get("squad") or []
        club_counts = {}
        for p in squad:
            club = p.get("team") or p.get("tn")
            if club:
                club_counts[club] = club_counts.get(club, 0) + 1
        row = {
            "manager": n,
            "budget_est": round(budget_est),
            "budget_est_confidence": "geschaetzt",
            "teile": {k: round(v) for k, v in teile.items()},
            "abgerechnete_spieltage": sorted(paid_days),
            "transfers_saison": len(mine),
            "erfolge_detail": erfolge_detail.get(n, []) + recon_detail.get(n, []),
            "kreditrahmen": kreditrahmen,
            "max_gebot": round(budget_est + kreditrahmen),
            "squad_size": len(squad),
            "freie_kaderplaetze": (max_squad_size - len(squad)
                                   if isinstance(max_squad_size, (int, float)) else None),
            "clubs_am_limit": sorted(c for c, k in club_counts.items()
                                     if isinstance(max_players_per_club, (int, float))
                                     and k >= max_players_per_club),
        }
        if own_name and n == own_name and isinstance(own_budget, (int, float)):
            row["budget_echt"] = round(own_budget)
            row["abweichung"] = round(budget_est - own_budget)
        rows.append(row)
    # Kai ist die Probe aufs Exempel: liegt seine Schaetzung mehr als 3 Mio
    # neben dem echten Kontostand, stimmt irgendwo eine Annahme nicht (z. B.
    # direkt nach einem Reset) - dann gelten alle Zahlen als unsicher.
    kai = next((r for r in rows if "abweichung" in r), None)
    if kai and abs(kai["abweichung"]) > 3_000_000:
        for r in rows:
            r["budget_est_confidence"] = "unsicher"
    return rows


def build_bid_profiles(manager_names, transfer_rows):
    """Overpay-Kalibrierung je Manager und Marktwert-Segment (Kai, 24.09.,
    Feature-Request). Segmentiert Kaeufe jedes Managers nach dem
    Marktwert zum Transferzeitpunkt (market_value_at_transfer) in feste
    Euro-Segmente (BID_PROFILE_SEGMENTS) und fasst pro Segment n,
    median_overpay_pct und max_overpay_pct zusammen.

    Nur Zeilen mit mv_source != "unbekannt" fliessen ein - ohne
    rekonstruierten Marktwert gibt es auch keinen Overpay-Prozentsatz,
    sondern eine leere Zelle (siehe overpay_pct in build_transfer_rows), die
    hier faelschlich als 0 % einginge statt einfach zu fehlen. Ein Segment
    mit n < 3 wird trotzdem ausgegeben (nicht unterschlagen), ist aber
    statistisch duenn - das gehoert in die Einordnung, wenn das benutzt
    wird, nicht in die Zahl selbst."""
    profiles = []
    for name in manager_names:
        kaeufe = [
            t for t in transfer_rows
            if t.get("kind") == "kauf" and t.get("buyer") == name
            and t.get("mv_source") not in (None, "", "unbekannt")
        ]
        segments = []
        for lo, hi in BID_PROFILE_SEGMENTS:
            in_segment = []
            for t in kaeufe:
                try:
                    mv = float(t.get("market_value_at_transfer"))
                    pct = float(t.get("overpay_pct"))
                except (TypeError, ValueError):
                    continue
                if mv >= lo and (hi is None or mv < hi):
                    in_segment.append(pct)
            segments.append({
                "von": lo,
                "bis": hi,
                "n": len(in_segment),
                "median_overpay_pct": (round(statistics.median(in_segment), 1)
                                       if in_segment else None),
                "max_overpay_pct": round(max(in_segment), 1) if in_segment else None,
            })
        profiles.append({"manager": name, "segments": segments})
    return profiles


def build_transfer_rows(transfers, mv_index, hist_players_rows):
    """Raw transfer events -> archive rows with market value at the time of
    the transfer and overpay, wherever that value is still reconstructable.
    Never guesses: a transfer with no recoverable market value keeps
    market_value_at_transfer/overpay/overpay_pct empty and mv_source is
    "unbekannt" instead of a made-up number."""
    rows = []
    for t in transfers:
        pid = str(t.get("player_id") or "")
        price = t.get("price")
        at_raw = t.get("at")
        day = None
        if at_raw:
            try:
                day = datetime.fromisoformat(str(at_raw).replace("Z", "+00:00")).date()
            except Exception:
                day = None

        mv, source = None, "unbekannt"
        if pid and day:
            hist = mv_index.get(pid)
            if hist:
                exact = _mv_at_date(hist, day)
                if exact is not None:
                    mv, source = exact, "mv_history_exakt"
            if mv is None:
                approx = _mv_from_history_players(hist_players_rows, pid, day)
                if approx is not None:
                    mv, source = approx, "history_players_naeherung"

        overpay = overpay_pct = ""
        if isinstance(mv, (int, float)) and mv and isinstance(price, (int, float)):
            overpay = round(price - mv)
            overpay_pct = round((price / mv - 1) * 100, 1)

        rows.append({
            "event_id": t.get("event_id") or "",
            "at": at_raw or "",
            "kind": t.get("kind") or "",
            "player": t.get("player") or "",
            "player_id": pid,
            "team": t.get("team") or "",
            "buyer": t.get("buyer") or "",
            "seller": t.get("seller") or "",
            "price": price if price is not None else "",
            "market_value_at_transfer": int(mv) if isinstance(mv, (int, float)) else "",
            "overpay": overpay,
            "overpay_pct": overpay_pct,
            "mv_source": source,
        })
    return rows


def get_text_with_gist_fallback(repo, token, gist_id, gist_token,
                                repo_path, gist_filename):
    """Plain-text 'previous run' read: repo first (get_repo_text), gist
    second - same precedence load_prev() uses for JSON files, just for a
    CSV gist file, which get_gist_file() cannot handle (it only parses
    JSON). Also unwraps a truncated gist blob, like get_gist_file() does."""
    text = get_repo_text(repo, token, repo_path)
    if not text.strip() and gist_id and gist_token:
        try:
            r = github.get(
                f"https://api.github.com/gists/{gist_id}",
                headers={"Authorization": f"Bearer {gist_token}",
                         "Accept": "application/vnd.github+json"},
                timeout=TIMEOUT,
            )
            if r.status_code == 200:
                entry = (r.json().get("files") or {}).get(gist_filename) or {}
                text = entry.get("content") or ""
                if entry.get("truncated") and entry.get("raw_url"):
                    raw = github.get(entry["raw_url"], timeout=60)
                    text = raw.text if raw.status_code == 200 else text
        except Exception as e:
            print(f"  Gist-Lesen {gist_filename} fehlgeschlagen: {e}")
    return text


def merge_transfer_archive(repo, token, gist_id, gist_token, transfers,
                           mv_index, hist_players_rows):
    """Reads the existing history_transfers.csv (repo first, gist second -
    same precedence as every other 'previous run' read here), adds every
    transfer this run saw that is not in it yet (deduped by event_id, or by
    a composite key on the rare event without one), and returns the merged
    CSV text, how many rows were actually new, the new total, and the full
    merged row list (so callers like the bid archive below do not have to
    reparse the CSV they just got)."""
    existing_text = get_text_with_gist_fallback(
        repo, token, gist_id, gist_token,
        "data/history_transfers.csv", "history_transfers.csv",
    )

    existing_rows = parse_transfer_csv(existing_text)

    # Nachtraeglicher Versuch fuer Zeilen, die beim ersten Mal mv_source
    # "unbekannt" bekamen: history_players.csv war zu dem Zeitpunkt oft noch
    # nicht weit genug zurueck archiviert, um _mv_from_history_players()
    # etwas liefern zu lassen. Das Archiv waechst aber jede Woche weiter
    # zurueck (neue Spieltage kommen hinzu), also kann ein spaeterer Lauf
    # genau dieselbe Zeile jetzt aufloesen - bisher blieb sie fuer immer
    # "unbekannt" stehen, weil existing_rows nie erneut durch
    # build_transfer_rows() lief (Kai, 24.09., Bug 11). Nur nachtraeglich
    # AUFFUELLEN, nie eine schon aufgeloeste Zeile anfassen.
    resolved_n = 0
    for r in existing_rows:
        if r.get("mv_source") != "unbekannt":
            continue
        pid = str(r.get("player_id") or "")
        at_raw = r.get("at")
        if not (pid and at_raw):
            continue
        try:
            day = datetime.fromisoformat(str(at_raw).replace("Z", "+00:00")).date()
        except Exception:
            continue
        mv, source = None, None
        hist = mv_index.get(pid)
        if hist:
            exact = _mv_at_date(hist, day)
            if exact is not None:
                mv, source = exact, "mv_history_exakt"
        if mv is None:
            approx = _mv_from_history_players(hist_players_rows, pid, day)
            if approx is not None:
                mv, source = approx, "history_players_naeherung"
        if mv is None:
            continue
        # existing_rows kommt aus dem geparsten CSV, price ist dort also ein
        # String - anders als im frischen Pfad in build_transfer_rows(), wo
        # price noch die rohe Zahl aus der API ist.
        try:
            price = float(r.get("price")) if r.get("price") not in (None, "") else None
        except (TypeError, ValueError):
            price = None
        r["market_value_at_transfer"] = int(mv)
        if isinstance(price, (int, float)) and mv:
            r["overpay"] = round(price - mv)
            r["overpay_pct"] = round((price / mv - 1) * 100, 1)
        r["mv_source"] = source
        resolved_n += 1
    if resolved_n:
        print(f"  Nachtraeglich aufgeloest: {resolved_n} vorher 'unbekannte' "
              f"mv_source-Zeile(n) in history_transfers.csv.")

    known_ids = {r.get("event_id") for r in existing_rows if r.get("event_id")}
    known_composite = {
        (r.get("at"), r.get("player_id"), r.get("buyer"), r.get("seller"), r.get("price"))
        for r in existing_rows
    }

    new_transfers = []
    for t in transfers:
        eid = t.get("event_id")
        if eid:
            if eid in known_ids:
                continue
        else:
            key = (t.get("at"), str(t.get("player_id") or ""), t.get("buyer"),
                  t.get("seller"), t.get("price"))
            if key in known_composite:
                continue
        new_transfers.append(t)

    new_rows = build_transfer_rows(new_transfers, mv_index, hist_players_rows)
    all_rows = existing_rows + new_rows
    all_rows.sort(key=lambda r: r.get("at") or "")
    return (render_transfer_csv(all_rows), len(new_rows), len(all_rows),
            all_rows, resolved_n)


# --------------------------------------------------------------------------
# bid archive (history_my_bids.csv)
# --------------------------------------------------------------------------
#
# my_open_bids in league.json is a live snapshot: it only shows bids that
# are STILL open right now. Once a listing resolves (won, lost to another
# manager, or withdrawn) it simply disappears from there, with no record of
# what happened - exactly the information Kai wants, to see how his bids
# need to change to actually win. This builds that record: every bid ever
# seen, upserted while it stays open (a re-bid on the same listing updates
# the same row, keyed by player_id+expires_at, instead of adding a second
# one), and resolved once it drops out of my_open_bids - "gewonnen" if the
# player is now in the squad with a matching purchase, "verloren" if
# history_transfers.csv shows someone else bought it after the bid expired,
# "unklar" if neither is found (checked again on later runs, in case the
# transfer archive simply had not caught up yet - see BID_RESOLVE_MAX_DAYS
# for the cutoff after which that stops being retried).

def parse_my_bids_csv(text):
    if not text or not text.strip():
        return []
    return list(csv.DictReader(io.StringIO(text)))


def render_my_bids_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=MY_BID_FIELDS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in MY_BID_FIELDS})
    return buf.getvalue()


def _parse_ts(s):
    """ISO timestamp -> aware datetime, or None. Tolerates both the 'Z'
    suffix Kickbase's own feed uses and the '+00:00' suffix Python's own
    isoformat() writes for expires_at - a plain string compare between the
    two would get the ordering wrong for otherwise-identical instants."""
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def _resolve_bid(row, squad_players, transfer_rows, now_iso, my_manager_name=None):
    """A bid that fell out of my_open_bids - figure out what happened to
    it, without ever guessing. Mutates and returns row; row['status'] stays
    'offen'/'unklar' (tried again next run) until a real answer is found,
    or BID_RESOLVE_MAX_DAYS have passed since expiry."""
    pid = str(row.get("player_id") or "")

    for p in squad_players:
        if str(p.get("i")) == pid and p.get("acquired") == "gekauft":
            price = p.get("purchase_price")
            if price is not None:
                row["status"] = "gewonnen"
                row["resolved_at"] = p.get("purchased_at") or now_iso
                row["resolved_price"] = price
                row["resolved_buyer"] = "ich"
                row["resolved_note"] = "eigener Kauf in squad.json gefunden"
                return row

    expires = _parse_ts(row.get("expires_at"))
    if expires:
        cutoff = expires + timedelta(days=BID_RESOLVE_MAX_DAYS)
        for t in transfer_rows:
            if str(t.get("player_id")) != pid or t.get("kind") != "kauf":
                continue
            at = _parse_ts(t.get("at"))
            if at and expires <= at <= cutoff:
                # "acquired"/"purchase_price" in squad.json koennen direkt
                # nach einem Kauf kurz leer sein (siehe Zahlenfalle), dann
                # greift der squad.json-Zweig oben noch nicht. Ohne diesen
                # Check wuerde ein SELBST gewonnenes Gebot hier trotzdem als
                # "verloren" archiviert, weil das Transfer-Archiv den Kauf
                # zwar findet, aber den Kaeufer nie mit dem eigenen Namen
                # abgleicht (Kai, 24.09., Bug 3).
                buyer = t.get("buyer") or ""
                if my_manager_name and buyer == my_manager_name:
                    row["status"] = "gewonnen"
                    row["resolved_at"] = t.get("at") or now_iso
                    row["resolved_price"] = t.get("price") or ""
                    row["resolved_buyer"] = "ich"
                    row["resolved_note"] = (
                        "eigener Kauf im Transfer-Archiv gefunden (squad.json "
                        "hatte acquired/purchase_price noch nicht gesetzt)"
                    )
                    return row
                row["status"] = "verloren"
                row["resolved_at"] = t.get("at") or ""
                row["resolved_price"] = t.get("price") or ""
                row["resolved_buyer"] = buyer or "unbekannt"
                row["resolved_note"] = ("Kauf durch anderen Manager im "
                                        "Transfer-Archiv gefunden")
                return row
        if datetime.now(timezone.utc) > cutoff:
            row["status"] = "unklar"
            row["resolved_note"] = (
                f"seit {BID_RESOLVE_MAX_DAYS} Tagen kein passender Transfer "
                "gefunden, Suche aufgegeben (evtl. zurueckgezogenes Listing)"
            )
            return row

    row["status"] = "unklar"
    row["resolved_note"] = "Gebot nicht mehr offen, noch kein passender Transfer gefunden"
    return row


def _collapse_drifted_bid_duplicates(rows):
    """One-time cleanup for rows the pre-fix expires_at drift already wrote
    (Kai, 24.09., Bug 4): same player, same bid amount and status, but
    expires_at a few seconds apart because it used to be computed fresh
    (down to the microsecond) on every single run instead of rounded to the
    minute. Collapses those into a single row (earliest first_seen, latest
    last_seen_open kept) without touching genuinely different bids - a real
    second bid on the same player normally sits hours apart, not seconds."""
    by_pid = {}
    for r in rows:
        by_pid.setdefault(r.get("player_id"), []).append(r)

    kept = []
    for pid, group in by_pid.items():
        group.sort(key=lambda r: r.get("expires_at") or "")
        clusters = []
        for r in group:
            placed = False
            for cluster in clusters:
                last = cluster[-1]
                t1, t2 = _parse_ts(last.get("expires_at")), _parse_ts(r.get("expires_at"))
                same_bucket = (
                    t1 and t2 and abs((t2 - t1).total_seconds()) <= 120
                    and (last.get("bid_amount") or "") == (r.get("bid_amount") or "")
                    and (last.get("status") or "") == (r.get("status") or "")
                )
                if same_bucket:
                    cluster.append(r)
                    placed = True
                    break
            if not placed:
                clusters.append([r])
        for cluster in clusters:
            if len(cluster) == 1:
                kept.append(cluster[0])
                continue
            merged = dict(cluster[-1])
            merged["first_seen"] = min(
                (c.get("first_seen") or "" for c in cluster), default=""
            ) or cluster[0].get("first_seen", "")
            merged["expires_at"] = max(c.get("expires_at") or "" for c in cluster)
            kept.append(merged)
    return kept


def merge_my_bids_archive(repo, token, gist_id, gist_token, open_bids,
                          squad_players, transfer_rows, my_manager_name=None):
    """Upserts every currently open bid and tries to resolve any bid that
    is no longer open and still unresolved. Returns the merged CSV text,
    how many rows were new/updated/newly resolved, and the new total."""
    existing_text = get_text_with_gist_fallback(
        repo, token, gist_id, gist_token,
        "data/history_my_bids.csv", "history_my_bids.csv",
    )
    parsed_rows = parse_my_bids_csv(existing_text)
    cleaned_rows = _collapse_drifted_bid_duplicates(parsed_rows)
    by_key = {(r.get("player_id"), r.get("expires_at")): r
             for r in cleaned_rows}
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # Zaehlt auch als Aenderung, wenn die einmalige Bereinigung oben
    # bereits Zeilen zusammengelegt hat - sonst wuerde ein Lauf ohne neue
    # Gebote das bereinigte Archiv gar nicht erst schreiben.
    changed = len(parsed_rows) - len(cleaned_rows)

    open_keys = set()
    for b in open_bids:
        pid = str(b.get("player_id") or "")
        expires = b.get("expires_at") or ""
        key = (pid, expires)
        open_keys.add(key)
        row = by_key.get(key)
        if row is None:
            row = {"player_id": pid, "first_seen": now_iso}
            by_key[key] = row
            changed += 1
        elif (str(row.get("bid_amount") or "") != str(b.get("my_bid") or "")
              or row.get("status") != "offen"):
            changed += 1
        row.update({
            "player": b.get("player") or "",
            "team": b.get("team") or "",
            "position": b.get("position") or "",
            "bid_amount": b.get("my_bid") if b.get("my_bid") is not None else "",
            "market_value_at_bid": b.get("market_value") if b.get("market_value") is not None else "",
            "bid_vs_mv_pct": b.get("bid_vs_mv_pct") if b.get("bid_vs_mv_pct") is not None else "",
            "competing_offers": b.get("competing_offers") if b.get("competing_offers") is not None else "",
            "expires_at": expires,
            "last_seen_open": now_iso,
            "status": "offen",
            "resolved_at": "", "resolved_price": "", "resolved_buyer": "",
            "resolved_note": "",
        })

    # Einmalkorrektur fuer Altzeilen von vor dem 24.09.-Fix in _resolve_bid():
    # dort konnte ein selbst gewonnenes Gebot als "verloren" mit dem eigenen
    # Managernamen als Kaeufer landen (9 Zeilen, 15.-23.09.). Idempotent,
    # danach findet die Schleife nichts mehr.
    if my_manager_name:
        for row in by_key.values():
            if (row.get("status") == "verloren"
                    and row.get("resolved_buyer") == my_manager_name):
                row["status"] = "gewonnen"
                row["resolved_buyer"] = "ich"
                row["resolved_note"] = (
                    "eigener Kauf im Transfer-Archiv gefunden (nachtraeglich "
                    "korrigiert, war vor dem 24.09.-Fix als verloren archiviert)"
                )
                changed += 1

    for key, row in by_key.items():
        if key in open_keys or row.get("status") not in ("offen", "unklar"):
            continue
        before = row.get("status")
        _resolve_bid(row, squad_players, transfer_rows, now_iso, my_manager_name)
        if row.get("status") != before:
            changed += 1

    all_rows = sorted(by_key.values(), key=lambda r: r.get("first_seen") or "")
    return render_my_bids_csv(all_rows), changed, len(all_rows)


def main():
    started_at = time.time()
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "saunaclub")
    data_repo = os.environ.get("DATA_REPO")
    data_token = os.environ.get("DATA_TOKEN")
    gist_id = os.environ.get("GIST_ID")
    gist_token = os.environ.get("GIST_TOKEN")

    mode = (os.environ.get("DUMP_MODE") or "full").strip().lower()
    if mode not in ("full", "light"):
        mode = "full"

    # One-time (or occasional) deep pull for history_transfers.csv. Only
    # makes sense on a full run - a light run always caps at one page
    # regardless, see collect(). Every normal run still merges whatever
    # transfers it saw into the same CSV, this flag just widens the net.
    transfer_backfill = os.environ.get("TRANSFER_BACKFILL") == "1"
    if transfer_backfill and mode != "full":
        print("TRANSFER_BACKFILL ignoriert: nur im Volllauf (DUMP_MODE=full) "
              "sinnvoll, ein Schnelllauf holt sowieso nur eine Seite.")
        transfer_backfill = False

    if not (data_repo and data_token) and not (gist_id and gist_token):
        sys.exit("Kein Ziel konfiguriert: weder DATA_REPO/DATA_TOKEN noch "
                 "GIST_ID/GIST_TOKEN gesetzt. Abbruch, bevor umsonst "
                 "hunderte API-Calls laufen.")

    prior_state, state_src = load_prev("_state.json", data_repo, data_token,
                                       gist_id, gist_token)
    prev = {}
    # Weder Vorgaengerdaten noch eine leere Kickbase-Antwort sollen den Lauf
    # noch hart abbrechen (das erzeugte alle 30 Minuten eine Fehlermail).
    # Stattdessen werden market.json/squad.json diesmal einfach ausgelassen,
    # der Rest wird ganz normal veroeffentlicht.
    skip_market_squad = False
    skip_reason = None
    if mode == "light":
        prev_market, m_src = load_prev("market.json", data_repo, data_token,
                                       gist_id, gist_token)
        prev_squad, s_src = load_prev("squad.json", data_repo, data_token,
                                      gist_id, gist_token)
        prev = {"market": prev_market, "squad": prev_squad}
        n_market = len(index_by_id(prev_market))
        n_squad = len(index_by_id(prev_squad))
        print(f"Schnelllauf: {n_market} Marktspieler ({m_src}) und {n_squad} "
              f"Kaderspieler ({s_src}) aus dem letzten Volllauf uebernommen, "
              f"Listing-Zustand aus {state_src}")
        # Without the previous dump a light run would publish records with no
        # history, no form and no purchase prices, overwriting good data with
        # worse data. Better to skip just these two files this cycle than to
        # abort the whole run (and page someone every 30 minutes for it).
        if n_market == 0 and n_squad == 0:
            skip_market_squad = True
            skip_reason = (
                "Vorgaengerdaten weder aus Repo noch aus Gist lesbar. Ein "
                "Schnelllauf ohne sie wuerde market.json und squad.json ohne "
                "Historie ueberschreiben, deshalb werden beide diesmal nicht "
                "geschrieben. Bestehende Dateien im Repo bleiben unangetastet, "
                "der Rest des Laufs wird normal veroeffentlicht."
            )
            print(f"  ACHTUNG: {skip_reason}")

    if mode == "full":
        # Marktwertverlaeufe des Pools: nach dem 22-Uhr-Update einmal frisch,
        # sonst aus dem letzten players.json (siehe collect)
        prev_players, _ = load_prev("players.json", data_repo, data_token,
                                    gist_id, gist_token)
        prev = {"players": prev_players}

    me_user = login(email, password)
    league_entry = find_league(league_name)

    league, market, squad, rivals, players_file, new_state = collect(
        league_entry, me_user, prior_state, mode=mode, prev=prev,
        backfill_transfers=transfer_backfill,
    )
    transfers_full = league.pop("_transfers_full", [])
    league["dump_mode"] = mode

    kickoffs = league.pop("_kickoffs", None) or {}
    if mode == "full" and data_repo and data_token:
        rotate_season_archives(data_repo, data_token, kickoffs)

    # ---- manager_budgets: Budget-/Gebotsschaetzung je Manager (Kai, 24.09.,
    # Feature-Request). Braucht rivals[].squad, das nur im Volllauf gefuellt
    # wird. Liest history_transfers.csv frisch aus dem Repo statt auf
    # transfer_rows von weiter unten zu warten - der Merge dort laeuft erst
    # NACH dem Haupt-Upload dieses Laufs, ein Tag alte Zahlen fuer eine
    # Schaetzung zu benutzen ist unproblematisch, eine zweite Upload-Runde
    # dafuer waere unnoetig kompliziert. ----
    if mode == "full":
        ident = league.get("my_identity") or {}
        hist_t_text = get_text_with_gist_fallback(
            data_repo, data_token, gist_id, gist_token,
            "data/history_transfers.csv", "history_transfers.csv",
        )
        budget_transfer_rows = parse_transfer_csv(hist_t_text)
        hist_p_text = get_text_with_gist_fallback(
            data_repo, data_token, gist_id, gist_token,
            "data/history_players.csv", "history_players.csv",
        )
        hist_p_rows_for_budget = (
            list(csv.DictReader(io.StringIO(hist_p_text))) if hist_p_text.strip() else []
        )
        managers = []
        if ident.get("manager_name"):
            managers.append({
                "name": ident["manager_name"],
                "user_id": ident.get("user_id"),
                "squad": squad.get("players") or [],
                "team_value": ident.get("team_value"),
            })
        for r in (rivals.get("rivals") or []):
            # rivals.json enthaelt auch Kai selbst - ohne diesen Filter stand
            # er in manager_budgets/bid_profiles doppelt (12 Zeilen bei 11
            # Managern, beobachtet am 12.10.).
            if (ident.get("user_id") and str(r.get("user_id")) == str(ident["user_id"])) \
                    or (ident.get("manager_name") and r.get("name") == ident["manager_name"]):
                continue
            managers.append({
                "name": r.get("name"),
                "user_id": r.get("user_id"),
                "squad": r.get("squad") or [],
                "team_value": (r.get("ranking") or {}).get("tv"),
            })
        # Bewusst ohne Bedingung an history_players.csv: zu Saisonbeginn (und
        # nach einer Rotation) ist die Datei leer, die Schaetzung muss trotzdem
        # ab Tag 1 laufen - Transfers, Bonus und Startbudget kommen aus der API.
        if managers:
            rules = league.get("rules") or {}
            hist_l_text = get_repo_text(data_repo, data_token, "data/history_league.csv")
            hist_l_rows = list(csv.DictReader(io.StringIO(hist_l_text))) if hist_l_text.strip() else []
            # MVP-Auto-Verkaeufe dieses Laufs sind erst nach dem Merge weiter
            # unten im Archiv - fuer die Schaetzung schon jetzt mitzaehlen.
            known_ev = {t.get("event_id") for t in budget_transfer_rows if t.get("event_id")}
            budget_transfer_rows = budget_transfer_rows + [
                t for t in transfers_full
                if t.get("kind") == "auto_verkauf_mvp" and t.get("event_id") not in known_ev]
            now_utc = datetime.now(timezone.utc)
            own_name = ident.get("manager_name")
            own_budget = (league.get("me") or {}).get("b")

            def budgets(epoch, only_me=False):
                return build_manager_budgets_v2(
                    [m for m in managers if not only_me or m.get("name") == own_name],
                    league.get("overview"), league.get("_manager_transfers") or [],
                    budget_transfer_rows, hist_l_rows, hist_p_rows_for_budget,
                    league.get("_lineups") or [], league.get("schedule"), now_utc,
                    rules.get("max_squad_size"), rules.get("max_players_per_club"),
                    own_name=own_name, own_budget=own_budget, epoch=epoch,
                    kickoffs=kickoffs)

            def kai_abweichung(start, nach):
                rows_ = budgets({"start": start.isoformat(), "nach_spieltag": nach},
                                only_me=True)
                return rows_[0].get("abweichung") if rows_ else None

            kai_zeiten = [_ts(t.get("at")) for t in (league.get("_manager_transfers") or [])
                          if t.get("manager") == own_name]
            epoch = detect_epoch(data_repo, data_token, league.get("overview"),
                                 league.get("ranking"), hist_l_rows, kickoffs, now_utc,
                                 kai_zeiten=kai_zeiten, kai_abweichung=kai_abweichung)
            league["manager_budgets"] = budgets(epoch)
            league["budget_epoche"] = epoch
            league["manager_budgets_note"] = (
                "Alles gilt ab Beginn der laufenden Epoche (budget_epoche.start: "
                "Saisonstart oder letzter Liga-Reset zur Saisonhaelfte; Spieltage "
                "bis budget_epoche.nach_spieltag zaehlen nicht mehr). "
                "budget_est = Startbudget (overview.b) + Verkaeufe - Kaeufe seit "
                "Epochenbeginn (/managers/{uid}/transfer, vollstaendig) + "
                "MVP-Auto-Verkaeufe (Feed Typ 32, aeltere Spieltage aus "
                "history_players rekonstruiert) + Login-Bonus 100 Tsd je Tag seit "
                "Saisonstart + Spieltagspunkte x 1.000 EUR je abgerechnetem "
                "Spieltag + Erfolge (Spieltagspunkte, Spieltagssieg, bester "
                "Starter, MVP aufgestellt, Tormaschine, Saisonpunkte, Saisonsiege, "
                "Transferkoenig). Aufschluesselung in teile, Einzelposten in "
                "erfolge_detail. Nicht enthalten: Teamwert- und Haendchen-Erfolge "
                "(meist schon frueher geholt), Kleinkram. Login-Bonus ist fuer "
                "Mitspieler angenommen (taeglich eingeloggt). Fuer Kai stehen "
                "budget_echt und abweichung daneben, als laufende Kontrolle. Liegt "
                "Kais abweichung ueber 3 Mio, steht budget_est_confidence bei allen "
                "auf 'unsicher'."
            )
            league["bid_profiles"] = build_bid_profiles(
                [m["name"] for m in managers if m.get("name")],
                budget_transfer_rows,
            )
            league["bid_profiles_note"] = (
                "Je Manager und Marktwert-Segment (von/bis in Euro, bis=null "
                "= nach oben offen) aus seinen eigenen Kaeufen in "
                "history_transfers.csv: n = Anzahl Kaeufe im Segment, "
                "median_overpay_pct/max_overpay_pct aus overpay_pct dieser "
                "Kaeufe. Nur Kaeufe mit bekanntem mv_source (nicht "
                "'unbekannt') zaehlen mit, siehe mv_source-Erklaerung in "
                "Abschnitt 4 des Skills. n und beide Prozentwerte sind null, "
                "wenn keine passenden Kaeufe gefunden wurden - dann NICHT als "
                "0 % lesen. Ein Segment mit kleinem n (unter 3) ist "
                "statistisch duenn, das beim Interpretieren mitsagen. "
                "Segmentgrenzen sind fest (0-3, 3-10, 10-20, 20+ Mio), nicht "
                "pro Manager angepasst."
            )
        else:
            print("  manager_budgets/bid_profiles uebersprungen: keine Manager "
                  "(my_identity und rivals leer).")
        league["full_fields_fetched_at"] = league.get("fetched_at")
    else:
        carry_full_league_fields(league, data_repo, data_token, gist_id, gist_token)

    # Nur fuer die Archive unten, nicht Teil von league.json.
    manager_transfers = league.pop("_manager_transfers", None)
    lineups_rows = league.pop("_lineups", None)
    feed_events = league.pop("_events_full", [])

    failed = [e for e in _probe_log if not e.get("ok")]
    probe = {
        "fetched_at": league["fetched_at"],
        "dump_mode": mode,
        "endpoints_ok": len(_probe_log) - len(failed),
        "endpoints_total": len(_probe_log),
        "failed": [{"path": e["path"], "status": e["status"]} for e in failed][:40],
    }

    files = {
        "league.json": league,
        "market.json": market,
        "squad.json": squad,
        "rivals.json": rivals,
        "players.json": players_file,
        "probe.json": probe,
        "_state.json": new_state,
    }
    if mode == "light":
        for skip in ("rivals.json", "players.json"):
            files.pop(skip, None)
    if skip_market_squad:
        for skip in ("market.json", "squad.json"):
            files.pop(skip, None)
        print(f"  market.json/squad.json werden diesmal NICHT veroeffentlicht: "
              f"{skip_reason}")

    print(f"=== MODUS: {mode.upper()} ===")
    print("=== ENDPOINTS ===")
    print(f"  {probe['endpoints_ok']}/{probe['endpoints_total']} OK, "
          f"{len(failed)} fehlgeschlagen")
    for e in failed[:15]:
        print(f"  {e['status']} {e['path']}")

    # A run that answers 200 to everything but returns nothing useful used to
    # look identical to a good run in the log. It no longer does - and it no
    # longer kills the whole run either, just these two files.
    if not market["players"] and not squad["players"]:
        skip_market_squad = True
        skip_reason = (
            (skip_reason + " Ausserdem hat ") if skip_reason else "Kickbase hat "
        ) + ("weder Markt- noch Kaderspieler geliefert (leere Antwort, "
             "vermutlich Wartung). market.json/squad.json bleiben im Repo "
             "unangetastet, der Rest wird normal veroeffentlicht.")
        print(f"  ACHTUNG: {skip_reason}")

    # Self-check: these two silently emptied themselves before and nobody
    # noticed until the briefing came out hollow. Print proof, every run.
    print("\n=== INHALTS-KONTROLLE ===")
    moves = league.get("activity_market_moves") or []
    others = league.get("activity_other") or []
    print(f"  Marktwert-Ereignisse: {len(moves)}, Sonstiges: {len(others)}")
    if moves:
        m = moves[0]
        print(f"    zuletzt: {m.get('player')} -> {m.get('market_value')}")
    print(f"  Feed-Typen: {league.get('activity_types_seen')}")
    known = {3, 15, 22}
    unknown = [t for t in (league.get("activity_types_seen") or []) if t not in known]
    if unknown:
        print(f"    unbekannte Typen {unknown} - Beispiele:")
        for o in others:
            if o.get("type") in unknown:
                print(f"      Typ {o['type']}: {json.dumps(o, ensure_ascii=False)[:180]}")
    trs = league.get("activity_transfers") or []
    print(f"  Transfers (type 15): {len(trs)}")
    for t in trs[:4]:
        if t.get("kind") == "kauf":
            what = f"{t.get('buyer')} kauft {t.get('player')}"
        elif t.get("kind") == "verkauf":
            what = f"{t.get('seller')} verkauft {t.get('player')}"
        else:
            what = f"{t.get('player')} an Kickbase verkauft"
        print(f"    {t.get('at')} {what} fuer {t.get('price')}")
    profs = league.get("transfers_by_buyer") or {}
    print(f"  Kaeuferprofile: {len(profs)}")
    for name, p in list(profs.items())[:5]:
        print(f"    {name}: {p['purchases']} Kaeufe, {p['total_spent']} gesamt, "
              f"Schnitt {p.get('avg_price')}")

    started = league.get("season_started")
    print(f"  Saison gestartet: {started}"
          + ("  -> Punkte stammen aus der VORSAISON" if started is False else ""))

    tops = league.get("top_players_reference") or []
    print(f"  Top-Spieler: {len(tops)} Eintraege")
    if tops:
        t = tops[0]
        print(f"    Bester: {t.get('n')} ({t.get('team', t.get('tid'))}) {t.get('p')} Punkte")
    else:
        print("    WARNUNG: Referenzliste leer")

    print(f"  Vereinsnamen zugeordnet: {len(league.get('team_names') or {})}")
    listed = [p for p in squad['players'] if p.get('listed_by_me')]
    print(f"  Von dir zum Verkauf gelistet: {len(listed)}"
          + (f" ({', '.join(p.get('name', '?') for p in listed)})" if listed else ""))
    ident = league.get("my_identity") or {}
    print(f"  Deine Kennung: {ident.get('manager_name')} "
          f"(Kader {ident.get('squad_size')} Spieler)")
    bd = league.get("budget_detail") or {}
    if bd:
        print(f"  Budget frei {bd.get('b')}, Saldo falls alle offenen Gebote "
              f"zuschlagen {bd.get('pbaa')}")
    if mode == "full":
        print(f"  Spielerpool: {len(players_file['players'])} Spieler aus allen Vereinen")
    bids = league.get("my_open_bids") or []
    print(f"  Offene Gebote: {len(bids)}, gesamt {league.get('my_open_bids_total')}")
    for b in bids[:5]:
        print(f"    {b['player']} {b['my_bid']} ({b['bid_vs_mv_pct']}% zum Marktwert, "
              f"{b['competing_offers']} Gebote gesamt)")
    exact = [p for p in squad["players"] if p.get("purchase_price")]
    print(f"  Echter Kaufpreis: {len(exact)}/{len(squad['players'])} Kaderspieler")
    withhist = [p for p in market["players"] if p.get("mv_history")]
    print(f"  Marktwert-Historie vorhanden: {len(withhist)}/{len(market['players'])} "
          f"Marktspieler")
    if mode == "light" and market["players"] and not withhist:
        print("  ACHTUNG: Schnelllauf ohne uebernommene Historie - "
              "Volllauf pruefen!")
    r = league.get("rules") or {}
    print(f"  Ligaregeln: max {r.get('max_squad_size')} Spieler, "
          f"max {r.get('max_players_per_club')} pro Verein, "
          f"Startbudget {r.get('start_budget')}")
    print(f"  Feed-Fenster: {league.get('activity_window_days')} Tage, "
          f"{len(league.get('activity_transfers') or [])} Transfers")
    bought = [p for p in squad['players'] if p.get('acquired') == 'gekauft']
    print(f"  Einstandspreis bekannt: {len(bought)}/{len(squad['players'])} Kaderspieler")
    exp = [p for p in market['players'] if p.get('expires_at')]
    print(f"  Ablaufzeit berechnet: {len(exp)}/{len(market['players'])} Listings")
    if exp:
        e = exp[0]
        print(f"    z.B. {e.get('name')}: laeuft {e.get('expires_at')[:16]} ab "
              f"({e.get('expires_at_source')})")
    sample = next((p for p in market['players'] if p.get('eff_points_per_mio')), None)
    if sample:
        print(f"  Kennzahlen-Beispiel: {sample.get('name')} "
              f"{sample.get('eff_points_per_mio')} Pkt/Mio, "
              f"24h {sample.get('mv_change_24h_pct')}%")

    print("\n=== DATEIGROESSEN ===")
    rendered = {}
    total = 0
    for name, payload in files.items():
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        rendered[name] = content
        total += len(content)
        flag = "  <-- ZU GROSS" if len(content) > 200_000 else ""
        print(f"  {name}: {len(content):>8} Zeichen{flag}")
    print(f"  gesamt:      {total} Zeichen")
    print(f"  Marktspieler: {len(market['players'])}, Kader: {len(squad['players'])}, "
          f"Rivalen: {len(rivals['rivals'])}")

    # Two destinations on purpose: the secret gist keeps the data private
    # when the briefing can reach it, the public repo guarantees the
    # briefing can always read *something* if that route is blocked.
    print("\n=== UPLOAD ===")
    gist_ok = False
    repo_ok = False

    if gist_id and gist_token:
        gist_ok, err = push_gist(gist_id, gist_token, rendered)
        print("  Gist (privat):      OK" if gist_ok else f"  Gist (privat):      FAIL {err}")
    else:
        print("  Gist (privat):      uebersprungen (GIST_ID/GIST_TOKEN fehlen)")

    if data_repo and data_token:
        results = []
        for name, content in rendered.items():
            ok, err = put_file(data_repo, data_token, f"data/{name}", content)
            results.append((name, ok, err))
            print(f"    {'OK  ' if ok else 'FAIL'} data/{name} "
                  f"({len(content)} Zeichen)" + (f" - {err}" if err else ""))
        good = sum(1 for _, ok, _ in results if ok)
        repo_ok = good == len(results)
        print(f"  Repo (oeffentlich): {good}/{len(results)} Dateien verifiziert")
        if not repo_ok:
            print("  ACHTUNG: nicht alle Dateien im Repo aktualisiert - "
                  "das Briefing liest sonst veraltete Daten!")
    else:
        print("  Repo (oeffentlich): uebersprungen (DATA_REPO/DATA_TOKEN fehlen)")

    # ---- transfer archive: append-only, never overwrites, see the section
    # comment above merge_transfer_archive() for why this exists at all. ----
    print("\n=== TRANSFER-ARCHIV ===")
    transfer_ok = True
    if transfers_full:
        hist_text = get_repo_text(data_repo, data_token, "data/history_players.csv")
        hist_players_rows = list(csv.DictReader(io.StringIO(hist_text))) if hist_text.strip() else []
        mv_index = _mv_history_index(
            squad.get("players"), market.get("players"), players_file.get("players"),
        )
        csv_text, n_new, n_total, transfer_rows, n_resolved = merge_transfer_archive(
            data_repo, data_token, gist_id, gist_token, transfers_full,
            mv_index, hist_players_rows,
        )
        resolved_note = f", {n_resolved} vorher unbekannte mv_source nachtraeglich aufgeloest" if n_resolved else ""
        print(f"  {len(transfers_full)} Transfers diesen Lauf gesehen, "
              f"{n_new} davon neu, Archiv jetzt {n_total} Zeilen "
              f"({len(csv_text)} Zeichen){resolved_note}")
        if n_new or n_resolved:
            gist_t_ok = True
            if gist_id and gist_token:
                gist_t_ok, err = push_gist(gist_id, gist_token,
                                           {"history_transfers.csv": csv_text})
                print("  Gist (privat):      OK" if gist_t_ok
                      else f"  Gist (privat):      FAIL {err}")
            repo_t_ok = True
            if data_repo and data_token:
                repo_t_ok, err = put_file(data_repo, data_token,
                                          "data/history_transfers.csv", csv_text)
                print(f"    {'OK  ' if repo_t_ok else 'FAIL'} "
                      f"data/history_transfers.csv" + (f" - {err}" if err else ""))
            transfer_ok = gist_t_ok or repo_t_ok
        else:
            print("  Nichts Neues, Archiv nicht neu geschrieben.")
    else:
        print("  Keine Transfer-Events diesen Lauf (leerer Feed-Abschnitt), "
              "Archiv unveraendert.")
        # Auch ohne neue Transfers diesen Lauf wird das bestehende Archiv
        # gebraucht, um Gebote gleich unten aufzuloesen (ein Verlust von vor
        # zwei Laeufen taucht ja erst jetzt als Transfer auf, nicht in
        # transfers_full dieses Laufs).
        transfer_rows = parse_transfer_csv(get_text_with_gist_fallback(
            data_repo, data_token, gist_id, gist_token,
            "data/history_transfers.csv", "history_transfers.csv",
        ))

    # ---- bid archive: every own bid, resolved once it leaves my_open_bids -
    # see the section comment above parse_my_bids_csv() for why. Runs every
    # time, light or full, since my_open_bids is cheap (comes straight out
    # of market_players, already fetched either way). ----
    print("\n=== GEBOTS-ARCHIV ===")
    open_bids = league.get("my_open_bids") or []
    bids_csv, n_bid_changed, n_bid_total = merge_my_bids_archive(
        data_repo, data_token, gist_id, gist_token, open_bids,
        squad.get("players") or [], transfer_rows,
        (league.get("my_identity") or {}).get("manager_name"),
    )
    print(f"  {len(open_bids)} offene Gebote gerade, {n_bid_changed} Zeilen "
          f"neu/aktualisiert/aufgeloest, Archiv jetzt {n_bid_total} Zeilen "
          f"({len(bids_csv)} Zeichen)")
    bids_ok = True
    if n_bid_changed:
        gist_b_ok = True
        if gist_id and gist_token:
            gist_b_ok, err = push_gist(gist_id, gist_token,
                                       {"history_my_bids.csv": bids_csv})
            print("  Gist (privat):      OK" if gist_b_ok
                  else f"  Gist (privat):      FAIL {err}")
        repo_b_ok = True
        if data_repo and data_token:
            repo_b_ok, err = put_file(data_repo, data_token,
                                      "data/history_my_bids.csv", bids_csv)
            print(f"    {'OK  ' if repo_b_ok else 'FAIL'} "
                  f"data/history_my_bids.csv" + (f" - {err}" if err else ""))
        bids_ok = gist_b_ok or repo_b_ok
    else:
        print("  Nichts Neues, Archiv nicht neu geschrieben.")

    # ---- neue Archive seit 29.10.: Ereignisse, Transfers je Manager,
    # Aufstellungen. Upsert ueber einen Schluessel, nie Zeilen loeschen - eine
    # leere oder halbe API-Antwort kann so kein Archiv verkuerzen. ----
    print("\n=== LIGA-ARCHIVE ===")
    names_by_uid = {str(r.get("i")): r.get("n") for r in (league.get("ranking") or [])}
    own_name = (league.get("my_identity") or {}).get("manager_name") or ""
    archives_ok = True

    def event_manager(t, d):
        if t == 32:
            return d.get("slr") or ""          # Besitzer bekommt den Erloes
        if t == 17:
            return names_by_uid.get(str(d.get("i")), "")
        return own_name                        # 22/26: nur eigene Ereignisse

    event_rows = []
    for e in feed_events or []:
        d, t = e.get("data") or {}, e.get("type")
        if t not in EVENT_TYPES:
            continue
        event_rows.append({
            "event_id": e.get("event_id") or f"{e.get('at')}|{t}|{d.get('pi') or d.get('i') or ''}",
            "at": e.get("at"), "type": t, "type_name": EVENT_TYPES[t],
            "manager": event_manager(t, d),
            "player": d.get("pn") or "", "player_id": d.get("pi") or "",
            "amount": d.get("trp") if t == 32 else d.get("bn") if t == 22 else "",
            "matchday": d.get("day") or "",
            "detail": (f"{d.get('p')} Punkte" if t == 32 else
                       d.get("n") or "" if t == 26 else ""),
        })
    archive_specs = [
        ("history_league_events.csv", EVENT_FIELDS, event_rows,
         lambda r: str(r.get("event_id"))),
        ("history_manager_transfers.csv", MANAGER_TRANSFER_FIELDS, manager_transfers,
         lambda r: f"{r.get('user_id')}|{r.get('at')}|{r.get('player_id')}|{r.get('kind')}"),
        ("history_lineups.csv", LINEUP_FIELDS, lineups_rows,
         lambda r: f"{r.get('nr')}|{r.get('user_id')}"),
    ]
    for fname, fields, rows_new, keyf in archive_specs:
        if not rows_new:
            print(f"  {fname}: nichts Neues in diesem Lauf")
            continue
        old_text = get_text_with_gist_fallback(data_repo, data_token, gist_id, gist_token,
                                               f"data/{fname}", fname)
        merged = {keyf(r): r for r in (list(csv.DictReader(io.StringIO(old_text)))
                                        if old_text and old_text.strip() else [])}
        before = dict(merged)
        for r in rows_new:
            merged[keyf(r)] = {k: ("" if r.get(k) is None else r.get(k)) for k in fields}
        changed = sum(1 for k, v in merged.items()
                      if k not in before or {f: str(before[k].get(f, "")) for f in fields}
                      != {f: str(v.get(f, "")) for f in fields})
        if not changed:
            print(f"  {fname}: unveraendert ({len(merged)} Zeilen)")
            continue
        ordered = sorted(merged.values(), key=lambda r: (str(r.get("nr", "")).zfill(3),
                                                         str(r.get("at", "")),
                                                         str(r.get("manager", ""))))
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in ordered:
            w.writerow({k: r.get(k, "") for k in fields})
        text = buf.getvalue()
        ok_any = False
        if gist_id and gist_token:
            g_ok, _ = push_gist(gist_id, gist_token, {fname: text})
            ok_any = ok_any or g_ok
        if data_repo and data_token:
            r_ok, err = put_file(data_repo, data_token, f"data/{fname}", text)
            ok_any = ok_any or r_ok
            print(f"  {'OK  ' if r_ok else 'FAIL'} data/{fname}: {changed} neu/geaendert, "
                  f"{len(merged)} Zeilen" + (f" - {err}" if err else ""))
        if not ok_any:
            archives_ok = False

    print(f"\nLaufzeit: {round(time.time() - started_at)}s")

    # A run that fetched fine but published nowhere is a failure, and the
    # Actions log should be red so it gets noticed instead of quietly
    # feeding the briefing stale files.
    if not (gist_ok or repo_ok):
        sys.exit("Abbruch: kein Ziel erfolgreich beschrieben.")
    # Archivfehler sollen das Actions-Log ebenfalls rot machen, statt still
    # verloren zu gehen (bis 13.10. wurden beide Flags gesetzt, aber nie
    # ausgewertet).
    if not (transfer_ok and bids_ok):
        sys.exit("Abbruch: history_transfers.csv oder history_my_bids.csv "
                 "konnte nirgends geschrieben werden.")
    if not archives_ok:
        sys.exit("Abbruch: ein Liga-Archiv (Ereignisse, Manager-Transfers, "
                 "Aufstellungen) konnte nirgends geschrieben werden.")


if __name__ == "__main__":
    main()
