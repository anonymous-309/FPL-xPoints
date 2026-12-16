"""Draft depth chart for every club (chat test, not used by the site).

Steps: (1) each player's share of starting minutes by place over the club's last 38 league matches, half-life 12
(DM merged into CM); his best place is the biggest share. (2) Starting XI: the places of the likely XI's formation,
each filled by the player whose best place it is with the highest xMin (x1.2 if he started the last league match).
(3) Bench: the next 9 by that score, one of them a keeper. (4) The minutes each starter leaves (90 - xMin) go to the
bench: first players whose best place it is, then any with xMin left, by their minutes in that place."""
import difflib
import json
import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fpl_xpoints as F  # noqa: E402

MG = {"LDM": "CM", "RDM": "CM", "DM": "CM", "LCM": "CM", "RCM": "CM", "CM": "CM", "RWB": "RB", "LWB": "LB",
      "LAM": "AM", "RAM": "AM", "RST": "ST", "LST": "ST", "RM": "RW", "LM": "LW", "CB": "CB"}
POS_OK = {"GK": {"GK"}, "RB": {"DEF"}, "LB": {"DEF"}, "RCB": {"DEF"}, "CB": {"DEF"}, "LCB": {"DEF"},
          "CM": {"MID", "DEF"}, "AM": {"MID", "FWD"}, "RW": {"MID", "FWD"}, "LW": {"MID", "FWD"}, "ST": {"FWD", "MID"}}


CBS = {"RCB", "CB", "LCB"}


def same(a, b):
    return a == b or (a in CBS and b in CBS)


_HC = {}


def history(cut=None):
    """Club -> matches oldest first: [{name key: (role, minutes, None)}] for starters, plus 1-for-1 substitutes as
    {name key: (role of the man he replaced, minutes, name key of that man)} (checked for the same FPL position later).
    2026-27: the substitution minute and the man he replaced. 2025-26 (no substitution minutes): the starters whose
    minutes and his add up to 90 (+-1); the first of them with his FPL position is taken."""
    import gzip
    out = {}
    for season in ("2025-26", "2026-27"):
        f = ROOT / "archive" / "fotmob" / f"{season}.json.gz"
        if not f.exists():
            continue
        ms = json.loads(gzip.decompress(f.read_bytes()))
        for m in sorted(ms.values(), key=lambda m: int(m.get("round") or 0)):
            if cut and season == "2026-27" and int(m.get("round") or 0) >= cut:  # a backtest: only matches before that gameweek
                continue
            mins = {str(p[0]): (p[2] or {}).get("minutes_played") for p in m.get("players") or [] if len(p) >= 3}
            ev = m.get("ev") or {}
            subs = [x for x in ev.get("subs") or [] if len(x) >= 5]
            for side, home in (("home", 1), ("away", 0)):
                lu = (m.get("lineup") or {}).get(side) or {}
                sts = lu.get("starters") or []
                if not sts or not m.get(side):
                    continue
                names = {int(x[0] or 0): x[1] for x in sts + (lu.get("subs") or []) if len(x) >= 2}
                off = {}
                for x in subs:
                    if int(x[2]) == home:
                        off[int(x[4])] = min(90, int(x[0]))
                for x in ev.get("reds") or []:
                    if len(x) >= 4 and int(x[2]) == home:
                        off.setdefault(int(x[3]), min(90, int(x[0] or 0)))
                one, role_of = {}, {}
                for st in sts:
                    if len(st) >= 3 and st[1]:
                        mn = mins.get(str(st[1]))
                        mn = int(mn if mn is not None else off.get(int(st[0] or 0), 90))
                        k = F._name_key(st[1])
                        one[k] = (F.ROLE_OF(st[2]), mn, None)
                        role_of[k] = (F.ROLE_OF(st[2]), mn)
                if subs:  # exact minutes
                    mine = [x for x in subs if int(x[2]) == home]
                    for x in mine:
                        t = int(x[0])
                        on, gone = names.get(int(x[3])), names.get(int(x[4]))
                        if not on or not gone or F._name_key(gone) not in role_of:
                            continue
                        end = off.get(int(x[3]), 90)
                        one.setdefault(F._name_key(on), [(role_of[F._name_key(gone)][0], max(0, end - t), F._name_key(gone))])
                else:  # minutes only
                    came = [(F._name_key(x[1]), mins.get(str(x[1]))) for x in lu.get("subs") or [] if len(x) >= 3 and x[2] and mins.get(str(x[1]))]
                    for k, mn in came:
                        goes = [g for g, (r, gm) in role_of.items() if gm < 90 and abs(gm + mn - 90) <= 1]
                        if goes:  # any of them: the one of his FPL position is picked later
                            one.setdefault(k, [(role_of[g][0], int(mn), g) for g in goes])
                one["_bench"] = [F._name_key(x[1]) for x in lu.get("subs") or [] if len(x) >= 2 and x[1]]  # named on the bench
                out.setdefault(F._club(m[side]), []).append(one)
    return out


