"""Draft (user's idea, 31 Dec 2026): each player's expected goals conceded per 90 (FPL's xGC, while he is on the pitch)
from the same chain as npxG: his latest 76 gameweeks (half-life 24, old-club matches 10 minutes), then his club's
latest 38 matches at 10 minutes each, then 38 league-average matches at 10 minutes each.
python tools/exp_xgc.py ARS -> archive/exp/xgc_<team>.json
"""
import csv
import io
import json
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

TEAM = sys.argv[1] if len(sys.argv) > 1 else "ARS"
UA = {"User-Agent": "FPL-xPoints research"}
HL, HIST, CLUB, LEAGUE, MIN = 24.0, 76, 38, 38, 10.0
OLD_W = 10 / 90
d = 0.5 ** (1 / HL)


def get(url):
    for _ in range(3):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60).read().decode()
        except Exception:
            time.sleep(2)
    raise RuntimeError(url)


boot = json.loads(get("https://fantasy.premierleague.com/api/bootstrap-static/"))
tshort = {t["id"]: t["short_name"] for t in boot["teams"]}
els = [e for e in boot["elements"] if tshort[e["team"]] == TEAM and e["minutes"] > 0]
pos = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}

# past seasons (vaastav merged gameweeks): per player per gameweek (team, minutes, xGC); and every team's xGC per match
past = defaultdict(list)          # code-less: by name -> [(season, gw, team, minutes, xgc)]
team_match = defaultdict(list)    # team -> [(season, gw, fixture, team xGC)] (from a 90-minute player of that team)
league = []                       # every team-match xGC
for season in ("2024-25", "2025-26"):
    txt = get(f"https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data/{season}/gws/merged_gw.csv")
    seen = {}
    for r in csv.DictReader(io.StringIO(txt)):
        try:
            gw, mins, x = int(r["GW"] if "GW" in r else r["round"]), float(r["minutes"]), float(r["expected_goals_conceded"] or 0)
        except (KeyError, ValueError):
            continue
        past[r["name"]].append((season, gw, r["team"], mins, x))
        if mins >= 90:
            seen[(r["team"], r["fixture"])] = (season, gw, x)
    for (t, fx), (s, gw, x) in seen.items():
        team_match[t].append((s, gw, x))
        league.append(x)

# this season: each player's history (element-summary)
cur = {}
for e in els:
    h = json.loads(get(f"https://fantasy.premierleague.com/api/element-summary/{e['id']}/"))["history"]
    cur[e["id"]] = [(r["round"], r["minutes"], float(r.get("expected_goals_conceded") or 0)) for r in h]
    time.sleep(0.3)
# this season's club matches (from players who played 90)
club_cur = {}
for rows in cur.values():
    for gw, m, x in rows:
        if m >= 90:
            club_cur.setdefault(gw, x)
names = {"ARS": "Arsenal"}
club_past = sorted(team_match.get(names.get(TEAM, TEAM), []), key=lambda z: (z[0], z[1]))
club_seq = [x for _, _, x in club_past] + [club_cur[g] for g in sorted(club_cur)]
lg_avg = sum(league) / len(league) if league else 1.3

out = []
for e in els:
    full = f"{e['first_name']} {e['second_name']}"
    rows = [(s, gw, t, m, x) for s, gw, t, m, x in past.get(full, [])]
    seq = [(t != names.get(TEAM, TEAM), m / 90, x) for s, gw, t, m, x in sorted(rows, key=lambda z: (z[0], z[1]))]
    seq += [(False, m / 90, x) for gw, m, x in sorted(cur[e["id"]])]
    old_n = sum(1 for o, n, _ in seq if o and n > 0)
    seq = [r for r in seq if not r[0]]  # xGC: matches for another club left out altogether (user, 31 Dec 2026)
    seq = seq[-HIST:][::-1]   # newest first
    n90 = xg = n_own = x_own = 0.0
    for age, (old, n, x) in enumerate(seq):
        w = d ** age * (OLD_W if old else 1.0)
        n90 += w * n
        xg += w * x
    n_own, x_own = n90, xg
    mm = len(seq)
    for q, x in enumerate(club_seq[::-1][:CLUB]):
        w = d ** (mm + q)
        n90 += w * MIN / 90
        xg += w * x * MIN / 90
    cq = min(CLUB, len(club_seq))
    n_noleague, x_noleague = n90, xg
    for j in range(LEAGUE):
        w = d ** (mm + cq + j)
        n90 += w * MIN / 90
        xg += w * lg_avg * MIN / 90
    mins_now = sum(m for _, m, _ in cur[e["id"]])
    xgc_now = sum(x for _, _, x in cur[e["id"]])
    out.append({"name": e["web_name"], "pos": pos[e["element_type"]], "mins": mins_now,
                "season_xgc90": round(xgc_now / mins_now * 90, 3) if mins_now else None,
                "own_n90": round(n_own, 1), "own_xgc90": round(x_own / n_own, 3) if n_own else None,
                "chain_xgc90": round(xg / n90, 3), "chain_noleague_xgc90": round(x_noleague / n_noleague, 3), "old_matches": old_n})
ts = club_seq[-HIST:][::-1]
tw = [d ** i for i in range(len(ts))]
team76 = sum(w * x for w, x in zip(tw, ts)) / sum(tw) if ts else None
res = {"team": TEAM, "team_xgc_76_24": round(team76, 3), "team_matches": len(ts), "team_seq_newest_first": [round(x, 2) for x in ts[:20]], "club_xgc90_season": round(sum(club_cur.values()) / max(1, len(club_cur)), 3),
       "club_matches_in_chain": cq, "league_avg": round(lg_avg, 3), "players": sorted(out, key=lambda r: (-(r["mins"] or 0)))}
Path("archive/exp").mkdir(parents=True, exist_ok=True)
Path(f"archive/exp/xgc_{TEAM}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
print(json.dumps(res, ensure_ascii=False)[:3000])
