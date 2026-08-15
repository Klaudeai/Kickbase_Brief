#!/usr/bin/env python3
"""
Endpoint diagnostic — round 3.

Two open questions:
  A) Where are my open bids? Two third-party tools display them, so the data
     exists. A market entry may simply carry them nested, in which case the
     dump was deleting them before writing the file.
  B) Is there any way to reach the full Bundesliga player pool?
     /competitions/{cpi}/players returns 25 rows regardless of parameters.

Prints RAW, UNTRUNCATED payloads for the interesting cases.
Needs: KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
"""

import json
import os
import sys

import requests

BASE = "https://api.kickbase.com/v4"
session = requests.Session()


def login(email, password):
    r = session.post(
        f"{BASE}/user/login",
        json={"em": email, "pass": password, "loy": False, "rep": {}},
        headers={"Content-Type": "application/json"},
        timeout=25,
    )
    if r.status_code != 200:
        sys.exit(f"Login fehlgeschlagen ({r.status_code})")
    d = r.json()
    session.headers.update({"Authorization": f"Bearer {d['tkn']}"})
    print("Login-Antwort Keys:", list(d.keys()))
    print("  user-Objekt:", json.dumps(d.get("user"), ensure_ascii=False)[:300])
    return d


def show(path, label="", chars=700):
    try:
        r = session.get(f"{BASE}{path}", timeout=25)
    except Exception as e:
        print(f"\n--- {path}\n    EXCEPTION {e}")
        return None
    print(f"\n--- {path}  [{r.status_code}] {label}")
    if r.status_code != 200:
        print(f"    {r.text[:120]}")
        return None
    try:
        data = r.json()
    except Exception:
        print(f"    (kein JSON) {r.text[:150]}")
        return None
    if isinstance(data, dict):
        print(f"    KEYS: {list(data.keys())}")
    print(f"    {json.dumps(data, ensure_ascii=False)[:chars]}")
    return data


def main():
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")

    login(email, password)
    sel = session.get(f"{BASE}/leagues/selection", timeout=25).json()
    lid = cpi = None
    for e in sel.get("it", []):
        if league_name.lower() in (e.get("n") or "").lower():
            lid, cpi = e["i"], e.get("cpi", "1")
    if not lid:
        sys.exit("Liga nicht gefunden")
    print(f"\nLiga {lid}, Wettbewerb {cpi}")

    print("\n\n=========== A) GEBOTE ===========")
    market = session.get(f"{BASE}/leagues/{lid}/market", timeout=25).json()
    entries = market.get("it") or []
    print(f"{len(entries)} Listings")

    # Which listings show bid activity, and what does a full entry look like?
    with_offers = [p for p in entries if p.get("ofc")]
    print(f"Listings mit ofc > 0: {len(with_offers)}")
    if with_offers:
        print("\nVOLLSTAENDIGER Eintrag eines Listings mit Geboten:")
        print(json.dumps(with_offers[0], ensure_ascii=False, indent=1))
    print("\nVOLLSTAENDIGER Eintrag des ersten Listings:")
    print(json.dumps(entries[0], ensure_ascii=False, indent=1) if entries else "keine")

    # Any nested keys anywhere in the market payload we might be dropping?
    nested = set()
    for p in entries:
        for k, v in p.items():
            if isinstance(v, (dict, list)):
                nested.add(k)
    print(f"\nVerschachtelte Felder in Markteintraegen: {sorted(nested)}")

    pid = (with_offers[0] if with_offers else (entries[0] if entries else {})).get("i")
    if pid:
        for path, label in [
            (f"/leagues/{lid}/market/{pid}", "Listing-Detail"),
            (f"/leagues/{lid}/market/players/{pid}", "Listing-Detail alt"),
            (f"/leagues/{lid}/players/{pid}/marketinfo", "marketinfo"),
            (f"/leagues/{lid}/players/{pid}/transferhistory", "transferhistory"),
        ]:
            show(path, label)

    for path, label in [
        (f"/leagues/{lid}/activitiesFeed?max=10&filter=offers", "Feed nach Geboten"),
        (f"/leagues/{lid}/market/bids", "bids"),
        (f"/leagues/{lid}/bids", "bids kurz"),
        (f"/leagues/{lid}/me/bids", "eigene bids"),
        (f"/leagues/{lid}/user/offers", "user offers"),
        (f"/leagues/{lid}/managers/me/offers", "managers me offers"),
        (f"/leagues/{lid}/me", "me (nach Gebotsfeldern absuchen)"),
    ]:
        show(path, label)

    print("\n\n=========== B) SPIELERPOOL ===========")
    for path, label in [
        (f"/competitions/{cpi}/players?sort=0", "sort"),
        (f"/competitions/{cpi}/players?position=1", "Position 1"),
        (f"/competitions/{cpi}/players?tid=2", "nach Verein"),
        (f"/competitions/{cpi}/teams/2", "Verein 2"),
        (f"/competitions/{cpi}/teams/2/teamprofile", "teamprofile"),
        (f"/competitions/{cpi}/teams/2/teamcenter", "teamcenter"),
        (f"/competitions/{cpi}/playersearch?t=mueller", "playersearch t"),
        (f"/competitions/{cpi}/players/search?query=mueller", "players/search"),
        (f"/competitions/{cpi}/search/players?query=mueller", "search/players"),
        (f"/search/players?query=mueller", "globale Suche"),
        (f"/competitions/{cpi}/matchdays/1", "Spieltag 1 (Aufstellungen?)"),
    ]:
        show(path, label, chars=400)


if __name__ == "__main__":
    main()
