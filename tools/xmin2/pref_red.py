"""Start points per player over the club's latest matches up to GW16, 6-5-4-3-2-1 (newest x6), started 1, came on 0.01,
unused 0.001, not in the squad 0. A gameweek marked red for him on the Minutes page (injury, doubtful, suspension,
recovery...) is skipped and the window reaches back past it (Rice: GW12-13 red -> GW9-10 used instead)."""
import sys, json, gzip, collections
sys.argv = ["x", "Arsenal"]
src = open("pref_pts2.py").read(); exec(src[:src.rindex("def table(club):")])
rep = _LS   # the site's data now: its red (left-out) gameweeks of every played match
red = {p["id"]: {int(g) for g in (p.get("pastWhy") or {}) if str(g).isdigit()} for p in rep["players"]}
def scores(club, last_gw=UPTO - 1):
    ms = [x for x in sorted(club_matches[club]) if x[1] <= last_gw]
    seen = {p for _, g, st, bench in ms for p in set(st) | set(bench)}
    out = {}
    for p in seen:
        use = [x for x in reversed(ms) if x[1] not in red.get(p, set())][:6]   # newest first
        pts = 0.0; row = []
        for w, (_, g, st, bench) in zip(range(6, 0, -1), use):
            k = "S" if p in st else "on" if p in came_on[(club, g)] else "b" if p in bench else "-"
            pts += w * V.get(k, 0.0); row.append(f"{g}:{k}")
        out[p] = (pts, " ".join(reversed(row)))
    return out
sc = scores("Arsenal")
K = {"CM": 2}
for r in ["GK", "RB", "RCB", "LCB", "LB", "CM", "RW", "CAM", "LW", "ST"]:
    ps = [p for p in sc if role_of(p) == r and sc[p][0] > 0]; k = K.get(r, 1)
    tot = sum(sc[p][0] for p in ps); sh = {p: k * sc[p][0] / tot for p in ps}
    while any(v > 1.0001 for v in sh.values()):
        over = {p for p, v in sh.items() if v >= 1}; rest = k - len(over); t = sum(sc[p][0] for p in ps if p not in over)
        sh = {p: 1.0 if p in over else rest * sc[p][0] / t for p in ps}
    for p in sorted(ps, key=lambda p: -sc[p][0]):
        print(f"{r}|{names.get(p,(p,))[0]}|{sc[p][1]}|{sc[p][0]:.3f}|{100*sh[p]:.1f}%|{rep and next((q.get('status') for q in rep['players'] if q['id']==p), '')}")
