"""Last season's model on real minutes: where do non-penalty goals and assists miss? Players owned by 1%+ only.

python tools/exp_split.py   -> archive/exp/split_2025-26.txt
Walk-forward on 2025-26 (refit every 4 gameweeks, as the backtest), each prediction put on the minutes he really played,
so the minutes guess drops out. Groups: share of goals in his predicted goals + assists, position, level, players.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fpl_xpoints as fx  # noqa: E402


def main():
    seasons = fx.HIST_SEASONS
    feat = fx.build_features(fx.load_history(Path("fpl_data"), seasons))
    pred = fx.walk_forward(feat, seasons[-1], 4)
    d = pred[(pred["minutes"] > 0) & (pred["position"] != "GK")].copy()
    d = d[pd.to_numeric(d.get("sel_pct"), errors="coerce").fillna(0) >= 0.01]
    e = (d["eff_min"].where(d["eff_min"] > 0, d["minutes"]) if "eff_min" in d else d["minutes"]) / 90
    ts = d["tscale"].fillna(1.0) if "tscale" in d else 1.0
    d["rg"] = d["g90_glm"] * ts                    # non-penalty goals per 90
    d["ra"] = d["a90"]                             # FPL assists per 90
    d["rr"] = d["real90"] if "real90" in d else np.nan   # Real assists per 90
    d["pg"], d["pa"], d["pr"] = d["rg"] * e, d["ra"] * e, d["rr"] * e
    d["ag"], d["aa"] = d["np_goals"].fillna(0), d["assists"].fillna(0)
    d["ar"] = d["real_a"] if "real_a" in d else np.nan
    d["share"] = d["rg"] / (d["rg"] + d["ra"]).replace(0, np.nan)
    d["inv"] = d["rg"] + d["ra"]
    out = [f"2025-26, model refit every 4 GWs, predictions on real minutes, owned 1%+ (not GK): {len(d)} player-matches",
           f"overall: npG {d.ag.sum():.0f} real / {d.pg.sum():.1f} predicted = {d.ag.sum()/d.pg.sum():.2f}; FPL assists {d.aa.sum():.0f} / {d.pa.sum():.1f} = {d.aa.sum()/d.pa.sum():.2f}"
           + (f"; Real assists {d.ar.sum():.0f} / {d.pr.sum():.1f} = {d.ar.sum()/d.pr.sum():.2f}" if d["pr"].notna().any() else "")]

    def table(title, key, groups):
        rows = []
        for lab, m in groups:
            x = d[m]
            if len(x) == 0:
                continue
            rows.append({"group": lab, "n": len(x), "npG real": int(x.ag.sum()), "npG pred": round(x.pg.sum(), 1), "npG r/p": round(x.ag.sum() / x.pg.sum(), 2),
                         "A real": int(x.aa.sum()), "A pred": round(x.pa.sum(), 1), "A r/p": round(x.aa.sum() / x.pa.sum(), 2),
                         "RealA r/p": round(x.ar.sum() / x.pr.sum(), 2) if x["pr"].notna().any() and x.pr.sum() > 0 else None,
                         "G+A r/p": round((x.ag + x.aa).sum() / (x.pg + x.pa).sum(), 2)})
        out.append(f"\n=== {title} ===\n" + pd.DataFrame(rows).to_string(index=False))

    sel = d["inv"] >= 0.15
    cuts = [0, 0.35, 0.5, 0.65, 0.8, 1.01]
    table("By goal share of predicted npG + A per 90 (players with 0.15+ per 90)", "share",
          [(f"{a:.2f}-{b:.2f}", sel & (d.share >= a) & (d.share < b)) for a, b in zip(cuts, cuts[1:])])
    table("By position", "position", [(p, d.position == p) for p in ("DEF", "MID", "FWD")])
    table("By position and goal share", "",
          [(f"{p} {a:.2f}-{b:.2f}", sel & (d.position == p) & (d.share >= a) & (d.share < b)) for p in ("MID", "FWD") for a, b in ((0, 0.5), (0.5, 0.65), (0.65, 1.01))])
    lv = [0, 0.15, 0.3, 0.45, 0.6, 0.8, 9]
    table("By predicted npG + A per 90", "inv", [(f"{a}-{b}", (d.inv >= a) & (d.inv < b)) for a, b in zip(lv, lv[1:])])
    nc = next(c for c in ("web_name", "name", "player_name", "player", "pid") if c in d)
    print("\n".join(out), flush=True)
    g = d.groupby(nc).agg(n=("minutes", "size"), mins=("minutes", "sum"), ag=("ag", "sum"), pg=("pg", "sum"), aa=("aa", "sum"), pa=("pa", "sum"),
                                  rg=("rg", "mean"), ra=("ra", "mean"))
    g = g[g.mins >= 900]
    g["dG"], g["dA"] = g.ag - g.pg, g.aa - g.pa
    g["dGA"] = g.dG + g.dA
    fmt = lambda x: x.round(2).to_string()
    out.append("\n=== Players (900+ minutes while owned 1%+): most under-predicted G+A ===\n" + fmt(g.sort_values("dGA", ascending=False).head(20)))
    out.append("\n=== Most over-predicted G+A ===\n" + fmt(g.sort_values("dGA").head(20)))
    names = ["Szoboszlai", "Haaland", "M.Salah", "Palmer", "Saka", "Bruno G.", "Mbeumo", "Isak", "Semenyo", "Gordon", "Ødegaard", "Watkins", "B.Fernandes", "Rice", "Wood"]
    out.append("\n=== Named ===\n" + fmt(g[g.index.isin(names)]))
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    txt = "\n".join(out) + "\n"
    Path("archive/exp/split_2025-26.txt").write_text(txt)
    print(txt)


if __name__ == "__main__":
    main()
