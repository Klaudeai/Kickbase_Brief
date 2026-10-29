#!/usr/bin/env python3
"""
Systematischer Pruefabruf (nur GET, nichts wird veraendert): jede fuer die
Liga relevante Abfrage aus der Community-Doku einmal aufrufen und die Struktur
ausgeben (Status, Felder, Beispiel). Bewusst ausgelassen: Challenges, Chat,
Shop, Onboarding und /bonus/collect (holt den Tagesbonus ab).
Needs: KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
"""

import json
import os
import sys

import requests

BASE = "https://api.kickbase.com/v4"
session = requests.Session()


def shape(v, depth=0):
    """Kurzbeschreibung der Struktur: Felder und Typen, Listen mit erstem Element."""
    if isinstance(v, dict):
        if depth > 2:
            return "{...}"
        return "{" + ", ".join(f"{k}: {shape(x, depth + 1)}" for k, x in list(v.items())[:40]) + "}"
    if isinstance(v, list):
        return f"[{len(v)}x " + (shape(v[0], depth + 1) if v else "") + "]"
    return type(v).__name__


def probe(path, chars=1200):
    try:
        r = session.get(f"{BASE}{path}", timeout=12)
    except Exception as e:
        print(f"\n### {path}\n    EXCEPTION {e}")
        return None
    print(f"\n### {path}  [{r.status_code}]")
    if r.status_code != 200:
        print(f"    {r.text[:160]}")
        return None
    try:
        d = r.json()
    except Exception:
        print(f"    kein JSON: {r.text[:160]}")
        return None
    print("SHAPE", shape(d)[:2500])
    print("DATA ", json.dumps(d, ensure_ascii=False)[:chars])
    return d


def main():
    r = session.post(f"{BASE}/user/login",
                     json={"em": os.environ["KICKBASE_EMAIL"], "pass": os.environ["KICKBASE_PASSWORD"],
                           "loy": False, "rep": {}},
                     headers={"Content-Type": "application/json"}, timeout=25)
    if r.status_code != 200:
        sys.exit(f"Login fehlgeschlagen ({r.status_code})")
    session.headers.update({"Authorization": f"Bearer {r.json()['tkn']}"})
    name = os.environ.get("KICKBASE_LEAGUE_NAME", "saunaclub").lower()
    sel = session.get(f"{BASE}/leagues/selection", timeout=12).json()
    lid = next((e["i"] for e in sel.get("it", []) if name in (e.get("n") or "").lower()), None)
    if not lid:
        sys.exit("Liga nicht gefunden")
    me, riv, pid, tid, mid, day = "2810214", "2699567", "8329", "2", "12019", 7

    feed = probe(f"/leagues/{lid}/activitiesFeed?start=0&max=5", 2500)
    act = ((feed or {}).get("af") or (feed or {}).get("it") or [{}])[0].get("i")

    paths = [
        "/user/me", "/user/settings", "/leagues", "/leagues/selection",
        f"/leagues/{lid}/me", f"/leagues/{lid}/me/budget", f"/leagues/{lid}/settings",
        f"/leagues/{lid}/settings/managers", f"/leagues/{lid}/overview?includeManagersAndBattles=true",
        f"/leagues/{lid}/ranking?dayNumber=1", f"/leagues/{lid}/squad", f"/leagues/{lid}/market",
        f"/leagues/{lid}/scoutedplayers", f"/leagues/{lid}/lineup", f"/leagues/{lid}/lineup/overview",
        f"/leagues/{lid}/lineup/teams", f"/leagues/{lid}/teamcenter/myeleven",
        f"/leagues/{lid}/managers/{riv}/squad", f"/leagues/{lid}/managers/{riv}/dashboard",
        f"/leagues/{lid}/managers/{riv}/performance", f"/leagues/{lid}/managers/{riv}/transfer?start=0",
        f"/leagues/{lid}/users/{riv}/teamcenter?dayNumber={day}",
        f"/leagues/{lid}/players/{pid}", f"/leagues/{lid}/players/{pid}/performance",
        f"/leagues/{lid}/players/{pid}/marketValue/92", f"/leagues/{lid}/players/{pid}/marketValue/365",
        f"/leagues/{lid}/players/{pid}/transferHistory?start=0", f"/leagues/{lid}/players/{pid}/transfers",
        f"/leagues/{lid}/teams/{tid}/teamprofile/",
        f"/competitions/1/players/{pid}", f"/competitions/1/players/{pid}/performance",
        f"/competitions/1/players/{pid}/marketValue/92",
        f"/competitions/1/playercenter/{pid}?dayNumber=4&leagueId={lid}",
        f"/competitions/1/players?position=1&sorting=1", f"/competitions/1/players/search?leagueId={lid}&query=a&start=0&max=50",
        "/competitions/1/ranking", "/competitions/1/table", "/competitions/1/matchdays",
        f"/competitions/1/teams/{tid}/teamcenter?dayNumber={day}", f"/competitions/1/teams/{tid}/teamprofile",
        "/competitions", f"/matches/{mid}/details", "/base/overview", "/base/stage",
        "/base/predictions/teams/1", "/base/news/1?start=0&max=3", "/base/news/permanent/1", "/config",
    ]
    for b in range(1, 6):
        paths.append(f"/leagues/{lid}/battles/{b}/users")
    if act:
        paths += [f"/leagues/{lid}/activitiesFeed/{act}", f"/leagues/{lid}/activitiesFeed/{act}/comments?start=0&max=5"]
    for p in paths:
        probe(p)


if __name__ == "__main__":
    main()
