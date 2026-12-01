"""Last season's FPL fantasy assists by kind, from FotMob goal events and shot maps (probe).
Real assist (FotMob/Opta assist), won the penalty, forced an own goal, his shot saved or blocked then scored (rebound),
or anything else (a deflected pass, a won free kick scored directly ...)."""
import gzip, json, sys, time, collections
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fpl_xpoints as F

SEASON = sys.argv[1] if len(sys.argv) > 1 else "2025-26"
arch = json.loads(gzip.decompress(Path(f"archive/fotmob/{SEASON}.json.gz").read_bytes()))
s = F.load_season(Path("fpl_data"), SEASON)
s["web_name"] = F._web_names(s) if "web_name" in s else None
sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
fx = {(F._club(h), F._club(a)): f for f, h, a in zip(sides.index, sides[True if True in sides else 1], sides[False if False in sides else 0])}
num = lambda v: int(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()) else None
kinds = collections.Counter(); ex = collections.defaultdict(list); opta_only = 0; shown = 0; bad = 0
pens = collections.Counter(); pen_ex = []; fm_assist = collections.Counter(); per = collections.defaultdict(collections.Counter)
for mid, m in arch.items():
    f = fx.get((F._club(m["home"]), F._club(m["away"])))
    if f is None or not m.get("lineup"):
        bad += 1; continue
    try:
        d = F._fotmob_get("matchDetails", {"matchId": mid})
    except Exception as e:
        bad += 1; continue
    time.sleep(0.3)
    c = d.get("content") or {}
    ev = ((c.get("matchFacts") or {}).get("events") or {}).get("events") or []
    goals = [e for e in ev if e.get("type") == "Goal" and not e.get("isPenaltyShootoutEvent")]
    for e in goals:
        if e.get("assistInput"): fm_assist[str(e.get("assistInput"))] += 1
    if shown < 2 and goals:
        print("SAMPLE", json.dumps({k: v for k, v in goals[0].items() if k != "shotmapEvent"}, ensure_ascii=False)[:900]); shown += 1
    teams = d.get("header", {}).get("teams") or []
    home_id = teams[0].get("id") if teams else None
    shots = (c.get("shotmap") or {}).get("shots") or []
    for side, home in (("home", 1), ("away", 0)):
        rows = s[(s["fixture"] == f) & (s["was_home"] == bool(home))]
        if rows.empty: continue
        lu = m["lineup"][side]
        names = {int(x[0]): x[1] for x in lu["starters"] + lu["subs"] if x[0] is not None}
        row_of = lambda i: F._one_web(names.get(i, ""), rows, rows["web_name"] if "web_name" in rows else None) if i is not None else None
        slots = {i: int(a) for i, a in rows["assists"].fillna(0).items() if a > 0}
        tg = [e for e in goals if bool(e.get("isHome")) == bool(home)]
        info = []
        for e in tg:
            a_id = num(e.get("assistPlayerId")) or num((e.get("assistInput") or {}).get("id") if isinstance(e.get("assistInput"), dict) else None)
            fk = any((num(sh.get("playerId")) == num(e.get("playerId"))) and sh.get("eventType") == "Goal" and str(sh.get("situation") or "").lower() in ("freekick", "directfreekick") and abs((num(sh.get("min")) or 0) - (num(e.get("time")) or 0)) <= 1 for sh in shots)
            info.append({"fk": fk, "t": num(e.get("time")) or 0, "pen": str(e.get("goalDescriptionKey") or "").lower() == "penalty" or bool(e.get("isPenalty")),
                         "og": bool(e.get("ownGoal")), "scorer": row_of(num(e.get("playerId"))), "a_row": row_of(a_id) if row_of(a_id) is not None else (F._one_web(str(e.get("assistInput")), rows, None) if e.get("assistInput") else None), "a_name": e.get("assistStr") or "", "done": False,
                         "desc": f"{m['home']} v {m['away']} {num(e.get('time'))}' {e.get('nameStr') or e.get('fullName')}"})
        # 1. real assists (FotMob/Opta) that FPL also gave
        for g in info:
            if g["a_row"] is not None and slots.get(g["a_row"], 0) > 0:
                slots[g["a_row"]] -= 1; g["done"] = True; kinds["Assist (Opta assist)"] += 1
                nm = rows.at[g["a_row"], "web_name"] if "web_name" in rows and isinstance(rows.at[g["a_row"], "web_name"], str) else rows.at[g["a_row"], "name"]
                per[(nm, rows.at[g["a_row"], "team"])]["Assist (Opta assist)"] += 1
            elif g["a_row"] is not None:
                opta_only += 1
        # 2. the other fantasy assists, goal by goal: penalties first, then own goals, then the rest
        my_shots = collections.defaultdict(list)
        for sh in shots:
            if (sh.get("teamId") == home_id) == bool(home):
                my_shots[row_of(num(sh.get("playerId")))].append((num(sh.get("min")) or 0, sh.get("eventType")))
        for g in info:
            if g["pen"]:
                pens["goals"] += 1
        order = sorted([g for g in info if not g["done"]], key=lambda g: (0 if g["pen"] else 1 if g["og"] else 2))
        for g in order:
            cand = [i for i, n in slots.items() if n > 0 and i != g["scorer"]]
            if not cand:
                if g["pen"]:
                    pens["no_fassist"] += 1
                    if len(pen_ex) < 15: pen_ex.append(g["desc"])
                continue
            shot_by = [i for i in cand if any(g["t"] - 2 <= t <= g["t"] and et != "Goal" for t, et in my_shots.get(i, []))]
            if g["pen"]:
                i, kind = cand[0], "1. Earned the penalty"; pens["fassist"] += 1
            elif shot_by:
                i, kind = shot_by[0], "3. Shot: deflected into an own goal, or saved / blocked and scored on the rebound"
            elif g["fk"]:
                i, kind = cand[0], "4. Other (won a free kick scored directly)"
            else:
                i, kind = cand[0], "2. Pass deflected (incl. a cross turned into his own net)"
            slots[i] -= 1; g["done"] = True; kinds[kind] += 1
            nm = rows.at[i, "web_name"] if "web_name" in rows and isinstance(rows.at[i, "web_name"], str) else rows.at[i, "name"]
            per[(nm, rows.at[i, "team"])][kind] += 1
            if len(ex[kind]) < 12:
                ex[kind].append(f"{nm}: {g['desc']}")
        for i, n in slots.items():
            if n > 0:
                kinds["4. Other (no goal left to match)"] += n
                nm = rows.at[i, "web_name"] if "web_name" in rows and isinstance(rows.at[i, "web_name"], str) else rows.at[i, "name"]
                per[(nm, rows.at[i, "team"])]["4. Other (no goal left to match)"] += n
