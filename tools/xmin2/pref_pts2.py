"""Per player: his last 6 matches with his name on the team sheet (started or on the bench), newest x6 ... oldest x1.
Started 1, came on 0.3, on the bench not used 0.01. Score = points / weights."""
import collections, sys
exec(open("pref_pts.py").read().split("def table(club):")[0])
V = {"S": 1.0, "on": 0.01, "b": 0.001}
def table(club):
    ms = sorted(club_matches[club])
    hist = collections.defaultdict(list)
    for _, g, st, bench in ms:
        for p in set(st) | set(bench):
            hist[p].append((g, "S" if p in st else "on" if p in came_on[(club, g)] else "b"))
    sc, det = {}, {}
    for p, h in hist.items():
        last = h[-6:]
        ws = list(range(7 - len(last), 7))
        sc[p] = sum(w * V[k] for w, (g, k) in zip(ws, last)) / sum(ws)
        det[p] = " ".join(f"GW{g}:{k}" for g, k in last)
    print(f"== {club} before GW{UPTO}: last 6 team sheets per player (x6 newest .. x1), start 1, on 0.3, unused 0.01")
    for r in ["GK", "RB", "RCB", "CB", "LCB", "LB", "CM", "RW", "CAM", "LW", "ST"]:
        ps = [p for p in sc if role_of(p) == r]
        if ps: print(f"  {r}: " + ", ".join(f"{names.get(p,(p,))[0]} {sc[p]:.2f}" for p in sorted(ps, key=lambda p: -sc[p])))
    return sc, det
sc, det = table(sys.argv[1])
if len(sys.argv) > 2:
    for nm in sys.argv[2:]:
        for p in sc:
            if names.get(p, (p,))[0] == nm: print(f"    {nm}: {det[p]} -> {sc[p]:.3f}")
