"""Before / after fitting the site's Start (GW17) to each club's places, by groups of places:
GK 1, full-backs (RB+LB), centre-backs (RCB+CB+LCB), midfield (CM+CAM), wingers (RW+LW), strikers; places per group =
the club's starters there over its last 6 (6-5-4-3-2-1). A player's place = where he started most in the club's last 6.
 more than the places: the weeks with all of them on the team sheet and not red (latest 6; 3+ needed, else pro rata),
   starts in that group 6-5-4-3-2-1 shared out (nobody above 100%);
 fewer: the next men by the 6-week table (start 1, on 0.01, bench 0.001; red weeks skipped), score > 0, fit, up to 100% each."""
import json, functools, collections, html
src = open("pref_red.py").read(); exec(src[:src.index('sc = scores("Arsenal")')])
L = json.load(open("live_start.json"))
GROUP = {"GK": "GK", "RB": "FB", "LB": "FB", "RCB": "CB", "CB": "CB", "LCB": "CB", "CM": "MID", "CAM": "MID", "RW": "W", "LW": "W", "ST": "ST"}
GORDER = ["GK", "FB", "CB", "MID", "W", "ST"]
GNAME = {"GK": "Goalkeeper", "FB": "Full-backs (RB+LB)", "CB": "Centre-backs", "MID": "Midfield (CM+CAM)", "W": "Wingers (RW+LW)", "ST": "Strikers"}
votes = collections.defaultdict(collections.Counter)
for club, ms in club_matches.items():
    for _, g, st, bench in ms:
        for p in set(st) | set(bench): votes[p][club] += 1
s2c = collections.defaultdict(collections.Counter)
for p in L["players"]:
    if votes[p["id"]]: s2c[p["team"]][votes[p["id"]].most_common(1)[0][0]] += 1
s2c = {s: c.most_common(1)[0][0] for s, c in s2c.items()}
def start_of(p):
    b = p["by"] or {}; pit = p.get("pitch") or {}; u = p.get("minUsual") or 0; mins = b.get("mins") or []
    if not pit or not mins: return 0.0
    return 1 - functools.reduce(lambda a, m: a * (1 - pit.get("start", 0) * (min(1, m / u) if u > 0 else 0)), mins, 1)
out = []; issues = collections.defaultdict(list)
for short, club in sorted(s2c.items(), key=lambda x: x[1]):
    ms = sorted(club_matches[club]); last6 = ms[-6:]; sc = scores(club)
    recent = collections.defaultdict(collections.Counter)
    for _, g, st, bench in last6:
        for p, r in st.items(): recent[p][r] += 1
    place = lambda i: recent[i].most_common(1)[0][0] if recent[i] else role_of(i)
    slots = collections.Counter()
    for w, (_, g, st, bench) in zip(range(1, 7), last6):
        for r in st.values(): slots[GROUP.get(r, r)] += w / 21
    pl_ = [p for p in L["players"] if p["team"] == short]
    groups = collections.defaultdict(list)
    for p in pl_: groups[GROUP.get(place(p["id"]), "MID")].append(p)
    rows_club = []; tot_b = tot_a = 0.0
    for G in GORDER:
        ps = groups[G]; k = round(slots[G])
        S = {p["id"]: start_of(p) for p in ps}; tot = sum(S.values()); new = dict(S)
        nm = {p["id"]: p["name"] for p in ps}; how = ""
        if tot > k + 0.005:
            ids = [i for i in S if S[i] > 0.005]
            both = [x for x in ms if all((i in x[2] or i in x[3]) and x[1] not in red.get(i, set()) for i in ids)]
            use = both[-6:]
            pts = {i: sum(w * (1.0 if GROUP.get(x[2].get(i), "") == G else 0.0) for w, x in zip(range(7 - len(use), 7), use)) for i in ids}
            T = sum(pts.values())
            if len(use) < 3 or T == 0:
                new = {i: S[i] * k / tot for i in S}; how = f"pro rata ({len(use)} weeks with all of them)"
                issues[club].append(f"{GNAME[G]}: {len(use)} weeks with all of {', '.join(nm[i] for i in ids)} on the sheet -> pro rata")
            else:
                sh = {i: k * pts[i] / T for i in ids}
                while any(v > 1.0001 for v in sh.values()):
                    over = {i for i, v in sh.items() if v >= 1}; rest = k - len(over); t = sum(pts[i] for i in ids if i not in over)
                    sh = {i: 1.0 if i in over else (rest * pts[i] / t if t else 0) for i in ids}
                new.update(sh); how = "weeks with all on the sheet: GW" + ",".join(str(x[1]) for x in use)
        elif tot < k - 0.005:
            need = k - tot; adds = []
            cand = sorted([p for p in ps if S[p["id"]] <= 0.005 and p.get("status", "a") == "a" and sc.get(p["id"], (0, ""))[0] > 0],
                          key=lambda p: -sc[p["id"]][0])
            for p in cand:
                if need <= 0.005: break
                a = min(1.0, need); new[p["id"]] = a; need -= a; adds.append(f"{p['name']} +{100*a:.0f}%")
            how = "filled by " + ", ".join(adds) if adds else ""
            if need > 0.005: issues[club].append(f"{GNAME[G]}: {100*tot:.0f}% of {100*k}% and no fit player with recent team sheets to fill {100*need:.0f}%")
        rows = []
        for p in sorted(ps, key=lambda p: (-new[p["id"]], -S[p["id"]])):
            i = p["id"]; x0 = (p["by"] or {}).get("xmin", 0) or 0; ms_ = (p.get("pitch") or {}).get("ms") or 80
            x1 = max(0.0, x0 + (new[i] - S[i]) * ms_); tot_b += x0; tot_a += x1
            if S[i] > 0.005 or new[i] > 0.005 or x0 >= 5:
                rows.append((p["name"], place(i), p.get("status", "a"), S[i], new[i], x0, x1))
        rows_club.append((G, k, tot, sum(new.values()), how, rows))
    out.append((club, tot_b, tot_a, rows_club))
