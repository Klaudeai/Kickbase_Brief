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

    import collections
    print("\n=========== AKTIVITAETSFEED KOMPLETT ===========")
    items, start = [], 0
    while start < 3000:
        r = session.get(f"{BASE}/leagues/{lid}/activitiesFeed?start={start}&max=100", timeout=15)
        af = (r.json() or {}).get("af") or [] if r.status_code == 200 else []
        if not af:
            break
        items += af
        start += len(af)
    print("Eintraege:", len(items), "aeltester:", items[-1]["dt"] if items else None)
    print("Typen:", collections.Counter(x.get("t") for x in items))
    seen = collections.Counter()
    for x in items:
        t = x.get("t")
        if t in (15, 3, 22):
            seen[t] += 1
            if seen[t] > 2:
                continue
        print(x.get("dt"), "t", t, json.dumps(x.get("data"), ensure_ascii=False)[:260])

    print("\n=========== AUTO-VERKAEUFE IN DEN MANAGER-TRANSFERS? ===========")
    for uid, pid in (("2003882", "8329"), ("2538807", "11675")):
        out, st = [], 0
        while st < 1000:
            r = session.get(f"{BASE}/leagues/{lid}/managers/{uid}/transfer?start={st}", timeout=15)
            it = (r.json() or {}).get("it") or [] if r.status_code == 200 else []
            if not it:
                break
            out += it
            st += len(it)
        hits = [x for x in out if str(x.get("pi")) == pid]
        print(uid, "Transfers gesamt", len(out), "zu", pid, ":", json.dumps(hits, ensure_ascii=False)[:800])
    probe(f"/leagues/{lid}/players/8329/transferHistory?start=0", 2500)


if __name__ == "__main__":
    main()
