"""Coach preference by role from head-to-heads: A started and B (same role, available, on the bench) did not -> A +1 over B.
Last 6 matches of the club weighted 6-5-4-3-2-1 (newest 6). Not counted: B flagged by FPL at the deadline, or B not in the squad."""
import sys, json, gzip, collections, random, math
sys.path.insert(0, ".."); import pl_archive as P
import os
_LS = json.load(open("live_start.json"))
SEASON, UPTO = "2026-27", int(_LS.get("upto", _LS["gw"]))   # preference as it stands before this gameweek (the first coming one)
def role6(p):
    """Exact place from the FotMob-style number (row x 10 + column; column below 5 = right, 5 = centre, above 5 = left)."""
    row, col = (p // 10, p % 10) if p < 100 else (10, p % 10) if p < 110 else (11, p % 10)
    side = "R" if col < 5 else "L" if col > 5 else "C"
    if p == 11: return "GK"
    if row == 3: return {"R": "RCB", "C": "CB", "L": "LCB"}[side] if 3 <= col <= 7 else ("RB" if col < 3 else "LB")
    if row in (5, 6, 7) and (col <= 2 or col >= 8): return "RB" if col <= 2 and row in (5, 6) else "LB" if row in (5, 6) else ("RW" if col <= 2 else "LW")
    if row in (6, 7): return "CM"   # holding and central midfield: one pool (CM1, CM2, ...)
    if row == 8: return {"R": "RW", "C": "CAM", "L": "LW"}[side] if col in (1, 2, 3, 4, 5, 6, 7, 8, 9) else None
    if row == 10: return "RW" if col <= 3 else "LW" if col >= 7 else "ST"
    if row == 11: return "ST"
    return None
def _old_role6(p):
    if p == 11: return "GK"
    if 33 <= p <= 37: return "CB"
    if p in (32, 38, 51, 52, 58, 59, 62, 68): return "FB"
    if 63 <= p <= 67 or 73 <= p <= 77: return "DM"
    if p in (71, 72, 78, 79) or 81 <= p <= 89 or p in (101, 102, 103, 107, 108, 109): return "AM"
    if p >= 100: return "FWD"
pl = json.loads(gzip.decompress(open(f"../../archive/pl/{SEASON}.json.gz", "rb").read()))
flags = {}   # gw -> pid -> status (FPL, at the deadline, as the replays saw it)
names = {}
for g in range(1, UPTO):
    # FPL flags at each deadline: the replay of that gameweek, else the copy kept before its deadline, else none known
    f_ = next((x for x in (f"../../archive/2026-27/replay/gw{g}/data.json.gz", f"../../archive/2026-27/gw{g}/data.json.gz") if os.path.exists(x)), None)
    d = json.load(gzip.open(f_, "rt")) if f_ else {"players": []}
    flags[g] = {p["id"]: p.get("status", "a") for p in d["players"]}
    for p in d["players"]: names[p["id"]] = (p["name"], p["team"], p.get("position"))
for p in _LS["players"]: names.setdefault(p["id"], (p["name"], p["team"], p.get("position")))
club_matches = collections.defaultdict(list)   # club -> [(kickoff, gw, starters{pid: role}, bench set)]
for m in pl.values():
    if not m.get("lineups") or not m.get("events") or m["mw"] >= UPTO: continue
    lu = P.to_fotmob(m)[0].get("lineup") or {}
    for side in ("home", "away"):
        L = lu.get(side) or {}
        st = {"c" + str(pid): role6(pl_) for pid, nm, pl_ in L.get("starters", []) if role6(pl_)}
        bench = {"c" + str(pid) for pid, nm, x in L.get("subs", [])}
        club_matches[m[side]].append((m["kickoff"], m["mw"], st, bench))
# each player's role: where he has started most this season (bench-only players: his FPL position's usual role)
role_count = collections.defaultdict(collections.Counter)
for ms in club_matches.values():
    for _, g, st, _ in ms:
        for pid, r in st.items(): role_count[pid][r] += 1
DEFAULT = {"GK": "GK", "DEF": "CB", "MID": "CM", "FWD": "ST"}
# players with no start this season: where they came on this season, else where they started last season
sub_count = collections.defaultdict(collections.Counter); last_count = collections.defaultdict(collections.Counter)
for m in pl.values():
    if not m.get("lineups") or not m.get("events") or m["mw"] >= UPTO: continue
    for side, key in (("home", "homeTeam"), ("away", "awayTeam")):
        lu = P.to_fotmob(m)[0]["lineup"][side]; place = {str(i): role6(p_) for i, _, p_ in lu["starters"]}
        for s_ in (m["events"].get(key) or {}).get("subs") or []:
            r = place.get(str(s_["playerOffId"]))
            if r: sub_count["c" + str(s_["playerOnId"])][r] += 1
for m in json.loads(gzip.decompress(open("../../archive/pl/2025-26.json.gz", "rb").read())).values():
    if not m.get("lineups") or not m.get("events"): continue
    for side in ("home", "away"):
        for i, _, p_ in P.to_fotmob(m)[0]["lineup"][side]["starters"]:
            if role6(p_): last_count["c" + str(i)][role6(p_)] += 1
def role_of(pid):
    for c in (role_count[pid], sub_count[pid], last_count[pid]):
        if c: return c.most_common(1)[0][0]
    return DEFAULT.get((names.get(pid) or ("", "", "MID"))[2], "CM")
LOG = json.load(open("../../injury_log.json"))
BACK = collections.defaultdict(set)   # pid -> gameweeks he was just back from an absence (his first two): not yet fully available
for e in LOG:
    if e.get("season") == SEASON and e.get("returnedGw"):
        BACK[e["pid"]].update({e["returnedGw"], e["returnedGw"] + 1})
def available(pid, g):
    return flags.get(g, {}).get(pid, "a") == "a" and g not in BACK[pid]
def preference(club):
    ms = sorted(club_matches[club])[-6:]
    W = collections.defaultdict(float); seen = collections.defaultdict(float); slots = collections.defaultdict(float); wsum = 0
    for w, (_, g, st, bench) in zip(range(7 - len(ms), 7), ms):
        wsum += w
        for r in set(st.values()): slots[r] += w * sum(1 for x in st.values() if x == r)
        for a, ra in st.items():
            for b in bench:
                if role_of(b) != ra or not available(b, g): continue
                W[(a, b)] += w
        for pid in list(st) + list(bench): seen[pid] += w
    return W, {r: v / wsum for r, v in slots.items()}, seen
def strengths(W, players, prior=1.0, it=200):
    s = {p: 1.0 for p in players}
    for _ in range(it):   # Bradley-Terry (MM updates), each pair padded with a small even prior
        new = {}
        for i in players:
            wins = sum(W.get((i, j), 0) + prior for j in players if j != i)
            den = sum((W.get((i, j), 0) + W.get((j, i), 0) + 2 * prior) / (s[i] + s[j]) for j in players if j != i)
            new[i] = wins / den if den else s[i]
        m = sum(new.values()) / len(new); s = {k: v / m for k, v in new.items()}
    # no head-to-head yet (out all along, or new): start below the weakest player he would compete with
    seen = {p for p in players if any(W.get((p, q), 0) or W.get((q, p), 0) for q in players)}
    if seen and len(seen) < len(players):
        low = min(s[p] for p in seen)
        for p in players:
            if p not in seen: s[p] = low * 0.5
    return s
def start_prob(s, k, n=20000):
    ps = list(s); out = collections.Counter()
    for _ in range(n):   # Plackett-Luce: draw k starters by strength
        pool = ps[:]; ws = [s[p] for p in pool]
        for _ in range(min(int(round(k)), len(pool))):
            i = random.choices(range(len(pool)), ws)[0]; out[pool[i]] += 1; pool.pop(i); ws.pop(i)
    return {p: out[p] / n for p in ps}
random.seed(1)
for club in sys.argv[1:]:
    W, slots, seen = preference(club)
    print(f"\n== {club} (last 6 league matches before GW{UPTO}, weights 6-5-4-3-2-1)")
    for r in ["GK", "RB", "RCB", "CB", "LCB", "LB", "CM", "RW", "CAM", "LW", "ST"]:
        players = [p for p in seen if role_of(p) == r]
        if not players: continue
        PRIOR = {"GK": 0.5, "RCB": 0.5, "CAM": 0.5, "CB": 1.0, "LCB": 1.0, "RB": 1.0, "RW": 1.0, "LW": 1.0, "LB": 2.0, "CM": 2.0, "ST": 2.0}
        if len(players) == 1:   # nobody competes with him lately: last season's starts in this place give his cover
            ms6 = sorted(club_matches[club])[-6:]
            cover = [p for p in seen if p not in players and last_count[p][r] > 0]
            # only those who are in the matchday squads (bench of 9) lately; the more often, the likelier the cover
            on_bench = {p: sum(1 for _, g, st, bench in ms6 if p in bench) for p in cover}
            cover = [p for p in cover if on_bench[p] >= 2]   # mostly on the bench lately (a starter elsewhere is not the cover)
            for best in sorted(cover, key=lambda p: (-last_count[p][r], -on_bench[p]))[:2]:
                players = players + [best]
                for w, (_, g, st, bench) in zip(range(7 - len(ms6), 7), ms6):
                    for a, ra in st.items():
                        if ra == r and best in bench and available(best, g): W[(a, best)] += w
                print(f"    (cover from last season: {names.get(best,(best,))[0]}: {last_count[best][r]} starts there in 2025-26, on the bench {on_bench[best]} of the last 6)")
        s = strengths(W, players, prior=PRIOR.get(r, 1.0)); k = slots.get(r, 0)
        pr = start_prob(s, k) if k >= 0.5 else {p: 0 for p in players}
        print(f"  {r} (starts {k:.1f} a match):")
        for p in sorted(players, key=lambda p: -s[p]):
            won = sum(v for (a, b), v in W.items() if a == p and role_of(b) == r); lost = sum(v for (a, b), v in W.items() if b == p)
            print(f"    {names.get(p, (p,))[0]:<18} strength {s[p]:5.2f} | won {won:4.0f} lost {lost:4.0f} | start chance if all fit {100*pr[p]:5.1f}%")
