"""xMin 0B: the site's xMin (xMin 0) fitted to each club's usual line-up, 990 minutes a match -> xmin_0b.json.

python tools/xmin0b.py _site/data.json

The user's rules (31 Dec 2026):
- Line-up: how many starters in each FPL position over the club's latest 12 league matches, weights 0.7 per match back,
  rounded to whole men, 10 outfield in all (e.g. 3.43 / 5.87 / 0.70 -> 3-6-1). Starters' positions are their FPL ones.
- In each line the best men (on their xMin without the flag, i.e. usual minutes, for a flagged man) fill the slots and
  keep their xMin; a flagged starter keeps his flagged xMin, and the minutes he leaves (usual - flagged) are kept for
  the next men in the order.
- A line short of 90 x slots: the gap shared equally by everyone in it who has xMin (0.5+) and no flag, starters too,
  nobody above 90. A line over: the others (bench) cut in proportion to their xMin, flagged men too.
- What a line can't take or give goes to the midfield bench, then to every outfield bench man, the same way.
- Flags count for the next gameweek only (later gameweeks have no flags, as on the site).
Used by the next build for clean sheets and goals conceded (in place of xMin 2).
"""
import gzip
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from lineups import team_of  # noqa: E402

POSES = ("DEF", "MID", "FWD")


def spread_cut(vals, delta):
    """delta < 0: cut in proportion to each man's minutes."""
    tot = sum(vals)
    if delta >= 0 or tot <= 0:
        return list(vals), delta
    cut = min(-delta, tot)
    return [v * (1 - cut / tot) for v in vals], delta + cut


def share_up(vals, delta, cap):
    vals = list(vals)
    idx = [i for i, v in enumerate(vals) if v < cap]
    while delta > 1e-9 and idx:
        sh = delta / len(idx)
        nxt = []
        for i in idx:
            add = min(sh, cap - vals[i])
            vals[i] += add
            delta -= add
            if vals[i] < cap - 1e-9:
                nxt.append(i)
        if len(nxt) == len(idx):
            break
        idx = nxt
    return vals, delta


def formations(data, season):
    """Each club's starters by FPL position in its latest 12 league matches, 0.7 decay, rounded to 10 outfield."""
    f = ROOT / "archive" / "fotmob" / f"{season}.json.gz"
    d = json.load(gzip.open(f, "rt"))
    pos = {int(p["id"][1:]): p["position"] for p in data["players"] if str(p["id"]).startswith("c")}
    names = defaultdict(dict)
    for p in data["players"]:
        names[p["team"]][p["name"].split(".")[-1].lower()] = p["position"]
    shorts = sorted({p["team"] for p in data["players"]})
    ms = defaultdict(list)
    for m in d.values():
        for side in ("home", "away"):
            st = ((m.get("lineup") or {}).get(side) or {}).get("starters") or []
            if len(st) != 11:
                continue
            t = team_of(m[side], shorts)
            c = defaultdict(int)
            for pid, nm, _ in st:
                c[pos.get(pid) or names[t].get(str(nm).split()[-1].lower(), "MID")] += 1
            if c["GK"] != 1:
                continue
            ms[t].append((m.get("round") or 0, c))
    out = {}
    for t, lst in ms.items():
        last = sorted(lst, key=lambda x: x[0])[-12:][::-1]
        w = [0.7 ** i for i in range(len(last))]
        avg = {q: sum(wi * c[q] for wi, (_, c) in zip(w, last)) / sum(w) for q in POSES}
        fl = {q: int(avg[q]) for q in POSES}
        for q in sorted(POSES, key=lambda q: -(avg[q] - int(avg[q])))[:10 - sum(fl.values())]:
            fl[q] += 1
        out[t] = {"GK": 1, **fl, "avg": {q: round(avg[q], 2) for q in POSES}}
    return out


