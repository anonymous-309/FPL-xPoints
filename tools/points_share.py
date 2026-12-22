"""Where a season's points came from, for every player in 1% or more of all FPL teams in the season's last gameweek
(his whole season counted), split into the same parts as the Chance 90min page: play under 60 / 60+, non-penalty and
penalty goals, missed penalties, real and fantasy assists, clean sheets, goals conceded, saves, penalty saves, DefCon,
bonus, yellow and red cards, own goals. Prints the result as a JSON line (site/points_share.json)."""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fpl_xpoints as F

SEASON = sys.argv[1] if len(sys.argv) > 1 else "2025-26"
GOAL = {"GK": 10, "DEF": 6, "MID": 5, "FWD": 4}
CS = {"GK": 4, "DEF": 4, "MID": 1, "FWD": 0}
s = F.load_history(Path("fpl_data"), [SEASON])
s = s[s["season"] == SEASON].copy()
s["position"] = s["position"].replace({"GKP": "GK"})
own = pd.to_numeric(s.get("sel_pct"), errors="coerce")
last = int(s["GW"].max())  # the group: every player in 1% or more of all FPL teams in the season's last gameweek, his whole season counted
keep = set(s.loc[(s["GW"] == last) & (own >= F.OWNED_MIN), "element"])
s = s[s["element"].isin(keep)].copy()
n = lambda c: pd.to_numeric(s[c], errors="coerce").fillna(0) if c in s else pd.Series(0.0, index=s.index)
mins, pos = n("minutes"), s["position"]
goals, pens = n("goals_scored"), np.minimum(n("core_pen_scored").round(), n("goals_scored"))
ra = pd.to_numeric(F.real_assists(s), errors="coerce").reindex(s.index)
ra = np.minimum(ra.fillna(n("assists")), n("assists"))
part = pd.DataFrame(index=s.index)
part["Play under 60"] = np.where((mins > 0) & (mins < 60), 1, 0)
part["Play 60+"] = np.where(mins >= 60, 2, 0)
part["NP goals"] = (goals - pens) * pos.map(GOAL).fillna(0)
part["Pen goals"] = pens * pos.map(GOAL).fillna(0)
part["Pen misses"] = -2 * n("penalties_missed")
part["Real assists"] = 3 * ra
part["Fantasy assists"] = 3 * (n("assists") - ra)
part["Clean sheets"] = np.where(mins >= 60, n("clean_sheets"), 0) * pos.map(CS).fillna(0)
part["Goals conceded"] = np.where(pos.isin(["GK", "DEF"]), -(n("goals_conceded") // 2), 0)
part["Saves"] = np.where(pos == "GK", n("saves") // 3, 0)
part["Pen saves"] = 5 * n("penalties_saved")
thr = np.where(pos == "DEF", 10, 12)
part["DefCon"] = np.where((pos != "GK") & (n("defensive_contribution") >= thr), 2, 0)
part["Bonus"] = n("bonus")
part["Yellow cards"] = -n("yellow_cards")
part["Red cards"] = -3 * n("red_cards")
part["Own goals"] = -2 * n("own_goals")
cats = list(part.columns)
part["Other"] = n("total_points") - part[cats].sum(axis=1)
cats.append("Other")
part["Total"] = n("total_points")
part["pid"], part["name"], part["team"], part["pos"] = s["element"], s["name"], s["team"], pos
out = {"season": SEASON, "group": f"owned {F.OWNED_MIN:.0%}+ in GW{last}", "lastGw": last, "categories": cats, "positions": {}}
for p in ["GK", "DEF", "MID", "FWD"]:
    g = part[part["pos"] == p]
    if g.empty:
        continue
    sums = {c: float(g[c].sum()) for c in cats}
    T = float(g["Total"].sum())
    tot = g.groupby("pid").agg({**{c: "sum" for c in cats + ["Total"]}, "name": "last", "team": "last"}).sort_values("Total", ascending=False)
    out["positions"][p] = {
        "players": [{"name": r["name"], "team": r["team"], "total": int(r["Total"]), **{c: int(r[c]) for c in cats}} for _, r in tot.iterrows()],
        "total": T, "perPlayer": T / len(tot), "share": {c: (sums[c] / T if T else 0.0) for c in cats}, "sum": sums}
    print(f"POS {p} ({len(tot)} players, {T / len(tot):.0f} pts each): " + ", ".join(f"{c} {sums[c] / T:.1%}" for c in cats))
print("JSON " + json.dumps(out, ensure_ascii=False))
