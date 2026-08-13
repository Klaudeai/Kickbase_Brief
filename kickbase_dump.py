#!/usr/bin/env python3
"""
Kickbase RAW DATA DUMP.

Philosophy: this script is deliberately dumb. It does NOT analyse anything.
It logs into Kickbase, pulls every endpoint that returns useful data, and
publishes the raw JSON to a public data repo. All interpretation happens
later, in the Cowork briefing session, which reads these files and does the
actual thinking (market analysis, lineup checks, news cross-referencing).

That split means the analysis can get smarter every day without ever
touching this code again.

Required secrets:
  KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
  GIST_ID     - the secret gist that carries the data files
  GIST_TOKEN  - GitHub token with 'gist' scope
"""

import json
import os
import sys
from datetime import datetime, timezone

import requests

BASE = "https://api.kickbase.com/v4"
TIMEOUT = 25

session = requests.Session()
_probe_log = []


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
    user = data.get("user") or {}
    return user


def try_get(path, note=""):
    """GET an endpoint. Never raises — records what happened and returns
    the parsed body or None. This is what lets us probe broadly."""
    try:
        r = session.get(f"{BASE}{path}", timeout=TIMEOUT)
    except Exception as e:
        _probe_log.append({"path": path, "status": "EXC", "error": str(e)[:200], "note": note})
        return None
    entry = {"path": path, "status": r.status_code, "note": note}
    if r.status_code == 200:
        try:
            body = r.json()
            entry["ok"] = True
            _probe_log.append(entry)
            return body
        except Exception:
            entry["ok"] = False
            entry["error"] = "no json"
            _probe_log.append(entry)
            return None
    entry["ok"] = False
    _probe_log.append(entry)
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


def collect(league_entry, me_user):
    lid = league_entry["i"]
    out = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "league_selection_entry": league_entry,
        "me_user": me_user,
    }

    # --- core league state ---
    out["me"] = try_get(f"/leagues/{lid}/me", "own status")
    out["overview"] = try_get(f"/leagues/{lid}/overview", "league overview")
    out["ranking"] = try_get(f"/leagues/{lid}/ranking", "table")
    out["market"] = try_get(f"/leagues/{lid}/market", "transfer market")
    out["squad"] = try_get(f"/leagues/{lid}/squad", "own squad")

    # --- activity / transfers, tried across plausible names ---
    for path, note in [
        (f"/leagues/{lid}/activitiesFeed", "activity feed"),
        (f"/leagues/{lid}/activities", "activity feed alt"),
        (f"/leagues/{lid}/feed", "feed alt"),
    ]:
        data = try_get(path, note)
        if data:
            out["activity"] = data
            break

    # --- lineup / matchday context ---
    for path, note in [
        (f"/leagues/{lid}/lineup", "lineup"),
        (f"/leagues/{lid}/teamcenter", "teamcenter"),
        (f"/leagues/{lid}/matchdays", "league matchdays"),
    ]:
        data = try_get(path, note)
        if data:
            out.setdefault("lineup_context", {})[note] = data

    # --- competition-wide context (fixtures, best players) ---
    cpi = league_entry.get("cpi", "1")
    for path, note in [
        (f"/competitions/{cpi}/matchdays", "fixtures"),
        (f"/competitions/{cpi}/table", "bundesliga table"),
        (f"/competitions/{cpi}/players", "all players"),
        (f"/competitions/{cpi}/teams", "teams"),
    ]:
        data = try_get(path, note)
        if data:
            out.setdefault("competition", {})[note] = data

    # --- rivals: squad + profile for every league member ---
    rivals = {}
    users = (out.get("ranking") or {}).get("us", []) or []
    for u in users:
        uid = u.get("i")
        if not uid:
            continue
        rec = {"ranking_row": u}
        for path, note in [
            (f"/leagues/{lid}/managers/{uid}/squad", "rival squad"),
            (f"/leagues/{lid}/users/{uid}/squad", "rival squad alt"),
        ]:
            data = try_get(path, f"{note} {uid}")
            if data:
                rec["squad"] = data
                break
        for path, note in [
            (f"/leagues/{lid}/managers/{uid}/dashboard", "rival dashboard"),
            (f"/leagues/{lid}/managers/{uid}/performance", "rival performance"),
        ]:
            data = try_get(path, f"{note} {uid}")
            if data:
                rec[note] = data
                break
        rivals[uid] = rec
    out["rivals"] = rivals

    # --- per-player detail + market value history ---
    # Covers every player currently on the market and in our own squad,
    # so the briefing can judge form, price trend and starting probability.
    pids = set()
    for p in (out.get("market") or {}).get("it", []) or []:
        if p.get("i"):
            pids.add(str(p["i"]))
    for p in (out.get("squad") or {}).get("it", []) or []:
        if p.get("i"):
            pids.add(str(p["i"]))

    players = {}
    for pid in sorted(pids):
        rec = {}
        for path, note in [
            (f"/leagues/{lid}/players/{pid}", "player detail"),
            (f"/competitions/{cpi}/players/{pid}", "player detail alt"),
        ]:
            data = try_get(path, f"{note} {pid}")
            if data:
                rec["detail"] = data
                break
        for path, note in [
            (f"/leagues/{lid}/players/{pid}/marketvalue/92", "mv history 92d"),
            (f"/competitions/{cpi}/players/{pid}/marketvalue/92", "mv history alt"),
        ]:
            data = try_get(path, f"{note} {pid}")
            if data:
                rec["marketvalue_history"] = data
                break
        for path, note in [
            (f"/leagues/{lid}/players/{pid}/performance", "player performance"),
            (f"/competitions/{cpi}/players/{pid}/performance", "player performance alt"),
        ]:
            data = try_get(path, f"{note} {pid}")
            if data:
                rec["performance"] = data
                break
        if rec:
            players[pid] = rec
    out["players"] = players

    out["_probe_log"] = _probe_log
    return out


