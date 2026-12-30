import re
"""Back to basics, per club:
1. every player goes in the places of his usual minutes (minUsual split by the places he played in the 6 matches of
   his xMin), ranked high to low;
2. each place but CM gets at least one sub: if only one man has usual minutes there, the man with the most xMin in
   all who plays the place well (2+ starts there this season or last; a winger either wing);
3. if none, the man with the most bench points (6-5-4-3-2-1 over the club's last 6) who plays it well, or has started
   there once."""
src = open("xmin_by_pos.py").read()
exec(src[:src.index("FILL_ORDER_NOTE = []")])
import html, collections, itertools
PORDER2 = ["GK", "RB", "RCB", "CB", "LCB", "LB", "CM", "AM", "RW", "LW", "ST", "Other"]
H = ['<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Usual minutes by position</title><style>',
     'body{font-family:system-ui,-apple-system,sans-serif;margin:16px;max-width:1000px;color:#1f2937}h1{font-size:20px}h2{margin-top:30px;font-size:18px}nav a{margin-right:10px;font-size:13px}',
     'table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:4px 6px;border-bottom:1px solid #eee;vertical-align:middle}th{background:#f3f4f6;position:sticky;top:0;text-align:left}td.n,th.n{text-align:right;width:80px}td.big{font-weight:700;font-size:14px}',
     'tr.pos td{background:#e8eef7;font-weight:700}.c{display:inline-block;min-width:40px;margin:1px 2px;padding:2px 4px;border-radius:4px;text-align:center;font-size:11px;line-height:1.2}.c small{display:block;font-size:10px;color:#6b7280}',
     '.here{background:#cdeed8;font-weight:700}.subin{background:#ffe4e6;color:#be123c;font-weight:700}.moved{background:#fff1c7;color:#a16207;font-weight:700}.else{background:#eef2f7;color:#475569}.zero{background:#f3f4f6;color:#6b7280}.out{background:#fff;border:1px solid #e5e7eb;color:#9ca3af}.inj{background:#fff;border:1px solid #e5e7eb;color:#b91c1c}.fl{color:#b91c1c;font-size:12px}.meta{color:#6b7280;font-size:12px;font-weight:400}',
     '.sub{color:#1e40af;font-weight:600;font-size:12px}.shape{font-size:15px;font-weight:600;color:#1e40af;background:#eef2ff;border-radius:6px;padding:2px 8px;margin-left:6px}</style></head><body>',
     f'<h1>Usual minutes by position · GW{GW} (back to basics)</h1>',
     '<p class="meta">1. Each player in the places he STARTED in over the club\'s last 6 matches (GW11-16 for everyone, weighted 6-5-4-3-2-1, ÷21). Minutes off the bench count in a place when he has started in the place of the man he replaced: in a one-for-one change, or in a group of changes at one minute where every pair (as the Premier League pairs them) fits; a keeper on for a keeper always counts (amber chip, \'on\'); every other sub is under Other, ranked high to low. '
     '2. Then everyone else who plays the place well (started there at least once, this season or last), the most starts there first, then xMin in all. '
     ''
     'Usual = minutes if fit; red = flagged by FPL now (his xMin is lower).</p>']
H.append("<nav>" + "".join(f'<a href="#{html.escape(c)}">{html.escape(c)}</a>' for _, c in clubs) + "</nav>")
# position filter: shows only that place's group in every club
H.append('<div class="posflt" style="position:sticky;top:44px;z-index:4;background:#fff;padding:6px 0;font-size:14px">Vị trí <select id="posf" style="font:inherit;padding:3px 6px"><option value="">Tất cả</option>' + "".join(f'<option>{P_}</option>' for P_ in ["GK", "RB", "RCB", "CB", "LCB", "LB", "CM", "AM", "RW", "LW", "ST", "Other"]) + '</select></div>')
H.append("<script>document.addEventListener('DOMContentLoaded',function(){const f=document.getElementById('posf');if(!f)return;f.onchange=function(){const v=f.value;document.querySelectorAll('tr[data-pos]').forEach(tr=>{tr.style.display=(!v||tr.dataset.pos===v)?'':'none';});};});</script>")
report = []
start_at = {}   # (pid, gw) -> the place he started in, this season
sub_at = {}     # (pid, gw) -> the place he came on in: one-for-one changes only, and only if he has started there before
import json as _json, os as _os
CONFIRMED = _json.load(open("subs_confirmed.json")) if _os.path.exists("subs_confirmed.json") else {}   # "club|gw|minute|on" -> place
# a pair the admin confirmed once (Merino on for Ødegaard = AM) holds wherever the same pair comes up, in a group too
ADM_PAIR = {}
for m_ in pl.values():
    if not m_.get("lineups") or not m_.get("events") or m_["mw"] >= GW: continue
    for side_, key_ in (("home", "homeTeam"), ("away", "awayTeam")):
        sm_ = [x for x in (m_["events"].get(key_) or {}).get("subs") or [] if str(x.get("playerOnId")) not in ("None", "")]
        for x in sm_:
            o = "c" + str(x["playerOnId"]); ck = f"{m_[side_]}|{m_['mw']}|{x['time']}|{names.get(o, (o,))[0]}"
            if ck in CONFIRMED: ADM_PAIR[("c" + str(x["playerOffId"]), o)] = CONFIRMED[ck]
PARK_CONF = _json.load(open("park_confirmed.json")) if _os.path.exists("park_confirmed.json") else {}
ROT_CONF = _json.load(open("rot_confirmed.json")) if _os.path.exists("rot_confirmed.json") else {}
import adm_can; ADM_CAN = adm_can.apply(can, pl, names, GW)
SPLIT = collections.defaultdict(collections.Counter)   # (pid, gw) -> place -> minutes there
# thạo (plays a place well) = starts + times on as a sub + times moved there + the admin's virtual starts >= 1.
# Subs and moves are known only once the changes are worked out, so this run uses the last run's counts (sub_counts.json)
# as well; run it until nothing changes
_PREV = _json.load(open("sub_counts.json")) if _os.path.exists("sub_counts.json") else {}
CUR_MW = [None]   # (season, gw) of the match being worked out: a one-GW admin place counts only there
def adm_here(q, r):
    return CUR_MW[0] is not None and CUR_MW[0][0] == "this" and CUR_MW[0][1] in adm_can.ADM_GW.get((q, r), ())
# a sub or move made possible only by a one-GW admin place is kept apart (sub_gw, mv_gw): it counts for minutes and is
# shown, but never makes the man play that place in other gameweeks
sub_gw = collections.defaultdict(collections.Counter); mv_gw = collections.defaultdict(collections.Counter)
def thao(q, r, gw_ok=True):   # may be moved there on the pitch: any start, sub, move or admin place
    if gw_ok and adm_here(q, r): return True
    return can[q][r] + sum(((_PREV.get(q) or {}).get(r) or [0])[:4]) + sub_n[q][r] + sub_adm[q][r] + sub_rot[q][r] + mv_n[q][r] >= 1
def thao_in(q, r, gw_ok=True):   # may be sent on there: starts, subs and admin start/sub places only - being moved there is not enough
    pv = ((_PREV.get(q) or {}).get(r) or [0, 0, 0, 0]) + [0, 0, 0, 0]
    if gw_ok and adm_here(q, r): return True
    return can[q][r] + pv[0] + pv[1] + pv[2] + sub_n[q][r] + sub_adm[q][r] + sub_rot[q][r] >= 1
TL = collections.defaultdict(list)   # (pid, gw) -> [(minute, place)] changes in the match after kick-off
FORM_OVR_RAW = _json.load(open("form_override.json")) if _os.path.exists("form_override.json") else {}
# a value may hold a start shape and a mid-match change: "3-4-2-1;88:3-4-3"
FORM_OVR = {k: next((x for x in v.split(";") if ":" not in x), None) for k, v in FORM_OVR_RAW.items()}
FORM_MID = {k: next((x for x in v.split(";") if ":" in x), None) for k, v in FORM_OVR_RAW.items()}
# admin: a player moved during play without a substitution ({"Ipswich Town|16": [[20, "Fatawu", "RB"]]}); whoever held
# that place takes his old one
MOVE_ON = False   # hidden for now (the user's call); set True to read move_override.json again
MOVE_OVR = (_json.load(open("move_override.json")) if _os.path.exists("move_override.json") else {}) if MOVE_ON else {}
START_OVR = {}
SHAPES_ = {"4-2-3-1": ["GK", "RB", "RCB", "LCB", "LB", "CM", "CM", "RW", "AM", "LW", "ST"],
           "3-4-2-1": ["GK", "RCB", "CB", "LCB", "RB", "CM", "CM", "LB", "AM", "AM", "ST"],
           "3-4-3": ["GK", "RCB", "CB", "LCB", "RB", "CM", "CM", "LB", "RW", "LW", "ST"],
           "5-4-1": ["GK", "RB", "RCB", "CB", "LCB", "LB", "RW", "CM", "CM", "LW", "ST"],
           "4-1-3-2": ["GK", "RB", "RCB", "LCB", "LB", "CM", "RW", "AM", "LW", "ST", "ST"],
           "4-2-2-2": ["GK", "RB", "RCB", "LCB", "LB", "CM", "CM", "AM", "AM", "ST", "ST"],
           "3-2-4-1": ["GK", "RCB", "CB", "LCB", "CM", "CM", "RW", "AM", "AM", "LW", "ST"],
           "5-2-3": ["GK", "RCB", "CB", "LCB", "RB", "LB", "CM", "CM", "RW", "LW", "ST"],
           "5-3-2": ["GK", "RCB", "CB", "LCB", "RB", "LB", "CM", "CM", "CM", "ST", "ST"],
           "4-4-2": ["GK", "RB", "RCB", "LCB", "LB", "RW", "CM", "CM", "LW", "ST", "ST"],
           "4-3-3": ["GK", "RB", "RCB", "LCB", "LB", "CM", "CM", "CM", "RW", "LW", "ST"]}
