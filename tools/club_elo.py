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
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "archive" / "elo" / "matches.json"
SITE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
LEAGUES = {"eng.1": 1, "eng.2": 2, "eng.3": 3, "eng.fa": 0, "eng.league_cup": 0}
FROM = dt.date(2018, 7, 1)
K, HOME = 20.0, 60.0
SEED = {1: 1600.0, 2: 1450.0, 3: 1350.0, 0: 1300.0}


def _get(url: str) -> dict:
    for _ in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            return json.loads(urllib.request.urlopen(req, timeout=60).read())
        except Exception as e:
            err = e
    raise err


def fetch(store: Path = STORE) -> dict:
    """{"months": {"eng.1 2024-08": done}, "matches": [[date, league, home id, home name, away id, away name, hg, ag]]}"""
    data = json.loads(store.read_text()) if store.exists() else {"months": {}, "matches": []}
    seen = {(m[0], m[2], m[4]) for m in data["matches"]}
    today = dt.date.today()
    for lg in LEAGUES:
        d = FROM
        while d <= today:
            key = f"{lg} {d:%Y-%m}"
            end = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
            done = data["months"].get(key)
            if not done or end >= today - dt.timedelta(days=3):  # a month is read again until it is over
                try:
                    ev = _get(f"{SITE}/{lg}/scoreboard?dates={d:%Y%m%d}-{end:%Y%m%d}&limit=900").get("events") or []
                except Exception as e:
                    print(f"{key}: not read ({e})")
                    ev = None
                if ev is not None:
                    for e in ev:
                        c = (e.get("competitions") or [{}])[0]
                        if not (c.get("status", {}).get("type", {}).get("completed")):
                            continue
                        side = {x.get("homeAway"): x for x in c.get("competitors", [])}
                        h, a = side.get("home"), side.get("away")
                        if not h or not a:
                            continue
                        try:
                            hg, ag = int(h["score"]), int(a["score"])
                        except Exception:
                            continue
                        row = [e["date"][:10], lg, h["team"]["id"], h["team"].get("displayName"), a["team"]["id"], a["team"].get("displayName"), hg, ag]
                        if (row[0], row[2], row[4]) not in seen:
                            seen.add((row[0], row[2], row[4]))
                            data["matches"].append(row)
                    data["months"][key] = end < today
            d = end + dt.timedelta(days=1)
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
    for m in data["matches"]:
        while want and m[0] >= want[0]:
            out[want.pop(0)] = {k: [name[k], round(v, 1), level.get(k)] for k, v in elo.items()}
        day, lg, hid, hn, aid, an, hg, ag = m
        lv = LEAGUES[lg]
        for i, n in ((hid, hn), (aid, an)):
            name[i] = n
            if i not in elo:
                elo[i] = SEED[lv]
            if lv:
                level[i] = lv
        neutral = lg == "eng.fa" and day[5:7] in ("04", "05")  # FA Cup semi-finals and final at Wembley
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