def run(data, news, only=None, positions=False, cut=None, from_last=False, collect=None):
    """collect: a dict filled with player id -> minutes (starter, plus what he fills in) instead of printing."""
    gw = str(cut) if cut else str(min(int(g) for p in data["players"] for g in p["byGw"]))
    if cut not in _HC:
        _HC[cut] = history(cut)
    hist_all = _HC[cut]
    fpl_pos_all = {}
    for p in data["players"]:
        fpl_pos_all.setdefault(F._name_key(p.get("fullName") or p["name"]), p["position"])
    for t in news["teams"]:
        if only and t["short"] not in only:
            continue
        squad = [p for p in data["players"] if p["team"] == t["short"]]
        hist = (hist_all.get(F._club(t["name"])) or [])[-38:]
        full = lambda p: F._name_key(p.get("fullName") or p["name"])
        memo = {}

        def find(name):
            if name in memo:
                return memo[name]
            nk, hit = F._name_key(name), None
            for test in (lambda p: full(p) == nk, lambda p: F._name_key(p["name"]) == nk, lambda p: set(nk.split()) <= set(full(p).split()),
                         lambda p: set(F._name_key(p["name"]).split()) <= set(nk.split()) and nk.split()[-1] in full(p).split(), lambda p: nk.split()[-1] == full(p).split()[-1], lambda p: nk.split()[-1] in full(p).split()):
                h = [p for p in squad if test(p)]
                if len(h) == 1:
                    hit = h[0]
                    break
            if hit is None:
                best = max(((max(difflib.SequenceMatcher(None, a_, b_).ratio() for a_ in (F._name_key(p["name"]), full(p), full(p).split()[-1]) for b_ in (nk, nk.split()[-1])), p) for p in squad), key=lambda x: x[0], default=(0, None))  # whole names or surnames only: "gabriel martinelli" is not Gabriel
                hit = best[1] if best[0] >= 0.8 else None
            memo[name] = hit
            return hit

        n = len(hist)
        w = 0.5 ** (np.arange(n - 1, -1, -1) / 12) if n else np.array([])
        share = {}
        benched = {}  # times named on the bench, weighted like the minutes
        for wi, one in zip(w, hist):
            for name in one.get("_bench", ()):
                q = find(name)
                if q:
                    benched[q["id"]] = benched.get(q["id"], 0.0) + wi
            for name, val in one.items():
                if name == "_bench":
                    continue
                q = find(name)
                if not q:
                    continue
                if isinstance(val, list):  # a substitute: only in the place of a man of his FPL position
                    hit = None
                    for r, m, gone in val:
                        g = find(gone)
                        if (g["position"] if g else fpl_pos_all.get(gone)) == q["position"]:
                            hit = (r, m)
                            break
                    if hit is None:
                        continue
                    r, m = hit
                else:
                    r, m, _ = val
                if q:
                    r = MG.get(r, r)
                    share.setdefault(q["id"], {})
                    share[q["id"]][r] = share[q["id"]].get(r, 0) + wi * m / w.sum()
        last = {find(k)["id"] for k, v in (hist[-1] if hist else {}).items() if k != "_bench" and not isinstance(v, list) and find(k)}
        xm = {p["id"]: float((p["byGw"].get(gw) or {}).get("xmin") or 0) for p in squad}
        fit = {p["id"]: (p.get("status") or "a") in ("a", "d") for p in squad}
        score = {i: xm[i] * (1.2 if i in last else 1.0) for i in xm}
        best = {i: max(s, key=s.get) for i, s in share.items()}
        by = {p["id"]: p for p in squad}
        if from_last:  # the places of the club's last line-up (a backtest has no team news)
            slots = [MG.get(v[0], v[0]) for k_, v in (hist[-1] if hist else {}).items() if k_ != "_bench" and not isinstance(v, list)]
        else:
            slots = [MG.get(o.get("role") or "", o.get("role") or "") for o in t["xi"]]
        order = ["GK", "RB", "RCB", "CB", "LCB", "LB", "CM", "AM", "RW", "LW", "ST"]
        slots.sort(key=lambda r: order.index(r) if r in order else 99)
        if positions:  # the list of players and their minutes by place, instead of the XI
            gw_ = gw
            print(f"\n## {t['name']}\n")
            print("| Player | xMin | Usual xMin (no injury) | Status | Minutes by place (a match, 38/12) | Good at |")
            print("|---|---|---|---|---|---|")
            lr = {}
            for k_, v in (hist[-1] if hist else {}).items():
                q = find(k_) if k_ != "_bench" else None
                if q and not isinstance(v, list):
                    lr[q["id"]] = MG.get(v[0], v[0])
            for p in sorted(squad, key=lambda p: (-xm[p["id"]], -float(p.get("minUsual") or 0))):
                i = p["id"]
                sh = share.get(i, {})
                tot_ = sum(sh.values())
                parts = ", ".join(f"{r} {v:.0f} ({v / tot_ * 100:.0f}%)" for r, v in sorted(sh.items(), key=lambda x: -x[1]) if v >= 0.5) if tot_ else "–"
                gd = sorted({r for r, v in sh.items() if tot_ and round(v / tot_ * 100) >= 30} | ({max(sh, key=sh.get)} if sh else set()) | ({lr[i]} if i in lr else set())) if (sh or i in lr) else []
                st = "" if fit[i] else " (out)"
                stt = {"a": "fit", "d": "doubtful", "i": "injured", "s": "suspended", "u": "unavailable", "n": "not eligible"}.get(p.get("status") or "a", p.get("status"))
                stt += f" ({p['news']})" if p.get("news") else ""
                print(f"| {p['name']}{st} | {xm[i]:.0f} | {float(p.get('minUsual') or 0):.0f} | {stt} | {parts} | {', '.join(gd) or '–'} |")
            continue
        # places he is good at: 30% or more of his starting minutes (and always his best place)
        good = {i: {r for r, v in sh.items() if round(v / (sum(sh.values()) or 1) * 100) >= 30} | {best[i]} for i, sh in share.items()}  # the % as shown, rounded
        for k, v in (hist[-1] if hist else {}).items():  # and the place he started in last match
            q = find(k) if k != "_bench" else None
            if q and not isinstance(v, list):
                good.setdefault(q["id"], set()).add(MG.get(v[0], v[0]))
        can = lambda i, r: any(same(g, r) for g in good.get(i, ()))
        # starting XI: the assignment of players to places with the most xMin in all (score: x1.2 if he started the
        # last match), players good at a place first; on a tie, the larger share of his minutes in that place, and the
        # place he started in last match
        from scipy.optimize import linear_sum_assignment
        last_role = {}
        for k_, v in (hist[-1] if hist else {}).items():
            q = find(k_) if k_ != "_bench" else None
            if q and not isinstance(v, list):
                last_role[q["id"]] = MG.get(v[0], v[0])
        cands = [i for i in xm if fit[i]]
        val = np.full((len(cands), len(slots)), -1e12)
        for a_, i in enumerate(cands):
            sh = share.get(i, {})
            tot_ = sum(sh.values()) or 1.0
            for k, r in enumerate(slots):
                pct = sum(v for g, v in sh.items() if same(g, r)) / tot_ * 100
                tie = sh.get(r, 0) / tot_ * 100 + (50 if last_role.get(i) == r else 0)  # the exact place (RCB, not LCB)
                sc = xm[i] * (1.0 if same(last_role.get(i), r) else 1.0)  # (no x1.1) in the place he started last match
                if can(i, r):
                    val[a_, k] = sc * 1000 + tie
                elif pct > 0:
                    val[a_, k] = sc * 1000 + tie - 1e9
                elif by[i]["position"] in POS_OK.get(r, set()):
                    val[a_, k] = sc * 1000 - 2e9
        xi = [None] * len(slots)
        used = set()
        if cands:
            rows, cols = linear_sum_assignment(-val)
            for a_, k in zip(rows, cols):
                if val[a_, k] > -1e11:
                    xi[k] = cands[a_]
                    used.add(cands[a_])
        # bench: 9, one a keeper
        rest = sorted((i for i in xm if fit[i] and i not in used), key=lambda i: -xm[i])
        gk = next((i for i in rest if by[i]["position"] == "GK"), None)
        bench = ([gk] if gk else []) + [i for i in rest if i != gk and xm[i] > 0][: 9 - (1 if gk else 0)]
        left = {i: xm[i] for i in bench}
        need = [max(0.0, 90 - xm[i]) if i else 90.0 for i in xi]
        fills = [[] for _ in xi]
        shown = {}  # a starter's minutes when his place was scaled up to 90

        def scale_up(ids, base):
            """Minutes for a place under 90 between them, scaled up to 90 in their ratio; a doubtful player (flagged)
            keeps his own minutes, the others share the rest."""
            flag = [i for i in ids if (by[i].get("status") or "a") == "d"]
            free = [i for i in ids if i not in flag]
            room = 90 - sum(base[i] for i in flag)
            tot_ = sum(base[i] for i in free)
            if not free or tot_ <= 0 or room <= 0:
                return {}
            out_ = {i: base[i] for i in flag}
            out_.update({i: base[i] * room / tot_ for i in free})
            return out_
        # the minutes each starter leaves go to the reserves good at that place, shared by their xMin; only with
        # nobody good at it on the bench do reserves who played there (then of the same FPL position) step in, up to
        # their xMin
        for k, r in enumerate(slots):
            if need[k] < 0.5:
                continue
            good_b = [i for i in bench if can(i, r)]
            if good_b:
                wts = {i: max(xm[i], 1.0) for i in good_b}
                tot = sum(wts.values())
                if xi[k] is not None and xm[xi[k]] + sum(xm[i] for i in good_b) < 90:  # under 90 between them: each his xMin, the rest left short
                    for i in sorted(good_b, key=lambda i: -xm[i]):
                        fills[k].append((i, xm[i]))
                        left[i] -= xm[i]
                    need[k] = 90 - xm[xi[k]] - sum(xm[i] for i in good_b)
                    continue
                else:
                    for i in sorted(good_b, key=lambda i: -wts[i]):
                        fills[k].append((i, need[k] * wts[i] / tot))
                        left[i] -= need[k] * wts[i] / tot
                need[k] = 0.0
                continue
            for i in sorted((i for i in bench if share.get(i, {}).get(r, 0) > 0), key=lambda i: -share[i][r]):
                g = min(need[k], max(left[i], 0.0))
                if g >= 0.5:
                    fills[k].append((i, g))
                    need[k] -= g
                    left[i] -= g
        for k, r in enumerate(slots):  # nobody good at it on the bench: a reserve of the same FPL position
            if need[k] < 0.5 or xi[k] is None:
                continue
            for i in sorted((i for i in bench if left[i] > 0.5 and by[i]["position"] == by[xi[k]]["position"]), key=lambda i: -left[i]):
                g = min(need[k], left[i])
                if g >= 0.5:
                    fills[k].append((i, g))
                    need[k] -= g
                    left[i] -= g
        added = []
        # fewer than 9 reserves with minutes: the 9th (and any free place) goes to a fit player for a place still short
        # (one who played there first, else one of the starter's FPL position); he takes what is missing there
        for k in sorted(range(len(slots)), key=lambda k: -need[k]):
            if need[k] < 0.5 or len(bench) >= 9 or xi[k] is None:
                continue
            r = slots[k]
            extra = [i for i in xm if fit[i] and i not in used and i not in bench]
            pick = sorted((i for i in extra if share.get(i, {}).get(r, 0) > 0), key=lambda i: (-benched.get(i, 0), -share[i][r])) or \
                sorted((i for i in extra if by[i]["position"] == by[xi[k]]["position"]), key=lambda i: -benched.get(i, 0))  # most often on the bench first
            if pick:
                i = pick[0]
                bench.append(i)
                added.append(i)
                left[i] = 0.0
                fills[k].append((i, need[k]))
                need[k] = 0.0
        for k, r in enumerate(slots):  # the players added also take what is still missing in other places they can fill
            if need[k] < 0.5 or xi[k] is None:
                continue
            c = sorted((i for i in added if share.get(i, {}).get(r, 0) > 0 or by[i]["position"] == by[xi[k]]["position"]), key=lambda i: (-share.get(i, {}).get(r, 0), -benched.get(i, 0)))
            if c:
                fills[k].append((c[0], need[k]))
                need[k] = 0.0
        if collect is not None:
            for k in range(len(slots)):
                if xi[k] is not None:
                    collect[xi[k]] = collect.get(xi[k], 0.0) + shown.get(k, xm[xi[k]])
                for j, g in fills[k]:
                    collect[j] = collect.get(j, 0.0) + g
            for i in xm:
                collect.setdefault(i, 0.0)
            continue
        print(f"\n## {t['name']}")
        for k, r in enumerate(slots):
            i = xi[k]
            s = f"{r}: " + (f"{by[i]['name']}{'*' if i in last else ''} {shown.get(k, xm[i]):.0f}" + (f" (xMin {xm[i]:.0f})" if k in shown and round(shown[k]) != round(xm[i]) else "") if i else "(none)")
            if any(g >= 0.5 for _, g in fills[k]):
                s += " <- " + ", ".join(f"{by[j]['name']} {g:.0f}" for j, g in fills[k] if g >= 0.5)
            if need[k] >= 0.5:
                s += f" [short {need[k]:.0f}]"
            print(s)
        gl = lambda i: ", ".join(sorted(good.get(i, ()), key=lambda r: -share.get(i, {}).get(r, 0))) or by[i]["position"]
        print("Bench: " + ", ".join(f"{by[i]['name']} {xm[i]:.0f} ({gl(i)})" for i in bench))
        out = [by[i]["name"] for i in xm if not fit[i]]
        if out:
            print("Out: " + ", ".join(out))


if __name__ == "__main__":
    d = json.load(open(sys.argv[1]))
    nw = json.load(open(sys.argv[2]))
    args = [a for a in sys.argv[3:] if a != "--positions"]
    run(d, nw, set(args) or None, positions="--positions" in sys.argv)