GROUPS = []; ALL_LOG = []; PARK_LOG = []; HOLE_LOG = []; ADM_LOG = []; ROTATED = []; ROT_LOG = []
sub_rot = collections.defaultdict(collections.Counter)
mv_n = collections.defaultdict(collections.Counter)   # pid -> place he was moved into on the pitch by a sub rotate
sub_adm = collections.defaultdict(collections.Counter)   # pid -> place -> subs the admin confirmed there
sub_n = collections.defaultdict(collections.Counter)   # pid -> place -> one-for-one subs in that place, last season and this
for season_, m_ in [("last", x) for x in last.values()] + [("this", x) for x in pl.values()]:
    if not m_.get("lineups") or not m_.get("events") or (season_ == "this" and m_["mw"] >= GW): continue
    for side_, key_ in (("home", "homeTeam"), ("away", "awayTeam")):
        lu_ = P.to_fotmob(m_)[0]["lineup"][side_]
        SHAPE_DONE = [False]
        cur = {"c" + str(i): role_in(p_, formation_of(m_, side_)) or "Other" for i, _, p_ in lu_["starters"]}
        # admin: the club played another shape that day (Brentford GW9 BRE vs nfo: 4-2-3-1, not 4-3-3): of three central
        # midfielders the one who plays AM most is the AM
        if season_ == "this" and FORM_OVR.get(f"{m_[side_]}|{m_['mw']}") == "4-2-3-1" and sum(r == "CM" for r in cur.values()) == 3:
            cms_ = [q for q, r in cur.items() if r == "CM"]
            if len(cms_) == 3:
                am_ = max(cms_, key=lambda q: (can[q]["AM"], -abs(cms_.index(q) - 1)))
                cur[am_] = "AM"; START_OVR[(am_, m_["mw"])] = "AM"
        # any other shape: seat the eleven in the new shape's places, each where he plays most, moving as few as possible
        # (Chelsea GW6 CHE vs bou: 3-4-2-1, Acheampong RCB, Lacroix CB, Neto RB wing-back, Palmer and Rogers AM)
        elif season_ == "this" and FORM_OVR.get(f"{m_[side_]}|{m_['mw']}") in SHAPES_:
            from scipy.optimize import linear_sum_assignment as _lsa0
            sl0_ = list(SHAPES_[FORM_OVR[f"{m_[side_]}|{m_['mw']}"]])
            mn0_ = [q for q in cur]
            C0_ = [[(0 if cur[q] == r else 1) - min(can[q][r], 40) / 20 + (5 if cur[q] != r and can[q][r] < 1 else 0) + (1000 if (r == "GK") != (cur[q] == "GK") else 0) for r in sl0_] for q in mn0_]
            for x_, y_ in zip(*_lsa0(C0_)):
                q = mn0_[x_]
                if cur[q] != sl0_[y_]: cur[q] = sl0_[y_]; START_OVR[(q, m_["mw"])] = sl0_[y_]
        subs_all = (m_["events"].get(key_) or {}).get("subs") or []
        # a man off with nobody on (all subs used, GW4 Villa: Maatsen off at 83', ten men) is not a substitution
        subs_m = [x for x in subs_all if str(x.get("playerOnId")) not in ("None", "")]
        # men lost: a red card, or off with nobody on. Their place is a hole a later sub may fill
        outs_ = sorted([(minute(x["time"]), "c" + str(x["playerOffId"])) for x in subs_all if str(x.get("playerOnId")) in ("None", "")]
                       + [(minute(c_["time"]), "c" + str(c_["playerId"])) for c_ in (m_["events"].get(key_) or {}).get("cards") or [] if any(w in str(c_.get("type", "")).lower() for w in ("red", "secondyellow", "second_yellow"))])
        holes_ = []
        ST0_ = dict(cur)   # where each man started this match: moving back there is almost free
        CUR_MW[0] = (season_, m_["mw"])
        mov_ = sorted(MOVE_OVR.get(f"{m_[side_]}|{m_['mw']}", [])) if season_ == "this" else []
        def do_moves_(upto):
            while mov_ and mov_[0][0] <= upto:
                tm_, who_, r_ = mov_.pop(0)
                q_ = next((q for q in cur if names.get(q, (q,))[0] == who_), None)
                if not q_ or cur[q_] == r_: continue
                old_ = cur[q_]; p_ = next((q for q in cur if cur[q] == r_), None)
                cur[q_] = r_; TL[(q_, m_["mw"])].append((tm_, r_))
                ALL_LOG.append((m_[side_], m_["mw"], tm_, str(tm_), 1, who_, old_, who_, r_, "đổi vị trí (admin)", who_))
                if p_:
                    cur[p_] = old_; TL[(p_, m_["mw"])].append((tm_, old_))
                    ALL_LOG.append((m_[side_], m_["mw"], tm_, str(tm_), 1, names.get(p_, (p_,))[0], r_, names.get(p_, (p_,))[0], old_, "dòng phụ", who_))
        for t_, grp_ in itertools.groupby(sorted(subs_m, key=lambda x: minute(x["time"])), key=lambda x: minute(x["time"])):
            grp_ = list(grp_)
            do_moves_(t_ - 1)   # an admin move at the minute of a substitution comes right after it
            while outs_ and outs_[0][0] <= t_:
                t0_, q0_ = outs_.pop(0); h_ = cur.pop(q0_, None)
                if season_ == "this" and h_: ALL_LOG.append((m_[side_], m_["mw"], t0_, str(t0_), 0, names.get(q0_, (q0_,))[0], h_, "", "", "thẻ đỏ / rời sân", None))
                if h_ and h_ != "Other": holes_.append(h_)
            pairs_ = [("c" + str(x["playerOffId"]), "c" + str(x["playerOnId"])) for x in grp_]
            places_ = [cur.pop(f, "Other") for f, _ in pairs_]
            OFFPL = dict(enumerate(places_))   # where the men going off were playing
            OFF0 = dict(OFFPL)
            is_gk = lambda o, r: r == "GK" and LINE.get((own.get(o) or {}).get("pos")) == "GK"
            # the admin's confirmations are virtual starts only (adm_can): they make a man play a place well; every step
            # below then works it out on its own
            ckeys = [f"{m_[side_]}|{m_['mw']}|{x['time']}|{names.get(o, (o,))[0]}" for x, (f, o) in zip(grp_, pairs_)] if season_ == "this" else [None] * len(pairs_)
            # a forward on for the striker: always ST (FPL FWD, like a keeper for a keeper)
            is_fw = lambda o, r: r == "ST" and LINE.get((own.get(o) or {}).get("pos")) == "FWD"
            fitf = lambda o, r: r != "Other" and (thao_in(o, r) or is_gk(o, r) or is_fw(o, r))
            fits = [fitf(o, r) for (f, o), r in zip(pairs_, places_)]
            rot_ = {}; swp_ = set(); hf_ = set()
            n_ = len(pairs_)
            perms_ = list(itertools.permutations(range(n_))) if 1 < n_ <= 5 else [tuple(range(n_))]
            def repair(perm):   # the same men, paired another way: man perm[k] comes on for man k
                return [(pairs_[k][0], pairs_[perm[k]][1]) for k in range(n_)], [ckeys[perm[k]] for k in range(n_)]
            # step 3, đổi cặp: another pairing where every pair fits straight
            if not all(fits):
                for perm in perms_[1:]:
                    p2, c2 = repair(perm)
                    if all(fitf(o, OFFPL[k]) for k, (f, o) in enumerate(p2)):
                        pairs_, ckeys = p2, c2; places_ = [OFFPL[k] for k in range(n_)]
                        swp_ = {k for k in range(n_) if perm[k] != k}; fits = [True] * n_
                        break
            # step 4, xoay bù người: a man down (LCB sent off), a forward off and a centre back on: he fills the hole (LCB),
            # the forward's place is left empty instead
            for i_, ((f, o), r, ok_) in enumerate(zip(pairs_, places_, fits)):
                if ok_ or not holes_: continue
                hs_ = [h for h in holes_ if thao_in(o, h) or is_gk(o, h)]
                if hs_:
                    h = hs_[0]; holes_.remove(h)
                    if r != "Other": holes_.append(r)
                    places_[i_] = h; fits[i_] = True; hf_.add(i_)
            for i_, ck in enumerate(ckeys):   # a rotation the admin confirmed
                if ck in ROT_CONF and not fits[i_]:
                    qs_ = [q for q in cur if names.get(q, (q,))[0] == ROT_CONF[ck]["moved"]]
                    if qs_: rot_[i_] = (qs_[0], cur[qs_[0]]); fits[i_] = True
            # step 5, sub xoay: when pairs still do not fit, re-seat the whole side at once: the men coming on and the men on
            # the pitch share the places (theirs + those of the men going off); a man coming on takes a place he plays well,
            # a man on the pitch keeps his place or moves to one he plays well; the fewest men moved wins.
            # (GW14 AVL vs cry: Alysson RW, Mbaye LW; Harwood-Bellis CM to RB, McGinn RW to CM, Buendía LW to AM)
            MOVES_ = []; SRC_ = {}; OLDP_ = dict(cur); HOLES0_ = []; VAC_ = []
            # admin: the club changed shape during the match ("Chelsea|10": "45:4-2-3-1"); the first change from that minute
            # re-seats the whole side in the new shape
            SHAPE_NOW = None
            _fo = FORM_MID.get(f"{m_[side_]}|{m_['mw']}") if season_ == "this" else None
            if _fo and ":" in _fo and not SHAPE_DONE[0] and max(t_, int(re.match(r"\d*", str(grp_[0]["time"])).group() or 0)) >= int(_fo.split(":")[0]) and _fo.split(":")[1] in SHAPES_:
                SHAPE_NOW = SHAPES_[_fo.split(":")[1]]; SHAPE_DONE[0] = True
            if (not all(fits) or SHAPE_NOW) and all(OFFPL[k] != "Other" for k in range(n_)):
                from scipy.optimize import linear_sum_assignment as _lsa
                stay_ = [q for q, h in cur.items() if h != "Other"]
                # a man down (red card): his empty place is on offer too, and whichever place is left over becomes the hole
                # undo step 4's hole fills: the solver seats everyone itself (GW4 CRY vs ips, 10 men: Gozo had taken the empty
                # AM and left ST empty, then Lerma had nowhere to go)
                H_ = list(holes_)
                for i_ in hf_:
                    if OFFPL[i_] != "Other" and OFFPL[i_] in H_: H_.remove(OFFPL[i_])
                    H_.append(places_[i_])
                slots_ = [cur[q] for q in stay_] + [OFFPL[k] for k in range(n_)] + list(H_)
                if SHAPE_NOW: slots_ = list(SHAPE_NOW)
                men_ = stay_ + [o for _, o in pairs_]
                BIG = 1e6
                sc_ = lambda q, r: can[q][r] + sub_n[q][r] + sub_adm[q][r] + sub_rot[q][r] + mv_n[q][r] + sum((_PREV.get(q) or {}).get(r) or [0])
                C = [[0.0] * len(slots_) for _ in men_]
                for a_i, q in enumerate(men_):
                    for b_i, r in enumerate(slots_):
                        if a_i < len(stay_):
                            if r == cur[q]: C[a_i][b_i] = 0.0
                            elif r != "GK" and cur[q] != "GK" and r == ST0_.get(q): C[a_i][b_i] = 0.05   # back to the place he started in
                            elif r != "GK" and cur[q] != "GK" and thao(q, r): C[a_i][b_i] = 1.0 - min(sc_(q, r), 50) / 100   # moved: a rotate-level admin place will do; his usual place first
                            else: C[a_i][b_i] = BIG
                        else:
                            C[a_i][b_i] = (0.0 - min(sc_(q, r), 50) / 1000) if fitf(q, r) else BIG
                # short of men: one place stays empty; leave a forward place empty before a midfield one, a midfield one
                # before the back line (GW11 HUL vs bha, 10 men: Hinshelwood drops from AM to CM, AM is left empty)
                EMPTY_PEN = {"GK": 100, "RCB": 4, "LCB": 4, "CB": 4, "RB": 3, "LB": 3, "CM": 2, "AM": 0.5, "RW": 0.5, "LW": 0.5, "ST": 0.7}
                for _ in range(len(slots_) - len(men_)):
                    C.append([EMPTY_PEN.get(r, 1) for r in slots_]); men_.append(None)
                HOLES0_ = list(H_)
                ri_, ci_ = _lsa(C)
                ri_, ci_ = zip(*[(x, y) for x, y in zip(ri_, ci_) if men_[x] is not None]) if len(ri_) else ((), ())
                if all(C[x][y] < BIG for x, y in zip(ri_, ci_)):
                    asg = {men_[x]: slots_[y] for x, y in zip(ri_, ci_)}
                    SRC_ = {men_[x]: (("q", stay_[y]) if y < len(stay_) else ("k", y - len(stay_)) if y < len(stay_) + n_ else ("h", slots_[y])) for x, y in zip(ri_, ci_)}   # whose place each man took
                    holes_[:] = [slots_[y] for y in range(len(slots_)) if y not in set(ci_)]
                    if SHAPE_NOW:   # new shape: each man took the place of whoever held it before, if anyone did
                        SRC_ = {}; used_ = set()
                        for q, r in asg.items():
                            if q is None or (q in cur and cur[q] == r): continue
                            p_ = next((p for p in stay_ if cur[p] == r and asg.get(p) != r and ("q", p) not in used_), None)
                            k_ = next((k for k in range(n_) if OFFPL[k] == r and ("k", k) not in used_), None) if p_ is None else None
                            SRC_[q] = ("q", p_) if p_ is not None else ("k", k_) if k_ is not None else ("h", "(đổi sơ đồ)", r)
                            used_.add(SRC_[q][:2])
                        taken_ = {v[:2] for v in SRC_.values()}
                        VAC_ = [cur[p] for p in stay_ if asg.get(p) != cur[p] and ("q", p) not in taken_]
                    men_ = [q for q in men_ if q is not None]
                    MOVES_ = [(q, asg[q]) for q in stay_ if asg[q] != cur[q]]
                    places_ = [asg[o] for _, o in pairs_]
                    fits = [True] * n_
                    if MOVES_: rot_ = {i_: (MOVES_[0][0], places_[i_]) for i_ in range(n_) if places_[i_] != OFFPL[i_]} or rot_
            # which pairs fit only thanks to an admin's virtual start
            adm_ = [r != "Other" and (ADM_CAN[o][r] >= 1 or adm_here(o, r)) and can[o][r] - ADM_CAN[o][r] < 1 and i_ not in rot_ for i_, ((f, o), r) in enumerate(zip(pairs_, places_))]
            # thay tử thủ: an attacker off (ST, LW, RW, AM) and a defender on, to go to a back five late on (GW9 LIV vs ars:
            # Hincapié on for Tzolis). The defender's minutes go to Other, the attacker's place is just lost; the rest of
            # the group is judged on its own
            park_ = set()
            BACK_ = ("RB", "RCB", "CB", "LCB", "LB", "RWB", "LWB")
            for i_, ((f, o), r, ok_) in enumerate(zip(pairs_, places_, fits)):
                # only when the admin has approved it (park_confirmed.json): never by itself
                if ok_ or ckeys[i_] not in PARK_CONF: continue
                park_.add(i_); fits[i_] = True
            clean = all(fits)
            if season_ == "this" and len(grp_) > 1: GROUPS.append((m_[side_], m_["mw"], grp_[0]["time"], [(names.get(f, (f,))[0], names.get(o, (o,))[0], r, ok_, a, names.get(rot_[i][0], ("",))[0] + " " + rot_[i][1] if i in rot_ else "") for i, ((f, o), r, ok_, a) in enumerate(zip(pairs_, places_, fits, adm_))], clean))
            if season_ == "this" and len(grp_) == 1 and (rot_ or hf_ or park_) and clean: ROTATED.append(ckeys[0])
            if season_ == "this":
                for i_, ((f, o), r, ok_, a_) in enumerate(zip(pairs_, places_, fits, adm_)):
                    nf, no = names.get(f, (f,))[0], names.get(o, (o,))[0]
                    if not clean and not is_gk(o, r): st_, pl_ = ("chưa khớp" if not ok_ else "chờ cả lượt"), "Other"
                    elif i_ in park_: st_, pl_ = "admin cho pass", "Other"
                    elif MOVES_ and clean: st_, pl_ = ("rotate" if r != OFF0.get(i_) else "khớp"), r
                    elif i_ in rot_: st_, pl_ = "rotate", rot_[i_][1]
                    elif i_ in hf_: st_, pl_ = "bù người", r
                    elif i_ in swp_: st_, pl_ = "swap", r
                    elif a_: st_, pl_ = "khớp (trận ảo)", r
                    elif is_gk(o, r): st_, pl_ = "thủ môn", r
                    elif can[o][r] - ADM_CAN[o][r] >= 1: st_, pl_ = "khớp", r
                    elif is_fw(o, r): st_, pl_ = "tiền đạo → ST", r
                    else: st_, pl_ = "khớp", r   # plays it well from earlier subs or moves there
                    ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), nf, OFF0.get(i_, r), no, pl_, st_, no))
            # sub rotate shown as a chain under each man coming on: Gyökeres on for Havertz (ST), Havertz ST -> AM (virtual),
            # Havertz on for Ødegaard (AM)
            if clean and season_ == "this" and MOVES_:
                nm_ = lambda q: names.get(q, (q,))[0]
                shown_ = set()   # men whose move a chain row already shows
                for k_, (f, o) in enumerate(pairs_):
                    src = SRC_.get(o)
                    if not src or src == ("k", k_): continue
                    prev = o
                    for _ in range(12):
                        if src[0] == "h":
                            lab_, pl0_ = (src[1], src[2]) if len(src) > 2 else ("(chỗ trống)", src[1])
                            ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), lab_, pl0_, nm_(prev), pl0_, "dòng phụ", nm_(o))); break
                        if src[0] == "k":
                            ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), nm_(pairs_[src[1]][0]), OFF0[src[1]], nm_(prev), OFF0[src[1]], "dòng phụ", nm_(o))); break
                        q = src[1]; oldp = OLDP_.get(q, "?"); newp = dict(MOVES_).get(q, oldp)
                        ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), nm_(q), oldp, nm_(prev), oldp, "dòng phụ", nm_(o)))
                        ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), nm_(q), oldp, nm_(q), newp, "dòng ảo", nm_(o)))
                        shown_.add(q); prev = q; src = SRC_.get(q)
                        if not src: break
                # moves that no incoming man's chain reaches (a man down: Hinshelwood AM -> CM in Andrés's place, AM left empty)
                seen_ = {o for _, o in pairs_} | shown_   # GW3 MCI vs cov 85': Amenda RCB -> LCB, Pinnock LCB -> LB were hidden
                for q, newp in MOVES_:
                    src = SRC_.get(q)
                    if q in seen_ or not src: continue
                    oldp = OLDP_.get(q, "?")
                    if src[0] == "k": f0, p0 = nm_(pairs_[src[1]][0]), OFF0[src[1]]
                    elif src[0] == "h": f0, p0 = (src[1], src[2]) if len(src) > 2 else ("(chỗ trống)", src[1])
                    else: f0, p0 = nm_(src[1]), OLDP_.get(src[1], "?")
                    if (oldp in holes_ and oldp not in HOLES0_) or (oldp in VAC_ and not VAC_.remove(oldp)):   # the place he leaves empty first, then where he goes
                        ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), nm_(q), oldp, "(đổi sơ đồ)" if SHAPE_NOW else "(bỏ trống)", oldp, "dòng phụ", nm_(pairs_[0][1])))
                    ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), f0, p0, nm_(q), newp, "dòng phụ", nm_(pairs_[0][1])))
                # a place of a man going off that nobody took (a man down): left empty
                H1_ = list(holes_)
                for h0 in HOLES0_:
                    if h0 in H1_: H1_.remove(h0)
                for k_, (f_, o_) in enumerate(pairs_):
                    if OFFPL[k_] in H1_ and SRC_.get(o_) != ("k", k_):
                        H1_.remove(OFFPL[k_])
                        ALL_LOG.append((m_[side_], m_["mw"], t_, grp_[0]["time"], len(grp_), nm_(f_), OFFPL[k_], "(bỏ trống)", OFFPL[k_], "dòng phụ", nm_(o_)))

            for i_, ((f, o), r, ok_, ck_, a_) in enumerate(zip(pairs_, places_, fits, ckeys, adm_)):
                if clean and i_ in park_:
                    cur[o] = "Other"
                    if season_ == "this":
                        TL[(o, m_["mw"])].append((t_, "Other")); PARK_LOG.append((m_[side_], m_["mw"], grp_[0]["time"], names.get(o, (o,))[0], names.get(f, (f,))[0], r))
                elif clean and MOVES_ and i_ in rot_:
                    cur[o] = places_[i_]; (sub_gw if (adm_here(o, places_[i_]) and not thao_in(o, places_[i_], False)) else sub_rot)[o][places_[i_]] += 1
                    if season_ == "this": TL[(o, m_["mw"])].append((t_, places_[i_]))
                elif clean and i_ in rot_:
                    q, h = rot_[i_]; cur[q] = r; cur[o] = h; sub_rot[o][h] += 1; mv_n[q][r] += 1   # an admin rotation also makes him play it well (virtual start, in adm_can), not shown
                    if season_ == "this": TL[(q, m_["mw"])].append((t_, r)); TL[(o, m_["mw"])].append((t_, h))
                    if season_ == "this": sub_at[(o, m_["mw"])] = h; ROT_LOG.append((m_[side_], m_["mw"], grp_[0]["time"], names.get(o, (o,))[0], h, names.get(q, (q,))[0], r, names.get(f, (f,))[0], bool(ADM_CAN[q][r] or ADM_CAN[o][h])))
                elif (clean and ok_) or is_gk(o, r):
                    if a_: ADM_LOG.append((m_[side_], season_, m_["mw"], grp_[0]["time"], names.get(o, (o,))[0], names.get(f, (f,))[0], r, "confirmed" if ck_ in CONFIRMED else "same pair", len(grp_)))
                    if season_ == "this": TL[(o, m_["mw"])].append((t_, r))
                    cur[o] = r; (sub_gw if (adm_here(o, r) and not thao_in(o, r, False) and not is_gk(o, r) and not is_fw(o, r)) else sub_rot if i_ in hf_ else sub_adm if a_ else sub_n)[o][r] += 1
                    if i_ in hf_ and season_ == "this": HOLE_LOG.append((m_[side_], m_["mw"], grp_[0]["time"], names.get(o, (o,))[0], r, names.get(f, (f,))[0]))
                    if season_ == "this": sub_at[(o, m_["mw"])] = r
                else:
                    cur[o] = "Other"
                    if season_ == "this": TL[(o, m_["mw"])].append((t_, "Other"))
            if clean and MOVES_:   # the men moved on the pitch
                for q, r in MOVES_:
                    cur[q] = r; (mv_gw if (adm_here(q, r) and not thao(q, r, False)) else mv_n)[q][r] += 1
                    if season_ == "this":
                        TL[(q, m_["mw"])].append((t_, r))
                        ROT_LOG.append((m_[side_], m_["mw"], grp_[0]["time"], ", ".join(f"{names.get(o, (o,))[0]} {places_[k]}" for k, (_, o) in enumerate(pairs_)), "", names.get(q, (q,))[0], r, ", ".join(names.get(f, (f,))[0] for f, _ in pairs_), False))
        do_moves_(999)   # admin moves after the last substitution
