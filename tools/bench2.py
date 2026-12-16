"""RMSE / MAE of replayed predictions for owned 1%+ players, two variants, from per-GW dumps in dumps/<variant>/gw<g>.json."""
import glob, json, math, sys, time, urllib.request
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
res = {}
for v in ("base", "beach"):
    for g in range(1, 16):
        try:
            d = json.load(open(f"dumps/{v}/gw{g}.json"))
        except FileNotFoundError:
            print(f"R missing {v} gw{g}"); continue
        x, y, xm, rm = [], [], [], []
        for pid, xp, xmin in d:
            if sel.get((pid, g), 0) / tot.get(g, 1e9) < 0.01 or pid not in live:
                continue
            act = [r for r in live[pid].get("seasonGw", []) if r[0] == g]
            x.append(xp); y.append(sum(r[4] for r in act)); xm.append(xmin); rm.append(sum(r[2] for r in act))
        x, y, xm, rm = map(np.array, (x, y, xm, rm))
        res[(v, g)] = (len(x), math.sqrt(np.mean((x - y) ** 2)), np.mean(np.abs(x - y)), math.sqrt(np.mean((xm - rm) ** 2)), np.mean(np.abs(xm - rm)))
print("R GW | n | base RMSE | beach RMSE | base MAE | beach MAE | base xMin RMSE | beach xMin RMSE | base xMin MAE | beach xMin MAE")
for g in range(1, 16):
    b, c = res.get(("base", g)), res.get(("beach", g))
    if b and c:
        print(f"R {g} | {b[0]} | {b[1]:.4f} | {c[1]:.4f} | {b[2]:.4f} | {c[2]:.4f} | {b[3]:.2f} | {c[3]:.2f} | {b[4]:.2f} | {c[4]:.2f}")
for lab, rng in (("GW1-15", range(1, 16)), ("GW1-5", range(1, 6)), ("GW6-15", range(6, 16))):
    ok = [g for g in rng if ("base", g) in res and ("beach", g) in res]
    m = lambda v, i: np.mean([res[(v, g)][i] for g in ok])
    print(f"R AVG {lab} | base RMSE {m('base',1):.4f} beach {m('beach',1):.4f} | base MAE {m('base',2):.4f} beach {m('beach',2):.4f} | xMin RMSE {m('base',3):.2f} vs {m('beach',3):.2f} | xMin MAE {m('base',4):.2f} vs {m('beach',4):.2f}")
cur = {}
for v in ("base", "beach"):
    try:
        cur[v] = {r[0]: r for r in json.load(open(f"dumps/{v}/gw0.json"))}
    except FileNotFoundError:
        pass
if len(cur) == 2:
    ch = [(cur["base"][k][3], cur["base"][k][4], cur["base"][k][1], cur["beach"][k][1], cur["base"][k][2], cur["beach"][k][2]) for k in cur["base"] if k in cur["beach"]]
    big = sorted([c for c in ch if abs(c[3] - c[2]) >= 1], key=lambda c: -abs(c[3] - c[2]))
    print(f"R CUR changed {len(big)} of {len(ch)}")
    for c in big[:60]:
        print(f"R CUR | {c[0]} | {c[1]} | {c[2]:.0f} | {c[3]:.0f} | {c[4]:.0f} | {c[5]:.0f}")
