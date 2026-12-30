import re
import itertools
"""xMin by position (GW17): each player's xMin split over the places he played in the 6 matches of his xMin formula
(red ones left out, reaching back), by minutes weighted 6-5-4-3-2-1 newest first. A starter's minutes go to his place;
a sub's to the place of the man he replaced if like for like (GK-GK, DEF-DEF, MID-MID, FWD-FWD), else 'Other'."""
import json, gzip, collections, html
sys_argv = None
import sys
sys.path.insert(0, ".."); import pl_archive as P
src = open("fit_all2.py").read(); exec(src[:src.index("out = []; issues")])
L = json.load(open("live_start.json")); GW = int(L["gw"])
import os as _os
# FPL position and minutes per gameweek: own.json.gz when there (the FPL API's histories), else the site data's
own = json.load(gzip.open("own.json.gz", "rt")) if _os.path.exists("own.json.gz") else {
    p["id"]: {"name": p["name"], "pos": p["position"], "team": p["team"],
              "h": [{"round": int(g), "minutes": sum(m or 0 for m in ms), "selected": 0} for g, ms in (p.get("pastMin") or {}).items() if str(g).isdigit()]}
    for p in L["players"]}
fplmin = collections.defaultdict(int)
for pid_, o_ in own.items():
    for r_ in o_["h"]: fplmin[(pid_, r_["round"])] += r_["minutes"]
def mins_of(pid, g): return fplmin[(pid, g)]
# shapes set by hand where the subs say too little (club, gameweek, minute): the places after the subs at that minute
OVERRIDE = {("Aston Villa", 14, 45): {"Harwood-Bellis": "RB", "McGinn": "CM", "Buendía": "AM", "Mbaye": "LW", "Alysson": "RW"}}   # seen on the touch map
PLINE = {"GK": "GK", "RB": "DEF", "RCB": "DEF", "CB": "DEF", "LCB": "DEF", "LB": "DEF", "CM": "MID", "AM": "MID", "RW": "MID", "LW": "MID", "ST": "FWD"}
LINE = {"GKP": "GK", "GK": "GK", "DEF": "DEF", "MID": "MID", "FWD": "FWD"}
PORDER = ["GK", "RB", "RCB", "CB", "LCB", "LB", "CM", "AM", "RW", "LW", "ST", "Other"]
# where each player can play: the places he has started this season or last (PL team sheets)
_r6 = role6
def role6(p_):
    r = _r6(p_); return "AM" if r == "CAM" else r
def formation_of(m, side):
    return (((m.get("lineups") or {}).get("home_team" if side == "home" else "away_team") or {}).get("formation") or {}).get("formation") or ""
def role_in(p_, form):
    # in an x-y-2-1 (3-4-2-1, 4-3-2-1) the two behind the striker are attacking midfielders, not wingers
    r = role6(p_)
    if form.endswith("-2-1") and p_ is not None and int(p_) // 10 == 8 and r in ("RW", "LW", "AM"): return "AM"
    # four across the attacking-mid row (4-1-4-1: 82 84 86 88): the inner two (84, 86) are central, not wingers
    parts_ = form.split("-")
    if len(parts_) >= 3 and parts_[-2] == "4" and p_ is not None and int(p_) // 10 == 8 and 3 <= int(p_) % 10 <= 7 and r in ("RW", "LW"): return "AM"
    return r
for _c in role_count.values():
    if "CAM" in _c: _c["AM"] += _c.pop("CAM")
can = collections.defaultdict(collections.Counter)
last = json.loads(gzip.decompress(open("../../archive/pl/2025-26.json.gz", "rb").read()))
for src_ in (last, pl):
    for m in src_.values():
        if not m.get("lineups"): continue
        lu = P.to_fotmob(m)[0].get("lineup") or {}
        for side in ("home", "away"):
            for i, _, p_ in (lu.get(side) or {}).get("starters", []):
                if role6(p_): can["c" + str(i)][role_in(p_, formation_of(m, side))] += 1
def is_back(pid):   # a defender: FPL says so, or he has started 2+ times in the back line (Röhl: RB 8 times)
    return LINE.get((own.get(pid) or {}).get("pos")) == "DEF" or sum(can[pid][R] for R in ("RB", "RCB", "CB", "LCB", "LB")) >= 2
def plays(pid, place):   # 2+ starts in that very place (no either-wing rule any more: Saka plays RW, not LW)
    return _plays(pid, place)
def plays_in(pid, place):   # for a man coming on, one start there is enough (Mbaye, RW once)
    return can[pid][place] >= 1
def _plays(pid, place): return can[pid][place] >= 1   # started there at least once: that is playing it well
sheets = collections.defaultdict(list)   # club -> [(kickoff, label, starters {pid: place}, squad set)]
for season, src_ in (("2025-26", last), ("2026-27", pl)):
    for m in src_.values():
        if not m.get("lineups") or (season == "2026-27" and m["mw"] >= GW): continue
        lu = P.to_fotmob(m)[0].get("lineup") or {}
        for side in ("home", "away"):
            L_ = lu.get(side) or {}
            st = {"c" + str(i): role_in(p_, formation_of(m, side)) for i, _, p_ in L_.get("starters", [])}
            sq = set(st) | {"c" + str(i) for i, _, _ in L_.get("subs", [])}
            sheets[m[side]].append((m["kickoff"], ("last season " if season == "2025-26" else "") + f"GW{m['mw']}", st, sq))
import os
SIM_BACK = set(filter(None, os.environ.get("SIM_BACK", "").split(",")))
SIM_OUT = set(filter(None, os.environ.get("SIM_OUT", "").split(",")))   # names to treat as out (what if)   # names to treat as fit again (what if)
seg = {}   # (pid, gw) -> {place: minutes}
moves = []   # for the log: (club, gw, text)
clubgws = collections.defaultdict(list)
slots = collections.defaultdict(collections.Counter)   # (club, gw) -> place -> starters there
def minute(t): 
    t = str(t); a_, _, b_ = t.partition("+"); return min(int(a_), 90)   # stoppage time (90+6 or 96) counts as 90