MX = ['<!DOCTYPE html><html><head><meta charset="utf-8"><title>Minute matrix</title><style>body{font:14px system-ui;margin:16px}table.mx{border-collapse:collapse;margin-bottom:28px}.mx td,.mx th{border:1px solid #e5e7eb;padding:3px 7px}.mx th{background:#f3f4f6}.n{text-align:right}.dim{color:#d1d5db}.b{font-weight:600}.oth{color:#6b7280}.sum td{background:#f9fafb;font-weight:600}.short{color:#b91c1c;background:#fee2e2!important}.over{color:#92400e;background:#fef3c7!important}.ok{color:#15803d}.fl{font-size:11px;color:#b91c1c}.shape{font-size:13px;color:#6b7280;font-weight:400}h3{font-size:14px;margin:14px 0 4px}.wknote{margin:-18px 0 22px;padding:6px 10px 6px 26px;background:#fef2f2;border:1px solid #fecaca;border-radius:6px;font-size:13px}.wknote .mt{color:#6b7280}.flt{position:sticky;top:44px;z-index:4;background:#fff;padding:6px 0;font-size:14px}.flt select{font:inherit;padding:3px 6px;margin-right:12px}.vs{font-weight:400;color:#374151}</style></head><body><p>One table per match, newest first (real minutes at each place; ✓ within 2 minutes, as FPL and the match sheet differ by a minute at a sub), then the total. Minutes at each place in GW11-16 (weighted 6-5-4-3-2-1, out of 90), players down, places across. Bottom rows: what the club has mapped to each place, what its main shape needs (slots × 90), and what is still missing. Other = minutes off the bench not yet mapped to a place.</p>']
for club_, ms_ in sheets.items():
    for ko, lab, st, sq in ms_:
        if lab.startswith("GW"):
            for q, r in st.items(): start_at[(q, int(lab[2:]))] = START_OVR.get((q, int(lab[2:]))) or r or "Other"
def wk_note(club, g, nw_, gw_):
    """why a match does not add up: men lost, changes not worked out yet, or a few minutes of FPL rounding"""
    out = []
    ev = [x for x in ALL_LOG if x[0] == club and x[1] == g]
    for x in ev:
        if x[9].startswith("thẻ đỏ"):
            out.append(f'<li><b>{html.escape(x[5])} ({x[6]})</b> rời sân phút {x[3]} (thẻ đỏ / không ai vào) → đội đá thiếu người, {x[6]} thiếu phút từ đó.</li>')
    for x in ev:
        if x[9] == "bù người":
            out.append(f'<li>Phút {x[3]}: <b>{html.escape(x[7])}</b> vào thay {html.escape(x[5])} ({x[6]}) nhưng lấp chỗ trống {x[8]} → {x[6]} bỏ trống từ đó.</li>')
    for x in ev:
        if x[9] in ("chưa khớp", "chờ cả lượt"):
            out.append(f'<li>Phút {x[3]}: <b>{html.escape(x[7])}</b> vào thay {html.escape(x[5])} ({x[6]}) — {"chưa khớp" if x[9] == "chưa khớp" else "chờ cả lượt"} → phút của {html.escape(x[7])} nằm ở Other, {x[6]} thiếu phút.</li>')
    for P_, need in nw_.items():
        d = need - gw_.get(P_, 0)
        if d < -2.5: out.append(f'<li>{P_} thừa {-d:.0f} phút.</li>')
    small = [P_ for P_, need in nw_.items() if 0.5 < abs(need - gw_.get(P_, 0)) <= 2.5]
    if small and out: out.append(f'<li class="mt">Lệch 1-2 phút ở {", ".join(small)}: phút FPL và phút thay người trong biên bản chênh nhau, bỏ qua.</li>')
    return ('<ul class="wknote">' + "".join(out) + '</ul>') if out else ""

