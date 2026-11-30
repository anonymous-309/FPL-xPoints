"""A past season's cup, European and international matches of Premier League players, from FotMob, for the Minutes
test page (shown for reference beside the league minutes, as on the Minutes page).

Writes archive/fotmob/extras_<season>.json.gz:
{match id: {"t": kick-off UTC, "c": UCL/UEL/UECL/EFL/FAC/INT, "comp": competition name,
            "h": [name, short name, FotMob team id], "a": [...], "pl": {FotMob player id: [minutes, "h"/"a", started 1/0]}}}
Club matches: those with a Premier League club of that season. International matches: World Cup qualifiers, the
Africa Cup of Nations and friendlies in the season's window. Only players in a Premier League matchday squad that
season (archive/fotmob/<season>.json.gz line-ups) are kept, starters and substitutes (unused ones with 0 minutes).
Already-read matches are kept, so a rerun only reads what is missing. Usage: python tools/fotmob_extras.py 2025-26"""
import gzip, json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fpl_xpoints as F  # noqa: E402

season = sys.argv[1] if len(sys.argv) > 1 else "2025-26"
y0 = int(season[:4])
fm_season = f"{y0}/{y0 + 1}"
WINDOW = (f"{y0}-07-15", f"{y0 + 1}-05-31")
CLUB = [(42, "UCL", fm_season), (10611, "UCL", fm_season), (73, "UEL", fm_season), (10613, "UEL", fm_season),
        (10216, "UECL", fm_season), (10615, "UECL", fm_season), (133, "EFL", fm_season), (132, "FAC", fm_season)]
# international competitions and the FotMob season holding this season's window
INTL = [(10195, None), (10196, None), (10197, None), (10198, None), (10199, None), (10201, None), (114, None), (289, None)]

src = Path("archive/fotmob") / f"{season}.json.gz"
out_path = Path("archive/fotmob") / f"extras_{season}.json.gz"
pl = json.loads(gzip.open(src, "rt", encoding="utf-8").read())
pl_ids, pl_teams = set(), set()
for m in pl.values():
    pl_teams.update(x for x in (m.get("home"), m.get("away")) if x)
    for side in ("home", "away"):
        lu = (m.get("lineup") or {}).get(side) or {}
        pl_ids.update(str(p[0]) for p in lu.get("starters", []) + lu.get("subs", []))
store = json.loads(gzip.open(out_path, "rt", encoding="utf-8").read()) if out_path.exists() else {}
print(f"{season}: {len(pl_ids)} Premier League squad players, {len(pl_teams)} clubs; {len(store)} matches already kept")


def league_matches(lid, want_season):
    d = F._fotmob_get("leagues", {"id": lid, **({"season": want_season} if want_season else {})})
    ms = ((d.get("fixtures") or {}).get("allMatches") or (d.get("matches") or {}).get("allMatches") or [])
    name = (d.get("details") or {}).get("name") or str(lid)
    return name, ms


todo = []
for lid, code, s in CLUB + [(lid, "INT", s) for lid, s in INTL]:
    try:
        name, ms = league_matches(lid, s)
    except Exception as e:
        print(f"League {lid} not read ({e})")
        continue
    n = 0
    for m in ms:
        t = (m.get("status") or {}).get("utcTime") or ""
        if not (WINDOW[0] <= t[:10] <= WINDOW[1]) or not (m.get("status") or {}).get("finished"):
            continue
        h, a = m.get("home") or {}, m.get("away") or {}
        if code != "INT" and h.get("name") not in pl_teams and a.get("name") not in pl_teams:
            continue
        n += 1
        if str(m["id"]) not in store:
            todo.append((str(m["id"]), code, name, t, h, a))
    print(f"{name}: {n} matches in the season")
    time.sleep(0.4)

read = 0
for mid, code, name, t, h, a in todo:
    try:
        d = F._fotmob_get("matchDetails", {"matchId": mid})
    except Exception as e:
        print(f"Match {mid} not read ({e})")
        continue
    lu = (d.get("content") or {}).get("lineup") or {}
    mins = {}
    for ps in ((d.get("content") or {}).get("playerStats") or {}).values():
        for blk in ps.get("stats") or []:
            v = ((blk.get("stats") or {}).get("Minutes played") or {}).get("stat", {}).get("value")
            if v is not None:
                mins[str(ps.get("id"))] = int(v)
                break
    players = {}
    for side, key in (("h", "homeTeam"), ("a", "awayTeam")):
        x = lu.get(key) or {}
        for p in x.get("starters") or []:
            if str(p.get("id")) in pl_ids:
                players[str(p["id"])] = [mins.get(str(p["id"]), 0), side, 1]
        for p in x.get("subs") or []:
            if str(p.get("id")) in pl_ids:
                players[str(p["id"])] = [mins.get(str(p["id"]), 0), side, 0]
    store[mid] = {"t": t, "c": code, "comp": name, "h": [h.get("name"), h.get("shortName") or h.get("name"), h.get("id")],
                  "a": [a.get("name"), a.get("shortName") or a.get("name"), a.get("id")], "pl": players}
    read += 1
    if read % 50 == 0:
        out_path.write_bytes(gzip.compress(json.dumps(store, ensure_ascii=False, separators=(",", ":")).encode()))
    time.sleep(0.35)
out_path.write_bytes(gzip.compress(json.dumps(store, ensure_ascii=False, separators=(",", ":")).encode()))
print(f"Read {read} of {len(todo)} new matches; {len(store)} kept, {sum(len(m['pl']) for m in store.values())} player entries")
