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
        r = session.get(f"{BASE}{path}", timeout=25)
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

    print("\n=========== 1) ERFOLGE ===========")
    ach = get(f"/leagues/{lid}/user/achievements")
    dump(ach, 6000)
    types = sorted({a.get("t") for a in (ach or {}).get("it", []) if a.get("t") is not None})
    for t in range(0, max(types + [60]) + 1):
        d = get(f"/leagues/{lid}/user/achievements/{t}")
        if d:
            dump(d, 1500)

    print("\n=========== 2) AUFSTELLUNGEN ===========")
    rk = get(f"/leagues/{lid}/ranking") or {}
    users = rk.get("us") or []
    print("ranking keys:", list(rk.keys()), "| user keys:", list(users[0].keys()) if users else None)
    for day in (1, 7):
        for u in users:
            d = get(f"/leagues/{lid}/users/{u['i']}/teamcenter?dayNumber={day}")
            if d:
                us = d.get("us") or []
                me = next((x for x in us if str(x.get("i")) == str(u["i"])), us[0] if us else {})
                print(f"ST{day} {u.get('n')}: mdp={me.get('mdp')} lp={me.get('lp')} keys={list(d.keys())}")

    print("\n=========== 3) MANAGER-LEISTUNG ===========")
    if users:
        dump(get(f"/leagues/{lid}/managers/{users[0]['i']}/performance"), 3000)
        dump(get(f"/leagues/{lid}/managers/{users[0]['i']}/dashboard"), 1500)

    print("\n=========== 4) SPIELER-EREIGNISSE ===========")
    # Olise (ST4, 663 Punkte) und Kane als Beispiele
    for pid, day in (("8329", 4), ("7226", 7), ("2030", 2)):
        d = get(f"/competitions/1/playercenter/{pid}?dayNumber={day}&leagueId={lid}")
        if d:
            print({k: v for k, v in d.items() if k != "events"})
            for e in d.get("events") or []:
                print("   ", e)
    et = get("/live/eventtypes")
    if et:
        print("eventtypes:", len(et.get("it", [])), "dds:", et.get("dds"))
        for x in et.get("it", []):
            print("   ", x.get("i"), x.get("ti"))


if __name__ == "__main__":
    main()