def push_gist(gist_id, token, files_dict):
    """Write all data files into the (secret) gist in a single PATCH."""
    payload = {
        "files": {
            name: {"content": content} for name, content in files_dict.items()
        }
    }
    r = requests.patch(
        f"https://api.github.com/gists/{gist_id}",
        json=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        timeout=TIMEOUT,
    )
    if r.status_code == 200:
        return True, None
    return False, f"status={r.status_code} {r.text[:300]}"


def main():
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")
    gist_id = os.environ.get("GIST_ID")
    gist_token = os.environ.get("GIST_TOKEN")

    me_user = login(email, password)
    league_entry = find_league(league_name)
    data = collect(league_entry, me_user)

    # Split into a few files so each stays comfortably readable.
    files = {
        "league.json": {
            "fetched_at": data["fetched_at"],
            "league_selection_entry": data["league_selection_entry"],
            "me_user": data["me_user"],
            "me": data.get("me"),
            "overview": data.get("overview"),
            "ranking": data.get("ranking"),
            "activity": data.get("activity"),
            "lineup_context": data.get("lineup_context"),
            "competition": data.get("competition"),
        },
        "market.json": {
            "fetched_at": data["fetched_at"],
            "market": data.get("market"),
        },
        "squad.json": {
            "fetched_at": data["fetched_at"],
            "squad": data.get("squad"),
        },
        "rivals.json": {
            "fetched_at": data["fetched_at"],
            "rivals": data.get("rivals"),
        },
        "players.json": {
            "fetched_at": data["fetched_at"],
            "players": data.get("players"),
        },
        "probe.json": {
            "fetched_at": data["fetched_at"],
            "probe_log": data.get("_probe_log"),
        },
    }

    print("=== PROBE SUMMARY ===")
    for e in _probe_log:
        if e.get("ok"):
            print(f"  OK   {e['path']}")
    print("  --- failed ---")
    for e in _probe_log:
        if not e.get("ok"):
            print(f"  {e['status']:>4} {e['path']}")

    if not gist_id or not gist_token:
        print("\n(GIST_ID/GIST_TOKEN nicht gesetzt - nichts hochgeladen)")
        return

    print("\n=== UPLOAD ===")
    rendered = {}
    for name, payload in files.items():
        content = json.dumps(payload, ensure_ascii=False, indent=1)
        rendered[name] = content
        print(f"  {name}: {len(content)} Zeichen")

    ok, err = push_gist(gist_id, gist_token, rendered)
    print("  -> Gist aktualisiert" if ok else f"  -> FEHLER: {err}")


if __name__ == "__main__":
    main()
