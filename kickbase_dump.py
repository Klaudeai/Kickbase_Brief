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
import json
import os
import sys
from datetime import datetime, timezone

import requests

BASE = "https://api.kickbase.com/v4"
TIMEOUT = 25

# Image/asset fields — pure bytes, zero decision value.
NOISE_KEYS = {
    "pim", "uim", "tim", "lim", "cpim", "f", "im", "fb",
    "profile", "profileBig", "teamCover", "cover",
}

MV_HISTORY_DAYS = 21   # enough to see a trend, not a novel
PERF_MATCHDAYS = 5     # recent form
FORM_KEYS_MAX = 6      # numeric fields kept per matchday

session = requests.Session()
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

def login(email, password):
    r = session.post(
        f"{BASE}/user/login",
        json={"em": email, "pass": password, "loy": False, "rep": {}},
        headers={"Content-Type": "application/json"},
        timeout=TIMEOUT,
    )
    if r.status_code != 200:
        sys.exit(f"Login fehlgeschlagen ({r.status_code}): {r.text[:400]}")
    data = r.json()
    token = data.get("tkn") or data.get("token")
    if not token:
        sys.exit(f"Kein Token, Keys: {list(data.keys())}")
    session.headers.update({"Authorization": f"Bearer {token}"})
    return scalars(data.get("user") or {})


def try_get(path, note=""):
    """GET without raising. Records the outcome so we learn what exists."""
    try:
        r = session.get(f"{BASE}{path}", timeout=TIMEOUT)
    except Exception as e:
        _probe_log.append({"path": path, "status": "EXC", "note": note})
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
    sys.exit(f"Keine Liga passend zu '{name_query}'. Verfügbar: {avail}")


# --------------------------------------------------------------------------
# per-player enrichment
# --------------------------------------------------------------------------

def enrich_player(lid, pid, base_fields):
    """Base entry + detail + recent market value trend + recent form."""
    rec = dict(base_fields)

    detail = try_get(f"/leagues/{lid}/players/{pid}", "detail")
    if detail:
        flat = scalars(detail)
        for k, v in flat.items():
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

    return rec


def player_base(p, include_market_fields=False):
    """Flatten a market/squad entry, keeping the owner's name."""
    out = scalars(p)
    owner = p.get("u")
    if isinstance(owner, dict):
        out["owner_id"] = owner.get("i")
        out["owner_name"] = owner.get("n")
    return out


# --------------------------------------------------------------------------
# collection
# --------------------------------------------------------------------------

def collect(league_entry, me_user):
    lid = league_entry["i"]
    cpi = league_entry.get("cpi", "1")
    stamp = datetime.now(timezone.utc).isoformat()

    # ---- league level ----
    league = {
        "fetched_at": stamp,
        "league": scalars(league_entry),
        "me_user": me_user,
        "me": scalars(try_get(f"/leagues/{lid}/me", "own status") or {}),
        "overview": scalars(try_get(f"/leagues/{lid}/overview", "overview") or {}),
    }

    ranking = try_get(f"/leagues/{lid}/ranking", "table")
    if ranking:
        league["ranking"] = [
            {**scalars(u), "matchday_points": u.get("lp")}
            for u in (ranking.get("us") or [])
        ]

    activity = try_get(f"/leagues/{lid}/activitiesFeed", "activity feed")
    if activity:
        items = find_longest_list(activity) or []
        league["activity_recent"] = [scalars(i) for i in items[:40]]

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

    bl_table = try_get(f"/competitions/{cpi}/table", "bundesliga table")
    if bl_table:
        rows = find_longest_list(bl_table) or []
        league["bundesliga_table"] = [scalars(t) for t in rows]

    # Full player pool is ~500 entries — keep only the elite as a reference
    # point for "what does a top score even look like this season".
    pool = try_get(f"/competitions/{cpi}/players", "all players")
    if pool:
        entries = find_longest_list(pool) or []
        flat = [scalars(p) for p in entries]
        flat = [p for p in flat if isinstance(p.get("ap"), (int, float))]
        flat.sort(key=lambda p: p.get("ap", 0), reverse=True)
        league["top_players_reference"] = flat[:30]

    # ---- market (with per-player enrichment) ----
    market_raw = try_get(f"/leagues/{lid}/market", "market") or {}
    market_players = []
    for p in (market_raw.get("it") or []):
        pid = p.get("i")
        base = player_base(p, include_market_fields=True)
        market_players.append(enrich_player(lid, pid, base) if pid else base)
    market = {
        "fetched_at": stamp,
        "market_closed": market_raw.get("c"),
        "players": market_players,
    }

    # ---- own squad (with per-player enrichment) ----
    squad_raw = try_get(f"/leagues/{lid}/squad", "own squad") or {}
    squad_players = []
    for p in (squad_raw.get("it") or []):
        pid = p.get("i")
        base = player_base(p)
        squad_players.append(enrich_player(lid, pid, base) if pid else base)
    squad = {"fetched_at": stamp, "players": squad_players}

    # ---- rivals (squad composition only, no deep history) ----
    rivals = []
    for u in (ranking or {}).get("us", []) or []:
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

    return league, market, squad, {"fetched_at": stamp, "rivals": rivals}


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------

