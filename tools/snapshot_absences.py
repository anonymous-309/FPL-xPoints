"""Rebuild the injury log's GW1-10 absences from FPL's own news just before each deadline (FPL-Elo-Insights snapshots,
archive/2026-27/fpl_news_deadlines.json.gz), the way the live log would have written them, and drop the absences that
came from other sources (Sofascore). Run once: python tools/snapshot_absences.py [minutes source data.json.gz]"""
import gzip, json, sys
from pathlib import Path

SEASON, LAST = "2026-27", 10
OUT = {"i": "Injury", "s": "Suspended", "d": "Doubtful", "n": "Unavailable"}
snaps = json.load(gzip.open("archive/2026-27/fpl_news_deadlines.json.gz", "rt", encoding="utf-8"))
src = sys.argv[1] if len(sys.argv) > 1 else max(Path("archive/2026-27/replay").glob("gw*/data.json.gz"), key=lambda p: int(p.parent.name[2:]))
players = {p["id"]: p for p in json.load(gzip.open(src, "rt", encoding="utf-8"))["players"]}
mins = {pid: sorted((int(r[0]), float(r[2])) for r in p.get("seasonGw") or []) for pid, p in players.items()}
log = json.loads(Path("injury_log.json").read_text(encoding="utf-8"))
live = [r for r in log if r.get("season") == SEASON and r.get("startFrom") in ("news", "matches") and r.get("firstSeen")]
dropped = [r for r in log if r.get("season") == SEASON and r.get("startFrom") == "history"]
keep = [r for r in log if r not in dropped]
live_start = {}
for r in live:
    live_start[r["pid"]] = min(live_start.get(r["pid"], 99), r["startGw"])
open_, made = {}, []
for g in range(1, LAST + 1):
    s = snaps.get(str(g))
    if not s:
        continue
    at = s["snapshot"]
    for pid, q in s["players"].items():
        st, rec = q["status"], open_.get(pid)
        if st in OUT:
            if rec is None:
                m = [x for x in mins.get(pid, []) if x[0] < g]
                k = len(m)
                while k > 0 and m[k - 1][1] == 0:
                    k -= 1
                start, how = (m[k][0], "matches") if k < len(m) else (g, "news")
                p = players.get(pid, {})
                rec = {"id": f"{pid}-{SEASON}-GW{start}", "season": SEASON, "pid": pid, "name": p.get("name", q["name"]), "team": p.get("team", ""),
                       "position": p.get("position", ""), "startGw": start, "startFrom": how, "firstSeen": at, "status": "out", "returnedGw": None,
                       "updates": [], "fromSnapshots": True}
                open_[pid] = rec
                made.append(rec)
            now = {"type": OUT[st], "news": q["news"], "chance": q["chance"], "expectedReturnGw": None, "expectedReturnDate": None}
            last = rec["updates"][-1] if rec["updates"] else {}
            if any(last.get(k) != v for k, v in now.items()):
                rec["updates"].append({"gw": g, "at": at, **now})
            rec.update(now, lastSeen=at)
        elif rec is not None:
            # back from his first match with minutes or the first deadline with no flag, whichever comes first
            back = min(next((gw for gw, mm in mins.get(pid, []) if gw >= rec["startGw"] and mm > 0), g), g)
            rec.update(status="back" if st == "a" else "left", returnedGw=back, closedAt=at)
            del open_[pid]
# still flagged at GW10's deadline: the live log took them over if it has them from GW11 on; else closed at their next match
for pid, rec in list(open_.items()):
    if live_start.get(pid, 99) <= LAST + 1:
        made.remove(rec)
        continue
    back = next((gw for gw, mm in mins.get(pid, []) if gw >= rec["startGw"] and mm > 0), None)
    rec.update(status="back" if back else "out", returnedGw=back, closedAt=snaps[str(LAST)]["snapshot"] if back else None)
ids = {r["id"] for r in keep}
made = [r for r in made if r["id"] not in ids]
keep += made
keep.sort(key=lambda r: (r["status"] != "out", -r["startGw"], r["name"]))
Path("injury_log.json").write_text(json.dumps(keep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(f"dropped {len(dropped)} absences from other sources; added {len(made)} from FPL's pre-deadline news (GW1-{LAST}); log now {len(keep)}")
