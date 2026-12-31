"""Finishing: goals with and without xGOT, assists 0.5 / 0.75 / 1. (Before: team attack from real goals mixed with xG (as clean sheets) against xG alone. (Before: form windows 76/24 vs 38/12.)

python tools/exp_form.py   -> archive/exp/finishing.txt
Each variant runs in its own process (the windows are read when fpl_xpoints is imported). Walk-forward on 2024-25 and
2025-26, refit every 4 gameweeks, xPoints RMSE: all players with a fixture, regulars (45+ min), owned 1%+.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

VARIANTS = {"today (g .5 + xGOT .25, a .5)": {}, "A goals .5, no xGOT": {"FPL_GOAL_BLEND": "g50_xg50"},
            "B goals .75, no xGOT": {"FPL_GOAL_BLEND": "g75"}, "C goals only": {"FPL_GOAL_BLEND": "goals_only"},
            "assists .75": {"FPL_AST_FIN_W": "0.75"}, "assists 1.0": {"FPL_AST_FIN_W": "1.0"}}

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
    # goals and assists on the minutes he really played (minutes guess out): log loss of "1+" and the totals
    pl = pred[pred["minutes"] > 0]
    sh = pl["minutes"] / 90
    def ll(lam, hit):
        p_ = np.clip(1 - np.exp(-lam), 1e-5, 1 - 1e-5)
        return float(-(hit * np.log(p_) + (1 - hit) * np.log(1 - p_)).mean())
    lg = (pl["g90_glm"] * pl["tscale"].fillna(1.0) if "tscale" in pl else pl["g90_glm"]).clip(lower=0) * sh
    la = pl["a90"].clip(lower=0) * sh
    out[season]["goal_ll"] = ll(lg, (pl["np_goals"].fillna(0) >= 1).astype(float))
    out[season]["assist_ll"] = ll(la, (pl["assists"].fillna(0) >= 1).astype(float))
    out[season]["goals_pred_real"] = [round(float(lg.sum()), 1), int(pl["np_goals"].fillna(0).sum())]
    out[season]["assists_pred_real"] = [round(float(la.sum()), 1), int(pl["assists"].fillna(0).sum())]
    nc = next((c for c in ("web_name", "name", "player_name") if c in pred.columns), None)
    if nc:
        w = pred[pred[nc].astype(str).str.contains("Wirtz|Morgan Rogers|Haaland|Mohamed Salah|Cole Palmer", regex=True)]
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
            lines.append(f"{name:30} {s}: all {v['all']:.4f}  regulars {v['regulars']:.4f}  owned 1%+ {v['owned 1%+']:.4f}  (n {v['n']})  "
                         f"goal LL {v.get('goal_ll', float('nan')):.5f}  assist LL {v.get('assist_ll', float('nan')):.5f}  "
                         f"goals pred/real {v.get('goals_pred_real')}  assists pred/real {v.get('assists_pred_real')}  mean xPts {v.get('named')}")
        print(lines[-2:], flush=True)
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    Path("archive/exp/finishing.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