EQ = {}; COVER = {}; ELIG = {}; FIN = collections.defaultdict(collections.Counter); FINP = {}; DEF_OUT = []; DX0 = {}; RESV = {}; CU = {}; LINE = {}; STM = {}; COMP = {}
for short, club in clubs:
    gws = sorted(set(clubgws[club])); last6 = gws[-6:]
    slot = collections.Counter()
    for g, w in zip(reversed(last6), W):
        for r, n in slots[(club, g)].items(): slot[r] += n * w / sum(W[:len(last6)])
    k = {r: round(v) for r, v in slot.items() if round(v) > 0}
    fw = collections.Counter()
    for w, m_ in zip(W, sorted([m_ for m_ in pl.values() if m_.get("lineups") and m_["mw"] < GW and club in (m_["home"], m_["away"])], key=lambda m_: m_["kickoff"], reverse=True)[:6]):
        f_ = formation_of(m_, "home" if m_["home"] == club else "away")
        if f_: fw[f_] += w
    last6s = sorted(sheets[club])[-6:]
    rows = collections.defaultdict(dict)   # place -> pid -> minutes there, the club's last 6
    rows_m = collections.defaultdict(dict)   # the same, a place the club no longer uses mapped to one it does (matrix)
    urows = collections.defaultdict(dict)   # place -> pid -> usual minutes there (his xMin window: missed matches skipped)
    info = {}
    def remap(R, pid):
        if R != "Other" and k.get(R, 0) == 0:   # a place the club no longer uses: to the used place he plays most
            # by the place, the same for every man (so a sub lands where the man he replaced was counted): a winger in a
            # shape with no wingers is an AM; only a centre back picks his side by where he plays
            alts = {"CB": ["RCB", "LCB"], "RCB": ["CB"], "LCB": ["CB"], "AM": ["CM"], "CM": ["AM"], "LW": ["AM", "CM"], "RW": ["AM", "CM"]}.get(R, [])
            alts = [A for A in alts if k.get(A, 0)] or [A for A in PORDER2[:-1] if k.get(A, 0) and PLINE.get(A) == PLINE.get(R)]
            R = (max(alts, key=lambda A: can[pid][A]) if R == "CB" else alts[0]) if alts else R
        return R
    # the expected shape for the next match: the starting places (as a set) the club used most in its last 6, weighted
    # 6-5-4-3-2-1; every figure in this table comes from the club's matches started in that same shape only
    tids0_ = [x["id"] for x in L["players"] if x["team"] == short]
    msh_ = {g: tuple(sorted(collections.Counter(start_at[(q, g)] for q in tids0_ if start_at.get((q, g)) not in (None, "Other")).items())) for g in gws}
    wsh_ = collections.Counter()
    for g, w in zip(reversed(last6), W): wsh_[msh_[g]] += w
    best_ = wsh_.most_common(1)[0][0] if wsh_ else ()
    eqg_ = [g for g in gws if msh_[g] == best_]
    if best_: k = dict(best_)
    EQ[club] = (best_, eqg_)
    REGW_ = [(x["id"], x.get("pastWhy") or {}) for x in L["players"] if x["team"] == short]
    for p in [x for x in L["players"] if x["team"] == short]:
        pid, why, pm = p["id"], p.get("pastWhy") or {}, p.get("pastMin") or {}
        # usual: as in xMin, a match he missed (injury, ban, flag: any pastWhy) is skipped and an older one taken instead
        # a match he started away from his own place while a starter of the previous match was out (Brentford GW15:
        # Janelt, a CM, at centre back)
        # says nothing about his own place: skipped like a missed match, an older one taken instead
        # his own place: where he started most in his last 3 starts, the latest first on a tie (Anthony: RW earlier, LW
        # now, so his LW matches are not covers)
        l3_ = [start_at[(pid, g)] for g in reversed(eqg_) if start_at.get((pid, g)) not in (None, "Other")][:3]
        main_ = max(l3_, key=lambda R: (l3_.count(R), -l3_.index(R))) if l3_ else None
        # a match in another shape still counts for him if every place he played in it is in the expected shape just
        # as often (Fulham GW11: Muniz at ST, the one striker in both shapes); not playing, if his own place is
        def okp_(g, R): return k.get(R, 0) > 0 and dict(msh_[g]).get(R, 0) == k.get(R, 0)
        def elig_(g):
            if g in eqg_: return True
            if sum(pm.get(str(g)) or [0]) > 0:
                pls_ = {start_at.get((pid, g))} | {r for t, r in TL.get((pid, g), [])}
                pls_.discard(None)
                return bool(pls_) and all(okp_(g, R) for R in pls_)
            return main_ is not None and okp_(g, main_)
        # not before he was at the club: his first match in a matchday squad or with minutes (Suzuki, Ajer: signed during
        # the season; the matches before count nothing, not 0)
        fg_ = min([g for g in gws if sum(pm.get(str(g)) or [0]) > 0 or any(pid in sq for ko, lab_, st, sq in sheets[club] if lab_ == f"GW{g}")] or [999])
        eg_ = [g for g in gws if g >= fg_ and elig_(g)]
        ELIG[pid] = set(eg_)
        win = eg_[-6:]   # his last 6 matches in the expected shape (or where his place was the same); no red ones skipped
        def cover_g_(g):
            R = start_at.get((pid, g))
            if not R or R == main_ or R == "Other": return False
            # someone who started the club's previous match was out for this one (Ajer, RCB, injured: Van den Berg to RCB,
            # Janelt to LCB)
            gp_ = [g2 for g2 in gws if g2 < g]
            if not gp_: return False
            return any((x, gp_[-1]) in start_at and any(w in ("i", "b", "m", "g") for w in (wy_.get(str(g)) or [])) for x, wy_ in REGW_)
        uwin = [g for g in reversed(eg_) if not why.get(str(g)) and not cover_g_(g)][:6][::-1]
        COVER[(pid)] = [g for g in eqg_ if cover_g_(g)]
        mw = {g: w for g, w in zip(reversed(win), W)}; umw = {g: w for g, w in zip(reversed(uwin), W)}
        byp = collections.Counter(); ubyp = collections.Counter()
        for g in sorted(set(win) | set(uwin)):
            mn = sum(pm.get(str(g)) or [0])
            if mn > 0:   # starts first: a starter's minutes all in the place he started; minutes off the bench under Other
                # his place through the match: where he started (or came on), then any move (a sub rotate moves the man
                # on the pitch too: Havertz from ST to AM when Gyökeres comes on for Ødegaard)
                tl = TL.get((pid, g), [])
                if (pid, g) in start_at: segs = [(0, start_at[(pid, g)])] + tl
                else: segs = tl or [(0, "Other")]
                s0 = segs[0][0]; end = s0 + mn
                for j_, (ts, pl_) in enumerate(segs):
                    te = segs[j_ + 1][0] if j_ + 1 < len(segs) else 999
                    ov_ = max(0.0, min(te, end) - max(ts, s0))
                    byp[pl_ or "Other"] += mw.get(g, 0) * ov_; ubyp[pl_ or "Other"] += umw.get(g, 0) * ov_
                    SPLIT[(pid, g)][pl_ or "Other"] += ov_
        tot = float(sum(W[:len(win)]) or 21); usual = 1.0   # minutes there weighted 6-5-4-3-2-1 over GW11-16, out of 21: 90 = started there all 6
        bench_w = sum(w for w, (ko, lab, st, sq) in zip(range(7 - len(last6s), 7), last6s) if pid in sq and pid not in st)
        stt = p.get("status", "a"); out = stt in ("i", "s", "n", "u")
        info[pid] = dict(p=p, win=win, uwin=uwin, pm=pm, xmin=(p.get("by") or {}).get("xmin") or 0, usual=usual, bench=bench_w, out=out, stt=stt)
        if tot > 0:
            # the table: every place as played, nothing moved to the main shape (by position); the matrix below maps
            # a place the club no longer uses to one it does (rows_m)
            for R, v in byp.items():
                rows[R][pid] = rows[R].get(pid, 0) + usual * v / tot
                Rm = remap(R, pid); rows_m[Rm][pid] = rows_m[Rm].get(pid, 0) + usual * v / tot
            for R, v in ubyp.items():
                urows[R][pid] = urows[R].get(pid, 0) + (v / sum(W[:len(uwin)]) if uwin else 0.0)
                rows[R].setdefault(pid, 0.0)
    # then everyone who plays the place well (started there at least once, this season or last) and is not in it yet:
    # most xMin in all first
    subs = {}
    for P_ in PORDER2[:-1]:
        if not k.get(P_): continue
        for q in sorted([q for q in info if thao(q, P_) and q not in rows.get(P_, {})], key=lambda q: (-info[q]["xmin"], -can[q][P_])):
            rows[P_][q] = 0.0; subs[(P_, q)] = "plays it well"
    shape = fw.most_common(1)[0][0] if fw else ""
    # the label of the expected shape (the places it uses), not the PL team sheet's label (Coventry GW15: the sheet says
    # 3-4-2-1, the admin set 4-2-3-1)
    _bs = sorted(collections.Counter(dict(EQ[club][0])).elements()) if EQ.get(club) and EQ[club][0] else []
    _nm = next((n_ for n_, sl_ in SHAPES_.items() if sorted(sl_) == _bs), None)
    if _nm is None and _bs:
        _d = sum(1 for r in _bs if r in ("RB", "RCB", "CB", "LCB", "LB")); _a = sum(1 for r in _bs if r in ("ST",))
        _nm = f"{_d}-{len(_bs) - 1 - _d - _a}-{_a}"
    if _nm: shape = _nm
    slots_txt = " ".join(f"{P_}×{k[P_]}" if k[P_] > 1 else P_ for P_ in PORDER2[:-1] if k.get(P_))
    H.append(f'<h2 id="{html.escape(club)}">{html.escape(club)} <span class="shape">{shape}</span></h2><p class="meta">Đội hình dự kiến (đội hình start dùng nhiều nhất trong 6 trận gần nhất, hệ số 6-5-4-3-2-1): {slots_txt} · chỉ tính các trận start đúng đội hình này: {", ".join("GW" + str(g) for g in EQ[club][1][-8:])}{" (chỉ có " + str(len(EQ[club][1])) + " trận)" if len(EQ[club][1]) < 6 else ""}</p><table><tr><th>Player</th><th>Phút last 6 (từng trận)</th><th class="n">Phút last 6 (6-5-4-3-2-1)</th><th>Usual min (từng trận, bỏ trận vắng)</th><th class="n">Usual min (6-5-4-3-2-1)</th><th class="n">xMin0<br><small>usual × hệ số trang xMin (cờ mới)</small></th><th class="n">xMin Final</th><th class="n">Start<br><small>thật + fm + ảo</small></th><th class="n">Sub<br><small>thật + fm + ảo</small></th></tr>')
    def adjc_(P_, q):
        x0_ = X0.get((P_, q), 0); v_ = ADJ.get((P_, q), 0)
        st__ = '<br><small style="color:#15803d">đá chính</small>' if (P_, q) in STARTER else ""
        if v_ - x0_ >= 0.5: return f'{v_:.0f}<br><small style="color:#2563eb">+{v_ - x0_:.0f}</small>{st__}'
        if x0_ - v_ >= 0.5: return f'{v_:.0f}<br><small class="fl">−{x0_ - v_:.0f}</small>{st__}'
        return f"{v_:.0f}{st__}"
    def brk_(q, P_, lvl):
        """total and its parts at this place: real, FotMob virtual, admin virtual"""
        if P_ == "Other": return ""
        fm_ = sum((x_ + [1])[0] for lv, gw, *x_ in adm_can.ADM_LEVEL.get((q, P_), []) if lv == lvl + " fm")
        av_ = sum(1 for lv, gw, *x_ in adm_can.ADM_LEVEL.get((q, P_), []) if lv == lvl)
        if lvl == "start": re_ = can[q][P_] - ADM_CAN[q][P_]
        else: re_ = sub_n[q][P_] + sub_adm[q][P_] + sub_rot[q][P_] + sub_gw[q][P_]
        tot_ = re_ + fm_ + av_
        if not tot_: return '<span class="dim">–</span>'
        return f'<b>{tot_}</b><br><small class="meta" style="white-space:nowrap">{re_}+<span style="color:#2563eb">{fm_}</span>+{av_}</small>'
    W21 = sum(W[:len(last6)])
    def chance_(p):
        """FPL flag: available 100%; doubtful 75/50/25% as the news says; injured, suspended, unavailable 0"""
        # the xMin page's own factor (its flag rules, recovery after injury, a return date): its xMin over his usual
        mu_ = p.get("minUsual") or 0; xm_ = (p.get("by") or {}).get("xmin")
        if mu_ > 0 and xm_ is not None:
            f_ = xm_ / mu_
            # minUsual is rounded to 0.1 (Quenda 1.3 against xMin 1.286: ×99%): within 5% of 1 is just rounding
            return 1.0 if abs(f_ - 1) < 0.05 or abs(xm_ - mu_) <= 0.05 else max(0.0, min(1.0, f_))
        st_ = p.get("status", "a")
        if st_ == "a": return 1.0
        if st_ == "d":
            m__ = re.search(r"(\d+)% chance", p.get("news") or "")
            return int(m__.group(1)) / 100 if m__ else 0.5
        return 0.0
    # ---- factors learnt from 2025-26 and 2026-27 GW1-16 (hist.py): a regular back from 4+ matches out plays 62%, 68%,
    # 76% of his usual in his first 3 matches (0.65 / 0.7 / 0.8 here), back from 1-3 matches out ~ his usual; a yellow
    # flag at the deadline: 25% -> 7%, 50% -> 25%, 75% -> 54% of his usual; out now 0
    OUTW_ = ("i", "b", "m", "g")
    def back_(q):   # (matches out in his last absence, matches since he came back)
        p_ = info[q]["p"]; why_ = p_.get("pastWhy") or {}; pm__ = p_.get("pastMin") or {}
        gl_ = sorted(gws); since_ = 0; i_ = len(gl_) - 1
        while i_ >= 0 and not (sum(pm__.get(str(gl_[i_])) or [0]) == 0 and any(w in OUTW_ for w in why_.get(str(gl_[i_])) or [])):
            since_ += 1; i_ -= 1
        n_ = 0
        while i_ >= 0 and sum(pm__.get(str(gl_[i_])) or [0]) == 0 and any(w in OUTW_ for w in why_.get(str(gl_[i_])) or []):
            n_ += 1; i_ -= 1
        return n_, since_
    def fh_(p):
        st__ = p.get("status", "a")
        if st__ in ("i", "s", "n", "u"): return 0.0
        if st__ == "d":   # learnt (hist.py, regulars flagged at the deadline): 25% played 7% of his usual, 50% 25%, 75% 54%
            m__ = re.search(r"(\d+)% chance", p.get("news") or "")
            c__ = int(m__.group(1)) if m__ else 50
            return {0: 0.0, 25: 0.07, 50: 0.25, 75: 0.54}.get(c__, 0.25)
        q = p["id"]
        if q in info:
            n_, since_ = back_(q)
            if n_ >= 4 and since_ < 3: return (0.65, 0.7, 0.8)[since_]
        return 1.0
    # ---- xMin chia lại (the admin's plan): the expected shape, every place exactly slots × 90, every other place 0
    # 1. the starting XI, place by place from the back (GK, RCB, CB, LCB, RB, LB, CM, AM, RW, LW, ST): at each place the
    #    fit men by usual there; when a place finds nobody free, go back to the earlier places and try their next man
    #    (Fulham: Robinson banned, Sessegnon out -> LB needs Castagne, so RB goes to Tete)
    # 2. the minutes of a place: the men competing for it (its starters and the fit men with minutes there who start
    #    nowhere else) share it as they did in the matches where all of them were available (Konsa and Saliba in turn;
    #    Merino's CM minutes came while Rice was out, so Rice keeps his); a man new to the place gets his minutes in a
    #    match he starts
    # 3. still short: the men with minutes there, then those who start there, then those who come on there (real + fm
    #    + virtual), nobody above 90 in all; last, the starter plays on
    def pmin_(q, g):   # his minutes at each place in match g, as played
        pm__ = info[q]["p"].get("pastMin") or {}
        mn = sum(pm__.get(str(g)) or [0]); out_ = collections.Counter()
        if mn <= 0: return out_
        tl = TL.get((q, g), [])
        segs = [(0, start_at[(q, g)])] + tl if (q, g) in start_at else (tl or [(0, "Other")])
        s0 = segs[0][0]; end = s0 + mn
        for j_, (ts, pl_) in enumerate(segs):
            te = segs[j_ + 1][0] if j_ + 1 < len(segs) else 999
            out_[pl_ or "Other"] += max(0.0, min(te, end) - max(ts, s0))
        return out_
    # available: no injury, ban or flag, and already at the club (Pinnock had not joined Coventry by GW2)
    first_ = {}
    for q in info:
        pm__ = info[q]["p"].get("pastMin") or {}
        gs_ = [g for g in gws if sum(pm__.get(str(g)) or [0]) > 0 or any(q in sq for ko, lab_, st, sq in sheets[club] if lab_ == f"GW{g}")]
        first_[q] = min(gs_) if gs_ else 999
    # a cover match (Janelt at centre back in GW15) counts as absent from his own place too
    avail_ = lambda q, g: g >= first_[q] and not (info[q]["p"].get("pastWhy") or {}).get(str(g)) and g not in COVER.get(q, [])
    ORDER_ = [P_ for P_ in ["GK", "RCB", "CB", "LCB", "RB", "LB", "CM", "AM", "RW", "LW", "ST"] if k.get(P_)]
    us_ = lambda q, P_: urows[P_].get(q, 0)
    fit_ = [q for q in info if fh_(info[q]["p"]) > 0]
    RANK = {P_: sorted([q for q in fit_ if us_(q, P_) >= 0.5 or thao(q, P_)], key=lambda q: (-us_(q, P_), -rows[P_].get(q, 0), -can[q][P_])) for P_ in ORDER_}
    slots_o = [P_ for P_ in ORDER_ for _ in range(k[P_])]
    # the XI as a whole (what going back to an earlier place does, done at once): the men and the places that give
    # the most usual minutes, a man only at a place he has minutes at or plays; his starts there break ties
    from scipy.optimize import linear_sum_assignment as _lsa3
    # a man flagged so badly he will mostly not start (25% or 50%: learnt 7% / 25% of his usual) is not picked to start;
    # he keeps his small share as a bench man
    linefit_ = lambda q: fh_(info[q]["p"]) >= 0.5
    line_ = {}
    # 1. the centre backs together, not place by place (Liverpool: Virgil out, Araujo banned; next to Jacquet it is
    #    Gomez, more starts and more minutes, not Chambers): the best men by minutes at centre back, then real starts
    #    there, then xMin in all; then each to the side that suits him
    CBP_ = [P_ for P_ in ORDER_ if P_ in ("RCB", "CB", "LCB")]
    ncb_ = sum(k[P_] for P_ in CBP_)
    if ncb_:
        pool_ = [q for q in info if linefit_(q) and any(us_(q, P_) >= 0.5 or thao(q, P_) for P_ in ("RCB", "CB", "LCB"))]
        merit_ = lambda q: (sum(us_(q, P_) for P_ in ("RCB", "CB", "LCB")) * fh_(info[q]["p"]),
                            sum(can[q][P_] - ADM_CAN[q][P_] for P_ in ("RCB", "CB", "LCB")), info[q]["xmin"])
        cbs_ = sorted(pool_, key=merit_, reverse=True)[:ncb_]
        cslots_ = [P_ for P_ in CBP_ for _ in range(k[P_])]
        if cbs_:
            Cc_ = [[-(us_(q, P_) + 0.01 * can[q][P_]) for P_ in cslots_] for q in cbs_]
            ri_, ci_ = _lsa3(Cc_)
            for a_, b_ in zip(ri_, ci_): line_.setdefault(cslots_[b_], []).append(cbs_[a_])
    # 1b. the full backs the same way, as a pair (RB and LB): the best two by minutes at full back, then real starts
    #     there, then xMin in all; then each to the side that suits him
    FBP_ = [P_ for P_ in ORDER_ if P_ in ("RB", "LB")]
    nfb_ = sum(k[P_] for P_ in FBP_)
    if nfb_:
        tk_ = {q for v in line_.values() for q in v}
        pool_ = [q for q in info if q not in tk_ and linefit_(q) and any(us_(q, P_) >= 0.5 or thao(q, P_) for P_ in ("RB", "LB"))]
        meritf_ = lambda q: (sum(us_(q, P_) for P_ in ("RB", "LB")) * fh_(info[q]["p"]),
                             sum(can[q][P_] - ADM_CAN[q][P_] for P_ in ("RB", "LB")), info[q]["xmin"])
        fbs_ = sorted(pool_, key=meritf_, reverse=True)[:nfb_]
        fslots_ = [P_ for P_ in FBP_ for _ in range(k[P_])]
        if fbs_:
            # each to his side; a man who never plays a side only goes there if nobody else can
            Cf_ = [[-(us_(q, P_) + 0.01 * can[q][P_]) + (0 if (us_(q, P_) >= 0.5 or thao(q, P_)) else 1000) for P_ in fslots_] for q in fbs_]
            ri_, ci_ = _lsa3(Cf_)
            for a_, b_ in zip(ri_, ci_): line_.setdefault(fslots_[b_], []).append(fbs_[a_])
    # 1c. the wingers the same way, as a pair (RW and LW)
    WGP_ = [P_ for P_ in ORDER_ if P_ in ("RW", "LW")]
    nwg_ = sum(k[P_] for P_ in WGP_)
    if nwg_:
        tk_ = {q for v in line_.values() for q in v}
        pool_ = [q for q in info if q not in tk_ and linefit_(q) and any(us_(q, P_) >= 0.5 or thao(q, P_) for P_ in ("RW", "LW"))]
        meritw_ = lambda q: (sum(us_(q, P_) for P_ in ("RW", "LW")) * fh_(info[q]["p"]),
                             sum(can[q][P_] - ADM_CAN[q][P_] for P_ in ("RW", "LW")), info[q]["xmin"])
        wgs_ = sorted(pool_, key=meritw_, reverse=True)[:nwg_]
        wslots_ = [P_ for P_ in WGP_ for _ in range(k[P_])]
        if wgs_:
            Cw_ = [[-(us_(q, P_) + 0.01 * can[q][P_]) + (0 if (us_(q, P_) >= 0.5 or thao(q, P_)) else 1000) for P_ in wslots_] for q in wgs_]
            ri_, ci_ = _lsa3(Cw_)
            for a_, b_ in zip(ri_, ci_): line_.setdefault(wslots_[b_], []).append(wgs_[a_])
    CBP_ = CBP_ + FBP_ + WGP_
    # 2. the other places as a whole: the men and places that give the most usual minutes, a man only at a place he
    #    has minutes at or plays; his starts there break ties
    taken_ = {q for v in line_.values() for q in v}
    oslots_ = [P_ for P_ in slots_o if P_ not in CBP_]
    menx_ = sorted({q for P_ in ORDER_ if P_ not in CBP_ for q in RANK[P_] if q not in taken_ and linefit_(q)})
    Cx_ = [[(-(us_(q, P_) * fh_(info[q]["p"])) - 0.01 * min(can[q][P_], 50)) if q in RANK[P_] else 1e6 for P_ in oslots_] for q in menx_]
    if menx_ and oslots_:
        ri_, ci_ = _lsa3(Cx_)
        for a_, b_ in zip(ri_, ci_):
            if Cx_[a_][b_] < 1e5: line_.setdefault(oslots_[b_], []).append(menx_[a_])
    STARTER = {(P_, q) for P_, v in line_.items() for q in v}
    allst_ = {q for v in line_.values() for q in v}
    capf_ = lambda q: 90.0 * fh_(info[q]["p"]) if info[q]["p"].get("status", "a") != "a" else 90.0
    def stmin_(q):   # his minutes in a match he starts: his last 6 starts in these matches
        gs_ = [g for g in reversed(eqg_) if (q, g) in start_at][:6]
        ms_ = [sum((info[q]["p"].get("pastMin") or {}).get(str(g)) or [0]) for g in gs_]
        return sum(ms_) / len(ms_) if ms_ else 90.0
    ADJ = {}; BACK = {}; XM = {}; MOVED = {}; SHORT = {}; COMPW = {}
    X0 = {(P_, q): urows[P_].get(q, 0) * chance_(info[q]["p"]) for P_ in rows for q in rows[P_]}
    used_ = collections.Counter()
    for P_ in rows:
        for q in rows[P_]: ADJ[(P_, q)] = 0.0
    for P_ in ORDER_:
        bud_ = k[P_] * 90.0; left_ = bud_; x_ = collections.Counter()
        sts_ = line_.get(P_, [])
        # the regulars of the place (most usual there, one per slot); one out now leaves his place to one man, who plays
        # a whole match as he does when he starts (learnt: one replacement, 84 minutes on average, not a split)
        regs_ = sorted([q for q in info if us_(q, P_) >= 45], key=lambda q: -us_(q, P_))[:k[P_]]
        nout_ = sum(1 for q in regs_ if fh_(info[q]["p"]) == 0)
        cover_ = [q for q in sorted(sts_, key=lambda q: us_(q, P_)) if q not in regs_][:nout_]
        for q in cover_:
            v_ = min(stmin_(q) * fh_(info[q]["p"]), 90.0 - used_[q], left_); x_[q] += v_; left_ -= v_
        for q in sts_:
            if q in cover_: continue
            if us_(q, P_) < 0.5:   # new to the place
                v_ = min(stmin_(q) * fh_(info[q]["p"]), 90.0 - used_[q], left_); x_[q] += v_; left_ -= v_
        # borrow and give back: the men in the running for the place (its starters, and the fit men with a usual of
        # 30+ there who start nowhere else) share it by the matches where all of them were available, so minutes one
        # borrowed while another was out are given back. Few such matches (Saliba out from the start, Konsa in his
        # place): 2 made-up matches, 66-33 for the man playing it now (the starter there in the latest match with them
        # all available, else in the latest match), counted as the oldest; 1 made-up match once there are 5 real ones,
        # none from 6
        # a rival needs 3+ matches behind his usual (Villa GW9: M.Bizot, 90 in his one match, is no rival to Suzuki)
        grp_ = [q for q in sts_ if us_(q, P_) >= 0.5 and q not in cover_] + [q for q in RANK[P_] if q not in allst_ and us_(q, P_) >= 30 and len(info[q]["uwin"]) >= 3]
        # no more men than places (Arsenal CM: Rice and Bruno G.): nobody competes, so no made-up matches; but their minutes
        # still come from the matches where all of them were available (with Rice out, Bruno G. may have played longer)
        solo_ = len(grp_) <= k[P_]
        cw_ = [g for g in reversed(gws) if all(avail_(q, g) and g in ELIG.get(q, ()) for q in grp_)][:6][::-1] if grp_ else []
        if solo_ and not cw_:
            for q in grp_:
                v_ = min(us_(q, P_) * fh_(info[q]["p"]), left_, max(0.0, 90 - used_[q] - x_[q])); x_[q] += v_; left_ -= v_
        nv_ = 2 if len(cw_) < 5 else (1 if len(cw_) == 5 else 0)
        if len(grp_) < 2: nv_ = 0
        cur_ = []
        if grp_:
            # the man playing it now: the starter there in the club's latest match with one of them starting there
            lastg_ = [g for g in reversed(gws) if any(start_at.get((q, g)) == P_ for q in grp_)][:1]
            if lastg_: cur_ = [q for q in grp_ if start_at.get((q, lastg_[0])) == P_]
            if not cur_: cur_ = grp_[:1]
        sh_ = {}
        if solo_: nv_ = 0
        if grp_ and (cw_ or nv_):
            wr_ = list(W[:len(cw_)]); wv_ = list(W[len(cw_):len(cw_) + nv_])
            vm_ = {}   # a made-up match: the man playing it now 60 (two thirds of 90), the others share the rest
            nc_ = min(len(cur_), k[P_])
            rest_ = max(0.0, k[P_] * 90 - 60 * nc_); oth__ = [q for q in grp_ if q not in cur_[:nc_]]
            for q in grp_: vm_[q] = 60.0 if q in cur_[:nc_] else (rest_ / len(oth__) if oth__ else 0.0)
            tw_ = sum(wr_) + sum(wv_)
            for q in grp_:
                re__ = sum(w * pmin_(q, g).get(P_, 0) for g, w in zip(reversed(cw_), wr_))
                sh_[q] = (re__ + sum(wv_) * vm_[q]) / tw_ if tw_ else 0.0
                # never above his own usual there: these matches may only take minutes away, not add (Bruno G. 81 -> 80)
                sh_[q] = min(sh_[q], us_(q, P_))
            for q in sorted(grp_, key=lambda q: (q not in sts_, -sh_[q])):   # the starters first
                v_ = min(sh_[q] * fh_(info[q]["p"]), left_, max(0.0, 90 - used_[q] - x_[q]))
                x_[q] += v_; left_ -= v_
        COMPW[P_] = (grp_, cw_, nv_, cur_)
        # a starter whose rival there now starts elsewhere or is out (Villa RB: Cash shared it with Harwood-Bellis, who
        # now covers CM) plays as he does when he starts, before the bench gets the rest
        # only then: someone with minutes there is gone (out now, or starting at another place); otherwise the bench men
        # keep their share (Arsenal ST: Gyökeres comes on for Havertz as before)
        # (out now, too doubtful to start - Sunderland AM: Le Fée 50% -, or starting at another place)
        gone_ = any((us_(q, P_) >= 5 or rows[P_].get(q, 0) >= 5) and (fh_(info[q]["p"]) < 0.5 or (q in allst_ and q not in sts_)) for q in info)
        for q in (sts_ if gone_ else []):
            if left_ <= 1e-6: break
            g_ = min(left_, max(0.0, stmin_(q) * fh_(info[q]["p"]) - x_[q]), max(0.0, 90 - used_[q] - x_[q])); x_[q] += g_; left_ -= g_
        # the rest: the bench men by their minutes there in the last 6 (xMin L6)
        bpool_ = [q for q in fit_ if q not in allst_ and q not in grp_ and rows[P_].get(q, 0) >= 0.5]
        while left_ > 1e-6 and bpool_:
            tw__ = sum(rows[P_][q] * fh_(info[q]["p"]) for q in bpool_)
            if tw__ <= 0: break
            moved_ = 0.0
            for q in list(bpool_):
                g_ = min(left_ * rows[P_][q] * fh_(info[q]["p"]) / tw__, max(0.0, 90 - used_[q] - x_[q]))
                x_[q] += g_; moved_ += g_
            left_ -= moved_
            bpool_ = [q for q in bpool_ if used_[q] + x_[q] < 90 - 1e-6]
            if moved_ <= 1e-9: break
        # still short: the starters there play on before anyone without real minutes there comes in (Villa CM: no
        # Bogarde or Manzambi, 0 minutes there)
        for q in sts_:   # a flagged man never above 90 × his flag's factor; a man back from injury with no flag may play on
            if left_ <= 1e-6: break
            g_ = min(left_, max(0.0, capf_(q) - used_[q] - x_[q])); x_[q] += g_; left_ -= g_
        d_ = left_
        for tier_ in (1, 2, 3):
            if d_ <= 1e-6: break
            pool_ = [q for q in fit_ if q not in allst_ and (us_(q, P_) >= 0.5 or rows[P_].get(q, 0) >= 0.5 or thao(q, P_))]
            if tier_ == 1: w_ = {q: rows[P_].get(q, 0) for q in pool_}
            elif tier_ == 2: w_ = {q: float(can[q][P_]) for q in pool_}
            else: w_ = {q: float(sub_n[q][P_] + sub_adm[q][P_] + sub_rot[q][P_] + sub_gw[q][P_]) + sum((x__ + [1])[0] for lv, gw, *x__ in adm_can.ADM_LEVEL.get((q, P_), []) if lv in ("sub", "sub fm")) for q in pool_}
            w_ = {q: v for q, v in w_.items() if v > 0 and used_[q] + x_[q] < 90 - 1e-6}
            while d_ > 1e-6 and w_:
                tw__ = sum(w_.values()); moved_ = 0.0
                for q in list(w_):
                    g_ = min(d_ * w_[q] / tw__, 90 - used_[q] - x_[q])
                    if g_ > 0: x_[q] += g_; moved_ += g_
                d_ -= moved_
                w_ = {q: v for q, v in w_.items() if used_[q] + x_[q] < 90 - 1e-6}
                if moved_ <= 1e-9: break
        for q in sts_:   # nobody left to come on: the starters play on (a flagged man up to 90 × his flag's factor)
            if d_ <= 1e-6: break
            g_ = min(d_, max(0.0, capf_(q) - used_[q] - x_[q])); x_[q] += g_; d_ -= g_
        # no more than 3 men at a place (5 at CM): the smallest shares go to the men kept, by what they have
        capn_ = 5 if P_ == "CM" else 3
        keep_ = sorted([q for q in x_ if x_[q] > 1e-6], key=lambda q: (q not in sts_, -x_[q]))[:capn_]
        drop_ = sum(v for q, v in x_.items() if q not in keep_)
        for q in list(x_):
            if q not in keep_: x_[q] = 0.0
        while drop_ > 1e-6:
            room_ = {q: max(0.0, 90 - used_[q] - x_[q]) for q in keep_}
            tw__ = sum(x_[q] for q in keep_ if room_[q] > 1e-6)
            if tw__ <= 0: break
            moved_ = 0.0
            for q in keep_:
                if room_[q] <= 1e-6: continue
                g_ = min(drop_ * x_[q] / tw__, room_[q]); x_[q] += g_; moved_ += g_
            drop_ -= moved_
            if moved_ <= 1e-9: break
        if drop_ > 0.5: SHORT[P_] = SHORT.get(P_, 0) + drop_
        if d_ > 0.5: SHORT[P_] = d_
        for q, v in x_.items():
            used_[q] += v; ADJ[(P_, q)] = v; rows[P_].setdefault(q, 0.0)
    LINE[club] = line_
    for (P_, q), v in ADJ.items():
        if v >= 0.05: FIN[q][P_] += v
    for q in info: FINP[q] = (club, info[q]["p"])
    for P_ in PORDER2:
        if P_ not in rows or not rows[P_]: continue
        sumP_ = sum(ADJ.get((P_, q), 0) for q in rows[P_])
        shtxt_ = f' · <span class="fl">thiếu {SHORT[P_]:.0f} phút: không còn ai đá được</span>' if P_ in SHORT else ""
        cp_ = COMPW.get(P_, ([], [], 0, []))
        if cp_[0]: shtxt_ += ' <span class="meta">· cạnh tranh: ' + ", ".join(html.escape(info[q]["p"]["name"]) + (" (đang đá)" if q in cp_[3] and len(cp_[0]) > 1 else "") for q in cp_[0]) + " · trận thật cả nhóm có mặt: " + (", ".join("GW" + str(g) for g in cp_[1]) or "không có") + (f" + {cp_[2]} trận ảo 66-33" if cp_[2] else "") + "</span>"
        H.append(f'<tr class="pos" data-pos="{P_}"><td colspan="9">{P_} <span class="meta">· {k.get(P_, 0)} in the main shape · xMin Final: {sumP_:.0f}/{k.get(P_, 0) * 90}</span>{shtxt_}</td></tr>')
        for pid in sorted(rows[P_], key=lambda q: (-round(urows[P_].get(q, 0), 1), -round(rows[P_][q], 1), -can[q][P_], -info[q]["xmin"])):   # usual here first, then last 6 here, then starts here
            I = info[pid]; p = I["p"]
            fl = f' <span class="fl">{html.escape((p.get("news") or I["stt"])[:50])}</span>' if I["stt"] != "a" else ""
            def chips_(gl):
                out_ = []
                for g in gl:
                    mn = sum(I["pm"].get(str(g)) or [0]); sp = start_at.get((pid, g))
                    if mn == 0:
                        why_ = (p.get("pastWhy") or {}).get(str(g)) or []
                        if why_: kk, lab = "inj", "inj" if "i" in why_ else "/".join(why_)   # missed it (injury, ban, flag): skipped in usual
                        elif any(pid in sq for ko, lab_, st, sq in sheets[club] if lab_ == f"GW{g}"): kk, lab = "zero", "0+0"   # on the bench, not used
                        else: kk, lab = "out", "&nbsp;"   # not in the matchday squad
                    else:
                        hr = SPLIT.get((pid, g), {}).get(P_, 0)
                        if hr >= 0.5:
                            kk = "here" if sp == P_ else ("moved" if sp else "subin")   # on from the bench: red; moved here on the pitch (rotate): yellow
                            lab = f"{round(hr)}{'' if sp else ' on'}"
                        else:   # minutes, but all at other places: 0 here + minutes elsewhere
                            kk = "zero"; lab = f"0+{round(mn)}"
                    out_.append(f'<span class="c {kk}"><small>GW{g}</small>{lab}</span>')
                return "".join(out_)
            H.append(f'<tr data-pos="{P_}"><td>{html.escape(p["name"])}{fl}</td><td>{chips_(I["win"])}</td><td class="n big">{rows[P_][pid]:.0f}</td><td>{chips_(I["uwin"])}</td><td class="n big">{urows[P_].get(pid, 0):.0f}</td><td class="n big">{urows[P_].get(pid, 0) * chance_(p):.0f}{f'<br><small class="fl">×{chance_(p):.0%}</small>' if chance_(p) < 1 else ""}</td><td class="n big">{adjc_(P_, pid)}</td><td class="n">{brk_(pid, P_, "start")}</td><td class="n">{brk_(pid, P_, "sub")}</td></tr>')
    H.append("</table>")
    # matrix: players down, places across; what is mapped per place against what the main shape needs
    cols = [P_ for P_ in PORDER2[:-1] if k.get(P_)] + ["Other"]
    who = {q for P_ in cols for q, v in rows_m.get(P_, {}).items() if v > 0.5}
    home = lambda q: max(cols, key=lambda P_: (rows_m.get(P_, {}).get(q, 0), -cols.index(P_)))
    MX.append(f'<div class="cb" data-club="{html.escape(club)}"><h2 id="{html.escape(club)}">{html.escape(club)} <span class="shape">{shape}</span></h2>')
    WKB = []
    for g in reversed(last6):
        wk = collections.defaultdict(collections.Counter)   # pid -> place -> minutes in that match
        for q in info:
            for R, v in SPLIT.get((q, g), {}).items():
                if v >= 0.5: wk[q][R] += v   # the match as it was played: its own places, nothing mapped to the main shape
        if not wk: continue
        needw = collections.Counter(start_at[(q, g)] or "Other" for q in info if (q, g) in start_at)
        used_w = set(needw) | {R for q in wk for R in wk[q]}
        wcols = [P_ for P_ in PORDER2 if P_ in used_w and P_ != "Other"] + ["Other"]
        hw = lambda q: max(wcols, key=lambda P_: (wk[q].get(P_, 0), -wcols.index(P_)))
        mm_ = [m for m in pl.values() if m["mw"] == g and club in (m["home"], m["away"])]
        vs_ = " · ".join(f'vs {html.escape(m["away"] if m["home"] == club else m["home"])} ({"H" if m["home"] == club else "A"})' for m in mm_)
        WKB.append(f'<div class="wk" data-wk="{g}"><h3>GW{g} <span class="vs">{vs_}</span></h3><table class="mx"><tr><th>Player</th>' + "".join(f'<th class="n">{P_}</th>' for P_ in wcols) + '<th class="n">Total</th></tr>')
        for q in sorted(wk, key=lambda q: (wcols.index(hw(q)), -wk[q][hw(q)])):
            fl = f' <span class="fl">{html.escape(info[q]["stt"])}</span>' if info[q]["stt"] != "a" else ""
            WKB.append(f'<tr><td>{html.escape(info[q]["p"]["name"])}{fl}</td>' + "".join((f'<td class="n{" oth" if P_ == "Other" else ""}">{v:.0f}</td>' if (v := wk[q].get(P_, 0)) >= 0.5 else '<td class="n dim">·</td>') for P_ in wcols) + f'<td class="n b">{sum(wk[q].values()):.0f}</td></tr>')
        gw_ = {P_: sum(wk[q].get(P_, 0) for q in wk) for P_ in wcols}
        nw_ = {P_: needw.get(P_, 0) * 90 for P_ in wcols if P_ != "Other"}
        WKB.append('<tr class="sum"><td>Mapped</td>' + "".join(f'<td class="n">{gw_[P_]:.0f}</td>' for P_ in wcols) + f'<td class="n">{sum(gw_.values()):.0f}</td></tr>')
        WKB.append('<tr class="sum"><td>Needed (started there × 90)</td>' + "".join(f'<td class="n">{nw_[P_]}</td>' for P_ in wcols if P_ != "Other") + f'<td class="n"></td><td class="n">{sum(nw_.values())}</td></tr>')
        def mw_(P_):
            d = nw_[P_] - gw_[P_]
            return '<td class="n ok">✓</td>' if abs(d) <= 2.5 else (f'<td class="n short">{d:.0f}</td>' if d > 0 else f'<td class="n over">+{-d:.0f}</td>')
        mtw = sum(nw_.values()) - sum(gw_[P_] for P_ in wcols if P_ != "Other")
        WKB.append('<tr class="sum"><td>Missing (red) / over (+)</td>' + "".join(mw_(P_) for P_ in wcols if P_ != "Other") + f'<td class="n oth">{gw_["Other"]:.0f} unmapped</td><td class="n {"short" if mtw > 0.5 else "ok"}">{mtw:.0f}</td></tr></table>' + wk_note(club, g, nw_, gw_) + '</div>')
    MX.append(f'<div class="wk" data-wk="total"><h3>Total GW{last6[0]}-{last6[-1]} (weighted 6-5-4-3-2-1, newest most)</h3><table class="mx"><tr><th>Player</th>'
              + "".join(f'<th class="n">{P_}</th>' for P_ in cols) + '<th class="n">Total</th></tr>')
    for q in sorted(who, key=lambda q: (cols.index(home(q)), -rows_m[home(q)].get(q, 0))):
        I = info[q]; p = I["p"]; tq = sum(rows_m.get(P_, {}).get(q, 0) for P_ in cols)
        fl = f' <span class="fl">{html.escape(I["stt"])}</span>' if I["stt"] != "a" else ""
        cells = "".join((f'<td class="n{" oth" if P_ == "Other" else ""}">{v:.0f}</td>' if (v := rows_m.get(P_, {}).get(q, 0)) > 0.5 else '<td class="n dim">·</td>') for P_ in cols)
        MX.append(f'<tr><td>{html.escape(p["name"])}{fl}</td>{cells}<td class="n b">{tq:.0f}</td></tr>')
    got = {P_: sum(rows_m.get(P_, {}).values()) for P_ in cols}
    need = {P_: k.get(P_, 0) * 90 for P_ in cols[:-1]}
    MX.append('<tr class="sum"><td>Mapped</td>' + "".join(f'<td class="n">{got[P_]:.0f}</td>' for P_ in cols) + f'<td class="n">{sum(got.values()):.0f}</td></tr>')
    MX.append('<tr class="sum"><td>Needed (main shape × 90)</td>' + "".join(f'<td class="n">{need[P_]}</td>' for P_ in cols[:-1]) + f'<td class="n"></td><td class="n">{sum(need.values())}</td></tr>')
    def miss(P_):
        d = need[P_] - got[P_]
        return f'<td class="n {"short" if d > 0.5 else "over" if d < -0.5 else "ok"}">{"+" if d < -0.5 else ""}{-d if d < -0.5 else d:.0f}</td>' if abs(d) > 0.5 else '<td class="n ok">✓</td>'
    mt = sum(need.values()) - sum(got[P_] for P_ in cols[:-1])
    MX.append('<tr class="sum"><td>Missing (red) / over (+)</td>' + "".join(miss(P_) for P_ in cols[:-1]) + f'<td class="n oth">{got["Other"]:.0f} unmapped</td><td class="n {"short" if mt > 0.5 else "ok"}">{mt:.0f}</td></tr>')
    MX.append("</table></div>")
    MX.extend(WKB); MX.append("</div>")
