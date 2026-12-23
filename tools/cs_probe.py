"""CI: clean sheet alone for one replay: CS-points squared errors (owned 1%+, real minutes) and team-level Brier."""
import gzip, json, math, sys
own_path, g, data_path, tag = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
own = json.load(gzip.open(own_path, "rt"))
tot = sum(r["selected"] for p in own.values() for r in p["h"] if r["round"] == g) / 15
CSP = {"GKP": 4, "GK": 4, "DEF": 4, "MID": 1, "FWD": 0}
d = json.load(open(data_path))
se = 0.0; n = 0; team = {}
for p in d["players"]:
    o = own.get(p["id"]); bg = (p.get("byGw") or {}).get(str(g))
    if not o or not bg: continue
    rows = [r for r in o["h"] if r["round"] == g]
    if not rows: continue
    fx = list(zip(bg.get("fx") or [], bg.get("cc") or []))
    for f, c in fx:
        full = [r for r in rows if r.get("fixture") == f and r["minutes"] >= 90]
        if full: team.setdefault((f, p["team"]), (c, full[0]["goals_conceded"] == 0))
    if rows[0]["selected"] / tot < 0.01 or CSP[o["pos"]] == 0: continue
    pr = ac = 0.0
    for f, c in fx:
        m = sum(r["minutes"] for r in rows if r.get("fixture") == f)
        pr += (m >= 60) * math.exp(-c * m / 90) * CSP[o["pos"]]
        ac += sum(r["clean_sheets"] for r in rows if r.get("fixture") == f and r["minutes"] >= 60) * CSP[o["pos"]]
    se += (pr - ac) ** 2; n += 1
b = sum((math.exp(-c) - a) ** 2 for c, a in team.values())
print(f"CS {tag} {g} {n} {se:.4f} {len(team)} {b:.4f} {sum(math.exp(-c) for c, a in team.values()):.3f} {sum(a for c, a in team.values())}")
