"""Top 15 overlap of replayed predictions: overall, and by position (2 GK, 5 DEF, 5 MID, 3 FWD)."""
import json, sys
import numpy as np
live = {p["id"]: p for p in json.load(open(sys.argv[1]))["players"]}
print("R positions", sorted({p["position"] for p in live.values()}))
quota = {"GK": 2, "DEF": 5, "MID": 5, "FWD": 3}
rows_all = []
for g in range(1, 16):
    d = json.load(open(f"dumps/base/gw{g}.json"))
    rows = []
    for pid, xp, xmin in d:
        if pid not in live:
            continue
        p = live[pid]
        pts = sum(r[4] for r in p.get("seasonGw", []) if r[0] == g)
        rows.append((pid, p["position"], xp, pts))
    top = lambda key, n, sub: {r[0] for r in sorted(sub, key=lambda r: -r[key])[:n]}
    plain = len(top(2, 15, rows) & top(3, 15, rows))
    pos = {}
    for k, n in quota.items():
        sub = [r for r in rows if r[1] == k]
        pos[k] = len(top(2, n, sub) & top(3, n, sub))
    tot = sum(pos.values())
    rows_all.append((g, plain, tot, pos))
    print(f"R {g} | {plain}/15 | {tot}/15 | GK {pos['GK']}/2 | DEF {pos['DEF']}/5 | MID {pos['MID']}/5 | FWD {pos['FWD']}/3")
print(f"R AVG | {np.mean([r[1] for r in rows_all])/15:.4f} | {np.mean([r[2] for r in rows_all])/15:.4f} | " + " | ".join(f"{k} {np.mean([r[3][k] for r in rows_all])/n:.3f}" for k, n in quota.items()))