H = ['<!DOCTYPE html><html><head><meta charset="utf-8"><title>Start before and after fitting, GW17</title><style>body{font-family:system-ui,sans-serif;margin:16px;max-width:1150px}h2{margin-top:30px;border-bottom:2px solid #ddd}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border-bottom:1px solid #eee;padding:3px 6px;text-align:left}th{background:#f6f6f6}td.n{text-align:right}.g td{background:#eef2f7;font-weight:600}.p td{background:#fafafa;font-weight:600;padding-left:10px}.up{color:#15803d;font-weight:600}.dn{color:#b45309;font-weight:600}.iss{color:#b91c1c;font-size:12px;margin-top:4px}.meta{color:#666;font-weight:400;font-size:12px}</style></head><body>',
     '<h1>Start before and after fitting to the places (GW17)</h1><p>Before = the site\'s Start now. After = fitted so each group of places adds up to its places. xMin moves with the start share (minutes off the bench unchanged). Green = up, orange = down.</p>',
     '<table><tr><th>Club</th><th class="n">Team xMin before</th><th class="n">after</th></tr>' + "".join(f'<tr><td><a href="#{html.escape(c)}">{html.escape(c)}</a></td><td class="n">{b:.0f}</td><td class="n">{a:.0f}</td></tr>' for c, b, a, _ in out) + '</table>']
for club, b, a, rows_club in out:
    H.append(f'<h2 id="{html.escape(club)}">{html.escape(club)} <span class="meta">team xMin {b:.0f} → {a:.0f}</span></h2><table><tr><th>Player</th><th>Place</th><th class="n">Start before</th><th class="n">Start after</th><th class="n">xMin before</th><th class="n">xMin after</th></tr>')
    for G, k, t0, t1, how, rows in rows_club:
        if not rows: continue
        H.append(f'<tr class="g"><td colspan="6">{GNAME[G]}: {k} place{"s" if k != 1 else ""} · Starts {100*t0:.0f}% → {100*t1:.0f}% <span class="meta">{html.escape(how)}</span></td></tr>')
        PORDER = ["GK", "RB", "LB", "RCB", "CB", "LCB", "CM", "CAM", "RW", "LW", "ST"]
        for P in PORDER:
            prow = [x for x in rows if x[1] == P]
            if not prow: continue
            H.append(f'<tr class="p"><td colspan="6">{P} <span class="meta">Start {100*sum(x[3] for x in prow):.0f}% → {100*sum(x[4] for x in prow):.0f}%</span></td></tr>')
            for n_, pl, stt, s0, s1, x0, x1 in prow:
                cls = "up" if s1 > s0 + 0.005 else "dn" if s1 < s0 - 0.005 else ""
                H.append(f'<tr><td style="padding-left:18px">{html.escape(n_)}{"" if stt == "a" else " <span class=meta>(" + stt + ")</span>"}</td><td>{pl}</td><td class="n">{100*s0:.0f}%</td><td class="n {cls}">{100*s1:.0f}%</td><td class="n">{x0:.0f}</td><td class="n {cls}">{x1:.0f}</td></tr>')
    H.append('</table>')
    if issues.get(club): H.append('<div class="iss">' + '<br>'.join(html.escape(x) for x in issues[club]) + '</div>')
H.append('</body></html>')
open("start_by_position_gw17.html", "w").write("\n".join(H))
for c, b, a, _ in out: print(f"{c}: {b:.0f} -> {a:.0f}")
print(sum(len(v) for v in issues.values()), "issues"); [print(" ", c, x) for c in issues for x in issues[c]]
