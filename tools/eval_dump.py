"""Scores a backtest dump (goals_dump.csv: one row per player-match with minutes, a predicted rate per 90 and the
real count) for experiments: log loss of "1+", Brier (squared error of that chance) and RMSE of the count, overall
and by position. Lower is better for all three.

    python tools/eval_dump.py goals_dump.csv TAG SEASON [rate actual] [rate actual] ...
    e.g. python tools/eval_dump.py goals_dump.csv base 2025-26 np_g90 np_goals a90 assists
"""
import sys

import numpy as np
import pandas as pd


def scores(x: pd.DataFrame, rate: str, act: str) -> tuple[float, float, float]:
    mu = x[rate].clip(lower=1e-6) * x["minutes"] / 90
    y = x[act].clip(lower=0).round()
    p = (1 - np.exp(-mu)).clip(1e-6, 1 - 1e-6)
    h = (y >= 1).astype(float)
    ll = -np.mean(h * np.log(p) + (1 - h) * np.log(1 - p))
    brier = np.mean((p - h) ** 2)
    rmse = float(np.sqrt(np.mean((mu - y) ** 2)))
    return float(ll), float(brier), rmse


def main() -> None:
    f, tag, season = sys.argv[1:4]
    pairs = sys.argv[4:] or ["np_g90", "np_goals"]
    d = pd.read_csv(f)
    d = d[d["minutes"] > 0]
    if "season" in d:
        d = d[d["season"] == season]
    for rate, act in zip(pairs[::2], pairs[1::2]):
        if rate not in d or act not in d:
            continue
        groups = [("ALL", d)] + ([(p, d[d.position == p]) for p in ("DEF", "MID", "FWD")] if "position" in d else [])
        out = []
        for g, x in groups:
            ll, br, rm = scores(x, rate, act)
            out.append(f"{g} LL={ll:.5f} Brier={br:.5f} RMSE={rm:.4f}")
        print(f"RESULT {season} {tag:10} {act:9} " + " | ".join(out))


if __name__ == "__main__":
    main()
