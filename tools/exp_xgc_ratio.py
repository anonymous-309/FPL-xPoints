"""Draft (user, 1 Jan 2027): line-up adjustment for the opponent's defence in the goals/assists model.
  new opponent defence = old opponent defence x (R_next / R_avg)^beta
  r_i    = player's xGC per 90 on the chain (own matches at his current club, latest 76, half-life 24; then the club's
           latest 38 matches at 10 minutes; then 38 league-average matches at 10 minutes)
  R_next = sum(r_i x xMin 0B next GW) / sum(xMin 0B)       (the line-up expected next)
  R_avg  = sum(r_i x minutes_i) / sum(minutes_i), minutes_i = his minutes for the club in the club's latest 76 matches,
           each match weighted 0.5^(age/24)              (the average line-up behind the team rating)
python tools/exp_xgc_ratio.py -> archive/exp/xgc_ratio.json
"""
import csv
import math
import io
import json
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

UA = {"User-Agent": "FPL-xPoints research"}
HL, HIST, CLUB, LEAGUE, MIN = 24.0, 76, 38, 38, 10.0
d = 0.5 ** (1 / HL)
GOAL_W = 0.3   # user, 2 Jan 2027: 30% goals conceded, 70% xGC (log scale), as the team ratings
ALIAS = {"Ipswich": "Ipswich Town", "Coventry": "Coventry City", "Hull": "Hull City"}


def get(url):
    for _ in range(4):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60).read().decode()
        except Exception:
            time.sleep(3)
    raise RuntimeError(url)


boot = json.loads(get("https://fantasy.premierleague.com/api/bootstrap-static/"))
tname = {t["id"]: t["name"] for t in boot["teams"]}
tshort = {t["id"]: t["short_name"] for t in boot["teams"]}
pos = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}

x0b = json.load(open("xmin_0b.json"))
gw_next = min(int(g) for g in x0b["gws"])
xnext = x0b["gws"][str(gw_next)]

# past seasons: rows per player name and the club's matches (season, fixture) in order, with the club's xGC
past = defaultdict(list)                 # name -> [(key, team, minutes, xgc)]
club_rows = defaultdict(dict)            # team name -> {key: xgc}  key = (season, gw, fixture)
league = []
for season in ("2024-25", "2025-26"):
    txt = get(f"https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data/{season}/gws/merged_gw.csv")
    for r in csv.DictReader(io.StringIO(txt)):
        try:
            gw = int(r["GW"] if "GW" in r else r["round"])
            mins, x, fx = float(r["minutes"]), float(r["expected_goals_conceded"] or 0), int(r["fixture"])
            gc = float(r.get("goals_conceded") or 0)
        except (KeyError, ValueError):
            continue
        key = (season, gw, fx)
        r["team"] = ALIAS.get(r["team"], r["team"])
        past[r["name"]].append((key, r["team"], mins, (x, gc)))
        cr = club_rows[r["team"]]
        if key not in cr:
            cr[key] = None
        if mins >= 90:
            cr[key] = (x, gc)

# this season: every player with a history row
cur = {}
for e in boot["elements"]:
    if e["minutes"] <= 0 and str(e["code"]) and f"c{e['code']}" not in xnext:
        continue
    h = json.loads(get(f"https://fantasy.premierleague.com/api/element-summary/{e['id']}/"))["history"]
    cur[e["id"]] = [(("2026-27", r["round"], r["fixture"]), r["minutes"], (float(r.get("expected_goals_conceded") or 0), float(r.get("goals_conceded") or 0))) for r in h]
    for key, m, x in cur[e["id"]]:
        cr = club_rows[tname[e["team"]]]
        if key not in cr:
            cr[key] = None
        if m >= 90:
            cr[key] = x
    time.sleep(0.15)
league = [x for cr in club_rows.values() for x in cr.values() if x is not None]   # every team-match once
lg_avg = sum(x for x, _ in league) / len(league)
lg_avg_g = sum(g for _, g in league) / len(league)

