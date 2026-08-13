#!/usr/bin/env python3
"""
Kickbase daily briefing — DIAGNOSTIC VERSION 2.

Login confirmed working. This step finds the league by name and probes
several likely v4 endpoint paths for standings/market/squad, printing raw
JSON for each so we can pin down exact field names before building the
pretty briefing.

Required secrets:
  KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
"""

import json
import os
import sys

import requests

BASE = "https://api.kickbase.com/v4"


def login(email, password):
    r = requests.post(
        f"{BASE}/user/login",
        json={"em": email, "pass": password, "loy": False, "rep": {}},
        headers={"Content-Type": "application/json"},
        timeout=20,
    )
    if r.status_code != 200:
        print(f"[login] status={r.status_code} body={r.text[:1000]}")
        sys.exit("Login fehlgeschlagen.")
    data = r.json()
    token = data.get("tkn") or data.get("token")
    if not token:
        sys.exit(f"Kein Token gefunden, Keys: {list(data.keys())}")
    print("[login] ok")
    return token


def get(path, token, label=None):
    r = requests.get(
        f"{BASE}{path}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=20,
    )
    tag = label or path
    print(f"\n===== {tag} -> status={r.status_code} =====")
    if r.status_code == 200:
        try:
            data = r.json()
            print(json.dumps(data, indent=2, ensure_ascii=False)[:5000])
            return data
        except Exception:
            print(f"(kein JSON) {r.text[:500]}")
            return None
    else:
        print(r.text[:800])
        return None


def find_league_id(token, name_query):
    data = get("/leagues/selection", token, label="leagues/selection")
    if not data:
        sys.exit("Konnte Liga-Liste nicht laden.")
    for entry in data.get("it", []):
        if name_query.lower() in (entry.get("n") or "").lower():
            return entry["i"], entry.get("n")
    sys.exit(f"Keine Liga gefunden, die zu '{name_query}' passt.")


def main():
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")

    token = login(email, password)
    league_id, matched_name = find_league_id(token, league_name)
    print(f"\n[league] gefunden: id={league_id} name={matched_name!r}")

    # Probe a batch of likely v4 endpoint paths for this league.
    candidates = [
        f"/leagues/{league_id}/me",
        f"/leagues/{league_id}/overview",
        f"/leagues/{league_id}/table",
        f"/leagues/{league_id}/ranking",
        f"/leagues/{league_id}/stats",
        f"/leagues/{league_id}/users",
        f"/leagues/{league_id}/market",
        f"/leagues/{league_id}/squad",
        f"/leagues/{league_id}/lineup",
        f"/leagues/{league_id}/teamcenter/myteam",
        f"/leagues/{league_id}/quickstats",
    ]
    for path in candidates:
        get(path, token)


if __name__ == "__main__":
    main()