H.append("</body></html>")
_clubs = [c for _, c in clubs]
_gws = sorted({g for c in clubgws for g in sorted(set(clubgws[c]))[-6:]}, reverse=True)
MX.insert(1, '<div class="flt"><span class="f-club-w">Team <select class="f-club"><option value="">All</option>' + "".join(f'<option>{html.escape(c)}</option>' for c in _clubs)
          + '</select></span> Week <select class="f-wk"><option value="">All</option><option value="total">Total</option>' + "".join(f'<option value="{g}">GW{g}</option>' for g in _gws) + '</select></div>')
MX.append("""<script>(function(){const c=document.querySelector('.f-club'),w=document.querySelector('.f-wk');
function f(){document.querySelectorAll('.cb').forEach(b=>{b.style.display=(!c.value||b.dataset.club===c.value)?'':'none';
b.querySelectorAll('.wk').forEach(x=>x.style.display=(!w.value||x.dataset.wk===w.value)?'':'none');});}
c.onchange=f;w.onchange=f;})();</script>""")
# no total table: match by match only
_MX2, _skip = [], False
for _l in MX:
    if 'data-wk="total"' in _l: _skip = True
    if not _skip: _MX2.append(_l)
    if _skip and _l.endswith("</table></div>"): _skip = False
MX = [l.replace('<option value="total">Total</option>', '') for l in _MX2]
open("minute_matrix.html", "w").write("\n".join(MX + ["</body></html>"]))
open("usual_by_position.html", "w").write("\n".join(H))
X1B = _json.load(open("xmin1b.json")) if _os.path.exists("xmin1b.json") else {}
X0D = _json.load(open("xmin0_diff.json")) if _os.path.exists("xmin0_diff.json") else {}
# owned 1%+ (FPL selected / managers, latest round in own.json.gz): a * by the name
import gzip as _gz
_OWN = _json.load(_gz.open("own.json.gz", "rt")) if _os.path.exists("own.json.gz") else {}
_LR = max((r["round"] for p_ in _OWN.values() for r in p_["h"]), default=0)
_TOT = sum(r["selected"] for p_ in _OWN.values() for r in p_["h"] if r["round"] == _LR) / 15 if _LR else 0
EO1 = {q for q, p_ in _OWN.items() for r in p_["h"] if r["round"] == _LR and _TOT and r["selected"] / _TOT >= 0.01}
def rr_fmt_(r):
    """'+14+1': minutes added for a red card, then the rounding to 990 (L6b - L6 - red)"""
    if not r or len(r) < 6: return ""
    red = round(r[5]); rnd = round(r[3]) - round(r[4]) - red      # so the shown numbers add up: 50 +14 +1 = 65
    out = (f"+{red}" if red else "") + (f"{rnd:+d}" if rnd else "")
    return out
