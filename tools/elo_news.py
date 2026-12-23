"""FPL news as it stood just before each GW deadline, from the FPL-Elo-Insights repo's commit history."""
import csv, gzip, io, json, subprocess, sys
repo, deadlines, out = sys.argv[1], json.load(open(sys.argv[2])), sys.argv[3]
season = sys.argv[4] if len(sys.argv) > 4 else "2026-2027"  # the repo's folder name
git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True).stdout
log = [l.split(" ", 1) for l in git("log", "--format=%H %cI", "--", f"data/{season}/By Gameweek").splitlines()]
log = sorted((subprocess.run(["date", "-u", "-d", t, "+%Y-%m-%dT%H:%M"], capture_output=True, text=True).stdout.strip(), h) for h, t in log)
codes = {}
res = {}
for g, dl in sorted(deadlines.items(), key=lambda x: int(x[0])):
    before = [x for x in log if x[0] < dl[:16]]
    if not before:
        print("no snapshot before GW", g); continue
    t, h = before[-1]
    files = [f for f in git("ls-tree", "-r", "--name-only", h, f"data/{season}/By Gameweek").splitlines() if f.endswith("/playerstats.csv")]
    f = f"data/{season}/By Gameweek/GW{max(int(g) - 1, 1)}/playerstats.csv"  # the gameweek being played (later folders are empty)
    if f not in files:
        print("missing", f, "at", t); continue
    for r in csv.DictReader(io.StringIO(git("show", f"{h}:data/{season}/players.csv"))):
        codes[r["player_id"]] = r["player_code"]
    rows = {}
    for r in csv.DictReader(io.StringIO(git("show", f"{h}:{f}"))):
        if r["id"] not in codes:
            continue
        ch = r["chance_of_playing_next_round"]
        rows[f"c{codes[r['id']]}"] = {"name": r["web_name"], "status": r["status"], "news": r["news"] or "", "news_added": r["news_added"] or None,
                                      "chance": None if ch in ("", None) else int(float(ch))}
    res[g] = {"deadline": dl, "snapshot": t + "Z", "file": f.split("/")[-2], "players": rows}
    fl = {k: v for k, v in rows.items() if v["status"] in ("i", "d", "s", "n")}
    print(f"GW{g}: deadline {dl[:16]}, snapshot {t} ({f.split('/')[-2]}), {len(rows)} players, {len(fl)} flagged")
json.dump(res, gzip.open(out, "wt"), ensure_ascii=False, separators=(",", ":"))
