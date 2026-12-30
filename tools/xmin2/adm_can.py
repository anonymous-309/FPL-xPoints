# Admin-confirmed subs: each one counts like a start in that place, so the man "plays it well" there (thạo)
import json, os, collections
def apply(can, pl, names, GW):
    conf = json.load(open("subs_confirmed.json")) if os.path.exists("subs_confirmed.json") else {}
    adm = collections.defaultdict(collections.Counter)
    for m_ in pl.values():
        if not m_.get("events") or m_["mw"] >= GW: continue
        for side_, key_ in (("home", "homeTeam"), ("away", "awayTeam")):
            for x in (m_["events"].get(key_) or {}).get("subs") or []:
                if str(x.get("playerOnId")) in ("None", ""): continue
                o = "c" + str(x["playerOnId"])
                ck = f"{m_[side_]}|{m_['mw']}|{x['time']}|{names.get(o, (o,))[0]}"
                if ck in conf: adm[o][conf[ck]] += 1
    # an admin-confirmed rotation: the man moved on the pitch plays his new place (Villa GW7: Mings to LB)
    rc = json.load(open("rot_confirmed.json")) if os.path.exists("rot_confirmed.json") else {}
    for ck, v in rc.items():
        for q, nm_ in names.items():
            if nm_[0] == v["moved"]: adm[q][v["to"]] += 1
    # a place the admin says a man plays, not tied to one change (Arsenal: Calafiori LW)
    # admin: "X plays Y" at level start or sub, for all gameweeks or for one gameweek (this season) only.
    # all-GW entries add a virtual start for good; one-GW entries count only in that gameweek (ADM_GW)
    at = json.load(open("admin_thao.json")) if os.path.exists("admin_thao.json") else {}
    # each man's clubs this season, so "Coventry City|Dasilva" is not also Brentford's Dasilva
    import sys; sys.path.insert(0, ".."); import pl_archive as _P
    clubs_of = collections.defaultdict(set)
    for m_ in pl.values():
        if not m_.get("lineups"): continue
        try: fm_ = _P.to_fotmob(m_)[0]["lineup"]
        except Exception: continue
        for side_ in ("home", "away"):
            lu_ = fm_.get(side_) or {}
            for grp in ("starters", "subs"):
                for row in lu_.get(grp) or []:
                    clubs_of["c" + str(row[0])].add(m_[side_]); FULL["c" + str(row[0])] = row[1]
    global ADM_GW, ADM_LEVEL
    ADM_GW = collections.defaultdict(set); ADM_LEVEL = {}
    for key, ents in at.items():
        club0, nm0 = key.split("|", 1)
        for q, nm_ in names.items():
            if nm_[0] != nm0 or (clubs_of and club0 not in clubs_of.get(q, ())): continue
            for e in ents:
                r, lv, gw = e["place"], e.get("level", "sub"), e.get("gw", "all")
                ADM_LEVEL.setdefault((q, r), []).append((lv, gw))
                if gw == "all": adm[q][r] += 1
                else: ADM_GW[(q, r)].add(int(gw))
    # FotMob: each player's main position = a virtual start ("start fm"), each other position = a virtual sub ("sub fm");
    # FotMob's unspecific ones ("forward", "midfielder", coaches) are left out
    CLUBS.clear(); CLUBS.update(clubs_of)
    FM.clear(); FM.update(fm_places(clubs_of, names))
    for q, ents in FM.items():
        for r, lv, n in ents:
            ADM_LEVEL.setdefault((q, r), []).append((lv, "all", n))
            adm[q][r] += n
    for o, c in adm.items():
        for r, n in c.items(): can[o][r] += n
    return adm


FULL = {}; FM = {}; CLUBS = {}
FM_CB = {"33": "RCB", "34": "RCB", "35": "CB", "36": "LCB", "37": "LCB"}
FM_PL = {"GK": "GK", "RB": "RB", "RWB": "RB", "LB": "LB", "LWB": "LB", "DM": "CM", "CM": "CM", "AM": "AM",
         "RM": "RW", "RW": "RW", "LM": "LW", "LW": "LW", "ST": "ST"}


def _key(s):
    import unicodedata, re
    s = (s or "").translate(str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "Ae", "ß": "ss", "đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "ı": "i", "'": "", "’": ""}))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z ]", " ", s).split())


def fm_club(slug):
    return {"afc-bournemouth": "Bournemouth", "brighton-hove-albion": "Brighton and Hove Albion"}.get(slug, slug.replace("-", " ").title())


def fm_place(p):
    if p[1] == "CB": return FM_CB.get(str(p[3]), "CB")
    return FM_PL.get(p[1])


def fm_places(clubs_of, names):
    """{q: [(place, "start fm" | "sub fm")]} from archive/fotmob/positions.json, matched to our players by club and name"""
    f = "../../archive/fotmob/positions.json"
    if not os.path.exists(f): return {}
    fm = json.load(open(f))
    by_club = collections.defaultdict(list)
    for q, cs in clubs_of.items():
        for c in cs: by_club[c].append(q)
    out = {}; MISS.clear()
    for fid, v in fm.items():
        prim = v.get("primary")
        if not prim or not prim[1]: continue   # unspecific: left aside
        club = fm_club(v["team"]); k = _key(v["name"]); kt = k.split()
        cands = by_club.get(club, [])
        hit = [q for q in cands if _key(FULL.get(q, "")).replace(" ", "") == k.replace(" ", "")]
        if not hit:   # "Kaine Kesler Hayden" vs "Kaine Kesler-Hayden", "Joao Pedro" vs "João Pedro Junqueira de Jesus"
            hit = [q for q in cands if set(kt) <= set(_key(FULL.get(q, "")).split()) or set(_key(FULL.get(q, "")).split()) <= set(kt)]
        if not hit:
            hit = [q for q in cands if kt and _key(FULL.get(q, "")).split()[-1:] == kt[-1:] and _key(FULL.get(q, ""))[:1] == k[:1]]
        if not hit:   # "Ferdi Kadoglu" (the page's address drops the ı) vs "Ferdi Kadıoğlu"
            import difflib
            sc = sorted(((difflib.SequenceMatcher(None, k, _key(FULL.get(q, ""))).ratio(), q) for q in cands), reverse=True)
            if sc and sc[0][0] >= 0.85 and (len(sc) < 2 or sc[1][0] < sc[0][0] - 0.1): hit = [sc[0][1]]
        if len(hit) != 1: MISS.append((club, v["name"], len(hit))); continue
        q = hit[0]; ents = {}
        # as many virtual matches as FotMob counts there (at least one); two FotMob places on one of ours (DM + CM) add up
        for p, lv in [(prim, "start fm")] + [(x, "sub fm") for x in v.get("others") or []]:
            r = fm_place(p)
            if not r: continue
            n = int(p[2] or 0) if len(p) > 2 else 0
            n = max(n, 1)
            if r in ents: ents[r] = (ents[r][0], ents[r][1] + n)
            else: ents[r] = (lv, n)
        out[q] = [(r, lv, n) for r, (lv, n) in ents.items()]
    return out
MISS = []
ADM_GW = collections.defaultdict(set); ADM_LEVEL = {}
