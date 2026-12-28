"""Each Premier League player's positions as FotMob's public player page shows them: the main position and the others.
Reads only the public web pages (league table -> each club's squad page -> each player's page), as a browser would;
no API and no token. Writes archive/fotmob/positions.json =
{FotMob player id: {"name", "team", "primary": [label, code, times, FotMob position id], "others": [[...], ...], "foot", "url"}}.
If FotMob answers with a challenge or refuses, the run stops and keeps what it has: nothing is worked around.
Usage: python tools/fotmob_positions.py"""
import json, re, sys, time, urllib.request, urllib.error, html as _html
from pathlib import Path

OUT = Path("archive/fotmob/positions.json")
DBG = Path("archive/fotmob/positions_debug.txt")
BASE = "https://www.fotmob.com"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-GB,en;q=0.9"}
LOG = []


def log(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LOG.append(s)


class Stop(Exception):
    pass


def get(path: str) -> str:
    req = urllib.request.Request(BASE + path, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            t = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise Stop(f"{path}: HTTP {e.code}")
    if "__NEXT_DATA__" not in t and ("challenge" in t.lower() or "captcha" in t.lower()):
        raise Stop(f"{path}: FotMob sent a check page; stopping, not working around it")
    time.sleep(1.0)
    return t


def next_data(t: str):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', t, re.S)
    return json.loads(m.group(1)) if m else None


def walk(o, key):
    """every value stored under `key` anywhere in o"""
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key: yield v
            yield from walk(v, key)
    elif isinstance(o, list):
        for v in o: yield from walk(v, key)


def lab(x):
    if isinstance(x, dict): return x.get("label") or x.get("fallback") or ""
    return x or ""


def positions(t: str):
    """(primary, others) from a player page, or None. Each position is [label, short code, times played there, FotMob
    position id]; the main one is FotMob's primaryPosition (or the one flagged main)."""
    nd = next_data(t)
    for pd in (walk(nd, "positionDescription") if nd else []):
        ps = (pd or {}).get("positions") or []
        pp = lab((pd or {}).get("primaryPosition"))
        if not ps and not pp: continue
        allp = [[lab(p.get("strPos")), lab(p.get("strPosShort")), p.get("occurences"), p.get("position"), bool(p.get("isMainPosition"))] for p in ps]
        prim = next((x for x in allp if x[4]), None) or next((x for x in allp if x[0] == pp), None) or ([pp, "", None, None, True] if pp else None)
        oth = [x for x in allp if x is not prim]
        return (prim[:4] if prim else None), [x[:4] for x in oth]
    return None


def foot(t: str):
    """preferred foot from the page, or "" """
    t2 = t.replace('\\"', '"')
    m = re.search(r'"title":"Preferred foot","value":\{"key":"(\w+)"', t2)
    if m: return m.group(1).title()
    nd = next_data(t)
    for info in (walk(nd, "playerInformation") if nd else []):
        for it in info or []:
            if isinstance(it, dict) and "foot" in str(it.get("title", "")).lower():
                v = it.get("value") or {}
                return (v.get("fallback") or v.get("key") or "") if isinstance(v, dict) else str(v)
    m = re.search(r">(Right|Left|Both)<[^>]*>(?:\s*<[^>]+>)*\s*Preferred foot", t)
    return m.group(1) if m else ""


def main():
    old = json.loads(OUT.read_text()) if OUT.exists() else {}
    res = dict(old)
    try:
        t = get("/leagues/47/table/premier-league")
        teams = sorted(set(x for x in re.findall(r'/teams/(\d+)/overview/([a-z0-9\-]+)', t) if x[1] != "england"))
        log("teams found:", len(teams))
        if not teams: raise Stop("no clubs on the league page")
        players = {}
        for tid, slug in teams:
            ts = get(f"/teams/{tid}/squad/{slug}")
            ids = sorted(set(re.findall(r'/players/(\d+)/([a-z0-9\-]+)', ts)))
            log(slug, "players:", len(ids))
            for pid, ps in ids: players.setdefault(pid, (ps, slug))
        log("players to read:", len(players))
        first = True
        import os
        items = sorted(players.items())
        if os.environ.get("SAMPLE"): items = [x for x in items if x[1][0] in ("jack-rudoni", "kaine-kesler-hayden", "bukayo-saka")] or items[:3]
        for n, (pid, (ps, slug)) in enumerate(items):
            pt = get(f"/players/{pid}/{ps}")
            r = positions(pt)
            if first:
                nd = next_data(pt)
                log("first page", pid, ps, "next_data:", bool(nd), "positionDescription:", bool(nd and list(walk(nd, "positionDescription"))), "parsed:", r)
                first = False
            if not r:
                log("no positions:", pid, ps); continue
            res[pid] = {"name": ps.replace("-", " ").title(), "team": slug, "primary": r[0], "others": r[1], "foot": foot(pt), "url": f"{BASE}/players/{pid}/{ps}"}
            if n % 50 == 0:
                log(n, "read"); OUT.write_text(json.dumps(res, ensure_ascii=False, indent=0, sort_keys=True))
    except Stop as e:
        log("STOP:", e)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=0, sort_keys=True))
    log("kept:", len(res))
    DBG.write_text("\n".join(LOG[:60] + ["..."] + LOG[-300:]) + "\n")


if __name__ == "__main__":
    main()
