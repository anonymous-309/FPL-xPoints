"""Ranking by upside: simulate each player's points in a match from the model's own rates, then rank by
P(10+ points) and other upside scores; compare top 15 / NDCG@15 against ranking by xPoints. Backtest predictions."""
import sys
import numpy as np, pandas as pd
GOAL = {"GK": 10, "DEF": 6, "MID": 5, "FWD": 4}
CS = {"GK": 4, "DEF": 4, "MID": 1, "FWD": 0}
pred = pd.read_pickle(sys.argv[1]); cal = pd.read_pickle(sys.argv[1] + ".cal")
season = pred["season"].iloc[0]
# bonus expected for a match outcome (position, goals 0/1/2+, assists 0/1+, clean sheet), 60+ minutes, from past seasons
c = cal[cal["minutes"] >= 60].copy()
c["g"], c["a"], c["c"] = c["goals_scored"].clip(0, 2), c["assists"].clip(0, 1), (c["clean_sheets"] > 0).astype(int)
btab = c.groupby(["position", "g", "a", "c"])["bonus"].mean()
sub = cal[(cal["minutes"] < 60)].assign(g=lambda d: d["goals_scored"].clip(0, 2), a=lambda d: d["assists"].clip(0, 1)).groupby(["position", "g", "a"])["bonus"].mean()
print("R bonus table (60+):", " ".join(f"{k}:{v:.2f}" for k, v in btab.items() if k[0] == "MID"))
pos_mean = c.groupby("position")["bonus"].mean()
d = pred.reset_index(drop=True)
n = len(d); N = 3000
rng = np.random.default_rng(11)
pos = d["position"].to_numpy()
gp, cp = np.array([GOAL[x] for x in pos]), np.array([CS[x] for x in pos])
pp, p60 = d["p_play"].to_numpy(float), d["p_60"].to_numpy(float)
m60 = np.nan_to_num(d["m60"].to_numpy(float), nan=85.0); m1 = np.nan_to_num(d["m1"].to_numpy(float), nan=20.0)
g90, a90, conc = d["g90"].to_numpy(float), d["a90"].to_numpy(float), d["conc90"].to_numpy(float)
sv90 = np.nan_to_num(d["saves90"].to_numpy(float)); pdc = np.nan_to_num(d["p_defcon_60"].to_numpy(float))
tilt = np.clip(d["bonus90"].to_numpy(float) / np.array([pos_mean.get(x, 0.3) for x in pos]), 0.4, 2.5)
isgd = np.isin(pos, ["GK", "DEF"]); gk = pos == "GK"
keyb = {k: v for k, v in btab.items()}; keys = {k: v for k, v in sub.items()}
p10 = np.zeros(n); p8 = np.zeros(n); up6 = np.zeros(n); simmean = np.zeros(n); p12 = np.zeros(n)
B = 400
for s0 in range(0, N, B):
    u = rng.random((B, n))
    st = np.where(u < p60, 2, np.where(u < pp, 1, 0))  # 2: 60+, 1: sub, 0: out
    mins = np.where(st == 2, m60, np.where(st == 1, m1, 0.0))
    g = rng.poisson(g90 * mins / 90); a = rng.poisson(a90 * mins / 90)
    ga = rng.poisson(np.where(st == 2, conc * mins / 90, 0.0))
    cs = (st == 2) & (ga == 0)
    pts = (st >= 1) * 1 + (st == 2) * 1 + g * gp + a * 3 + cs * cp - isgd * (st == 2) * (ga // 2)
    pts += (gk & (st >= 1)) * (rng.poisson(sv90 * mins / 90) // 3)
    pts += (~gk) * (st == 2) * (rng.random((B, n)) < pdc) * 2
    gi, ai, ci = np.clip(g, 0, 2), np.clip(a, 0, 1), cs.astype(int)
    bon = np.zeros((B, n))
    for P in ("GK", "DEF", "MID", "FWD"):
        mP = pos == P
        for gg in range(3):
            for aa in range(2):
                for cc in range(2):
                    sel = (st == 2) & mP & (gi == gg) & (ai == aa) & (ci == cc)
                    bon[sel] = keyb.get((P, gg, aa, cc), 0.0)
                sel = (st == 1) & mP & (gi == gg) & (ai == aa)
                bon[sel] = keys.get((P, gg, aa), 0.0)
    pts = pts + bon * tilt
    p10 += (pts >= 10).sum(0); p8 += (pts >= 8).sum(0); p12 += (pts >= 12).sum(0); up6 += np.clip(pts - 6, 0, None).sum(0); simmean += pts.sum(0)
d["p10"], d["p8"], d["p12"], d["up6"], d["simmean"] = p10 / N, p8 / N, p12 / N, up6 / N, simmean / N
d["attack"] = d["pts_goal"] + d["pts_ast"] + d["pts_bonus"]
d["nodc"] = d["xpts"] - d["pts_defcon"] - d["pts_app"]
print(f"R {season} sim check: mean sim {d['simmean'].mean():.3f} vs xpts {d['xpts'].mean():.3f}, corr {np.corrcoef(d['simmean'], d['xpts'])[0,1]:.3f}")
# per player per GW (double gameweeks: points add; upside: 1 - product of no-haul as a rough combine, others add)
agg = {"xpts": "sum", "total_points": "sum", "simmean": "sum", "up6": "sum", "attack": "sum", "nodc": "sum", "position": "last", "p10": lambda x: 1 - np.prod(1 - x), "p8": lambda x: 1 - np.prod(1 - x), "p12": lambda x: 1 - np.prod(1 - x)}
gw = d.groupby(["GW", "pid"], as_index=False).agg(agg)
for k in [0.25, 0.5, 1.0]:
    gw[f"mix{k}"] = gw["xpts"] + k * gw["up6"]
quota = {"GK": 2, "DEF": 5, "MID": 5, "FWD": 3}
disc = 1 / np.log2(np.arange(2, 17))
scores = ["xpts", "simmean", "p10", "p8", "p12", "up6", "attack", "nodc", "mix0.25", "mix0.5", "mix1.0"]
res = {s: [] for s in scores}
for g, x in gw.groupby("GW"):
    if g < 6:
        continue
    y = x["total_points"].to_numpy(float)
    ideal = np.sum(np.sort(y)[::-1][:15] * disc)
    atop = set(x.sort_values("total_points", ascending=False, kind="stable")["pid"][:15])
    apos = {P: set(x[x.position == P].sort_values("total_points", ascending=False, kind="stable")["pid"][:q]) for P, q in quota.items()}
    for s in scores:
        o = x.sort_values(s, ascending=False, kind="stable")
        ndcg = np.sum(o["total_points"].to_numpy(float)[:15] * disc) / ideal
        t15 = len(set(o["pid"][:15]) & atop)
        tp = sum(len(set(o[o.position == P]["pid"][:q]) & apos[P]) for P, q in quota.items())
        res[s].append((ndcg, t15, tp, o["total_points"][:15].mean(), o["total_points"][:1].mean()))
print(f"R {season} GWs {len(res['xpts'])} | score | NDCG@15 | top15 | top15 by pos | real pts of top 15 | real pts of #1")
for s in scores:
    a = np.array(res[s])
    print(f"R {season} | {s} | {a[:,0].mean():.4f} | {a[:,1].mean()/15:.4f} | {a[:,2].mean()/15:.4f} | {a[:,3].mean():.2f} | {a[:,4].mean():.2f}")