teams_out = {}
old = {}
try:
    old = json.load(open("archive/exp/team_steps_live.json"))["teams"]
except Exception:
    pass
for tid, tn in tname.items():
    cr = club_rows.get(tn, {})
    if not any(k[0] == "2025-26" for k in cr):   # promoted: this season's matches only (user, 2 Jan 2027)
        cr = {k: v for k, v in cr.items() if k[0] == "2026-27"}
    keys = sorted(k for k, v in cr.items() if v is not None)
    club_seq = [cr[k] for k in keys]
    age_of = {k: i for i, k in enumerate(keys[::-1][:HIST])}      # club match -> age (0 = newest)
    rows = []
    num_next = den_next = num_avg = den_avg = 0.0
    for e in boot["elements"]:
        if e["team"] != tid or e["id"] not in cur:
            continue
        full = f"{e['first_name']} {e['second_name']}"
        seq = [(k, m, x) for k, t, m, x in past.get(full, []) if t == tn] + cur[e["id"]]
        seq = sorted([s for s in seq if s[1] > 0 or True], key=lambda z: z[0])
        seq = [s for s in seq if s[0] in cr]            # own matches for this club only (old clubs left out)
        own = seq[-HIST:][::-1]
        def chain(i, lg, pad_min):
            n90 = tot = 0.0
            for a, (k, m, xx) in enumerate(own):
                w = d ** a
                n90 += w * m / 90
                tot += w * xx[i]
            mm = len(own)
            cq = min(CLUB, len(club_seq))
            for q, xx in enumerate(club_seq[::-1][:CLUB]):
                w = d ** (mm + q)
                n90 += w * pad_min / 90
                tot += w * xx[i] * pad_min / 90
            for j in range(LEAGUE):
                w = d ** (mm + cq + j)
                n90 += w * pad_min / 90
                tot += w * lg * pad_min / 90
            return tot / n90
        r_x = chain(0, lg_avg, MIN)
        r_g = chain(1, lg_avg_g, 2 * MIN)      # real goals padded twice as much (as the team ratings: 8 matches, xG 4)
        r = math.exp(GOAL_W * math.log(max(r_g, 1e-6)) + (1 - GOAL_W) * math.log(r_x))
        # minutes in the team window
        wm = sum(d ** age_of[k] * m for k, m, x in seq if k in age_of)
        xm = float(xnext.get(f"c{e['code']}", 0) or 0)
        num_next += r * xm
        den_next += xm
        num_avg += r * wm
        den_avg += wm
        if xm > 0 or wm > 30:
            rows.append({"name": e["web_name"], "pos": pos[e["element_type"]], "r": round(r, 3), "r_x": round(r_x, 3), "r_g": round(r_g, 3),
                         "xmin_next": round(xm, 1), "avg_min_w": round(wm, 1),
                         "share_next": round(xm / 990, 4)})
    Rn = num_next / den_next if den_next else None
    Ra = num_avg / den_avg if den_avg else None
    o = old.get(tn, {})
    teams_out[tshort[tid]] = {"name": tn, "promoted": not any(k[0] == "2025-26" for k in club_rows.get(tn, {})), "R_next": Rn and round(Rn, 4), "R_avg": Ra and round(Ra, 4),
                              "ratio": Rn and Ra and round(Rn / Ra, 4), "xmin_total": round(den_next, 1),
                              "avg_min_total_w": round(den_avg, 1), "old_def": o.get("def"),
                              "players": sorted(rows, key=lambda z: -(z["xmin_next"] * 1000 + z["avg_min_w"]))}
res = {"gw": gw_next, "made": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()), "league_avg": round(lg_avg, 3), "league_avg_goals": round(lg_avg_g, 3), "teams": teams_out}
Path("archive/exp").mkdir(parents=True, exist_ok=True)
Path("archive/exp/xgc_ratio.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
for k, v in sorted(teams_out.items(), key=lambda z: -(z[1]["ratio"] or 0)):
    print(k, v["R_next"], v["R_avg"], v["ratio"], v["old_def"])
