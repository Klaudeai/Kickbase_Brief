#!/usr/bin/env python3
"""
Daily Kickbase league briefing.

Logs into Kickbase, finds your league by name, pulls standings, market
movers, and your squad status, formats a text briefing, and pushes it
via ntfy.sh (falls back to just printing it if no ntfy topic is set).

Required environment variables (set these as GitHub Actions secrets,
never commit real values):
  KICKBASE_EMAIL         - your Kickbase login email
  KICKBASE_PASSWORD      - your Kickbase login password
  KICKBASE_LEAGUE_NAME   - league name to match, e.g. "suanaclub"
                            (case-insensitive substring match)

Optional:
  NTFY_TOPIC             - ntfy.sh topic to push the briefing to
                            (see https://ntfy.sh - no signup needed,
                            just pick a hard-to-guess topic name and
                            subscribe to it in the ntfy app)
"""

import os
import sys
from datetime import date

from kickbase_api.kickbase import Kickbase
from kickbase_api.models.player import PlayerStatus

STATUS_LABELS = {
    PlayerStatus.INJURED: "verletzt",
    PlayerStatus.STRICKEN: "angeschlagen",
    PlayerStatus.REHAB: "im Aufbautraining",
    PlayerStatus.RED_CARD: "gesperrt (Rot)",
    PlayerStatus.YELLOW_RED_CARD: "gesperrt (Gelb-Rot)",
    PlayerStatus.FIFTH_YELLOW_CARD: "gesperrt (5. Gelbe)",
    PlayerStatus.NOT_IN_TEAM: "nicht im Kader",
    PlayerStatus.ABSENT: "fehlt",
}


def find_league(kb, name_query):
    _, leagues = kb.login(os.environ["KICKBASE_EMAIL"], os.environ["KICKBASE_PASSWORD"])
    for league in leagues:
        if name_query.lower() in league.name.lower():
            return league
    available = ", ".join(l.name for l in leagues)
    raise SystemExit(
        f'Keine Liga gefunden, die zu "{name_query}" passt. '
        f"Verfügbare Ligen für diesen Account: {available}"
    )


def build_briefing(kb, league):
    lines = []
    lines.append(f"⚽ Kickbase-Briefing – {league.name} – {date.today().isoformat()}")
    lines.append("")

    # --- your own standing ---
    me = kb.league_me(league)
    lines.append("Dein Status:")
    lines.append(f"  Platz {me.placement} · {me.points} Punkte")
    lines.append(f"  Budget: {me.budget:,.0f} € · Teamwert: {me.team_value:,.0f} €".replace(",", "."))
    lines.append("")

    # --- league table ---
    try:
        stats = kb.league_stats(league)
        users = {u.id: u.name for u in kb.league_users(league)}
        current = stats.match_days.get(stats.current_day, [])
        table = sorted(current, key=lambda d: d.placement)
        lines.append(f"Tabelle (Spieltag {stats.current_day}):")
        for row in table:
            name = users.get(row.user_id, row.user_id)
            lines.append(f"  {row.placement}. {name} – {row.points} Pkt (Teamwert {row.team_value:,.0f} €)".replace(",", "."))
        lines.append("")
    except Exception as e:
        lines.append(f"(Tabelle konnte nicht geladen werden: {e})")
        lines.append("")

    # --- market movers ---
    try:
        market = kb.market(league)
        players = sorted(market.players, key=lambda p: (p.market_value_trend or 0), reverse=True)
        risers = [p for p in players if (p.market_value_trend or 0) > 0][:5]
        fallers = sorted(
            [p for p in players if (p.market_value_trend or 0) < 0],
            key=lambda p: p.market_value_trend,
        )[:5]

        lines.append("Marktwert-Gewinner (aktuell im Markt):")
        if risers:
            for p in risers:
                lines.append(
                    f"  {p.first_name} {p.last_name}: {p.market_value:,.0f} € "
                    f"({p.market_value_trend:+,.0f} €)".replace(",", ".")
                )
        else:
            lines.append("  keine")
        lines.append("")

        lines.append("Marktwert-Verlierer (aktuell im Markt):")
        if fallers:
            for p in fallers:
                lines.append(
                    f"  {p.first_name} {p.last_name}: {p.market_value:,.0f} € "
                    f"({p.market_value_trend:+,.0f} €)".replace(",", ".")
                )
        else:
            lines.append("  keine")
        lines.append("")
    except Exception as e:
        lines.append(f"(Markt konnte nicht geladen werden: {e})")
        lines.append("")

    # --- your squad / injury & suspension flags ---
    try:
        my_players = kb.league_user_players(league, kb.user)
        flagged = [p for p in my_players if p.status in STATUS_LABELS]
        lines.append("Dein Kader – Achtung nötig:")
        if flagged:
            for p in flagged:
                label = STATUS_LABELS[p.status]
                lines.append(f"  {p.first_name} {p.last_name}: {label}")
        else:
            lines.append("  Alle Spieler einsatzbereit.")
        lines.append("")
    except Exception as e:
        lines.append(f"(Kader konnte nicht geladen werden: {e})")
        lines.append("")

    return "\n".join(lines)


def push_ntfy(text):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        return False
    import requests

    resp = requests.post(
        f"https://ntfy.sh/{topic}",
        data=text.encode("utf-8"),
        headers={"Title": "Kickbase-Briefing".encode("utf-8"), "Content-Type": "text/plain; charset=utf-8"},
    )
    return resp.status_code == 200


def main():
    kb = Kickbase()
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")
    league = find_league(kb, league_name)
    briefing = build_briefing(kb, league)

    print(briefing)

    if push_ntfy(briefing):
        print("\n(Briefing via ntfy.sh gesendet.)")
    else:
        print("\n(Kein NTFY_TOPIC gesetzt oder Push fehlgeschlagen — Briefing nur im Log oben.)")


if __name__ == "__main__":
    main()
