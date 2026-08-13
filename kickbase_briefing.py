#!/usr/bin/env python3
#!/usr/bin/env python3
"""
Kickbase daily briefing — DIAGNOSTIC VERSION.

The old `Kickbase-API` PyPI library speaks an outdated version of the
Kickbase API and its login fails against the current service. This version
talks to the current v4 API directly (confirmed against the community docs
at github.com/kevinskyba/kickbase-api-doc) and, instead of guessing the
exact shape of every downstream endpoint, logs in and prints the RAW JSON
for your leagues so we can see the real field names and build the pretty
briefing on the next iteration from actual data instead of guesses.

Required secrets:
  KICKBASE_EMAIL, KICKBASE_PASSWORD, KICKBASE_LEAGUE_NAME
"""

import json
import os
import sys

import requests

BASE = "https://api.kickbase.com/v4"


def login(email, password):
    r = requests.post(
        f"{BASE}/user/login",
        json={"em": email, "pass": password, "loy": False, "rep": {}},
        headers={"Content-Type": "application/json"},
        timeout=20,
    )
    print(f"[login] status={r.status_code}")
    if r.status_code != 200:
        print(f"[login] body={r.text[:2000]}")
        sys.exit(f"Login fehlgeschlagen mit Status {r.status_code}")
    data = r.json()
    token = data.get("tkn") or data.get("token")
    if not token:
        print(f"[login] unerwartete Antwortstruktur, volle Keys: {list(data.keys())}")
        print(json.dumps(data, indent=2)[:3000])
        sys.exit("Kein Token in der Login-Antwort gefunden.")
    print("[login] Token erhalten.")
    return token


def get(path, token):
    r = requests.get(
        f"{BASE}{path}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=20,
    )
    print(f"[GET {path}] status={r.status_code}")
    if r.status_code != 200:
        print(f"[GET {path}] body={r.text[:1500]}")
        return None
    try:
        return r.json()
    except Exception:
        print(f"[GET {path}] kein JSON: {r.text[:500]}")
        return None


def main():
    email = os.environ["KICKBASE_EMAIL"]
    password = os.environ["KICKBASE_PASSWORD"]
    league_name = os.environ.get("KICKBASE_LEAGUE_NAME", "suanaclub")

    token = login(email, password)

    # Try the most likely spots for "my leagues" — print whatever we get
    # back so we can pin down the real shape.
    for candidate_path in ["/leagues/selection", "/leagues", "/leagues/"]:
        data = get(candidate_path, token)
        if data:
            print(f"\n===== RAW RESPONSE for {candidate_path} =====")
            print(json.dumps(data, indent=2, ensure_ascii=False)[:6000])
            print("===== END =====\n")

    print(f"\n(Gesucht wird später nach einer Liga, die zu '{league_name}' passt, "
          f"sobald wir wissen, in welchem Feld der Name/die ID stecken.)")


if __name__ == "__main__":
    main()
