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

    from datetime import datetime, timezone
    ts = lambda x: datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()
    ov = session.get(f"{BASE}/leagues/{lid}/overview", timeout=15).json()
    t0 = ts(ov["dt"])
    print("Saisonstart", ov["dt"], "Startbudget Liga b =", ov.get("b"))
    print("\n=========== STARTBUDGET KAI ===========")
    out, st = [], 0
    while st < 2000:
        it = session.get(f"{BASE}/leagues/{lid}/managers/{me}/transfer?start={st}", timeout=15).json().get("it") or []
        if not it:
            break
        out += it
        st += len(it)
        if ts(it[-1]["dt"]) < t0:
            break
    season = sorted([x for x in out if ts(x["dt"]) >= t0], key=lambda x: x["dt"])
    print("Saison-Transfers:", len(season), "erster:", season[0]["dt"] if season else None)
    early = [x for x in season if x["dt"] < "2026-08-13T12:39:11Z"]
    for x in early:
        print("   ", x["dt"], "Kauf" if x["tty"] == 1 else "Verkauf", x["pn"], x["trp"])
    net = sum(x["trp"] for x in early if x["tty"] == 2) - sum(x["trp"] for x in early if x["tty"] == 1)
    print("Netto bis 13.08. 12:39:", net, "-> Konto 42.658.758 minus Netto =", 42658758 - net)
    first = {}
    for x in season:
        first.setdefault(x["pi"], x)
    sq = session.get(f"{BASE}/leagues/{lid}/managers/{me}/squad", timeout=15).json().get("it") or []
    start_ids = [pi for pi, x in first.items() if x["tty"] == 2] + [str(p.get("pi")) for p in sq if str(p.get("pi")) not in first]
    tot = 0
    day0 = int(t0 // 86400)
    for pi in start_ids:
        mv = session.get(f"{BASE}/leagues/{lid}/players/{pi}/marketValue/365", timeout=15).json().get("it") or []
        v = None
        for e in mv:
            if e["dt"] <= day0:
                v = e["mv"]
        print("    Startspieler", pi, (first.get(pi) or {}).get("pn"), "MW am Start", v)
        tot += v or 0
    print("Startkader:", len(start_ids), "Spieler, MW", tot, "-> 150 Mio minus MW =", 150e6 - tot)
    for x in session.get(f"{BASE}/leagues/{lid}/players/{start_ids[0]}/transferHistory?start=0", timeout=15).json().get("it", [])[-4:]:
        print("    Historie", x)


if __name__ == "__main__":
    main()
