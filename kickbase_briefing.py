#!/usr/bin/env python3
"""
Kickbase daily briefing — production version.

Logs into the current Kickbase v4 API, finds your league by name, and
builds a briefing covering your standing, the league table, market movers,
and injury/suspension flags on your own squad.

Delivery:
  - Always printed (visible in the Actions log).
  - If NTFY_TOPIC is set: pushed to your phone via ntfy.sh.
  - If GIST_ID + GIST_TOKEN are set: the structured JSON is written to that
    secret Gist, so a separate daily Cowork task can read it (via its raw
    URL) and merge it into one combined briefing message.

Required secrets: KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
Optional secrets: NTFY_TOPIC, GIST_ID, GIST_TOKEN
"""

import json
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


def find_own_row(rows, user_id, email):
    if user_id:
        for u in rows:
            if u.get("i") == user_id:
                return u
    local_part = email.split("@")[0].lower()
    for u in rows:
        name = (u.get("n") or "").strip().lower()
        if name and (name in local_part or local_part.startswith(name)):
            return u
    return None


def clean_name(*parts):
    return " ".join(p.strip() for p in parts if p and p.strip())


def build_data(token, user_id, league_entry, email):
    """Gather everything into a plain-data dict — the single source of
    truth for both the text report and the JSON pushed to the gist."""
    lid = league_entry["i"]
    data = {
        "date": date.today().isoformat(),
        "league_name": league_entry.get("n", "?"),
        "own": {
            "placement": league_entry.get("pl"),
            "budget": league_entry.get("b", 0),
            "team_value": league_entry.get("tv", 0),
        },
        "table": None,
        "table_note": None,
        "market_risers": [],
        "market_fallers": [],
        "squad_alerts": [],
        "errors": [],
    }

    try:
        ranking = get(f"/leagues/{lid}/ranking", token)
        rows = sorted(ranking.get("us", []), key=lambda u: u.get("spl", 999))
        own_row = find_own_row(rows, user_id, email)
        own_id = own_row.get("i") if own_row else None
        all_zero = all((u.get("sp", 0) or 0) == 0 for u in rows)
        if all_zero:
            data["table_note"] = "Saison hat noch keinen gespielten Spieltag - Reihenfolge ist noch nicht aussagekraeftig."
        data["table"] = [
            {
                "placement": u.get("spl"),
                "name": u.get("n", "?"),
                "points": u.get("sp", 0),
                "is_you": bool(own_id and u.get("i") == own_id),
            }
            for u in rows
        ]
    except Exception as e:
        data["errors"].append(f"Tabelle nicht verfuegbar: {e}")

    try:
        market = get(f"/leagues/{lid}/market", token)
        players = market.get("it", [])
        risers = sorted([p for p in players if p.get("mvt") == 1], key=lambda p: p.get("mv", 0), reverse=True)
        fallers = sorted([p for p in players if p.get("mvt") == 2], key=lambda p: p.get("mv", 0), reverse=True)
        data["market_risers"] = [
            {"name": clean_name(p.get("fn", ""), p.get("n", "")), "position": POSITION_LABELS.get(p.get("pos"), "?"), "value": p.get("mv", 0)}
            for p in risers[:5]
        ]
        data["market_fallers"] = [
            {"name": clean_name(p.get("fn", ""), p.get("n", "")), "position": POSITION_LABELS.get(p.get("pos"), "?"), "value": p.get("mv", 0)}
            for p in fallers[:5]
        ]
    except Exception as e:
        data["errors"].append(f"Markt nicht verfuegbar: {e}")

    try:
        squad = get(f"/leagues/{lid}/squad", token)
        players = squad.get("it", [])
        data["squad_alerts"] = [
            {"name": p.get("n", "?"), "position": POSITION_LABELS.get(p.get("pos"), "?"), "status": STATUS_LABELS.get(p.get("st"), "unbekannt")}
            for p in players
            if p.get("st", 0) in STATUS_LABELS
        ]
    except Exception as e:
        data["errors"].append(f"Kader nicht verfuegbar: {e}")

    return data


def eur(v):
    try:
        return f"{v:,.0f} EUR".replace(",", ".")
    except Exception:
        return str(v)


def render_text(data):
    lines = [f"KICKBASE BRIEFING - {data['league_name']} - {data['date']}", ""]

    lines.append("DEIN STATUS")
    if data["own"]["placement"] is not None:
        lines.append(f"  Platz {data['own']['placement']}")
    lines.append(f"  Budget: {eur(data['own']['budget'])}")
    lines.append(f"  Teamwert: {eur(data['own']['team_value'])}")
    lines.append("")

    lines.append("TABELLE")
    if data["table"] is None:
        lines.append("  nicht verfuegbar")
    else:
        if data["table_note"]:
            lines.append(f"  ({data['table_note']})")
        for row in data["table"]:
            marker = "  <- DU" if row["is_you"] else ""
            lines.append(f"  {row['placement']}. {row['name']} - {row['points']} Pkt{marker}")
    lines.append("")

    lines.append("MARKT - AUFSTEIGER")
    if data["market_risers"]:
        for p in data["market_risers"]:
            lines.append(f"  {p['name']} ({p['position']}) - {eur(p['value'])} steigend")
    else:
        lines.append("  keine")
    lines.append("")

    lines.append("MARKT - ABSTEIGER")
    if data["market_fallers"]:
        for p in data["market_fallers"]:
            lines.append(f"  {p['name']} ({p['position']}) - {eur(p['value'])} fallend")
    else:
        lines.append("  keine")
    lines.append("")

    lines.append("DEIN KADER - ACHTUNG NOETIG")
    if data["squad_alerts"]:
        for p in data["squad_alerts"]:
            lines.append(f"  {p['name']} ({p['position']}) - {p['status']}")
    else:
        lines.append("  Alle Spieler einsatzbereit.")
    lines.append("")

    for err in data["errors"]:
        lines.append(f"(Hinweis: {err})")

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


def push_gist(data):
    gist_id = os.environ.get("GIST_ID")
    gist_token = os.environ.get("GIST_TOKEN")
    if not gist_id or not gist_token:
        return False, "GIST_ID/GIST_TOKEN nicht gesetzt"

    body = {
        "files": {
            "kickbase_briefing.json": {
                "content": json.dumps(data, ensure_ascii=False, indent=2)
            }
        }
    }
    r = requests.patch(
        f"https://api.github.com/gists/{gist_id}",
        json=body,
        headers={
            "Authorization": f"Bearer {gist_token}",
            "Accept": "application/vnd.github+json",
        },
        timeout=20,
    )
    if r.status_code == 200:
        return True, None
    return False, f"status={r.status_code} body={r.text[:500]}"


def main():
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")

    token, user_id = login(email, password)
    league_entry = find_league(token, league_name)
    data = build_data(token, user_id, league_entry, email)

    report = render_text(data)
    print(report)

    if push_ntfy(report):
        print("(via ntfy.sh gesendet)")
    else:
        print("(kein NTFY_TOPIC gesetzt oder Push fehlgeschlagen)")

    ok, err = push_gist(data)
    if ok:
        print("(Gist aktualisiert)")
    else:
        print(f"(Gist nicht aktualisiert: {err})")


if __name__ == "__main__":
    main()
