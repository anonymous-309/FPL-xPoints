"""Start points by place, last 6 matches 6-5-4-3-2-1: started 1, came on 0.5, on the bench and not used 0.1.
Only matches he was available for count (in the squad, no FPL flag, not just back); his score = points / weights counted."""
import collections, json, gzip, sys
exec(open("pref_cm2.py").read().split("def preference(club):")[0])
came_on = collections.defaultdict(set)   # (club, gw) -> pids that came on
for m in pl.values():
    if not m.get("events"): continue
    for side, key in (("home", "homeTeam"), ("away", "awayTeam")):
        for s_ in (m["events"].get(key) or {}).get("subs") or []: came_on[(m[side], m["mw"])].add("c" + str(s_["playerOnId"]))
def table(club):
    ms = sorted(club_matches[club])[-6:]
    pts, wts, det = collections.defaultdict(float), collections.defaultdict(float), collections.defaultdict(list)
    for w, (_, g, st, bench) in zip(range(7 - len(ms), 7), ms):
        for p in set(st) | set(bench):
            if p not in st and p not in came_on[(club, g)] and not available(p, g):   # started or came on: he was available
                det[p].append(f"GW{g} out"); continue
            v = 1.0 if p in st else 0.5 if p in came_on[(club, g)] else 0.1
            pts[p] += w * v; wts[p] += w; det[p].append(f"GW{g} {'S' if v == 1 else 'on' if v == .5 else 'b'}")
    print(f"== {club} before GW{UPTO}: start 1, on 0.5, bench 0.1 (x 6-5-4-3-2-1, over the matches he was available)")
    for r in ["GK", "RB", "RCB", "CB", "LCB", "LB", "CM", "RW", "CAM", "LW", "ST"]:
        ps = [p for p in pts if role_of(p) == r]
        if not ps: continue
        sc = {p: pts[p] / wts[p] for p in ps}
        print(f"  {r}: " + ", ".join(f"{names.get(p,(p,))[0]} {sc[p]:.2f}" for p in sorted(ps, key=lambda p: -sc[p])))
for c in sys.argv[1:]: table(c)
