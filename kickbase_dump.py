#!/usr/bin/env python3
"""
One-off endpoint diagnostic.

Two things are still missing from the daily dump and guessing has not
worked: (a) transfer details — who bought whom for how much, (b) a
reference list of the competition's best players.

This script calls a batch of candidate endpoints and prints the RAW
beginning of each response, so the actual shape can be read off instead of
inferred. Run it once from the Actions tab, paste the log back.

Needs: KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
"""

import json
import os
import sys

import requests

BASE = "https://api.kickbase.com/v4"
CHARS = 700          # per endpoint, keeps the log readable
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
    data = r.json()
    session.headers.update({"Authorization": f"Bearer {data['tkn']}"})
    return data.get("user") or {}


def show(path, label=""):
    try:
        r = session.get(f"{BASE}{path}", timeout=25)
    except Exception as e:
        print(f"\n--- {path}\n    EXCEPTION {e}")
        return None
    print(f"\n--- {path}  [{r.status_code}] {label}")
    if r.status_code != 200:
        print(f"    {r.text[:150]}")
        return None
    try:
        data = r.json()
    except Exception:
        print(f"    (kein JSON) {r.text[:200]}")
        return None
    if isinstance(data, dict):
        print(f"    KEYS: {list(data.keys())}")
        for k, v in data.items():
            if isinstance(v, list):
                print(f"    '{k}' ist Liste mit {len(v)} Eintraegen")
    raw = json.dumps(data, ensure_ascii=False)
    print(f"    {raw[:CHARS]}")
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
    print(f"Liga-ID {lid}, Wettbewerb {cpi}")

    print("\n\n=========== A) TRANSFER-DETAILS ===========")
    feed = show(f"/leagues/{lid}/activitiesFeed", "Standard-Feed")

    # If the feed only carries stubs, the detail may hang off the entry id.
    first_id = None
    if isinstance(feed, dict):
        for v in feed.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                first_id = v[0].get("i")
                break
    if first_id:
        show(f"/leagues/{lid}/activitiesFeed/{first_id}", "Detail zu erstem Eintrag")

    for path, label in [
        (f"/leagues/{lid}/activitiesFeed?max=50", "mit max-Parameter"),
        (f"/leagues/{lid}/activitiesFeed?start=0&max=50", "mit start+max"),
        (f"/leagues/{lid}/activitiesFeed/transfers", "Transfer-Filter"),
        (f"/leagues/{lid}/transfers", "Transfers direkt"),
        (f"/leagues/{lid}/market/transfers", "Markt-Transfers"),
        (f"/leagues/{lid}/transfermarket", "Transfermarkt"),
        (f"/leagues/{lid}/activity", "Activity"),
        (f"/leagues/{lid}/feed", "Feed alt"),
    ]:
        show(path, label)

    print("\n\n=========== B) BESTE SPIELER ===========")
    for path, label in [
        (f"/competitions/{cpi}/players", "wie bisher genutzt"),
        (f"/competitions/{cpi}/players?start=0", "mit start"),
        (f"/competitions/{cpi}/best", "best"),
        (f"/competitions/{cpi}/best?position=0", "best mit Position"),
        (f"/competitions/{cpi}/ranking", "ranking"),
        (f"/competitions/{cpi}/playercenter", "playercenter"),
        (f"/competitions/{cpi}/scorers", "scorers"),
        (f"/competitions/{cpi}", "Wettbewerb-Wurzel"),
    ]:
        show(path, label)

    print("\n\n=========== C) OFFENE GEBOTE ===========")
    # Which of my own bids are outstanding, and how much budget they tie up.
    market = show(f"/leagues/{lid}/market", "Markt (Feld ofc = Anzahl Gebote?)")
    first_pid = None
    if isinstance(market, dict) and isinstance(market.get("it"), list):
        for p in market["it"]:
            if p.get("ofc"):
                first_pid = p.get("i")
                break
        first_pid = first_pid or (market["it"][0].get("i") if market["it"] else None)
    if first_pid:
        for path, label in [
            (f"/leagues/{lid}/market/{first_pid}/offers", "Gebote zu einem Spieler"),
            (f"/leagues/{lid}/players/{first_pid}/offers", "Gebote alt"),
        ]:
            show(path, label)
    for path, label in [
        (f"/leagues/{lid}/me/offers", "eigene Gebote"),
        (f"/leagues/{lid}/myoffers", "myoffers"),
        (f"/leagues/{lid}/market/myoffers", "market myoffers"),
        (f"/leagues/{lid}/me/transfers", "eigene Transfers"),
        (f"/leagues/{lid}/me/budget", "Budgetdetails"),
    ]:
        show(path, label)

    print("\n\n=========== D) ALLE BUNDESLIGASPIELER ===========")
    # /competitions/1/players returns only 25 (top scorers). Find the full pool.
    for path, label in [
        (f"/competitions/{cpi}/players?start=0&max=500", "mit max"),
        (f"/competitions/{cpi}/players?page=1", "mit page"),
        (f"/competitions/{cpi}/playersearch", "playersearch"),
        (f"/competitions/{cpi}/search?t=a", "search"),
        (f"/leagues/{lid}/players", "Liga-Spielerpool"),
        (f"/leagues/{lid}/players?start=0&max=500", "Liga-Pool mit max"),
        (f"/competitions/{cpi}/teams/2/players", "Kader eines Vereins (Bayern)"),
    ]:
        show(path, label)


if __name__ == "__main__":
    main()
