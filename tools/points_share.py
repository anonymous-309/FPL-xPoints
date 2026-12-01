"""Where last season's points came from, for the core group (best 15 GK, 35 DEF, 35 MID, 15 FWD by total points):
appearance (minus cards and own goals), goals (minus missed penalties), assists, clean sheets (minus goals conceded),
DefCon, saves (with penalty saves), bonus, and whatever is left. Writes site/points_share.json."""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fpl_xpoints as F

SEASON = sys.argv[1] if len(sys.argv) > 1 else "2025-26"
CORE = {"GK": 15, "DEF": 35, "MID": 35, "FWD": 15}
GOAL = {"GK": 10, "DEF": 6, "MID": 5, "FWD": 4}
s = F.load_season(Path("fpl_data"), SEASON)
s["position"] = s["position"].replace({"GKP": "GK"})
n = lambda c: pd.to_numeric(s[c], errors="coerce").fillna(0) if c in s else pd.Series(0.0, index=s.index)
mins, pos = n("minutes"), s["position"]
part = pd.DataFrame(index=s.index)
part["Appearance"] = np.where(mins >= 60, 2, np.where(mins > 0, 1, 0)) - n("yellow_cards") - 3 * n("red_cards") - 2 * n("own_goals")
part["Goals"] = n("goals_scored") * pos.map(GOAL).fillna(0) - 2 * n("penalties_missed")
part["Assists"] = 3 * n("assists")
part["Clean sheets"] = np.where(pos.isin(["GK", "DEF"]), 4 * n("clean_sheets") - (n("goals_conceded") // 2), np.where(pos == "MID", n("clean_sheets"), 0))
thr = np.where(pos == "DEF", 10, 12)
part["DefCon"] = np.where((pos != "GK") & (n("defensive_contribution") >= thr), 2, 0)
part["Saves"] = np.where(pos == "GK", n("saves") // 3 + 5 * n("penalties_saved"), 0)
part["Bonus"] = n("bonus")
part["Other"] = n("total_points") - part.sum(axis=1)
part["Total"] = n("total_points")
part["pid"], part["name"], part["team"], part["pos"] = s["element"], s["name"], s["team"], pos
tot = part.groupby("pid").agg({**{c: "sum" for c in part.columns if c not in ("pid", "name", "team", "pos")}, "name": "last", "team": "last", "pos": "last"})
cats = ["Appearance", "Goals", "Assists", "Clean sheets", "DefCon", "Saves", "Bonus", "Other"]
out = {"season": SEASON, "core": CORE, "categories": cats, "positions": {}}
for p, k in CORE.items():
    g = tot[tot["pos"] == p].sort_values("Total", ascending=False).head(k)
    sums = {c: float(g[c].sum()) for c in cats}
    T = float(g["Total"].sum())
    out["positions"][p] = {
        "players": [{"name": r["name"], "team": r["team"], "total": int(r["Total"]), **{c: int(r[c]) for c in cats}} for _, r in g.iterrows()],
        "total": T, "perPlayer": T / len(g), "share": {c: sums[c] / T for c in cats}, "sum": sums}
    print(f"POS {p} ({len(g)} players, {T:.0f} pts, {T / len(g):.0f} each): " + ", ".join(f"{c} {sums[c] / T:.1%}" for c in cats))
print("OTHER check (should be ~0): " + ", ".join(f"{p} {out['positions'][p]['sum']['Other']:.0f}" for p in CORE))
print("JSON " + json.dumps(out, ensure_ascii=False))