def push_gist(gist_id, token, files_dict):
    """Write all data files into the secret gist in one PATCH."""
    r = requests.patch(
        f"https://api.github.com/gists/{gist_id}",
        json={"files": {n: {"content": c} for n, c in files_dict.items()}},
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        timeout=60,
    )
    if r.status_code == 200:
        return True, None
    return False, f"status={r.status_code} {r.text[:200]}"


def put_file(repo, token, path, content_str):
    """Create or update one file in the public data repo.

    Gists are unusable as a source here: raw.githubusercontent.com is
    readable by the briefing's fetcher, gist.githubusercontent.com is not
    (robots.txt), and private repos need an auth header the fetcher cannot
    send. Hence a public repo with an unguessable name."""
    api = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    sha = None
    r = requests.get(api, headers=headers, timeout=TIMEOUT)
    if r.status_code == 200:
        sha = r.json().get("sha")

    body = {
        "message": f"update {datetime.now(timezone.utc).isoformat()}",
        "content": base64.b64encode(content_str.encode("utf-8")).decode("ascii"),
    }
    if sha:
        body["sha"] = sha

    r = requests.put(api, headers=headers, json=body, timeout=60)
    if r.status_code in (200, 201):
        return True, None
    return False, f"status={r.status_code} {r.text[:200]}"


def main():
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")
    data_repo = os.environ.get("DATA_REPO")
    data_token = os.environ.get("DATA_TOKEN")

    me_user = login(email, password)
    league_entry = find_league(league_name)
    league, market, squad, rivals = collect(league_entry, me_user)

    failed = [e for e in _probe_log if not e.get("ok")]
    probe = {
        "fetched_at": league["fetched_at"],
        "endpoints_ok": len(_probe_log) - len(failed),
        "failed": [{"path": e["path"], "status": e["status"]} for e in failed][:40],
    }

    files = {
        "league.json": league,
        "market.json": market,
        "squad.json": squad,
        "rivals.json": rivals,
        "probe.json": probe,
    }

    print("=== ENDPOINTS ===")
    print(f"  {probe['endpoints_ok']} OK, {len(failed)} fehlgeschlagen")
    for e in failed[:15]:
        print(f"  {e['status']} {e['path']}")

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

    gist_id = os.environ.get("GIST_ID")
    gist_token = os.environ.get("GIST_TOKEN")
    if gist_id and gist_token:
        ok, err = push_gist(gist_id, gist_token, rendered)
        print("  Gist (privat):      OK" if ok else f"  Gist (privat):      FAIL {err}")
    else:
        print("  Gist (privat):      uebersprungen (GIST_ID/GIST_TOKEN fehlen)")

    if data_repo and data_token:
        results = []
        for name, content in rendered.items():
            ok, err = put_file(data_repo, data_token, f"data/{name}", content)
            results.append((name, ok, err))
        good = sum(1 for _, ok, _ in results if ok)
        print(f"  Repo (oeffentlich): {good}/{len(results)} Dateien")
        for name, ok, err in results:
            if not ok:
                print(f"    FAIL data/{name}: {err}")
    else:
        print("  Repo (oeffentlich): uebersprungen (DATA_REPO/DATA_TOKEN fehlen)")


if __name__ == "__main__":
    main()