evmin = {}   # (club, kickoff) -> pid -> {place: minutes on the pitch there, from the match events}
def side_timeline(m, side, key, log=True):
    lu = P.to_fotmob(m)[0]["lineup"][side]
    place = {"c" + str(i): role_in(p_, formation_of(m, side)) or "Other" for i, _, p_ in lu["starters"]}
    starters = dict(place)
    tl = {pid: [(0, r)] for pid, r in place.items()}   # pid -> [(from minute, place)]
    offt = {}
    nm = lambda q: names.get(q, (q,))[0]
    subs_all_ = (m["events"].get(key) or {}).get("subs") or []
    subs_ = sorted([x for x in subs_all_ if str(x.get("playerOnId")) not in ("None", "")], key=lambda x: minute(x["time"]))
    # a man off with nobody coming on (all subs used: ten men): treated like a red card, his place stays empty
    reds_extra = [(minute(x["time"]), "c" + str(x["playerOffId"])) for x in subs_all_ if str(x.get("playerOnId")) in ("None", "")]
    ln = lambda q: LINE.get((own.get(q) or {}).get("pos"))
    fix = {t_: v for (c_, g_, t_), v in OVERRIDE.items() if c_ == m[side] and g_ == m["mw"]}
    # all the subs at one minute together: the men on the pitch who play a free place may move into it (up to 3 moves),
    # and the men coming on take the places left. Best: the most men coming on in a place they play, then the fewest
    # moves. GW14 Villa, Cash and Manzambi off, Mbaye and Alysson on: Harwood-Bellis CM→RB, McGinn RW→CM, Buendía
    # LW→AM, Alysson RW, Mbaye LW. If every sub is like for like, only men of those lines move (Merino for Ødegaard
    # takes AM himself, Havertz stays up front).
    # red cards: the man sent off leaves his place empty; the next change can fill it (GW11 Everton: Tarkowski sent off
    # at 40', Keane on at 69' plays centre-back)
    reds = sorted([(minute(c["time"]), "c" + str(c["playerId"])) for c in (m["events"].get(key) or {}).get("cards") or []
                   if any(w in str(c.get("type", "")).lower() for w in ("red", "secondyellow", "second_yellow"))] + reds_extra)
    red_holes = []
    def apply_reds(upto):
        nonlocal_reds = [r for r in reds if r[0] <= upto]
        for r in nonlocal_reds:
            reds.remove(r); tr, q = r
            if q in place:
                offt[q] = tr; h = place.pop(q)
                if h != "Other": red_holes.append(h)
    for t, grp in itertools.groupby(subs_, key=lambda x: minute(x["time"])):
        grp = list(grp)
        apply_reds(t)
        # a defender on for a forward (shutting up shop) changes the shape: he goes under Other and nobody moves for it
        # also when the forward and the defender are in the same group of changes but paired with others (GW11 Everton,
        # Barry off and Keane on at 69'): the forward's place goes, the defender goes under Other
        fwd_off = [x for x in grp if ln("c" + str(x["playerOffId"])) == "FWD"]
        def_on = [x for x in grp if is_back("c" + str(x["playerOnId"])) and ln("c" + str(x["playerOffId"])) != "DEF"]
        n_park = 0 if any(PLINE.get(h) == "DEF" for h in red_holes) else min(len(fwd_off), len(def_on))
        if n_park:
            for x in fwd_off[:n_park]:
                f_ = "c" + str(x["playerOffId"]); offt[f_] = t; place.pop(f_, None)
            for x in def_on[:n_park]:
                o_ = "c" + str(x["playerOnId"]); place[o_] = "Other"; tl[o_] = [(t, "Other")]
            # the rest of the group: the other men off and on, paired again below
            offs_rest = [x["playerOffId"] for x in grp if x not in fwd_off[:n_park]]
            ons_rest = [x["playerOnId"] for x in grp if x not in def_on[:n_park]]
            grp = [{"playerOffId": f_, "playerOnId": o_, "time": t} for f_, o_ in zip(offs_rest, ons_rest)]
        if not grp: continue
        offs = ["c" + str(x["playerOffId"]) for x in grp]; ons = ["c" + str(x["playerOnId"]) for x in grp]
        same_all = all(ln(f) == ln(o) for f, o in zip(offs, ons))
        lines_ok = {ln(f) for f in offs}
        holes0 = []
        for f in offs:
            offt[f] = t
            holes0.append(place.pop(f, None) or "Other")
        n_off_holes = len(holes0)
        holes0 += red_holes   # a place left empty by a red card can be filled now
        best = [None]
        def evaluate(pl_, holes, movelist):
            hs = list(holes)
            for perm in itertools.permutations(range(len(hs)), min(len(ons), len(hs))):
                n_play = n_ok = n_relax = cs = n_orig = 0; asg = {}
                for o, hi in zip(ons, perm):
                    h = hs[hi]
                    if h == holes0[ons.index(o)] if ons.index(o) < len(holes0) else False: n_orig += 1   # the place of the man he came on for
                    if h != "Other" and plays(o, h): n_play += 1; n_ok += 1; asg[o] = h; cs += can[o][h]
                    # one start on a wing: only a tie-break once nothing better fits (Mbaye LW, GW14 Villa)
                    elif h != "Other" and plays_in(o, h): n_relax += 1; n_ok += 1; asg[o] = h
                    elif h != "Other" and PLINE.get(h) == ln(o): n_ok += 1; asg[o] = h
                    # nobody fits: he still takes the place of the man he came on for (Alcaraz on for Barry: ST), only a
                    # defender on for a forward (shutting up shop) goes under Other
                    else: asg[o] = h
                cs += sum(can[q][h] for q, _, h in movelist)
                sc = (n_play, n_ok, n_relax, -len(movelist), n_orig, cs)
                if best[0] is None or sc > best[0][0]: best[0] = (sc, dict(pl_), asg, list(movelist))
        def rec(pl_, holes, moved, movelist, depth):
            evaluate(pl_, holes, movelist)
            if depth == 3: return
            for h in set(holes):
                if h == "Other": continue
                for q, rq in list(pl_.items()):
                    if q in moved or rq == "Other" or can[q][h] < 2: continue   # a man moved mid-match: 2+ starts there (Bruno, LW once, stays put)
                    if same_all and ln(q) not in lines_ok: continue
                    npl = dict(pl_); npl[q] = h; nh = list(holes); nh.remove(h); nh.append(rq)
                    rec(npl, nh, moved | {q}, movelist + [(q, rq, h)], depth + 1)
        rec(place, holes0, set(), [], 0)
        _, npl, asg, mv = best[0]
        filled = collections.Counter(v for v in asg.values()) + collections.Counter(h for _, _, h in mv)
        left = collections.Counter(holes0) ; left.subtract(filled)   # places still empty after this change
        red_holes[:] = [h for h in dict.fromkeys(red_holes) for _ in range(max(0, min(left[h], red_holes.count(h))))]
        for q, rq, h in mv: tl[q].append((t, h))
        place = npl
        for o in ons:
            place[o] = asg.get(o, "Other"); tl[o] = [(t, place[o])]
        if log and (mv or any(v == "Other" for v in asg.values())):
            moves.append((m[side], m["mw"], f"{t}': " + ", ".join(f"{nm(f)} off" for f in offs) + "; " + ", ".join(f"{nm(q)} {rq}→{h}" for q, rq, h in mv) + "; " + ", ".join(f"{nm(o)} {asg.get(o)}" for o in ons) + (" (nobody fits)" if any(v == "Other" for v in asg.values()) else "")))
        if t in fix:   # the admin's shape after the subs at that minute
            for nm_, r_ in fix[t].items():
                q = next((q for q in place if names.get(q, (q,))[0] == nm_), None)
                if q and place[q] != r_:
                    place[q] = r_
                    if tl[q][-1][0] == t: tl[q][-1] = (t, r_)
                    else: tl[q].append((t, r_))
    em = {}
    for pid, parts in tl.items():
        end = offt.get(pid, 90); d = collections.Counter()
        for k, (t0, r) in enumerate(parts):
            t1 = parts[k + 1][0] if k + 1 < len(parts) else end
            d[r] += max(0, min(t1, end) - t0)
        em[pid] = d
    evmin[(m[side], m["kickoff"])] = em
    return starters, tl
