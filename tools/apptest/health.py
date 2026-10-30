"""Kurzer Gesundheitscheck der Kickbase-API (nur lesend).

Meldet je Abfrage HTTP-Status, Dauer und Groesse. Kein Token im Log.
"""
import json, os, sys, time, urllib.error, urllib.request

BASE = "https://api.kickbase.com/v4"
TOKEN = None


def call(path, body=None, timeout=20):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body else None,
                                 method="POST" if body else "GET")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    if TOKEN:
        req.add_header("Authorization", "Bearer " + TOKEN)
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, code = r.read(), r.status
    except urllib.error.HTTPError as e:
        raw, code = e.read(), e.code
    except Exception as e:
        print(f"FEHLER {path:<60} {type(e).__name__}: {e} nach {time.time()-t:.1f}s")
        return None
    ms = (time.time() - t) * 1000
    try:
        data = json.loads(raw) if raw else None
    except Exception:
        data = None
    tag = "OK " if 200 <= code < 300 else "!! "
    print(f"{tag} {code} {ms:6.0f} ms {len(raw):8d} B  {path}" + ("" if data is not None or not raw else f"  kein JSON: {raw[:120]!r}"))
    if code >= 300 and data is not None:
        print("      ", json.dumps(data, ensure_ascii=False)[:300])
    return data if 200 <= code < 300 else None


def main():
    global TOKEN
    print("Zeit (UTC):", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
    call("/live/eventtypes")
    login = call("/user/login", {"em": os.environ["KICKBASE_EMAIL"], "pass": os.environ["KICKBASE_PASSWORD"],
                                 "loy": False, "rep": {}})
    if not login or "tkn" not in login:
        sys.exit("Login fehlgeschlagen")
    TOKEN = login["tkn"]
    name = os.environ.get("KICKBASE_LEAGUE_NAME", "saunaclub").lower()
    sel = call("/leagues/selection") or {}
    lid = next((e["i"] for e in sel.get("it", []) if name in (e.get("n") or "").lower()), None)
    if not lid:
        sys.exit("Liga nicht gefunden")
    me, pid = "2810214", "8329"
    ov = call(f"/leagues/{lid}/overview") or {}
    call(f"/leagues/{lid}/me")
    call(f"/leagues/{lid}/me/budget")
    call(f"/leagues/{lid}/squad")
    call(f"/leagues/{lid}/market")
    call(f"/leagues/{lid}/ranking")
    call(f"/leagues/{lid}/managers/{me}/squad")
    call(f"/leagues/{lid}/managers/{me}/transfer?start=0")
    call(f"/leagues/{lid}/users/{me}/teamcenter")
    call(f"/leagues/{lid}/players/{pid}")
    call(f"/leagues/{lid}/players/{pid}/performance")
    call(f"/leagues/{lid}/players/{pid}/marketValue/92")
    call(f"/leagues/{lid}/players/{pid}/transferHistory?start=0")
    call(f"/leagues/{lid}/activitiesFeed?start=0&max=20")
    call("/competitions/1/table")
    call("/competitions/1/matchdays")
    print("Saisonstart laut overview:", ov.get("dt"))


main()
