"""GW-by-GW accuracy of the site's pre-deadline predictions (replays) against real points, fplbench-style metrics."""
import gzip, json, math, sys, time, urllib.request
from pathlib import Path
import numpy as np

live = {p["id"]: p for p in json.load(open(sys.argv[1]))["players"]}
season = sys.argv[2]
gws = range(1, int(sys.argv[3]) + 1)
get = lambda u: json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30))
boot = get("https://fantasy.premierleague.com/api/bootstrap-static/")
sel = {}
for el in boot["elements"]:
    for t in range(3):
        try:
            h = get(f"https://fantasy.premierleague.com/api/element-summary/{el['id']}/")["history"]; break
        except Exception:
            time.sleep(2)
    else:
        h = []
    for r in h:
        k = (f"c{el['code']}", int(r["round"]))
        sel[k] = r["selected"]
tot = {}
for (c, g), v in sel.items():
    tot[g] = tot.get(g, 0) + v / 15


def ndcg(pred, act, k=15):
    o = np.argsort(-pred, kind="stable")[:k]
    disc = 1 / np.log2(np.arange(2, k + 2))
    dcg = np.sum(act[o] * disc)
    idcg = np.sum(np.sort(act)[::-1][:k] * disc)
    return dcg / idcg if idcg > 0 else float("nan")


res = {}
for g in gws:
    f = Path(f"archive/{season}/replay/gw{g}/data.json.gz")
    if not f.exists():
        f = Path(f"_rep{g}/data.json")
        if not f.exists():
            continue
        d = json.load(open(f))
    else:
        d = json.load(gzip.open(f))
    rows = []
    for p in d["players"]:
        bg = (p.get("byGw") or {}).get(str(g))
        lp = live.get(p["id"])
        if not bg or lp is None:
            continue
        act = [r for r in lp.get("seasonGw", []) if r[0] == g]
        pts = sum(r[4] for r in act)
        mins = sum(r[2] for r in act)
        own = sel.get((p["id"], g), 0) / tot[g] if g in tot else 0
        rows.append((float(bg.get("xpts") or 0), pts, mins, own))
    a = np.array(rows, float)
    out = {}
    for lab, m in (("all", np.ones(len(a), bool)), ("played", a[:, 2] > 0), ("own1", a[:, 3] >= 0.01), ("xp2", a[:, 0] >= 2)):
        x, y = a[m, 0], a[m, 1]
        out[lab] = (m.sum(), math.sqrt(np.mean((x - y) ** 2)), np.mean(np.abs(x - y)))
    x, y = a[:, 0], a[:, 1]
    top_p = set(np.argsort(-x, kind="stable")[:15]); top_a = set(np.argsort(-y, kind="stable")[:15])
    out["ndcg"] = ndcg(x, y)
    out["top15"] = len(top_p & top_a) / 15
    res[g] = out
    print(f"R GW{g} | " + " | ".join(f"{k} n{v[0]} rmse {v[1]:.4f} mae {v[2]:.4f}" for k, v in out.items() if isinstance(v, tuple)) + f" | ndcg {out['ndcg']:.4f} | top15 {out['top15']:.4f}")
for k in ("all", "played", "own1", "xp2"):
    print(f"R AVG {k} rmse {np.mean([r[k][1] for r in res.values()]):.4f} mae {np.mean([r[k][2] for r in res.values()]):.4f}")
print(f"R AVG ndcg {np.nanmean([r['ndcg'] for r in res.values()]):.4f} top15 {np.mean([r['top15'] for r in res.values()]):.4f} over {len(res)} GWs")
