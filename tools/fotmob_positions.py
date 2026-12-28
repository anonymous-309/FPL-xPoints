"""Each Premier League player's positions as FotMob's public player page shows them: the main position and the others.
Reads only the public web pages (league table -> each club's squad page -> each player's page), as a browser would;
no API and no token. Writes archive/fotmob/positions.json =
{FotMob player id: {"name", "team", "primary": [label, code], "others": [[label, code], ...], "foot", "url"}}.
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
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', t, re.S)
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
    """(primary, others) from a player page, or None"""
    # the page's data may sit in streamed script chunks with escaped quotes: read the position objects from the raw text
    t2 = t.replace('\\"', '"')
    prim, oth, seen = None, [], set()
    for m in re.finditer(r'"isMainPosition":(true|false)', t2):
        # the object around this flag: walk back to its opening brace, forward to its closing one
        d, a = 0, m.start()
        while a > 0:
            a -= 1
            if t2[a] == "}": d += 1
            elif t2[a] == "{":
                if d == 0: break
                d -= 1
        d, b = 0, m.end()
        while b < len(t2):
            if t2[b] == "{": d += 1
            elif t2[b] == "}":
                if d == 0: break
                d -= 1
            b += 1
        try: o = json.loads(t2[a:b + 1])
        except Exception: continue
        e = [lab(o.get("strPos")), lab(o.get("strPosShort"))]
        if not e[1] or tuple(e) in seen: continue
        seen.add(tuple(e))
        if o.get("isMainPosition") and not prim: prim = e
        else: oth.append(e)
    if prim or oth:
        if prim: oth = [x for x in oth if x != prim]
        return prim, oth
    nd = next_data(t)
    for pd in (walk(nd, "positionDescription") if nd else []):
        ps = (pd or {}).get("positions") or []
        if not ps: continue
        prim, oth = None, []
        for p in ps:
            e = [lab(p.get("strPos")), lab(p.get("strPosShort"))]
            if p.get("isMainPosition"): prim = e
            else: oth.append(e)
        if prim or oth: return prim, oth
    # fallback: the text of the page ("Position Primary Attacking Midfielder Others Defensive Midfielder, Right Winger")
    txt = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", t)))
    m = re.search(r"Primary\s+([A-Za-z\- ]+?)\s+(?:Others\s+([A-Za-z\-, ]+?)\s+)?(?:[A-Z]{2,3}\s)", txt)
    if m:
        return [m.group(1).strip(), ""], [[s.strip(), ""] for s in (m.group(2) or "").split(",") if s.strip()]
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
                k_ = pt.find("isMainPosition"); Path("archive/fotmob/positions_sample.html").write_text(pt[max(0, k_ - 3000):k_ + 3000])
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
