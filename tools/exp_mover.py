"""Players who changed club: matches at the old club weighted less (FPL_MOVER_W) and / or their goals, assists, npxG and
xA moved by new club attack / old club attack (FPL_MOVER_ATT). python tools/exp_mover.py -> archive/exp/mover.txt

Walk-forward on 2024-25 and 2025-26, refit every 4 GWs. xPoints RMSE for all / regulars / owned 1%+, and for two groups:
movers (30%+ of his record, by 90s, at another club) and players of promoted clubs (club not in the league the season
before). For each group: mean xPts - real points, and goals and assists predicted on the minutes really played vs real.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

# first run (archive/exp/mover.txt): today, old club x0.5, attack ratio ^0.5 and ^1, x0.5 + ratio ^1
# second run (mover_30.txt): old club x1/3. Third (finish_pad.txt): finishing padded with 15 (today) vs 10 xG, goals and Real assists
# 2 Jan 2027 (user): the opponent's defence in goals/assists/bonus from 30% real goals, 35% xG, 35% npxG (FPL_OPPDEF_GOAL_W 0.3),
# and clean sheets as the site works them out: the other side's goals per 90 x expected minutes (min_long, scaled to 990)
VARIANTS = {"today (opp defence xG only)": {}, "opp defence 30% real goals": {"FPL_OPPDEF_GOAL_W": "0.3"}}
OUT = "archive/exp/oppdef_goals30.txt"

CHILD = r'''
import json, sys, numpy as np
from pathlib import Path
sys.path.insert(0, ".")
import fpl_xpoints as fx
feat = fx.build_features(fx.load_history(Path("fpl_data"), fx.HIST_SEASONS))
seasons = sorted(feat["season"].unique())
teams_in = {s: set(feat.loc[feat["season"] == s, "team"].astype(str)) for s in seasons}
out = {}
for season in ("2024-25", "2025-26"):
    pred = fx.walk_forward(feat, season, 4)
    prev = seasons[seasons.index(season) - 1]
    pred = pred.assign(promoted=~pred["team"].astype(str).isin(teams_in[prev]), mover=pred["mv_share"].fillna(0) >= 0.3)
    gw = pred.groupby(["GW", "pid"], as_index=False).agg(tp=("total_points", "sum"), xp=("xpts", "sum"), ml=("min_long", "last"),
                                                       sel=("sel_pct", "last"), mover=("mover", "last"), promoted=("promoted", "last"))
    e = gw["tp"] - gw["xp"]
    r = lambda m: float(np.sqrt((e[m] ** 2).mean()))
    o = {"all": r(e == e), "regulars": r(gw["ml"] >= 45), "owned": r(gw["sel"].fillna(0) >= 0.01), "n": int(len(gw))}
    pl = pred[pred["minutes"] > 0]
    sh = pl["minutes"] / 90
    lg = (pl["g90_glm"] * pl["tscale"].fillna(1.0) if "tscale" in pl else pl["g90_glm"]).clip(lower=0) * sh
    la = pl["a90"].clip(lower=0) * sh
    def ll(lam, hit):
        p_ = np.clip(1 - np.exp(-lam), 1e-5, 1 - 1e-5)
        return float(-(hit * np.log(p_) + (1 - hit) * np.log(1 - p_)).mean())
    o["goal_ll"] = ll(lg, (pl["np_goals"].fillna(0) >= 1).astype(float))
    o["assist_ll"] = ll(la, (pl["assists"].fillna(0) >= 1).astype(float))
    for grp in ("mover", "promoted"):
        m = gw[grp].astype(bool) & (gw["ml"] >= 45)
        mp = pl[grp].astype(bool)
        o[grp] = {"n": int(m.sum()), "players": int(gw.loc[m, "pid"].nunique()), "rmse_reg": r(m), "bias_reg": round(float(-e[m].mean()), 3),
                  "goals": [round(float(lg[mp].sum()), 1), int(pl.loc[mp, "np_goals"].fillna(0).sum())],
                  "assists": [round(float(la[mp].sum()), 1), int(pl.loc[mp, "assists"].fillna(0).sum())],
                  "goal_ll": ll(lg[mp], (pl.loc[mp, "np_goals"].fillna(0) >= 1).astype(float))}
    if {"xgc_def_own", "team_def", "conc90", "ga", "fixture"} <= set(pred.columns):
        tm = pred.groupby(["fixture", "team"], as_index=False).agg(c=("conc90", "first"), ga=("ga", "first"), td=("team_def", "first"), xo=("xgc_def_own", "first"))
        tm = tm[tm["ga"].notna() & tm["c"].notna()]
        cs = {}
        for wq in (0.0, 0.25, 0.5, 0.75, 1.0):
            ok = tm["xo"].notna() & (tm["xo"] > 0) & (tm["td"] > 0)
            lam = tm["c"].to_numpy(float).copy()
            lam[ok.to_numpy()] = (tm.loc[ok, "c"] * np.exp(wq * (np.log(tm.loc[ok, "xo"]) - np.log(tm.loc[ok, "td"])))).to_numpy()
            pcs = np.clip(np.exp(-lam), 1e-5, 1 - 1e-5); y = (tm["ga"] == 0).to_numpy(float)
            cs[f"{wq:.2f}"] = {"n": int(len(tm)), "cs_rmse": float(np.sqrt(((pcs - y) ** 2).mean())),
                               "cs_ll": float(-(y * np.log(pcs) + (1 - y) * np.log(1 - pcs)).mean()),
                               "ga_rmse": float(np.sqrt(((lam - tm["ga"]) ** 2).mean()))}
        o["cs"] = cs
    # clean sheets from the other side's players (as the site does with xMin 0B): sum of goals/90 x minutes, minutes scaled to 990
    if {"fixture", "team", "g90", "min_long", "ga", "conc90"} <= set(pred.columns):
        q = pred[["fixture", "team", "g90", "min_long", "ga", "conc90"]].copy()
        q["ml"] = q["min_long"].fillna(0).clip(lower=0)
        q["gm"] = q["g90"].fillna(0).clip(lower=0) * q["ml"]
        sd = q.groupby(["fixture", "team"], as_index=False).agg(gm=("gm", "sum"), ml=("ml", "sum"), ga=("ga", "first"), c=("conc90", "first"))
        sd["att"] = sd["gm"] * 990 / sd["ml"].replace(0, np.nan) / 90
        other = sd[["fixture", "team", "att"]].rename(columns={"team": "opp_t", "att": "opp_att_sum"})
        mm = sd.merge(other, on="fixture")
        mm = mm[(mm["team"] != mm["opp_t"]) & mm["ga"].notna() & mm["opp_att_sum"].notna()]
        y = (mm["ga"] == 0).to_numpy(float)
        res_ = {}
        for nm_, lam in (("team model", mm["c"].to_numpy(float)), ("players' sum", mm["opp_att_sum"].to_numpy(float))):
            pcs = np.clip(np.exp(-lam), 1e-5, 1 - 1e-5)
            res_[nm_] = {"n": int(len(mm)), "cs_rmse": float(np.sqrt(((pcs - y) ** 2).mean())), "cs_ll": float(-(y * np.log(pcs) + (1 - y) * np.log(1 - pcs)).mean()),
                         "ga_rmse": float(np.sqrt(((lam - mm["ga"]) ** 2).mean())), "mean_lam": float(lam.mean()), "mean_ga": float(mm["ga"].mean())}
        o["cs_sum"] = res_
    out[season] = o
print("RESULT " + json.dumps(out))
'''


def main():
    lines = ["xPoints RMSE, walk-forward (refit every 4 GWs); movers = 30%+ of record at another club; promoted = club not in the league the season before",
             "group lines: regulars (45+ usual min) RMSE, bias = mean xPts - real; goals / assists predicted on real minutes vs real"]
    for name, env in VARIANTS.items():
        r = subprocess.run([sys.executable, "-c", CHILD], env={**os.environ, "PYTHONWARNINGS": "ignore", **env}, capture_output=True, text=True)
        res = next((json.loads(l[7:]) for l in r.stdout.splitlines() if l.startswith("RESULT ")), None)
        lines += [f"  [{name}] " + l for l in r.stdout.splitlines() if l.startswith("xGC defence")][:3]
        if res is None:
            lines.append(f"{name}: failed\n{r.stdout[-1500:]}\n{r.stderr[-2500:]}")
            continue
        for s, v in res.items():
            lines.append(f"{name:20} {s}: all {v['all']:.4f}  regulars {v['regulars']:.4f}  owned {v['owned']:.4f}  goal LL {v['goal_ll']:.5f}  assist LL {v['assist_ll']:.5f}")
            for wq, q in (v.get("cs") or {}).items():
                lines.append(f"    CS own defence {float(wq):.0%} from players' xGC: n {q['n']}  CS RMSE {q['cs_rmse']:.4f}  CS log loss {q['cs_ll']:.4f}  goals conceded RMSE {q['ga_rmse']:.4f}")
            for k_, q in (v.get("cs_sum") or {}).items():
                lines.append(f"    clean sheets, {k_:13}: n {q['n']}  CS RMSE {q['cs_rmse']:.4f}  CS log loss {q['cs_ll']:.4f}  goals conceded RMSE {q['ga_rmse']:.4f}  mean conceded {q['mean_lam']:.3f} (real {q['mean_ga']:.3f})")
            for g in ("mover", "promoted"):
                q = v[g]
                lines.append(f"    {g:9} n {q['n']} ({q['players']} players)  RMSE {q['rmse_reg']:.4f}  bias {q['bias_reg']:+.3f}  goals {q['goals']}  assists {q['assists']}  goal LL {q['goal_ll']:.5f}")
        print("\n".join(lines[-6:]), flush=True)
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    Path(OUT).write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