for m in last.values():
    if not m.get("lineups") or not m.get("events"): continue
    for side, key in (("home", "homeTeam"), ("away", "awayTeam")): side_timeline(m, side, key, log=False)
for m in pl.values():
    if not m.get("lineups") or not m.get("events") or m["mw"] >= GW: continue
    g = m["mw"]
    for side, key in (("home", "homeTeam"), ("away", "awayTeam")):
        clubgws[m[side]].append(g)
        place, tl = side_timeline(m, side, key)
        for pid, r in place.items():
            if r != "Other": slots[(m[side], g)][r] += 1
        # his FPL minutes over his time on the pitch, place by place
        for pid, parts in tl.items():
            M = mins_of(pid, g)
            if M <= 0: continue
            start = parts[0][0]; end = start + M
            d = collections.Counter()
            for k, (t0, r) in enumerate(parts):
                t1 = parts[k + 1][0] if k + 1 < len(parts) else end
                d[r] += max(0, min(t1, end) - max(t0, start))
            if sum(d.values()) <= 0: d[parts[-1][1]] = M
            k_ = M / sum(d.values()); seg[(pid, g)] = {r: v * k_ for r, v in d.items()}
W = [6, 5, 4, 3, 2, 1]
H = ['<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>xMin by position</title><style>',
     'body{font-family:system-ui,-apple-system,sans-serif;margin:16px;max-width:980px;color:#1f2937}h1{font-size:20px}h2{margin-top:30px;font-size:18px}nav a{margin-right:10px;font-size:13px}',
     'table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:4px 6px;border-bottom:1px solid #eee;vertical-align:middle}th{background:#f3f4f6;position:sticky;top:0;text-align:left}td.n,th.n{text-align:right;width:80px}td.big{font-weight:700;font-size:14px}',
     'tr.pos td{background:#e8eef7;font-weight:700}tr.pos td.n{font-size:14px}.over{color:#b91c1c}.under{color:#b45309}.c{display:inline-block;min-width:40px;margin:1px 2px;padding:2px 4px;border-radius:4px;text-align:center;font-size:11px;line-height:1.2}.c small{display:block;font-size:10px;color:#6b7280}',
     '.here{background:#cdeed8;font-weight:700}.else{background:#eef2f7;color:#475569}.zero{background:#f3f4f6;color:#9ca3af}.fl{color:#b91c1c;font-size:12px}.chg{font-size:12px}.chg.sub{color:#1e40af;font-weight:600}.pref{font-size:12px;color:#1e40af;background:#f5f8ff}.up{color:#15803d}.down{color:#b45309}.meta{color:#6b7280;font-size:12px;font-weight:400}.shape{font-size:15px;font-weight:600;color:#1e40af;background:#eef2ff;border-radius:6px;padding:2px 8px;margin-left:6px}</style></head><body>',
     f'<h1>xMin by position · GW{GW}</h1>',
     '<p class="meta">Each player\'s xMin for GW' + str(GW) + ' split over the places he played in the 6 matches of his xMin formula, by minutes weighted 6-5-4-3-2-1 (newest 6). '
     'A starter\'s minutes count in his place. A sub takes the place of the man he replaced if he has started there twice or more; if not, a man on the pitch who has moves there and the sub takes his place (Lindelöf off, Cash on: Harwood-Bellis RB to RCB, Cash RB); if nobody fits, a like-for-like sub takes the place, any other goes under Other. A man moved during a match has his minutes split at the time of the change. '
     'The chips are his minutes in those 6 matches, oldest to newest: green = in this place, grey-blue = another place (named), grey = 0. '
     'Each position line: the sum of the players\' xMin there, against the minutes the club has given that place over its last 6 matches (90 for a place it always fills, 180 for two CMs and so on): red when the sum is over by 10+, amber when under by 10+. Fitted: where a place has too many minutes because a player is back (he missed some of the club&#39;s last 6 and is fit now), the others give way, the last in the pecking order first (the sub with the fewest minutes there), then up, then the regulars; where it has too few because a player is out, a regular out: the next men share his minutes by their xMin in that place, each up to 90 there, giving up minutes elsewhere to stay within 90 in all; a few minutes short: the top man there takes them, up to 90 in all.</p>']
