"""Replays before/after the absences fix: owned 1%+ RMSE/MAE, top 15 (overall, by position), NDCG@15, players in our top 15 who did not play."""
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
Q = {"GK": 2, "DEF": 5, "MID": 5, "FWD": 3}
disc = 1 / np.log2(np.arange(2, 17))
res = {}
for v in ("old", "new"):
    for g in range(1, 16):
        rows = []
        for pid, xp, xm in json.load(open(f"dumps/{v}/gw{g}.json")):
            p = live.get(pid)
            if p is None:
                continue
            m = [r for r in p.get("seasonGw", []) if r[0] == g]
            rows.append((pid, p["position"], xp, sum(r[4] for r in m), sum(r[2] for r in m), sel.get((pid, g), 0) / tot.get(g, 1e9), xm))
        own = [r for r in rows if r[5] >= 0.01]
        x, y = np.array([r[2] for r in own]), np.array([r[3] for r in own])
        xm_, rm_ = np.array([r[6] for r in own]), np.array([r[4] for r in own])
        top = lambda k, n, s: [r for r in sorted(s, key=lambda r: -r[k])[:n]]
        pt, at = top(2, 15, rows), top(3, 15, rows)
        hit = len({r[0] for r in pt} & {r[0] for r in at})
        hp = sum(len({r[0] for r in top(2, n, [r for r in rows if r[1] == P])} & {r[0] for r in top(3, n, [r for r in rows if r[1] == P])}) for P, n in Q.items())
        ndcg = sum(r[3] * d for r, d in zip(pt, disc)) / sum(r[3] * d for r, d in zip(at, disc))
        dnp = [r for r in pt if r[4] == 0]
        res[(v, g)] = (math.sqrt(np.mean((x - y) ** 2)), np.mean(np.abs(x - y)), hit, hp, ndcg, len(dnp), math.sqrt(np.mean((xm_ - rm_) ** 2)))
print("R GW | RMSE old/new | MAE old/new | top15 old/new | by pos old/new | NDCG old/new | did not play in our top 15 old/new | xMin RMSE old/new")
for g in range(1, 16):
    a, b = res[("old", g)], res[("new", g)]
    print(f"R {g} | {a[0]:.4f} / {b[0]:.4f} | {a[1]:.4f} / {b[1]:.4f} | {a[2]} / {b[2]} | {a[3]} / {b[3]} | {a[4]:.4f} / {b[4]:.4f} | {a[5]} / {b[5]} | {a[6]:.2f} / {b[6]:.2f}")
for lab, rng in (("GW1-15", range(1, 16)), ("GW1-9", range(1, 10)), ("GW6-15", range(6, 16))):
    m = lambda v, i: np.mean([res[(v, g)][i] for g in rng])
    s = lambda v, i: sum(res[(v, g)][i] for g in rng)
    print(f"R AVG {lab} | RMSE {m('old',0):.4f} / {m('new',0):.4f} | MAE {m('old',1):.4f} / {m('new',1):.4f} | top15 {m('old',2)/15:.4f} / {m('new',2)/15:.4f} | by pos {m('old',3)/15:.4f} / {m('new',3)/15:.4f} | NDCG {m('old',4):.4f} / {m('new',4):.4f} | DNP {s('old',5)} / {s('new',5)} | xMin RMSE {m('old',6):.2f} / {m('new',6):.2f}")