def l6_site_(p):
    """Min L6 as on the xMin page: his last 6 league matches, 6-5-4-3-2-1 (newest 6), red ones (left out of the
    formula: injured, banned, sent off, out) dropped; None if all 6 are red"""
    pm, pw = p.get("pastMin") or {}, p.get("pastWhy") or {}
    ms = []
    for gk in sorted((k for k in pm if str(k).isdigit()), key=int):
        w = pw.get(gk) or []
        for i, m in enumerate(pm[gk]): ms.append((m or 0, w[i] if i < len(w) else ""))
    last = ms[-6:][::-1]; W = [6, 5, 4, 3, 2, 1]
    den = sum(w for (m, r), w in zip(last, W) if not r)
    return sum(w * m for (m, r), w in zip(last, W) if not r) / den if den else None
# ---- Final: each player's xMin Final = his minutes at every place added up, next to the xMin page's own xMin
F = ['<!DOCTYPE html><html><head><meta charset="utf-8"><title>Final</title><style>body{font:14px system-ui;margin:16px}table.fin{border-collapse:collapse;margin-bottom:24px}.fin td,.fin th{border:1px solid #e5e7eb;padding:3px 8px}.fin th{background:#f3f4f6;position:sticky;top:44px}.n{text-align:right}.big{font-weight:700}.up{color:#15803d}.dn{color:#b91c1c}.fl{color:#b91c1c;font-size:11px}.meta{color:#6b7280;font-size:12px}</style></head><body>']
F.append('<p class="meta">xMin0 = trang xMin với hệ số cờ mới (75% ×0.59, 50% ×0.26, 25% ×0.08). * = sở hữu từ 1% (theo vòng FPL gần nhất có số liệu). Min L6 = phút thật trong đúng 6 trận gần nhất của đội (6-5-4-3-2-1), không thêm bớt gì (vắng = 0). Thẻ đỏ + làm tròn: số đầu = phút cộng cho cầu thủ bị đuổi (giữ chỗ từ lúc bị đuổi đến phút 90, theo trọng số 6-5-4-3-2-1), số sau = phần làm tròn để mỗi trận đủ 990 (bù ~1 phút mỗi lần thay người). Min L6b = Min L6 + thẻ đỏ + làm tròn, rồi mỗi trận làm tròn đủ 990 (bù ~1 phút mỗi lần thay người) → tổng đội đúng 990; đây là gốc để bù trừ. xMin0 − L6b dương: phần chênh lấy từ những người khác đã đá vị trí của anh ta trong 6 trận gần nhất; âm: chia cho những người khác cùng vị trí (theo phút họ đá ở đó, tối đa 90). Bù trừ: anh ta lấy/chia cho ai, và anh ta nhận (+) / nhường (−) bao nhiêu từ người khác (chỉ chia cho người có từ 10% thời gian ở vị trí đó). xMin 1 = lấy Min L6b làm gốc; người lấy/nhường phút ở mỗi vị trí chọn theo xMin 2 (ai được xMin 2 xếp đá nhiều hơn/ít hơn L6b ở vị trí đó); phần còn lại cân về 990 cho những người xMin 2 xếp cao hơn/thấp hơn xMin 1 ở bất kỳ vị trí nào; mỗi người lên/xuống đúng xMin0 của mình, người cùng vị trí bù ngược lại phần chênh. xMin 2 = tổng phút ở mọi vị trí (tab Minutes by position).</p>')
for short_, club_ in clubs:
    qs_ = [q for q, (c_, p_) in FINP.items() if c_ == club_ and (sum(FIN[q].values()) >= 0.5 or ((p_.get("by") or {}).get("xmin") or 0) >= 0.5 or abs((X0D.get(q) or [0])[0] or 0) >= 0.5)]
    if not qs_: continue
    F.append(f'<h2 id="{html.escape(club_)}">{html.escape(club_)}</h2><table class="fin"><tr><th>Player</th><th class="n">xMin0</th><th class="n">Min L6</th><th class="n">Thẻ đỏ + làm tròn</th><th class="n">Min L6b</th><th class="n">xMin0 − L6b</th><th>Bù trừ</th><th class="n">xMin 1</th><th class="n">xMin 1 − L6b</th><th class="n">xMin 2</th><th class="n">xMin 2 − L6b</th></tr>')
    for q in sorted(qs_, key=lambda q: (-sum(FIN[q].values()), -((FINP[q][1].get("by") or {}).get("xmin") or 0))):
        p_ = FINP[q][1]; xm_ = (p_.get("by") or {}).get("xmin") or 0; xf_ = sum(FIN[q].values()); l6a_ = (X0D.get(q) or [None, "", 0, None, None])[4]; l6_ = (X0D.get(q) or [None, "", 0, None])[3]; dd_ = (X0D.get(q) or [None])[0]
        fl = f' <span class="fl">{html.escape((p_.get("news") or p_.get("status", ""))[:40])}</span>' if p_.get("status", "a") != "a" else ""
        F.append(f'<tr><td>{html.escape(p_["name"])}{" <b title=\"sở hữu 1%+\">*</b>" if q in EO1 else ""}{fl}</td><td class="n">{xm_:.0f}</td><td class="n">{"–" if l6a_ is None else f"{l6a_:.0f}"}</td><td class="n">{rr_fmt_(X0D.get(q))}</td><td class="n">{"–" if l6_ is None else f"{l6_:.0f}"}</td><td class="n {"up" if (dd_ or 0) >= 0.5 else ("dn" if (dd_ or 0) <= -0.5 else "")}">{"–" if dd_ is None else (f"{dd_:+.0f}" if abs(dd_) >= 0.5 else "0")}</td><td class="meta">{html.escape(X0D.get(q, [None, ""])[1])}</td><td class="n big">{(X0D.get(q) or [0, "", xm_])[2]:.0f}</td>{(lambda d1_: f'<td class="n {"up" if d1_ >= 0.5 else ("dn" if d1_ <= -0.5 else "")}">{(f"{d1_:+.0f}" if abs(d1_) >= 0.5 else "0")}</td>')(round((X0D.get(q) or [0, "", xm_])[2]) - round(l6_ or 0))}<td class="n big">{xf_:.0f}</td>{(lambda d2_: f'<td class="n {"up" if d2_ >= 0.5 else ("dn" if d2_ <= -0.5 else "")}">{(f"{d2_:+.0f}" if abs(d2_) >= 0.5 else "0")}</td>')(round(xf_) - round(l6_ or 0))}</tr>')
    sx_ = sum(((FINP[q][1].get("by") or {}).get("xmin") or 0) for q in qs_); sf_ = sum(sum(FIN[q].values()) for q in qs_)
    sl_ = sum((X0D.get(q) or [0, "", 0, 0])[3] for q in qs_)
    F.append(f'<tr style="background:#f3f4f6;font-weight:700"><td>Tổng</td><td class="n">{sx_:.0f}</td><td class="n">{sum((X0D.get(q) or [0, "", 0, 0, 0])[4] for q in qs_):.0f}</td><td class="n">{rr_fmt_([0, "", 0, sum((X0D.get(q) or [0, "", 0, 0, 0, 0])[3] for q in qs_), sum((X0D.get(q) or [0, "", 0, 0, 0, 0])[4] for q in qs_), sum((X0D.get(q) or [0, "", 0, 0, 0, 0])[5] for q in qs_)])}</td><td class="n">{sl_:.0f}</td><td class="n">{sx_ - sl_:+.0f}</td><td class="meta">gốc = Min L6b; sau bù trừ và cân theo xMin 2, tổng xMin 1 = 990</td><td class="n">{sum((X0D.get(q) or [0, "", ((FINP[q][1].get("by") or {}).get("xmin") or 0)])[2] for q in qs_):.0f}</td><td class="n">{sum((X0D.get(q) or [0, "", 0])[2] for q in qs_) - sl_:+.0f}</td><td class="n">{sf_:.0f}</td><td class="n">{sf_ - sl_:+.0f}</td></tr>')
    F.append('</table>')
