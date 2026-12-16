"""Base vs no goal damping on replayed GW1-15: owned 1%+ RMSE/MAE, NDCG@15, top 15 overall and by position."""
import json, math, sys, time, urllib.request
import numpy as np
live = {p["id"]: p for p in json.load(open(sys.argv[1]))["players"]}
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
        sel[(f"c{el['code']}", int(r["round"]))] = r["selected"]
tot = {}
for (c, g), v in sel.items():
    tot[g] = tot.get(g, 0) + v / 15
quota = {"GK": 2, "DEF": 5, "MID": 5, "FWD": 3}
disc = 1 / np.log2(np.arange(2, 17))
def ndcg(x, y):
    o = np.argsort(-x, kind="stable")[:15]
    return np.sum(y[o] * disc) / np.sum(np.sort(y)[::-1][:15] * disc)
res = {}
for v in ("base", "nodamp"):
    for g in range(1, 16):
        try:
            d = json.load(open(f"dumps/{v}/gw{g}.json"))
        except FileNotFoundError:
            print(f"R missing {v} {g}"); continue
        rows = []
        for pid, xp, xm in d:
            if pid not in live:
                continue
            p = live[pid]
            pts = sum(r[4] for r in p.get("seasonGw", []) if r[0] == g)
            rows.append((pid, p["position"], xp, pts, sel.get((pid, g), 0) / tot.get(g, 1e9)))
        x = np.array([r[2] for r in rows]); y = np.array([r[3] for r in rows], float); own = np.array([r[4] for r in rows])
        m = own >= 0.01
        top = lambda key, n, sub: {r[0] for r in sorted(sub, key=lambda r: -r[key])[:n]}
        plain = len(top(2, 15, rows) & top(3, 15, rows))
        pos = sum(len(top(2, n, [r for r in rows if r[1] == k]) & top(3, n, [r for r in rows if r[1] == k])) for k, n in quota.items())
        # top 10 by prediction: their real points on average (captain-ish view)
        o = np.argsort(-x, kind="stable")
        res[(v, g)] = (math.sqrt(np.mean((x[m] - y[m]) ** 2)), np.mean(np.abs(x[m] - y[m])), ndcg(x, y), plain, pos, y[o[:10]].mean(), y[o[0]], x[o[0]], rows[o[0]][0])
print("R GW | RMSE base/nodamp | MAE base/nodamp | NDCG base/nodamp | top15 base/nodamp | top15 pos base/nodamp | top10 real pts base/nodamp")
for g in range(1, 16):
    b, c = res.get(("base", g)), res.get(("nodamp", g))
    if b and c:
        print(f"R {g} | {b[0]:.4f} / {c[0]:.4f} | {b[1]:.4f} / {c[1]:.4f} | {b[2]:.4f} / {c[2]:.4f} | {b[3]} / {c[3]} | {b[4]} / {c[4]} | {b[5]:.2f} / {c[5]:.2f}")
ok = [g for g in range(1, 16) if ("base", g) in res and ("nodamp", g) in res]
for i, lab in enumerate(["RMSE own1", "MAE own1", "NDCG@15", "top15", "top15 by position", "top10 real pts"]):
    a = np.mean([res[("base", g)][i] for g in ok]); b = np.mean([res[("nodamp", g)][i] for g in ok])
    if lab.startswith("top15"):
        a, b = a / 15, b / 15
    print(f"R AVG {lab}: base {a:.4f} nodamp {b:.4f}")
for v in ("base", "nodamp"):
    d = json.load(open(f"dumps/{v}/gw15.json"))
    t = sorted(d, key=lambda r: -r[1])[:15]
    print(f"R TOP {v} GW15: " + ", ".join(f"{live[r[0]]['name'] if r[0] in live else r[0]} {r[1]:.1f}" for r in t))
