#!/usr/bin/env python3
"""
Kickbase daily briefing — production version.

Logs into the current Kickbase v4 API, finds your league by name, and
builds a text briefing covering your standing, the league table, market
movers, and injury/suspension flags on your own squad. Prints it (visible
in the Actions log) and, if NTFY_TOPIC is set, pushes it to your phone via
ntfy.sh.

Required secrets: KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
Optional secret:  NTFY_TOPIC
"""

import os
import sys
from datetime import date

import requests

BASE = "https://api.kickbase.com/v4"

STATUS_LABELS = {
    1: "verletzt",
    2: "angeschlagen",
    4: "im Aufbautraining",
    8: "gesperrt (Rot)",
    16: "gesperrt (Gelb-Rot)",
    32: "gesperrt (5. Gelbe)",
    64: "nicht im Kader",
    128: "nicht in der Liga",
    256: "fehlt",
}
POSITION_LABELS = {1: "TW", 2: "ABW", 3: "MF", 4: "ST"}


def login(email, password):
    r = requests.post(
        f"{BASE}/user/login",
        json={"em": email, "pass": password, "loy": False, "rep": {}},
        headers={"Content-Type": "application/json"},
        timeout=20,
    )
    if r.status_code != 200:
        sys.exit(f"Login fehlgeschlagen (status {r.status_code}): {r.text[:500]}")
    data = r.json()
    token = data.get("tkn") or data.get("token")
    if not token:
        sys.exit(f"Kein Token in Login-Antwort, Keys: {list(data.keys())}")
    user = data.get("user") or {}
    user_id = user.get("i") or user.get("id")
    return token, user_id


def get(path, token):
    r = requests.get(
        f"{BASE}{path}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()


def find_league(token, name_query):
    data = get("/leagues/selection", token)
    for entry in data.get("it", []):
        if name_query.lower() in (entry.get("n") or "").lower():
            return entry
    available = ", ".join(e.get("n", "?") for e in data.get("it", []))
    sys.exit(f"Keine Liga gefunden, die zu '{name_query}' passt. Verfügbar: {available}")


def eur(v):
    try:
        return f"{v:,.0f} EUR".replace(",", ".")
    except Exception:
        return str(v)


def find_own_row(rows, user_id, email):
    if user_id:
        for u in rows:
            if u.get("i") == user_id:
                return u
    # Fallback: match the ranking display name against the email's local
    # part (works for accounts where the display name is a plain first
    # name, e.g. "kai.mayen@..." -> "Kai").
    local_part = email.split("@")[0].lower()
    for u in rows:
        name = (u.get("n") or "").strip().lower()
        if name and (name in local_part or local_part.startswith(name)):
            return u
    return None


def build_report(token, user_id, league_entry, email):
    lid = league_entry["i"]
    lines = []
    lines.append(f"KICKBASE BRIEFING - {league_entry.get('n', '?')} - {date.today().isoformat()}")
    lines.append("")

    lines.append("DEIN STATUS")
    if "pl" in league_entry:
        lines.append(f"  Platz {league_entry['pl']}")
    lines.append(f"  Budget: {eur(league_entry.get('b', 0))}")
    lines.append(f"  Teamwert: {eur(league_entry.get('tv', 0))}")
    lines.append("")

    try:
        ranking = get(f"/leagues/{lid}/ranking", token)
        rows = sorted(ranking.get("us", []), key=lambda u: u.get("spl", 999))
        own_row = find_own_row(rows, user_id, email)
        own_id = own_row.get("i") if own_row else None
        all_zero = all((u.get("sp", 0) or 0) == 0 for u in rows)
        lines.append("TABELLE")
        if all_zero:
            lines.append("  (Saison hat noch keinen gespielten Spieltag - Reihenfolge ist noch nicht aussagekraeftig)")
        for u in rows:
            marker = "  <- DU" if own_id and u.get("i") == own_id else ""
            pts = u.get("sp", 0)
            lines.append(f"  {u.get('spl', '?')}. {u.get('n', '?')} - {pts} Pkt{marker}")
        lines.append("")
    except Exception as e:
        lines.append(f"(Tabelle nicht verfuegbar: {e})")
        lines.append("")

    try:
        market = get(f"/leagues/{lid}/market", token)
        players = market.get("it", [])
        risers = sorted([p for p in players if p.get("mvt") == 1], key=lambda p: p.get("mv", 0), reverse=True)
        fallers = sorted([p for p in players if p.get("mvt") == 2], key=lambda p: p.get("mv", 0), reverse=True)

        lines.append("MARKT - AUFSTEIGER")
        if risers:
            for p in risers[:5]:
                pos = POSITION_LABELS.get(p.get("pos"), "?")
                name = f"{p.get('fn', '')} {p.get('n', '')}".split()
                name = " ".join(name)
                lines.append(f"  {name} ({pos}) - {eur(p.get('mv', 0))} steigend")
        else:
            lines.append("  keine")
        lines.append("")

        lines.append("MARKT - ABSTEIGER")
        if fallers:
            for p in fallers[:5]:
                pos = POSITION_LABELS.get(p.get("pos"), "?")
                name = f"{p.get('fn', '')} {p.get('n', '')}".split()
                name = " ".join(name)
                lines.append(f"  {name} ({pos}) - {eur(p.get('mv', 0))} fallend")
        else:
            lines.append("  keine")
        lines.append("")
    except Exception as e:
        lines.append(f"(Markt nicht verfuegbar: {e})")
        lines.append("")

    try:
        squad = get(f"/leagues/{lid}/squad", token)
        players = squad.get("it", [])
        flagged = [p for p in players if p.get("st", 0) in STATUS_LABELS]
        lines.append("DEIN KADER - ACHTUNG NOETIG")
        if flagged:
            for p in flagged:
                pos = POSITION_LABELS.get(p.get("pos"), "?")
                label = STATUS_LABELS.get(p.get("st"), "unbekannt")
                lines.append(f"  {p.get('n', '?')} ({pos}) - {label}")
        else:
            lines.append("  Alle Spieler einsatzbereit.")
        lines.append("")
    except Exception as e:
        lines.append(f"(Kader nicht verfuegbar: {e})")
        lines.append("")

    return "\n".join(lines)


def push_ntfy(text):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        return False
    resp = requests.post(
        f"https://ntfy.sh/{topic}",
        data=text.encode("utf-8"),
        headers={"Title": "Kickbase Briefing", "Content-Type": "text/plain; charset=utf-8"},
        timeout=20,
    )
    return resp.status_code == 200


def main():
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")

    token, user_id = login(email, password)
    league_entry = find_league(token, league_name)
    report = build_report(token, user_id, league_entry, email)

    print(report)

    if push_ntfy(report):
        print("(via ntfy.sh gesendet)")
    else:
        print("(kein NTFY_TOPIC gesetzt oder Push fehlgeschlagen - Briefing nur im Log oben)")


if __name__ == "__main__":
    main()