F.append('</body></html>')
open("final.html", "w").write("\n".join(F))
_json.dump({q: {P_: round(v, 2) for P_, v in FIN[q].items()} for q in FIN}, open("fin_dump.json", "w"))
_json.dump({c_: {P_: q for P_, q in l_.items()} for c_, l_ in LINE.items()}, open("line_dump.json", "w"))

# ---- Hậu vệ tab
D = ['<!DOCTYPE html><html><head><meta charset="utf-8"><title>Hậu vệ</title><style>body{font:14px system-ui;margin:16px}table.dv{border-collapse:collapse;margin-bottom:24px}.dv td,.dv th{border:1px solid #e5e7eb;padding:3px 7px;vertical-align:middle}.dv th{background:#f3f4f6}.n{text-align:right}.big{font-weight:700}tr.pos td{background:#e8eef7;font-weight:700}.c{display:inline-block;min-width:40px;margin:1px 2px;padding:2px 4px;border-radius:4px;text-align:center;font-size:11px;line-height:1.2}.c small{display:block;font-size:10px;color:#6b7280}.here{background:#cdeed8;font-weight:700}.subin{background:#ffe4e6;color:#be123c;font-weight:700}.moved{background:#fff1c7;color:#a16207;font-weight:700}.zero{background:#f3f4f6;color:#6b7280}.out{background:#fff;border:1px solid #e5e7eb;color:#9ca3af}.inj{background:#fff;border:1px solid #e5e7eb;color:#b91c1c}.fl{color:#b91c1c;font-size:11px}.meta{color:#6b7280;font-size:12px;font-weight:400}</style></head><body>']
D.append('<p>Hậu vệ: 1) số hậu vệ trận tới = số hậu vệ đá chính nhiều hơn trong 6 trận gần nhất (hệ số 6-5-4-3-2-1); 2) chỉ lấy các trận đội đá chính đúng số hậu vệ đó; 3) xếp trung vệ trước (RCB, CB, LCB), mỗi chỗ đúng 90; 4) rồi RB, LB với phần phút còn lại của mỗi người (không ai quá 90).</p>')
for club, nback_, w45_, fl6_, dslots_, dinfo_, DALLOC, info_, used_ in DEF_OUT:
    D.append(f'<h2 id="{html.escape(club)}">{html.escape(club)} <span class="meta">· {nback_} hậu vệ (trọng số 4 HV: {w45_.get(4, 0)}, 5 HV: {w45_.get(5, 0)}) · các trận {nback_} HV gần nhất: {", ".join("GW" + str(g) for g in fl6_)}</span></h2><p class="meta">Hàng thủ đá chính: {" · ".join(P_ + " " + html.escape(info_[LINE[club][P_]]["p"]["name"]) for P_ in dslots_ if P_ in LINE.get(club, {}))}</p>')
    D.append('<table class="dv"><tr><th>Player</th><th>Phút last 6 (các trận ' + str(nback_) + ' HV)</th><th class="n">Phút last 6 (6-5-4-3-2-1)</th><th>Usual min (bỏ trận vắng)</th><th class="n">Usual min (6-5-4-3-2-1)</th><th class="n">xMin<br><small>usual × hệ số</small></th><th class="n">Usual khi người trên khỏe<br><small>chỉ các trận người xếp trên đều có mặt</small></th><th class="n">Xếp</th><th class="n">Tổng ở hàng thủ</th><th class="n">Giữ cho vị trí khác</th></tr>')
    for P_ in dslots_:
        tot_ = sum(v for (a, q), v in DALLOC.items() if a == P_)
        cp_ = COMP.get((club, P_), ([], []))
        cpt_ = (" · cạnh tranh: " + ", ".join(html.escape(info_[q]["p"]["name"]) for q in cp_[0]) + " (các trận cả nhóm đều có mặt: " + ", ".join("GW" + str(g) for g in cp_[1]) + ")") if cp_[0] else ""
        D.append(f'<tr class="pos"><td colspan="10">{P_} <span class="meta">· xếp: {tot_:.0f}/90{cpt_}</span></td></tr>')
        qs_ = [q for (a, q), v in DALLOC.items() if a == P_ and (v >= 0.5 or dinfo_[q]["us"].get(P_, 0) >= 0.5 or dinfo_[q]["l6"].get(P_, 0) >= 0.5)]
        for q in sorted(qs_, key=lambda q: (-DALLOC[(P_, q)], -dinfo_[q]["us"].get(P_, 0))):
            I = info_[q]; p = I["p"]; pm__ = p.get("pastMin") or {}
            def ch_(gl):
                o_ = []
                for g in gl:
                    mn = sum(pm__.get(str(g)) or [0]); why_ = (p.get("pastWhy") or {}).get(str(g)) or []
                    if mn == 0:
                        o_.append(f'<span class="c {"inj" if why_ else "zero"}"><small>GW{g}</small>{"/".join(why_) if why_ else "0+0"}</span>'); continue
                    v = dinfo_[q]["pg"].get(g, {}).get(P_, 0); sp = start_at.get((q, g))
                    if v >= 0.5: o_.append(f'<span class="c {"here" if sp else "subin"}"><small>GW{g}</small>{round(v)}{"" if sp else " on"}</span>')
                    else: o_.append(f'<span class="c zero"><small>GW{g}</small>0+{round(mn)}</span>')
                return "".join(o_)
            x0_ = dinfo_[q]["us"].get(P_, 0) * (lambda pp: 1.0)(p)
            fl = f' <span class="fl">{html.escape((p.get("news") or I["stt"])[:40])}</span>' if I["stt"] != "a" else ""
            D.append(f'<tr><td>{html.escape(p["name"])}{fl}</td><td>{ch_(fl6_)}</td><td class="n">{dinfo_[q]["l6"].get(P_, 0):.0f}</td><td>{ch_(dinfo_[q]["uw"])}</td><td class="n">{dinfo_[q]["us"].get(P_, 0):.0f}</td><td class="n">{DX0.get((club, P_, q), 0):.0f}</td><td class="n">{(f"{CU[(club, P_, q)][0]:.0f}<br><small class=meta>{len(CU[(club, P_, q)][1])} trận</small>") if (club, P_, q) in CU else ""}</td><td class="n big">{DALLOC[(P_, q)]:.0f}{"<br><small class=meta>đá chính</small>" if LINE.get(club, {}).get(P_) == q else ""}</td><td class="n">{used_.get(q, 0):.0f}</td><td class="n">{RESV.get((club, q), 0):.0f}</td></tr>')
    D.append('</table>')
