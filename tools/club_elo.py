"""Club Elo for English clubs from ESPN results (Premier League, Championship, League One, FA Cup, League Cup), for the
starting belief of a newly promoted team. ClubElo's own site cannot be reached from GitHub, so the ratings are worked
out here the same way: every result moves both sides by K x (result - expected), more for a bigger win.

  python tools/club_elo.py            fetch new results into archive/elo/matches.json and print the start-of-season ratings
"""
from __future__ import annotations

import datetime as dt
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "archive" / "elo" / "matches.json"
SITE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
K, HOME = 20.0, 60.0
SEED = {1: 1600.0, 2: 1450.0, 3: 1350.0}


def _get(url: str) -> dict:
    for _ in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            return json.loads(urllib.request.urlopen(req, timeout=60).read())
        except Exception as e:
            err = e
    raise err


WEB = "https://site.web.api.espn.com/apis/site/v2/sports/soccer"
SEASONS = list(range(2019, dt.date.today().year + 1))  # ESPN season = the year it starts


def fetch(store: Path = STORE) -> dict:
    """{"done": ["2024 eng.2 123", ...], "matches": [[date, competition, home id, home name, away id, away name, hg, ag]]}
    from each Premier League and Championship club's schedule of the season (every competition; matches against clubs
    outside those two leagues are kept only if both are English clubs seen here). Past seasons are read once."""
    data = json.loads(store.read_text()) if store.exists() else {"done": [], "matches": []}
    data.setdefault("done", [])
    seen = {(m[0], m[2], m[4]) for m in data["matches"]}
    this = SEASONS[-1] if dt.date.today().month >= 7 else SEASONS[-1] - 1
    for yr in SEASONS:
        if yr > this:
            break
        for lg in ("eng.1", "eng.2"):
            try:
                teams = [t["team"] for t in _get(f"{SITE}/{lg}/teams?season={yr}")["sports"][0]["leagues"][0]["teams"]]
            except Exception as e:
                print(f"{yr} {lg} teams: not read ({e})")
                continue
            for t in teams:
                key = f"{yr} {lg} {t['id']}"
                if key in data["done"] and yr < this:
                    continue
                time.sleep(0.4)
                try:
                    ev = _get(f"{WEB}/all/teams/{t['id']}/schedule?season={yr}&fixture=false").get("events") or []
                except Exception as e:
                    print(f"{key} {t.get('displayName')}: not read ({e})")
                    continue
                for e in ev:
                    c = (e.get("competitions") or [{}])[0]
                    if not (c.get("status", {}).get("type", {}).get("completed")):
                        continue
                    side = {x.get("homeAway"): x for x in c.get("competitors", [])}
                    h, a = side.get("home"), side.get("away")
                    if not h or not a:
                        continue
                    sc = lambda x: (x.get("score") or {}).get("value") if isinstance(x.get("score"), dict) else x.get("score")
                    try:
                        hg, ag = int(float(sc(h))), int(float(sc(a)))
                    except Exception:
                        continue
                    comp = ((e.get("league") or {}).get("slug") or (e.get("season") or {}).get("slug") or "")
                    row = [e["date"][:10], comp, str(h["team"]["id"]), h["team"].get("displayName"), str(a["team"]["id"]), a["team"].get("displayName"), hg, ag]
                    if (row[0], row[2], row[4]) not in seen:
                        seen.add((row[0], row[2], row[4]))
                        data["matches"].append(row)
                if yr < this:
                    data["done"].append(key)
                data.setdefault("level", {})[f"{yr} {t['id']}"] = 1 if lg == "eng.1" else 2
    data["matches"].sort()
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps(data, separators=(",", ":")))
    return data


def ratings(data: dict, dates: list[str]) -> dict:
    """{date: {ESPN id: [name, Elo, league level]}} just before each date."""
    elo: dict = {}
    level: dict = {}
    name: dict = {}
    out = {}
    want = sorted(dates)
    lv_of = data.get("level", {})
    english = {k.split()[1] for k in lv_of}
    for m in data["matches"]:
        if m[2] not in english or m[4] not in english:
            continue
        while want and m[0] >= want[0]:
            out[want.pop(0)] = {k: [name[k], round(v, 1), level.get(k)] for k, v in elo.items()}
        day, lg, hid, hn, aid, an, hg, ag = m
        yr = int(day[:4]) - (1 if int(day[5:7]) < 7 else 0)
        for i, n in ((hid, hn), (aid, an)):
            name[i] = n
            lv = lv_of.get(f"{yr} {i}", 3)
            if i not in elo:
                elo[i] = SEED[lv]
            level[i] = lv
        neutral = "fa" in lg and day[5:7] in ("04", "05")  # FA Cup semi-finals and final at Wembley
        dr = elo[hid] - elo[aid] + (0 if neutral else HOME)
        exp = 1 / (1 + 10 ** (-dr / 400))
        res = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
        gd = abs(hg - ag)
        g = 1 if gd <= 1 else 1.5 if gd == 2 else (11 + gd) / 8
        d = K * g * (res - exp)
        elo[hid] += d
        elo[aid] -= d
    for w in want:
        out[w] = {k: [name[k], round(v, 1), level.get(k)] for k, v in elo.items()}
    return out


def season_start(season: str) -> str:
    return f"{season[:4]}-08-01"


if __name__ == "__main__":
    data = fetch()
    print(f"{len(data['matches'])} matches")
    seasons = sys.argv[1:] or ["2022-23", "2023-24", "2024-25", "2025-26", "2026-27"]
    r = ratings(data, [season_start(s) for s in seasons])
    for s in seasons:
        top = sorted(r[season_start(s)].values(), key=lambda x: -x[1])[:30]
        print(s, ", ".join(f"{n}:{e:.0f}(L{l})" for n, e, l in top))
