"""CI: RMSE (actual Min) pieces for one replay: sum of squared errors, owned 1%+, real minutes in place of xMin."""
import gzip, json, math, sys
from collections import defaultdict
import numpy as np
own_path, g, data_path, tag = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
sys.argv = ["x"]; import os; sys.path.insert(0, os.getcwd())
import fpl_xpoints as F
own = json.load(gzip.open(own_path, "rt"))
tot = sum(r["selected"] for p in own.values() for r in p["h"] if r["round"] == g) / 15
POSMAP = {"GKP": "GK", "GK": "GK", "DEF": "DEF", "MID": "MID", "FWD": "FWD"}
SCALE = ["goal", "assist", "bonus", "saves", "pensave", "penmiss", "own", "cards"]
d = json.load(open(data_path))
dc_size = d.get("dcSize") or None
se_am = se_x = 0.0; n = 0
for p in d["players"]:
    o = own.get(p["id"]); bg = (p.get("byGw") or {}).get(str(g))
    if not o or not bg: continue
    rows = [r for r in o["h"] if r["round"] == g]
    if not rows or rows[0]["selected"] / tot < 0.01: continue
    P = POSMAP[o["pos"]]; fx = bg.get("fx") or []; k_n = max(len(fx), 1); full = bg.get("full") or {}
    pts = 0.0
    for k, f in enumerate(fx):
        m = sum(r["minutes"] for r in rows if r.get("fixture") == f)
        on60 = 1.0 if m >= 60 else 0.0
        pts += (m > 0) + on60 + sum(full.get(c, 0.0) for c in SCALE) / k_n * m / 90
        on = (bg.get("cc") or [0.0] * k_n)[k] * m / 90
        pts += on60 * math.exp(-on) * F.CS_PTS[P]
        if P in ("GK", "DEF"): pts += -on60 * (on - (1 - math.exp(-2 * on)) / 2) / 2
        if P != "GK" and m > 0:
            dm = (bg.get("dm") or [0.0] * k_n)[k]
            pts += F.DEFCON_PTS * float(F._nb_sf(np.array([F.DEFCON_THRESHOLD.get(P, 12)], float), np.array([max(dm * min(m, 90) / 90, 1e-6)]), dc_size)[0])
    real = sum(r["total_points"] for r in rows)
    se_am += (pts - real) ** 2; se_x += (bg["xpts"] - real) ** 2; n += 1
print(f"AM {tag} {g} {n} {se_am:.4f} {se_x:.4f}")