tot = s["assists"].fillna(0).sum()
print(f"TOTAL FPL fantasy assists {SEASON}: {int(tot)}; matched by kind: {sum(kinds.values())}; matches not read: {bad}")
for k, v in kinds.most_common():
    print(f"KIND {k}: {v} ({v / max(1, sum(kinds.values())):.0%})")
print(f"KIND Opta assist that FPL did not give: {opta_only}")
for k, l in ex.items():
    print(f"EX {k}: " + " | ".join(l))
print(f"PENS penalty goals {pens['goals']}: with a fantasy assist to a team-mate {pens['fassist']}, without {pens['no_fassist']}")
print("PENEX " + " | ".join(pen_ex))
K = ["1. Earned the penalty", "2. Pass deflected (incl. a cross turned into his own net)", "3. Shot: deflected into an own goal, or saved / blocked and scored on the rebound", "4. Other (won a free kick scored directly)", "4. Other (no goal left to match)"]
rows_out = []
for (nm, tm), c in per.items():
    fa = sum(c[k] for k in K)
    rows_out.append([nm, tm, c["Assist (Opta assist)"] + fa, c["Assist (Opta assist)"], fa] + [c[k] for k in K])
t = pd.DataFrame(rows_out, columns=["name", "team", "fpl", "real", "fassist", "pen", "pass", "shot", "fk", "unmatched"]).sort_values(["fassist", "fpl"], ascending=False)
print("CSV " + t.to_csv(index=False).replace("\n", " ## "))
print("FMA " + "; ".join(f"{k} {v}" for k, v in fm_assist.most_common(25)))
nomatch = collections.Counter()
