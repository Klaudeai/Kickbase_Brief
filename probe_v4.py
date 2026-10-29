#!/usr/bin/env python3
"""
Pruefabruf (nur lesend) fuer die Kontoschaetzung der Mitspieler:
  1) offizielle Erfolgsliste mit Praemie je Erfolg (auch Saison-Erfolge)
  2) Aufstellung jedes Managers an Spieltag 1 und 7 (teamcenter)
  3) Leistungsverlauf eines Managers (managers/{id}/performance)
  4) Ereignisse eines Spielers in einem Spiel (playercenter) und die
     Ereignistypen, fuer Tore, Vorlagen und Rohpunkte
Schreibt nichts, gibt alles im Log aus.
Needs: KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
"""

import json
import os
import sys

import requests

BASE = "https://api.kickbase.com/v4"
session = requests.Session()


def get(path):
    try:
        r = session.get(f"{BASE}{path}", timeout=12)
    except Exception as e:
        print(f"--- {path}  EXCEPTION {e}")
        return None
    print(f"--- {path}  [{r.status_code}]")
    if r.status_code != 200:
        print(f"    {r.text[:200]}")
        return None
    try:
        return r.json()
    except Exception:
        print(f"    (kein JSON) {r.text[:200]}")
        return None


def dump(data, chars=4000):
    print(json.dumps(data, ensure_ascii=False)[:chars])


def main():
    r = session.post(f"{BASE}/user/login",
                     json={"em": os.environ["KICKBASE_EMAIL"], "pass": os.environ["KICKBASE_PASSWORD"],
                           "loy": False, "rep": {}},
                     headers={"Content-Type": "application/json"}, timeout=25)
    if r.status_code != 200:
        sys.exit(f"Login fehlgeschlagen ({r.status_code})")
    session.headers.update({"Authorization": f"Bearer {r.json()['tkn']}"})

    name = os.environ.get("KICKBASE_LEAGUE_NAME", "saunaclub").lower()
    sel = get("/leagues/selection") or {}
    lid = next((e["i"] for e in sel.get("it", []) if name in (e.get("n") or "").lower()), None)
    if not lid:
        sys.exit("Liga nicht gefunden")

    print("\n=========== 5) LEISTUNGSVERLAUF MIT TOREN? ===========")
    for path in (f"/leagues/{lid}/players/8329/performance", f"/competitions/1/players/8329/performance"):
        d = get(path)
        if d:
            seasons = d.get("it") or []
            cur = seasons[-1] if seasons else {}
            print("Saison-Keys:", list(cur.keys()))
            for e in (cur.get("ph") or [])[:5]:
                print("   ", e)
    me = get(f"/leagues/{lid}/me") or {}
    uid = None
    rk = get(f"/leagues/{lid}/ranking") or {}
    for u in rk.get("us") or []:
        dd = get(f"/leagues/{lid}/managers/{u['i']}/dashboard")
        if dd:
            print(f"{u.get('n')}: t={dd.get('t')} prft={dd.get('prft')} mdw={dd.get('mdw')} nd={dd.get('nd')} keys={list(dd.keys())}")


if __name__ == "__main__":
    main()
