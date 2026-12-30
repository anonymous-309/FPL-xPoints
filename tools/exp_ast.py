"""Experiment: real assists modelled like goals (blend_a50, team attack, opponent defence, home) against today's model.

python tools/exp_ast.py   -> archive/exp/ast_like_goals.txt
Tested on 2025-26 (the first season whose training rows have real assists), refit every 4 gameweeks as the backtest does.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fpl_xpoints as fx  # noqa: E402


def log_loss(p, y):
    p = np.clip(p, 1e-5, 1 - 1e-5)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def scores(pred):
    played = pred[pred["minutes"] > 0]
    share = played["minutes"] / 90
    lam = played["a90"].clip(lower=0) * share
    y = played["assists"].fillna(0)
    hit = (y >= 1).astype(float)
    dev = 2 * (np.where(y > 0, y * np.log(np.maximum(y, 1e-9) / lam.clip(lower=1e-9)), 0) - (y - lam)).mean()
    out = {"assist_logloss_1+": log_loss(1 - np.exp(-lam), hit), "assist_deviance": float(dev),
           "pred_assists": float(lam.sum()), "real_assists": float(y.sum())}
    if "real_a" in played and "real90" in played:
        ok = played["real_a"].notna()
        lr = played.loc[ok, "real90"].clip(lower=0) * share[ok]
        out["real_assist_logloss_1+"] = log_loss(1 - np.exp(-lr), (played.loc[ok, "real_a"] >= 1).astype(float))
    gw = pred.groupby(["GW", "pid"], as_index=False).agg(total_points=("total_points", "sum"), xpts=("xpts", "sum"), min_long=("min_long", "last"))
    err = gw["total_points"] - gw["xpts"]
    out["RMSE_all"] = float(np.sqrt((err ** 2).mean()))
    reg = gw["min_long"] >= 45
    out["RMSE_regulars"] = float(np.sqrt((err[reg] ** 2).mean()))
    return out


def main():
    seasons = fx.HIST_SEASONS
    feat = fx.build_features(fx.load_history(Path("fpl_data"), seasons))
    base_feats = list(fx.REAL_FEATS)
    rows = []
    for name, feats in (("today", base_feats), ("like goals", ["blend_a50", "l_team_att", "l_opp_def", "was_home"])):
        fx.REAL_FEATS = feats
        pred = fx.walk_forward(feat, seasons[-1], 4)
        r = {"model": name, **scores(pred)}
        m = fx.XPointsModel().fit(feat[feat["season"] != seasons[-1]])
        if getattr(m, "rate_real", None) is not None:
            sc, glm = m.rate_real.steps[0][1], m.rate_real.steps[-1][1]
            r["weights"] = ", ".join(f"{f} {c:.3f}" for f, c in zip(feats + fx.PDUM, glm.coef_ / sc.scale_))
        rows.append(r)
        print(r, flush=True)
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    txt = f"Real assists like goals, test season {seasons[-1]}\n" + pd.DataFrame(rows).to_string(index=False) + "\n"
    Path("archive/exp/ast_like_goals.txt").write_text(txt)
    print(txt)


if __name__ == "__main__":
    main()