D.append('</body></html>')
open("defenders.html", "w").write("\n".join(D))

print('ok')

import json as _j; _j.dump(GROUPS, open("groups_dump.json", "w"), ensure_ascii=False)
_j.dump({"rotated": ROTATED, "log": ROT_LOG, "holes": HOLE_LOG, "park": PARK_LOG}, open("rotated.json", "w"), ensure_ascii=False)
if _os.environ.get("DBG"):
    for nm_ in ("Havertz", "Eze", "Madueke", "Tzolis", "Saka", "Trossard", "Merino"):
        q = [k_ for k_, v in names.items() if v[0] == nm_]
        for q_ in q: print(nm_, {r: (can[q_][r], sub_n[q_][r], sub_adm[q_][r]) for r in ("AM", "ST", "LW", "RW", "CM") if can[q_][r] or sub_n[q_][r]})

# admin positions page: places the admin put in by hand (and the same pair met again)
A = ['<!DOCTYPE html><html><head><meta charset="utf-8"><title>Admin positions</title><style>body{font:14px system-ui;margin:16px}table{border-collapse:collapse;margin-bottom:24px}td,th{border:1px solid #e5e7eb;padding:3px 8px;text-align:left}th{background:#f3f4f6}.meta{color:#6b7280;font-size:12px}.p{font-weight:700}.pair{color:#92400e}h3{font-size:14px;margin:4px 0}</style></head><body>',
     f'<p class="meta">Admin ghi "cầu thủ X đá được vị trí Y". Dòng All GW = 1 trận ảo: không thêm phút, chỉ giúp hệ thống xếp các pha thay người (khớp thẳng, swap, xoay) và hiện thành +1 màu đen ở tab Starts by position.<br><b>Mức start</b>: được xếp start, vào sân và dạt sang vị trí đó. <b>Mức sub</b>: được vào sân và dạt sang, không xếp start.<br><b>All GW</b>: áp dụng mọi trận. <b>GWx</b>: không phải trận ảo, chỉ cho phép trong đúng vòng đó (trường hợp đặc biệt); pha khớp nhờ dòng này không tính là thạo cho vòng khác.<br>Admin cũng có thể ghi đè sơ đồ của một trận (Đổi sơ đồ trận): cả trận, hoặc từ một phút (ví dụ "từ 45\': 4-2-3-1"), khi đó lần thay người đầu tiên từ phút đó xếp lại cả đội theo sơ đồ mới.</p>']
byclub = collections.defaultdict(list)
for x in ADM_LOG: byclub[x[0]].append(x)
parkby = collections.defaultdict(list)
for x in PARK_LOG: parkby[x[0]].append(x)
SHORT = {c: sh for sh, c in clubs}
def mlabel(club, gw):   # home team upper case, away lower case: LIV vs ars
    for m in pl.values():
        if m["mw"] == gw and club in (m["home"], m["away"]):
            return f'{SHORT.get(m["home"], m["home"][:3]).upper()} vs {SHORT.get(m["away"], m["away"][:3]).lower()}'
    return ""
rotby = collections.defaultdict(list)
for x in ROT_LOG: rotby[x[0]].append(x)
holeby = collections.defaultdict(list)
for x in HOLE_LOG: holeby[x[0]].append(x)
ATH = _json.load(open("admin_thao.json")) if _os.path.exists("admin_thao.json") else {}
athby = collections.defaultdict(list)
for k_, v_ in ATH.items(): athby[k_.split("|")[0]].append((k_.split("|", 1)[1], v_))
fovby = collections.defaultdict(list)
for k_, v_ in FORM_OVR_RAW.items():
    for x_ in v_.split(";"): fovby[k_.split("|")[0]].append((int(k_.split("|")[1]), x_))
movby = collections.defaultdict(list)
for k_, v_ in MOVE_OVR.items():
    c_, g_ = k_.rsplit("|", 1)
    for mv_ in v_: movby[c_].append((int(g_),) + tuple(mv_))
for club in [c for _, c in clubs if c in parkby or c in athby or c in fovby or c in movby]:
    xs = byclub.get(club, [])
    summ = collections.Counter((x[4], x[6]) for x in xs)
    A.append(f'<h2 id="{html.escape(club)}">{html.escape(club)}</h2>')
    if fovby.get(club):
        A.append('<h3>Đổi sơ đồ trận (admin)</h3><table><tr><th>Phạm vi</th><th>Trận</th><th>Từ</th><th>Sơ đồ</th></tr>')
        for g_, f_ in sorted(fovby[club]): A.append(f'<tr><td>GW{g_}</td><td>{mlabel(club, g_)}</td><td>{("từ " + f_.split(":")[0] + "\'") if ":" in f_ else "start"}</td><td class="p">{f_.split(":")[-1]}</td></tr>')
        A.append("</table>")
    if movby.get(club):
        A.append('<h3>Đổi vị trí giữa trận (admin)</h3><table><tr><th>Trận</th><th>Phút</th><th>Cầu thủ</th><th>Sang</th></tr>')
        for g_, t_m, w_, r_ in sorted(movby[club]): A.append(f'<tr><td>GW{g_} · {mlabel(club, g_)}</td><td>{t_m}\'</td><td>{html.escape(w_)}</td><td class="p">{r_}</td></tr>')
        A.append("</table>")
    if athby.get(club):
        A.append('<h3>Vị trí admin thêm (All GW = 1 trận ảo cho mọi vòng; GWx = chỉ có hiệu lực trong vòng đó)</h3><table><tr><th>Player</th><th>Vị trí</th><th>Mức</th><th>Phạm vi</th><th>Trận</th></tr>')
        LVN = {"start": "start", "sub": "sub"}
        rows_ = [(pn, e) for pn, ents in athby[club] for e in (ents if isinstance(ents, list) else [])]
        # All GW first, then GW1, GW2...; within each, start before sub
        rows_.sort(key=lambda x: (0 if x[1].get("gw", "all") == "all" else 1, 0 if x[1].get("gw", "all") == "all" else int(x[1]["gw"]), 0 if x[1].get("level") == "start" else 1, x[0], x[1]["place"]))
        for pn, e in rows_:
            if True:
                A.append(f'<tr><td>{html.escape(pn)}</td><td class="p">{e["place"]}</td><td>{LVN.get(e.get("level"), e.get("level"))}</td><td>{"All GW" if e.get("gw", "all") == "all" else "GW" + str(e["gw"])}</td><td>{"–" if e.get("gw", "all") == "all" else mlabel(club, int(e["gw"]))}</td></tr>')
        A.append("</table>")
    if parkby.get(club):
        A.append('<h3>Admin cho pass (người vào → Other, không tính phút; vị trí người ra mất phút)</h3><table><tr><th>Trận</th><th>Vào</th><th>Ra</th><th>Vị trí mất phút</th></tr>')
        for c_, gw, t, on, off, r in sorted(parkby[club], key=lambda x: (x[1], minute(x[2]))):
            A.append(f'<tr><td>GW{gw} {t}\' · {mlabel(club, gw)}</td><td>{html.escape(on)}</td><td>{html.escape(off)}</td><td class="p">{r}</td></tr>')
        A.append("</table>")
open("admin_positions.html", "w").write("\n".join(A + ["</body></html>"]))
_j.dump({q: {r: [sub_n[q][r], sub_adm[q][r], sub_rot[q][r], mv_n[q][r], sub_gw[q][r], mv_gw[q][r]] for r in set(sub_n[q]) | set(sub_adm[q]) | set(sub_rot[q]) | set(mv_n[q]) | set(sub_gw[q]) | set(mv_gw[q])} for q in set(sub_n) | set(sub_adm) | set(sub_rot) | set(mv_n) | set(sub_gw) | set(mv_gw)}, open("sub_counts.json", "w"))

_j.dump(clubs, open("clubs_order.json", "w"), ensure_ascii=False)
_j.dump(ALL_LOG, open("all_log.json", "w"), ensure_ascii=False, default=str)

# every sub this season, match by match
SB = ['<!DOCTYPE html><html><head><meta charset="utf-8"><title>Subs by match</title><style>body{font:14px system-ui;margin:16px}table{border-collapse:collapse;margin-bottom:18px}td,th{border:1px solid #e5e7eb;padding:3px 7px;text-align:left}th{background:#f3f4f6}h3{font-size:14px;margin:10px 0 4px}.bad{color:#b91c1c;font-weight:700}.ok{color:#15803d}.rot{color:#a16207}.adm{color:#7c3aed}.red{color:#b91c1c}.grp{color:#6b7280;font-size:12px}.virt td{background:#fffbeb;font-style:italic}.sub2 td{background:#fafafa;font-style:italic;color:#4b5563}tr.rotm td{border-top:2px solid #f59e0b}</style></head><body>']
alb = collections.defaultdict(list)
for x in ALL_LOG: alb[x[0]].append(x)
for club in [c for _, c in clubs if c in alb]:
    SB.append(f'<h2 id="{html.escape(club)}">{html.escape(club)}</h2>')
    for gw in sorted({x[1] for x in alb[club]}):
        xs0 = [x for x in alb[club] if x[1] == gw]
        xs = []
        for tm in sorted({x[2] for x in xs0}):
            at = [x for x in xs0 if x[2] == tm]
            reds_ = [x for x in at if x[9].startswith("thẻ đỏ")]
            chain_ = [x for x in at if x[9] in ("dòng phụ", "dòng ảo")]
            mains_ = [x for x in at if x not in reds_ and x not in chain_]
            rot_m = [x for x in mains_ if x[9] == "rotate"]
            xs += reds_ + [x for x in mains_ if x not in rot_m]   # the changes that fit, on their own
            for x in rot_m:                                       # each turned change, its chain right below
                xs.append(x); xs += [c for c in chain_ if c[10] == x[10]]
        SB.append(f'<h3>GW{gw} · {mlabel(club, gw)}</h3><table><tr><th>Phút</th><th>Ra</th><th>Vị trí</th><th>Vào</th><th>Vị trí</th><th>Trạng thái</th></tr>')
        prev_kind = None
        for c_, g_, tm, tstr, n, off, offp, on, plc, st_, own_ in xs:
            if st_ == "dòng ảo": continue   # the move itself is clear from the side rows around it
            if False:
                SB.append(f'<tr class="virt"><td></td><td>{html.escape(off)}</td><td>{offp}</td><td>{html.escape(on)}</td><td><b>{plc}</b></td><td class="rot">rotate · dòng ảo (dạt chỗ)</td></tr>'); continue
            if st_ == "dòng phụ":
                SB.append(f'<tr class="sub2"><td></td><td>↳ {html.escape(off)}</td><td>{offp}</td><td>{html.escape(on)}</td><td><b>{plc}</b></td><td class="rot">rotate · dòng phụ</td></tr>'); continue
            if st_.startswith("thẻ đỏ"):
                SB.append(f'<tr><td>{tstr}\'</td><td class="red">{html.escape(off)}</td><td class="red">{offp}</td><td></td><td></td><td class="red">thẻ đỏ / rời sân, không ai vào</td></tr>'); continue
            cls = "bad" if st_ in ("chưa khớp", "chờ cả lượt") else "rot" if st_.startswith(("rotate", "swap", "bù")) else "adm" if "trận ảo" in st_ else "ok"
            SB.append(f'<tr class="{"rotm" if st_ == "rotate" else ""}"><td>{tstr}\'{" <span class=grp>(" + str(n) + " người)</span>" if n > 1 else ""}</td><td>{html.escape(off)}</td><td>{offp}</td><td>{html.escape(on)}</td><td><b>{plc}</b></td><td class="{cls}">{html.escape(st_)}</td></tr>')
        SB.append("</table>")
open("subs_by_match.html", "w").write("\n".join(SB + ["</body></html>"]))
