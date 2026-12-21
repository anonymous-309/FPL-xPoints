"""Owned 1%+ accuracy by position from replays: fetch ownership and real points (own), then rows per replay (rows)."""
import gzip, json, math, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

def get(u):
    for t in range(4):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30))
        except Exception:
            time.sleep(2 + t)
    return None

if sys.argv[1] == "own":
    boot = get("https://fantasy.premierleague.com/api/bootstrap-static/")
    pos = {t["id"]: t["singular_name_short"].replace("GKP", "GK") for t in boot["element_types"]}
    team = {t["id"]: t["short_name"] for t in boot["teams"]}
    els = boot["elements"]
    with ThreadPoolExecutor(8) as ex:
        hs = list(ex.map(lambda e: get(f"https://fantasy.premierleague.com/api/element-summary/{e['id']}/"), els))
    out = {}
    for e, h in zip(els, hs):
        out[f"c{e['code']}"] = {"name": e["web_name"], "pos": pos[e["element_type"]], "team": team[e["team"]],
                                "h": [] if not h else [{k: r.get(k) for k in ("round", "selected", "minutes", "total_points", "goals_scored", "assists", "clean_sheets", "goals_conceded", "own_goals", "penalties_saved", "penalties_missed", "yellow_cards", "red_cards", "saves", "bonus", "defensive_contribution")} for r in h.get("history", [])]}
    json.dump(out, open("own.json", "w"))
    print("players", len(out))
    sys.exit()

own = json.load(open(sys.argv[2])); [p.update(pos=p["pos"].replace("GKP", "GK")) for p in own.values()]; g = int(sys.argv[3]); d = json.load(open(sys.argv[4]))
tot = sum(r["selected"] for p in own.values() for r in p["h"] if r["round"] == g) / 15
GP = {"GK": 10, "DEF": 6, "MID": 5, "FWD": 4}; CS = {"GK": 4, "DEF": 4, "MID": 1, "FWD": 0}; DCT = {"GK": 99, "DEF": 10, "MID": 12, "FWD": 12}
for p in d["players"]:
    o = own.get(p["id"]); bg = (p.get("byGw") or {}).get(str(g))
    if not o or not bg:
        continue
    rs = [r for r in o["h"] if r["round"] == g]
    if not rs:
        continue
    sel = rs[0]["selected"] / tot
    if sel < 0.01:
        continue
    P = o["pos"]; a = {}
    for r in rs:
        m = r["minutes"]
        add = {"app": (m > 0) + (m >= 60), "goal": r["goals_scored"] * GP[P], "assist": r["assists"] * 3,
               "cs": r["clean_sheets"] * CS[P] if m >= 60 else 0, "conceded": -(r["goals_conceded"] // 2) if P in ("GK", "DEF") else 0,
               "saves": r["saves"] // 3 if P == "GK" else 0, "bonus": r["bonus"], "defcon": 2 * ((r.get("defensive_contribution") or 0) >= DCT[P]),
               "cards": -r["yellow_cards"] - 3 * r["red_cards"], "pen": 5 * r["penalties_saved"] - 2 * r["penalties_missed"] - 2 * r["own_goals"]}
        for k, v in add.items():
            a[k] = a.get(k, 0) + v
    pts = sum(r["total_points"] for r in rs); mins = sum(r["minutes"] for r in rs)
    pp = bg.get("parts", {})
    pr = {"app": pp.get("app", 0), "goal": pp.get("goal", 0), "assist": pp.get("assist", 0), "cs": pp.get("cs", 0), "conceded": pp.get("conceded", 0),
          "saves": pp.get("saves", 0), "bonus": pp.get("bonus", 0), "defcon": pp.get("defcon", 0), "cards": pp.get("cards", 0),
          "pen": pp.get("pensave", 0) + pp.get("penmiss", 0) + pp.get("own", 0)}
    print("ROW " + json.dumps([g, p["id"], o["name"], o["team"], P, round(sel, 4), round(bg["xpts"], 3), pts, round(bg.get("xmin", 0), 1), mins, pr, a]))
