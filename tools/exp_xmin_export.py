"""Export the live site's xMin by player and gameweek (from the deployed data.json) -> archive/exp/xmin_live.json"""
import json
import urllib.request
from pathlib import Path

URL = "https://anonymous-309.github.io/FPL-xPoints/data.json"
d = json.loads(urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "FPL-xPoints export"}), timeout=60).read())
gws = [int(g) for g in d["gws"]]
out = {"updatedAt": d.get("updatedAt"), "gws": gws, "players": []}
for p in d["players"]:
    by = p.get("byGw") or {}
    out["players"].append({"id": p["id"], "name": p["name"], "team": p["team"], "pos": p["position"], "price": p.get("price"), "status": p.get("status"),
                           "news": p.get("news"), "usual": p.get("minUsual"),
                           "x": {g: [round(by[str(g)].get("xmin", 0), 1), by[str(g)].get("opp")] for g in gws if str(g) in by}})
Path("archive/exp").mkdir(parents=True, exist_ok=True)
Path("archive/exp/xmin_live.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
print(len(out["players"]), "players", gws)
# the team ratings' working (Team odds > Steps), for explaining them
ts = urllib.request.urlopen(urllib.request.Request("https://anonymous-309.github.io/FPL-xPoints/team_steps.json", headers={"User-Agent": "FPL-xPoints export"}), timeout=60).read()
Path("archive/exp/team_steps_live.json").write_bytes(ts)
# Team strength (xPoints > Team strength), for checking it
try:
    tsj = urllib.request.urlopen(urllib.request.Request("https://anonymous-309.github.io/FPL-xPoints/team_strength.json", headers={"User-Agent": "FPL-xPoints export"}), timeout=60).read()
    Path("archive/exp/team_strength_live.json").write_bytes(tsj)
    print("team_strength.json", len(tsj))
except Exception as e:
    print("team_strength.json not there", e)
# run 2027-01-02T17:17:21Z
