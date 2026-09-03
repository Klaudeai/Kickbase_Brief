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
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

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
FORM_KEYS_MAX = 6         # numeric fields kept per matchday
ACTIVITY_WINDOW_DAYS = 30 # how far back the transfer history should reach
ACTIVITY_MAX_PAGES = 6    # hard stop so a chatty league cannot run away
UNIVERSE_MAX = 120        # extra players fetched beyond market + own squad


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


def compact_form(payload, n):
    """Recent matchdays, numeric fields only."""
    series = tail_series(payload, n)
    if not series:
        return None
    out = []
    for entry in series:
        if not isinstance(entry, dict):
            continue
        nums = {
            k: v for k, v in entry.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        if nums:
            out.append(dict(list(nums.items())[:FORM_KEYS_MAX]))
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
        mins = [f.get("mp") for f in form if isinstance(f.get("mp"), (int, float))]
        pts = [f.get("p") for f in form if isinstance(f.get("p"), (int, float))]
        if mins:
            rec["minutes_last_matchdays"] = sum(mins)
            rec["appearances_last_matchdays"] = sum(1 for m in mins if m > 0)
            rec["matchdays_counted"] = len(mins)
        if pts:
            rec["points_recent_avg"] = round(sum(pts) / len(pts), 1)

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
    for key in ("mv_history", "recent_form", "ap", "p", "points_recent_avg",
                "minutes_last_matchdays", "appearances_last_matchdays",
                "matchdays_counted", "no_recent_appearances",
                "purchase_price", "purchased_at", "acquired",
                "owner_history_count"):
        if key not in rec and key in old:
            rec[key] = old[key]
    return rec


def index_by_id(payload):
    return {
        str(p.get("i")): p
        for p in ((payload or {}).get("players") or [])
        if p.get("i")
    }


def collect(league_entry, me_user, state=None, mode="full", prev=None):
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
            "und acquired in squad.json."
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
                "b = freies Budget. pbaa ist negativ und entspricht sehr "
                "wahrscheinlich dem in offenen Geboten gebundenen Kapital, "
                "pbas dem Spielraum inklusive Kreditrahmen. Einzelne Gebote "
                "gibt die API nicht heraus (offers-Endpoint nur schreibend); "
                "die Zahl offener Gebote je Listing steht als ofc in market.json."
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
    items = []
    seen_ids = set()
    cutoff = now - timedelta(days=ACTIVITY_WINDOW_DAYS)
    for page in range(1 if light else ACTIVITY_MAX_PAGES):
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
    league["activity_window_days"] = ACTIVITY_WINDOW_DAYS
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
            elif etype == 3:
                mv_moves.append({
                    "at": entry.get("dt"),
                    "player": player,
                    "player_id": payload.get("pi"),
                    "market_value": payload.get("mv"),
                })
            else:
                other.append({"at": entry.get("dt"), "type": etype, "data": clean})

        league["activity_transfers"] = transfers[:80]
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

    fixtures = try_get(f"/competitions/{cpi}/matchdays", "fixtures")
    if fixtures:
        days = find_longest_list(fixtures) or []
        # Only the matchdays around now matter for a daily briefing.
        league["matchdays"] = [scalars(d) for d in days[:3]]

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
    for p in (market_raw.get("it") or []):
        pid = p.get("i")
        base = player_base(p, include_market_fields=True)
        if light:
            rec = derive_metrics(carry_over(prev_market, base))
        else:
            rec = enrich_player(lid, pid, base) if pid else base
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
            rec["expires_at"] = (now + timedelta(seconds=remaining)).isoformat()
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
            "des Spielers, Bietverhalten der Mitspieler in transfers_by_buyer)."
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

    # league.tv (Teamwert im league-Objekt) hinkt der echten Tabelle spuerbar
    # hinterher, teils um zweistellige Millionenbetraege. Die ranking-Zeile
    # ist tagesaktuell, darum place/season_points/team_value von dort holen.
    # Budget steht in der ranking-Zeile NICHT (dort existiert kein
    # entsprechendes Feld); me.b ist die einzige verlaessliche Quelle dafuer
    # und wird schon in kickbase_history.py so verwendet.
    my_place = (league.get("league") or {}).get("pl")
    me_row = next(
        (r for r in (league.get("ranking") or []) if r.get("spl") == my_place),
        None,
    )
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
            "Gebote; place/season_points/team_value aus der ranking-Zeile "
            "mit spl == league.pl (league.tv ist oft veraltet); "
            "budget aus me.b (nicht aus ranking, dort gibt es kein "
            "Budget-Feld)."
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
            "competing_offers": p.get("ofc"),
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
        if light:
            rec = derive_metrics(carry_over(prev_squad, base))
        else:
            rec = enrich_player(lid, pid, base) if pid else base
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
        hist = None if light else try_get(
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
        elif not light:
            rec["acquired"] = "unbekannt"

        if not light:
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
            rec["squad"] = [scalars(p) for p in (find_longest_list(rsquad) or [])]
        dash = try_get(f"/leagues/{lid}/managers/{uid}/dashboard", "rival dashboard")
        if dash:
            rec["dashboard"] = scalars(dash)
        rivals.append(rec)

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
    for tid, tname in ({} if light else team_names).items():
        prof = try_get(f"/competitions/{cpi}/teams/{tid}/teamprofile", "team squad")
        for p in ((prof or {}).get("it") or []):
            rec = derive_metrics(scalars(p))
            rec["team"] = tname
            pid_ = str(rec.get("i") or "")
            if owner_by_pid.get(pid_):
                rec["owner_name"] = owner_by_pid[pid_]
            rec["on_market"] = pid_ in {str(x.get("i")) for x in market_players}
            pool.append(rec)

    # Market value history is the single most useful field, but 450 extra
    # calls would bloat runtime and file size. Fetch it for the players that
    # are not already covered elsewhere, prioritised by market value.
    need = [] if light else [p for p in pool if str(p.get("i")) not in covered]
    need.sort(key=lambda p: p.get("mv") or 0, reverse=True)
    histories = {}
    for p in need[:UNIVERSE_MAX]:
        pid_ = str(p.get("i"))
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
            f"jeweiligen Dateien und zusaetzlich fuer die {len(histories)} "
            f"wertvollsten uebrigen Spieler hier."
        )

    league["rivals_budget_note"] = (
        "Falls die API das Budget der Mitspieler liefert, steht es in "
        "rivals[].dashboard bzw. rivals[].ranking."
    )
    new_state = {"listings": new_listing_state, "updated_at": stamp}
    players_file = {"fetched_at": stamp, "players": pool,
                    "note": league["player_pool_note"]}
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


def load_prev(name, repo, repo_token, gist_id, gist_token):
    """Repo first, gist second."""
    data = get_repo_file(repo, repo_token, f"data/{name}")
    if data:
        return data, "repo"
    data = get_gist_file(gist_id, gist_token, name)
    if data:
        return data, "gist"
    return {}, "keine"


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

    me_user = login(email, password)
    league_entry = find_league(league_name)

    league, market, squad, rivals, players_file, new_state = collect(
        league_entry, me_user, prior_state, mode=mode, prev=prev
    )
    league["dump_mode"] = mode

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
        print(f"  Budget frei {bd.get('b')}, in Geboten gebunden {bd.get('pbaa')}")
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

    print(f"\nLaufzeit: {round(time.time() - started_at)}s")

    # A run that fetched fine but published nowhere is a failure, and the
    # Actions log should be red so it gets noticed instead of quietly
    # feeding the briefing stale files.
    if not (gist_ok or repo_ok):
        sys.exit("Abbruch: kein Ziel erfolgreich beschrieben.")


if __name__ == "__main__":
    main()