def team_gw(players, need, nmatch, flags_on):
    """xMin 0B for one club and gameweek. players: [{id, pos, x0, usual, flagged}]."""
    cap = 90.0 * nmatch
    fm, lockset, flagset, spill = {}, set(), set(), 0.0
    for pos, k in ((q, need[q]) for q in ("GK",) + POSES):
        line = [p for p in players if p["pos"] == pos]
        x0 = {p["id"]: p["x0"] for p in line}
        flagged = {p["id"] for p in line if flags_on and p["flagged"]}
        rank = {p["id"]: (p["usual"] if p["id"] in flagged else p["x0"]) for p in line}
        order = sorted(line, key=lambda p: -rank[p["id"]])
        locked = {p["id"] for p in order[:k]}
        missing = cap * k - sum(x0.values())
        out = dict(x0)
        if missing > 0:
            takers = [i for i in x0 if i not in flagged and x0[i] >= 0.5]
            vals, rest = share_up([x0[i] for i in takers], missing, cap)
            out.update(zip(takers, vals))
        else:
            fixed = {}
            U = sum(max(0.0, rank[i] - x0[i]) for i in locked if i in flagged)
            for p in order[k:]:
                i = p["id"]
                if U <= 1e-9:
                    break
                if i in flagged:
                    continue
                take = min(U, x0[i])
                fixed[i] = take
                U -= take
            bench = [i for i in x0 if i not in locked and x0[i] > 0]
            vals, rest = spread_cut([x0[i] - fixed.get(i, 0.0) for i in bench], missing)
            out.update({i: fixed.get(i, 0.0) + v for i, v in zip(bench, vals)})
        for i, v in out.items():
            fm[(i, pos)] = v
        lockset |= {(i, pos) for i in locked}
        flagset |= {(i, pos) for i in flagged}
        spill += rest
    x0all = {(p["id"], p["pos"]): p["x0"] for p in players}
    for grp in (("MID",), POSES):
        if abs(spill) < 1e-9:
            break
        if spill > 0:
            cand = [q for q in fm if q[1] in grp and q not in flagset and x0all.get(q, 0) >= 0.5]
            vals, spill = share_up([fm[q] for q in cand], spill, cap)
        else:
            cand = [q for q in fm if q[1] in grp and q not in lockset and x0all.get(q, 0) > 0]
            vals, spill = spread_cut([fm[q] for q in cand], spill)
        fm.update(zip(cand, vals))
    return {i: v for (i, _), v in fm.items()}


def main():
    src = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "_site" / "data.json")
    data = json.load(gzip.open(src, "rt") if src.suffix == ".gz" else open(src))
    season = data.get("season") or "2026-27"
    if not isinstance(season, str):
        season = "2026-27"
    gws = [int(g) for g in data["gws"]]
    form = formations(data, season)
    res = {}
    for gi, g in enumerate(gws):
        out = {}
        for t, need in form.items():
            ps = []
            nmatch = 1
            for p in data["players"]:
                if p["team"] != t:
                    continue
                by = (p.get("byGw") or {}).get(str(g))
                if not by:
                    continue
                nm = max(1, len(by.get("opp") or [1]))
                nmatch = max(nmatch, nm)
                st = p.get("status") or "a"
                ps.append({"id": str(p["id"]), "pos": p["position"], "x0": float(by.get("xmin") or 0.0),
                           "usual": float(p.get("minUsual") or 0.0) * nm, "flagged": st != "a"})
            if not ps:
                continue
            got = team_gw(ps, need, nmatch, flags_on=(gi == 0))
            out.update({i: round(v, 1) for i, v in got.items() if v >= 0.05})
        res[str(g)] = out
    made = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    body = None
    (ROOT / "xmin_0b.json").write_text(json.dumps({"made": made, "upto": gws[0], "source": "xMin 0B (tools/xmin0b.py)",
                                                   "formations": form, "gws": res}, separators=(",", ":")))
    if src.parent.name == "_site":  # the page built this run gets this run's file too
        (src.parent / "xmin_0b.json").write_text((ROOT / "xmin_0b.json").read_text())
    tot = {t: round(sum(v for i, v in res[str(gws[0])].items() if any(p["team"] == t and str(p["id"]) == i for p in data["players"]))) for t in form}
    print(f"xmin_0b.json: GW{gws[0]}-{gws[-1]}, {len(form)} clubs; GW{gws[0]} totals: {tot}")


if __name__ == "__main__":
    main()
