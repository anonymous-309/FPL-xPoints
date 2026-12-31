"""Team attack from real goals mixed with xG (as clean sheets) against xG alone. (Before: form windows 76/24 vs 38/12.)

python tools/exp_form.py   -> archive/exp/team_goals.txt
Each variant runs in its own process (the windows are read when fpl_xpoints is imported). Walk-forward on 2024-25 and
2025-26, refit every 4 gameweeks, xPoints RMSE: all players with a fixture, regulars (45+ min), owned 1%+.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

VARIANTS = {"xG (today)": {}, "att goals 0.5": {"FPL_ATT_GOAL_W": "0.5"}, "att goals 0.7": {"FPL_ATT_GOAL_W": "0.7"},
            "att+opp goals 0.5": {"FPL_ATT_GOAL_W": "0.5", "FPL_OPPDEF_GOAL_W": "0.5"}, "att+opp goals 0.7": {"FPL_ATT_GOAL_W": "0.7", "FPL_OPPDEF_GOAL_W": "0.7"}}

CHILD = r'''
import json, sys, numpy as np
from pathlib import Path
sys.path.insert(0, ".")
import fpl_xpoints as fx
feat = fx.build_features(fx.load_history(Path("fpl_data"), fx.HIST_SEASONS))
out = {}
for season in ("2024-25", "2025-26"):
    pred = fx.walk_forward(feat, season, 4)
    gw = pred.groupby(["GW", "pid"], as_index=False).agg(tp=("total_points", "sum"), xp=("xpts", "sum"), ml=("min_long", "last"), sel=("sel_pct", "last"))
    e = gw["tp"] - gw["xp"]
    r = lambda m: float(np.sqrt((e[m] ** 2).mean()))
    out[season] = {"all": r(e == e), "regulars": r(gw["ml"] >= 45), "owned 1%+": r(gw["sel"].fillna(0) >= 0.01), "n": int(len(gw))}
    nc = next((c for c in ("web_name", "name", "player_name") if c in pred.columns), None)
    if nc:
        w = pred[pred[nc].astype(str).isin(["Wirtz", "Rogers", "Haaland", "M.Salah", "Palmer"])]
        out[season]["named"] = {k: round(float(v), 2) for k, v in w.groupby(nc)["xpts"].mean().items()}
print("RESULT " + json.dumps(out))
'''


def main():
    lines = ["xPoints RMSE, walk-forward (refit every 4 GWs)"]
    for name, env in VARIANTS.items():
        r = subprocess.run([sys.executable, "-c", CHILD], env={**os.environ, "PYTHONWARNINGS": "ignore", **env}, capture_output=True, text=True)
        res = next((json.loads(l[7:]) for l in r.stdout.splitlines() if l.startswith("RESULT ")), None)
        if res is None:
            lines.append(f"{name}: failed\n{r.stdout[-1500:]}\n{r.stderr[-2500:]}")
            continue
        for s, v in res.items():
            lines.append(f"{name:18} {s}: all {v['all']:.4f}  regulars {v['regulars']:.4f}  owned 1%+ {v['owned 1%+']:.4f}  (n {v['n']})")
        print(lines[-2:], flush=True)
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    Path("archive/exp/team_goals.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