clubs = sorted(s2c.items(), key=lambda x: x[1])
H.append("<nav>" + "".join(f'<a href="#{html.escape(c)}">{html.escape(c)}</a>' for _, c in clubs) + "</nav>")
FILL_ORDER_NOTE = []
shape_note = []
covers = []
for short, club in clubs:
    gws = sorted(set(clubgws[club]))
    last6 = gws[-6:]; cap = collections.Counter()
    for g, w in zip(reversed(last6), W):
        for r, n in slots[(club, g)].items(): cap[r] += n * w / sum(W[:len(last6)])
    # the club's main shape: each place's weighted number of starters over its last 6, rounded to whole places
    # (Brentford had no AM in GW13 only: 0.86 of an AM is still its AM, 90 minutes, not 77)
    cap_raw = dict(cap)
    cap = collections.Counter({r: 90 * round(v) for r, v in cap.items() if round(v) > 0})
    if sum(cap.values()) != 990: shape_note.append((club, {r: round(v, 2) for r, v in cap_raw.items()}))
    info = {}   # pid -> dict
    subtag = {}
    guess = set()
    contrib = collections.defaultdict(list)   # pid -> [(gw, place, weighted minutes)]
    totw = {}
    covtag = {}
    xm = collections.defaultdict(dict)   # place -> pid -> xMin by the formula
    outw = collections.defaultdict(dict)   # place -> pid out -> his usual minutes there
    for p in [x for x in L["players"] if x["team"] == short]:
        xmin = (p.get("by") or {}).get("xmin") or 0
        pid, why, pm = p["id"], p.get("pastWhy") or {}, p.get("pastMin") or {}
        win = [g for g in reversed(gws) if not why.get(str(g))][:6][::-1]
        mw = {g: w for g, w in zip(reversed(win), W)}
        byp = collections.Counter()
        for g in win:
            mn = sum(pm.get(str(g)) or [0])
            if mn > 0:
                sg = seg.get((pid, g)) or {"Other": mn}
                for r_, v_ in sg.items():
                    byp[r_] += mw[g] * mn * v_ / sum(sg.values()); contrib[pid].append((g, r_, mw[g] * mn * v_ / sum(sg.values())))
        tot = sum(byp.values())
        last6s = sorted(sheets[club])[-6:]
        bench_n = sum(1 for ko, lab, st, sq in last6s if pid in sq and pid not in st)
        # weighted 6-5-4-3-2-1 like everything else: on the bench in the latest match counts 6, the oldest 1
        bench_w = sum(w for w, (ko, lab, st, sq) in zip(range(7 - len(last6s), 7), last6s) if pid in sq and pid not in st)
        # back from injury just now: out for the club's latest match and fit (or doubtful) for this one (J.Araujo,
        # out GW1-16); a man back some weeks who has not even made the bench since (Milosavljević, back GW12) is not
        # back from injury: 6 club matches to make a bench; out (injury, ban, flag) in any of the club's last 6 and fit now
        # keeps him; once 6 matches have gone by since and he has not made a bench, he goes until he does
        just_back = any(w in ("i", "b", "m", "d") for g in gws[-6:] for w in (why.get(str(g)) or [])) and p.get("status", "a") in ("a", "d")
        def used(Rs):   # only places the club uses now (no 'CB' for a back four): CB → both centre-backs, else the same line
            out_ = []
            for R in Rs:
                if cap.get(R, 0) > 0: out_.append(R); continue
                alt = {"CB": ["RCB", "LCB"], "RCB": ["CB"], "LCB": ["CB"], "AM": ["CM"], "CM": ["AM"]}.get(R, [])
                alt = [A for A in alt if cap.get(A, 0) > 0] or [A for A in PORDER[:-1] if cap.get(A, 0) > 0 and PLINE.get(A) == PLINE.get(R)][:2]
                out_ += alt
            return list(dict.fromkeys(out_))
        # minutes in a place the club no longer uses (CB of an old back three) go to the used place he plays most
        for R in [R for R in byp if R != "Other" and cap.get(R, 0) <= 0]:
            alts = used([R])
            if alts:
                tgt = max(alts, key=lambda A: can[pid][A]); byp[tgt] += byp.pop(R)
        if tot == 0 and p["name"] not in SIM_BACK:
            # no minutes in his 6: on the bench at least once in the club's last 6 → a sub, in every place he plays well;
            # back from injury → his usual place; otherwise (3rd keeper, youngsters never named) left off the page
            if bench_n or just_back:
                pl_ = [R for R in can[pid] if plays(pid, R)] or [R for R in can[pid] if can[pid][R] >= 1]
                if not pl_:   # never started: where he played when he came on (Soler: LB twice, RB once)
                    sub_n, sub_min = collections.Counter(), collections.Counter()
                    for em_ in evmin.values():
                        for R, v in (em_.get(pid) or {}).items():
                            if R != "Other" and v > 0: sub_n[R] += 1; sub_min[R] += v
                    if sub_n: pl_ = [max(sub_n, key=lambda R: (sub_n[R], sub_min[R]))]   # the most appearances, then minutes
                if not pl_:   # no start, no sub appearance: only his FPL position (J.Araujo) — a guess, not a cover
                    pl_ = ["GK"] if LINE.get((own.get(pid) or {}).get("pos")) == "GK" else [{"DEF": "CB", "MID": "CM", "FWD": "ST"}.get(LINE.get((own.get(pid) or {}).get("pos")), "CM")]
                    if pl_ != ["GK"]: guess.add(pid)   # a keeper is a keeper
                for R in used(pl_): byp[R] = 0
                if bench_n: subtag[pid] = f"on the bench {bench_n} of the last 6 ({bench_w}/21)"
                if pid in guess: subtag[pid] = (subtag.get(pid, "back from injury") + "; place unknown, FPL " + str(LINE.get((own.get(pid) or {}).get("pos"))))
            else:
                continue
        stt = p.get("status", "a")
        if p["name"] in SIM_OUT: stt = "i"; xmin = 0
        if p["name"] in SIM_BACK:
            stt = "a"; xmin = p.get("minUsual") or 0
            if tot == 0:   # his last matches before the injury: his usual place
                byp = collections.Counter({max(can[pid], key=can[pid].get) if can[pid] else "CM": 1.0}); tot = 1.0
            why = dict(why); why[str(last6[-1])] = why.get(str(last6[-1])) or ["i"]
        out = stt in ("i", "s", "n", "u") or (stt == "d" and xmin < 1)
        back = not out and any(why.get(str(g)) for g in last6)   # missed some of the club's last 6, fit now
        info[pid] = dict(p=p, win=win, pm=pm, xmin=xmin, out=out, back=back, stt=stt, bench=bench_w,
                         there=min(1.0, xmin / p["minUsual"]) if p.get("minUsual") else 0.0)
        totw[pid] = tot
        for P_, v in byp.items():
            xm[P_][pid] = xmin * v / tot if tot else 0.0
            if out: outw[P_][pid] = (p.get("minUsual") or 0) * v / tot if tot else 0.0   # what he would play there if fit
            elif stt == "d" and tot:   # doubtful: the part his flag takes off counts as missing (Virgil at 25%)
                miss = max(0.0, (p.get("minUsual") or 0) - xmin) * v / tot
                if miss > 0: outw[P_][pid] = miss
    why_ = collections.defaultdict(dict)   # place -> pid -> note
    # minutes played out of place only because that place's regular was missing go back to the man's own place once
    # the regular is fit (GW15 Brentford, Ajer out: Van den Berg LCB→RCB, Janelt CM→LCB; with Ajer back, Van den Berg's
    # minutes that day count at LCB and Janelt's at CM, so neither loses minutes to the other)
    # a man out counts with the minutes he would play if fit (Araujo, banned, is still Liverpool's RB: Szoboszlai's RB
    # minutes in GW16 stay at RB while Araujo is out)
    worth = lambda P_, q: xm[P_].get(q, 0) + outw[P_].get(q, 0)
    home = {}
    for q in info:
        pl_q = {P_: worth(P_, q) for P_ in xm if q in xm[P_] and P_ != "Other" and worth(P_, q) > 0}
        if pl_q: home[q] = max(pl_q, key=pl_q.get)
    regular = {}
    for P_ in xm:
        own_ = [q for q in xm[P_] if home.get(q) == P_]
        # a regular is a man who plays there most of the time (45+): a fit one first (Van den Berg, not Collins who is
        # out); if the only one is out (Araujo at RB), he is the regular and the cover minutes stay where they were played
        fit_ = [q for q in own_ if not info[q]["out"] and worth(P_, q) >= 45]
        out_ = [q for q in own_ if info[q]["out"] and worth(P_, q) >= 45]
        if fit_: regular[P_] = max(fit_, key=lambda q: worth(P_, q))
        elif out_: regular[P_] = max(out_, key=lambda q: worth(P_, q))
    moved_back = []
    for q, items in contrib.items():
        if q not in home or not totw.get(q) or info[q]["out"]: continue
        shift = collections.Counter()
        for g, R, v in items:
            if R in ("Other", home[q]) or R not in regular: continue
            r = regular[R]
            if r == q or info[r]["out"]: continue
            if (seg.get((r, g)) or {}).get(R, 0) < 45:   # the regular did not play that place that day
                shift[R] += v
        for R, v in shift.items():
            mv = info[q]["xmin"] * v / totw[q]
            xm[R][q] -= mv; xm[home[q]][q] = xm[home[q]].get(q, 0) + mv
            if mv >= 0.5: moved_back.append((club, q, R, home[q], mv))
            why_[home[q]][q] = (why_[home[q]].get(q, "") + "; " if why_[home[q]].get(q) else "") + f"+{mv:.0f} back from {R}"
    adj = {P_: dict(d) for P_, d in xm.items()}
    total = collections.Counter()
    for P_, d in xm.items():
        for pid, v in d.items(): total[pid] += v
    prefs = {}   # place -> text
    fixed = collections.defaultdict(set)
    for P_ in PORDER[:-1]:
        d = adj.get(P_) or {}
        ret = [q for q in d if info[q]["back"] and xm[P_][q] >= 20]
        if not ret: continue
        # a man back from an absence the admin set (Palmer, ill) who was the club's regular here (60+ of his minutes
        # here by the formula) just takes his place back: no who-plays check, the men who covered for him give way from the bottom up
        admin = lambda q: any("m" in (info[q]["p"].get("pastWhy") or {}).get(str(g), []) for g in gws[-6:])   # an absence the admin set
        if all(xm[P_][q] >= 60 and admin(q) for q in ret):
            prefs[P_] = ", ".join(info[q]["p"]["name"] for q in ret) + " back as the regular here: the men who covered give way"
            continue
        k = max(1, round(cap.get(P_, 90) / 90))
        # he is up against the men who would lose the place to him: the k-th and next in the pecking order of the
        # others (one place: the man playing there now; two CMs back to Rice: the 3rd and 4th CM, not Bruno beside him)
        # the pecking order of the others: their xMin in all (Szoboszlai, 86, above Nyoni, who filled in for Mac Allister)
        others = sorted([q for q in d if q not in ret and not info[q]["out"] and xm[P_][q] > 0], key=lambda q: (-info[q]["xmin"], -xm[P_][q]))
        inc = [q for q in others[k - 1:k + 1] if xm[P_][q] >= 1]   # men with next to no minutes here are not in it (Osman)
        if not inc: continue
        grp = ret + inc
        # the matches with all of them on the team sheet, newest last; matches red for any of them left out; 1 dummy match before them (the man playing
        # now 2/3, the one back 1/3 of a place), then the latest 6 weighted 6-5-4-3-2-1
        # a match left out of the formula for any of them (red on the Minutes page: injury, back on reduced minutes...) says nothing of who the coach prefers
        red_ = lambda lab: lab.startswith("GW") and any((info[q]["p"].get("pastWhy") or {}).get(lab[2:]) for q in grp)
        ref = [(lab, {q: (evmin.get((club, ko)) or {}).get(q, {}).get(P_, 0) for q in grp}) for ko, lab, st, sq in sorted(sheets[club]) if all(q in sq for q in grp) and not red_(lab)]
        dummy = {q: 30.0 for q in ret}   # the place he left, in minutes: 60 to the men who took it, 30 to him
        share = {q: xm[P_][q] for q in inc}; tot_ = sum(share.values())
        for q in inc: dummy[q] = 60.0 * share[q] / tot_
        seq = [("dummy", dummy)] + ref   # one dummy match, pushed out by the 6th real one
        seq = seq[-6:]
        ww = W[:len(seq)][::-1]
        rate = {q: sum(w * r[q] for w, (_, r) in zip(ww, seq)) / sum(ww) for q in grp}
        for q in grp:   # rate: his weighted minutes in this place over those 6 matches
            new_ = rate[q] * info[q]["there"]
            if q not in ret: new_ = min(new_, xm[P_][q])   # the men he is up against can only lose minutes to him, not gain
            total[q] += new_ - d[q]; d[q] = new_
            if q in ret: fixed[P_].add(q)   # only the man back is kept; the others still give way, last in the order first
            why_[P_][q] = f"{rate[q]:.0f} min here when all fit"
        labs = [lab for lab, _ in seq]
        prefs[P_] = (" vs ".join(info[q]["p"]["name"] for q in grp) + f": {len(labs)} matches (" + ", ".join(labs) + ") → " +
                     ", ".join(f"{info[q]['p']['name']} {rate[q]:.0f} min" for q in grp))
    def note(P_, q, t):
        why_[P_][q] = (why_[P_][q] + "; " if why_[P_].get(q) else "") + t
    promoted = {}   # pid -> the place he takes over for a man out
    for _pass in range(6):
        changed = False
        for P_ in PORDER[:-1]:
            c = cap.get(P_, 0)
            if c <= 0 and P_ not in adj: continue
            d = adj.setdefault(P_, {})
            s_ = sum(d.values())
            if s_ > c + 0.5:   # too many minutes: someone is back; the others give way, the last in the pecking order first, then up
                ex = s_ - c
                # straight up from the bottom of the pecking order (Brentford CM, Janelt back from LCB: Jensen, then
                # Yarmoliuk, then M.Sangaré). The order: the formula's minutes here, but for a man back from injury the
                # minutes the who-plays check gave him (his formula is from before); a man just moved in for a man out stays
                ret = [q for q in d if promoted.get(q) == P_ and d[q] > 0]
                rank = lambda q: d[q] if (info[q]["back"] or q in fixed[P_]) else xm.get(P_, {}).get(q, d[q])
                order = sorted([q for q in d if q not in ret], key=rank) + sorted(ret, key=lambda q: d[q])
                backs = [info[r]["p"]["name"] + " back" for r in d if (info[r]["back"] or r in fixed[P_]) and d[r] > 0] + \
                        [info[r]["p"]["name"] + " " + re.search(r"back from \w+", why_[P_][r]).group(0) for r in d if "back from" in why_[P_].get(r, "")]
                for q in order:
                    if ex <= 0.01: break
                    cut = min(d[q], ex); d[q] -= cut; total[q] -= cut; ex -= cut
                    if cut >= 0.5: note(P_, q, f"−{cut:.0f}" + (f" ({', '.join(backs)})" if backs else "")); changed = True
            elif s_ < c - 0.5:   # minutes missing
                need = c - s_
                # a regular out (45+ usual minutes there between them: Lindelöf) means the next man takes over; a man long
                # out who hardly played there (Sanchez, 18' in GW6) does not, the place is just a few minutes short
                outs = [q for q in d if (info[q]["out"] or info[q]["stt"] == "d") and outw[P_].get(q, 0) > 0]
                if sum(outw[P_].get(q, 0) for q in outs) < 45: outs = []
                more = sorted([q for q in info if q not in d and not info[q]["out"] and plays(q, P_)], key=lambda q: -can[q][P_])
                if outs:
                    # a man out: the next man takes over his place in full (Lindelöf out: Harwood-Bellis 90 at RCB),
                    # and gives up his minutes elsewhere; the top of the pecking order first, the regulars there kept as they are
                    # the next men share the missing minutes by their xMin there (McGinn 6 : Barkley 2), each up to 90 in
                    # that place (Kamara tops up first to 90, the rest goes on); what he gains here he gives up elsewhere
                    names_out = ", ".join(info[q]["p"]["name"] for q in outs)
                    # a man already moved up to cover another place still shares here, within his 90 in all (Gonzalo: AM for
                    # King, and RW where he has minutes)
                    pool = {q: d[q] for q in d if not info[q]["out"] and info[q]["stt"] != "d" and d[q] > 0}
                    # and men who have lost minutes elsewhere (their xMin minus what they have now) and have started here:
                    # Chelsea, Colwill out at LCB, Lacroix back at RCB: Acheampong's lost RCB minutes go to LCB
                    later = {}
                    for q in info:
                        spare = info[q]["xmin"] - total[q]
                        if spare > 1 and can[q][P_] >= 1 and not info[q]["out"] and info[q]["stt"] != "d" and q not in guess and not (q in promoted and promoted[q] != P_):
                            if q not in pool: later[q] = spare   # only after the men with xMin here have taken what they can
                    FAM = {"RCB": ("RCB", "CB", "LCB"), "CB": ("RCB", "CB", "LCB"), "LCB": ("RCB", "CB", "LCB"), "RW": ("RW", "LW"), "LW": ("RW", "LW")}.get(P_, (P_,))
                    if not pool and not later:   # nobody here with minutes: men who have started here or next to it (a centre-back
                        # either side: Gomez, RCB twice, for Virgil at LCB), the most starts first; he moves up from where he plays now
                        pool = {q: float(sum(can[q][R] for R in FAM)) for q in info if not info[q]["out"] and info[q]["stt"] != "d" and q not in guess
                                and sum(can[q][R] for R in FAM) >= 1 and not (q in promoted and promoted[q] != P_)}
                    if not pool:   # then the same line; a man whose place is only a guess (J.Araujo) last of all
                        pool = {q: 1.0 for q in info if not info[q]["out"] and info[q]["stt"] != "d" and q not in guess and LINE.get((own.get(q) or {}).get("pos")) == PLINE.get(P_)
                                and not (q in promoted and promoted[q] != P_) and total[q] < 89}
                    # a doubtful man (Mitchell, 50%) keeps the minutes his flag leaves him; he takes more only if nobody else can
                    if not pool:
                        pool = {q: 1.0 for q in guess if q in d and not info[q]["out"]}
                    gain = collections.Counter()
                    # first the men who are not a regular somewhere else (45+ minutes in another place): Fulham CM,
                    # Charles out: Cairney before Iwobi, who plays out wide; the regulars elsewhere only for what is left
                    busy_ = lambda q: any(adj[R].get(q, 0) >= 45 for R in adj if R != P_)
                    pool.update(later)
                    for tier in ([q for q in pool if not busy_(q) and q not in later], [q for q in later if not busy_(q)], [q for q in pool if busy_(q)]):
                        for _ in range(10):
                            live = {q: pool[q] for q in tier if d.get(q, 0) + gain[q] < 90 - 0.01 and not (q in promoted and promoted[q] != P_ and total[q] + gain[q] >= 90 - 0.01)}
                            if need <= 0.5 or not live: break
                            tw = sum(live.values()); step = need
                            for q, w in live.items():
                                cap_q = 90 - d.get(q, 0) - gain[q]
                                if q in promoted and promoted[q] != P_: cap_q = min(cap_q, 90 - total[q] - gain[q])
                                add = max(0.0, min(step * w / tw, cap_q)); gain[q] += add; need -= add
                    for q, add in gain.items():
                        if add < 0.5: continue
                        d[q] = d.get(q, 0) + add; total[q] += add; promoted[q] = P_; changed = True
                        note(P_, q, f"+{add:.0f} ({names_out} out)")
                        over = total[q] - 90   # he cannot play more than 90 in all: his minutes elsewhere go
                        if over > 0.01:
                            elsewhere = {R: adj[R][q] for R in adj if R != P_ and adj[R].get(q, 0) > 0}
                            tot_e = sum(elsewhere.values())
                            for R, v in elsewhere.items():
                                cut = min(v, over * v / tot_e); adj[R][q] -= cut; total[q] -= cut
                                if cut >= 0.5: note(R, q, f"−{cut:.0f} (to {P_} for {names_out})")
                else:   # short with nobody out: shared by their xMin here (Chelsea RB: Palestra and Gusto), each up to 90 in all
                    # a doubtful man (Rudoni, 75%) gets no top-up: the minutes his flag takes off go to the others
                    pool = {q: d[q] for q in d if not info[q]["out"] and info[q]["stt"] != "d" and q not in guess and d[q] > 0}
                    for q in info:   # men who have lost minutes elsewhere and have started here, as above
                        spare = info[q]["xmin"] - total[q]
                        if spare > 1 and can[q][P_] >= 1 and not info[q]["out"] and info[q]["stt"] != "d" and q not in guess:
                            pool[q] = pool.get(q, 0) + spare
                    gain = collections.Counter()
                    for _ in range(10):
                        live = {q: w for q, w in pool.items() if total[q] + gain[q] < 90 - 0.01}
                        if need <= 0.01 or not live: break
                        tw = sum(live.values()); step = need
                        for q, w in live.items():
                            add = min(step * w / tw, 90 - total[q] - gain[q]); gain[q] += add; need -= add
                    for q in more:   # then men who play here, if the ones here are all at 90
                        if need <= 0.01: break
                        add = min(max(0.0, 90 - total[q] - gain[q]), need); gain[q] += add; need -= add
                    for q, add in gain.items():
                        if add < 0.5: continue
                        d[q] = d.get(q, 0) + add; total[q] += add; changed = True
                        note(P_, q, f"+{add:.0f}")
        if not changed: break
    # the formation the Premier League gives for each team sheet: the one with the most weight over the last 6
    fw = collections.Counter()
    for w, m_ in zip(W, sorted([m_ for m_ in pl.values() if m_.get("lineups") and m_["mw"] < GW and club in (m_["home"], m_["away"])], key=lambda m_: m_["kickoff"], reverse=True)[:6]):
        f_ = ((m_["lineups"].get("home_team" if m_["home"] == club else "away_team") or {}).get("formation") or {}).get("formation")
        if f_: fw[f_] += w
    n_ = lambda *Ps: sum(cap.get(P, 0) // 90 for P in Ps)
    dfn, cmn, amn, wn, stn = n_("RB", "RCB", "CB", "LCB", "LB"), n_("CM"), n_("AM"), n_("RW", "LW"), n_("ST")
    if dfn == 5:   # three centre-backs: the full-backs are wing-backs (5-2-3 is a 3-4-3)
        dfn, cmn = 3, cmn + 2
    shape = f"{dfn}-{cmn}-{amn + wn}-{stn}" if amn else f"{dfn}-{cmn}-{wn + stn}" if wn else f"{dfn}-{cmn}-{stn}"
    if fw: shape = fw.most_common(1)[0][0]
    H.append(f'<h2 id="{html.escape(club)}">{html.escape(club)} <span class="shape">{shape}</span></h2><table><tr><th>Player</th><th>Minutes in the 6 matches of his xMin</th><th class="n">xMin here (formula)</th><th class="n">xMin here (fitted)</th><th>Change</th></tr>')
    for P_ in PORDER:
        if P_ not in adj or not adj[P_]: continue
        t0 = sum(xm.get(P_, {}).values()); t1 = sum(adj[P_].values()); c = cap.get(P_, 0)
        cls = lambda t: "" if P_ == "Other" else "over" if t > c + 10 else "under" if t < c - 10 else ""
        H.append(f'<tr class="pos"><td colspan="2">{P_} <span class="meta">· the club\'s main shape over its last 6: {c:.0f}</span></td><td class="n {cls(t0)}">{t0:.0f}</td><td class="n {cls(t1)}">{t1:.0f}</td><td></td></tr>')
        # a place with one fit man only (Gabriel at LCB): a cover from the men on this page, the first who fits:
        # 1) started here the latest time that man was out of the XI (this season or last); 2) has started here, the most;
        # 3) same line, started next to it. Not a regular elsewhere if anyone else fits.
        fitm = [q for q in adj[P_] if not info[q]["out"] and q not in guess]
        if P_ != "Other" and c > 0 and len(fitm) <= 1:
            only = fitm[0] if fitm else None
            busy = lambda q: any(adj[R].get(q, 0) >= 45 for R in adj if R != P_)
            cov, cwhy = None, ""
            for strict in (True, False):
                if cov: break
                ok = lambda q: q in info and q != only and not info[q]["out"] and not (strict and (busy(q) or q in guess))
                if only:
                    for ko, lab, st, sq in sorted(sheets[club], reverse=True):
                        if only in st: continue
                        q = next((q for q, r in st.items() if r == P_ and ok(q)), None)
                        if q and only in sq | set(st) or q and any(only in sq2 for _, lab2, _, sq2 in sheets[club] if lab2.startswith("last") == lab.startswith("last")):
                            cov, cwhy = q, f"started here in {lab} with {info[only]['p']['name']} out of the XI"; break
                if not cov:
                    # has started here, once is enough here (a place with one man only: Diakité, LCB once)
                    pool = sorted([q for q in info if ok(q) and can[q][P_] >= 1], key=lambda q: (-can[q][P_], -info[q]["xmin"]))
                    if pool: cov, cwhy = pool[0], f"has started here {can[pool[0]][P_]} time" + ("s" if can[pool[0]][P_] > 1 else "")
                if not cov and only:   # the men who came on when he went off: 2+ times, or once in a one-for-one change
                    repl, single = collections.Counter(), collections.Counter()   # (Everton, Barry: Alcaraz 3, Johnson 2 incl. GW9 alone)
                    for m_ in pl.values():
                        if not m_.get("events") or m_["mw"] >= GW or club not in (m_["home"], m_["away"]): continue
                        key_ = "homeTeam" if m_["home"] == club else "awayTeam"
                        subs_m = [x for x in (m_["events"].get(key_) or {}).get("subs") or [] if str(x.get("playerOnId")) not in ("None", "")]
                        for s_ in subs_m:
                            on_ = "c" + str(s_["playerOnId"])
                            # a defender on for a forward is shutting up shop, not a replacement: not counted
                            parks = is_back(on_) and LINE.get((own.get("c" + str(s_["playerOffId"])) or {}).get("pos")) == "FWD"
                            if "c" + str(s_["playerOffId"]) == only and ok(on_) and not parks:
                                repl[on_] += 1
                                if sum(1 for x in subs_m if minute(x["time"]) == minute(s_["time"])) == 1: single[on_] += 1
                    keep = sorted([q for q in repl if repl[q] >= 2 or single[q]], key=lambda q: (-repl[q], -info[q]["xmin"]))
                    if keep:
                        cov = keep[0]
                        for q in keep:
                            w_ = f"came on for {info[only]['p']['name']} {repl[q]} time" + ("s" if repl[q] > 1 else "") + (f", {single[q]} of them one for one" if single[q] else "")
                            if q != cov:
                                adj[P_].setdefault(q, 0.0)
                                why_[P_][q] = (why_[P_].get(q) + "; " if why_[P_].get(q) else "") + "cover · " + w_
                                covers.append((club, P_, info[only]["p"]["name"], info[q]["p"]["name"], w_))
                            else: cwhy = w_
                if not cov:
                    near = [q for q in info if ok(q) and LINE.get((own.get(q) or {}).get("pos")) == PLINE.get(P_)]
                    near.sort(key=lambda q: (-sum(can[q][R] for R in can[q] if PLINE.get(R) == PLINE.get(P_)), -info[q]["xmin"]))
                    if near: cov, cwhy = near[0], "same line"
            if cov:
                adj[P_].setdefault(cov, 0.0)
                why_[P_][cov] = (why_[P_].get(cov) + "; " if why_[P_].get(cov) else "") + "cover · " + cwhy
                covers.append((club, P_, info[only]["p"]["name"] if only else "-", info[cov]["p"]["name"], cwhy))
        if P_ in prefs: H.append(f'<tr><td colspan="5" class="pref">Who plays (weighted minutes here in the 6 matches with all of them fit): {html.escape(prefs[P_])}</td></tr>')
        if P_ in prefs: print(club, P_, prefs[P_], {info[q]["p"]["name"]: round(adj[P_][q]) for q in adj[P_] if adj[P_][q] >= 1})
        # at equal minutes here: his xMin in all, then a man who has started here before a guess (Diakité above J.Araujo)
        for pid in sorted(adj[P_], key=lambda q: (-round(adj[P_][q], 1), info[q]["out"], -round(info[q]["xmin"], 1), -info[q]["bench"], q in guess, -can[q][P_], -xm.get(P_, {}).get(q, 0))):
            I = info[pid]; p = I["p"]
            fl = f' <span class="fl">{html.escape((p.get("news") or I["stt"])[:50])}</span>' if I["stt"] != "a" else ""
            chips = []
            for g in I["win"]:
                mn = sum(I["pm"].get(str(g)) or [0]); sg = seg.get((pid, g)) or {"Other": mn}
                hh = sg.get(P_, 0) * mn / max(sum(sg.values()), 1e-9)
                k, lab = ("zero", "0") if mn == 0 else ("here", str(round(mn))) if hh >= mn - 0.5 else ("here", f"{round(hh)}/{round(mn)}") if hh > 0.5 else ("else", f"{round(mn)} {max(sg, key=sg.get)}")
                chips.append(f'<span class="c {k}"><small>GW{g}</small>{lab}</span>')
            x0 = xm.get(P_, {}).get(pid, 0.0); x1 = adj[P_][pid]
            note = why_[P_].get(pid, "") or covtag.get((pid, P_), "") or (f"sub · {subtag[pid]}" if pid in subtag else "")
            H.append(f'<tr><td>{html.escape(p["name"])}{fl}</td><td>{"".join(chips)}</td><td class="n">{x0:.0f}</td><td class="n big">{x1:.0f}</td><td class="{"chg sub" if note.startswith("sub") or "cover ·" in note else "chg up" if note.startswith("+") else "chg down" if note else ""}">{html.escape(note)}</td></tr>')
    H.append("</table>")
H.append("</body></html>")
open("xmin_by_position.html", "w").write("\n".join(H)); print("ok")
for x in shape_note: print("SHAPE", *x)
for x in covers: print("COVER", *x)
print("moves", len(moves), "nobody", sum(1 for x in moves if "nobody" in x[2]))
