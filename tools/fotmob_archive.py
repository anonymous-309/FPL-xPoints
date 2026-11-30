"""Keep FotMob's per-player match stats for every Premier League match of a season, in case FotMob stops being
readable: archive/fotmob/<season>.json.gz = {match id: {"round", "home", "away", "players": [[name, team id, {stat key: value}]],
"unavailable": {"home": [[FotMob id, name, type, expected return]], "away": [...]} (who FotMob listed as missing),
"lineup": {"home": {"starters": [[FotMob id, name, FotMob position id]], "subs": [[FotMob id, name, came on 1/0]]}, "away": {...}}}}
(the matchday squad: anyone of the club not in it did not play, for whatever reason),
"ev": {"pens": [[minute, added time, home 1/0, FotMob id, name, "scored"/"missed"]], "subs": [[minute, added, home, id on, id off]],
"reds": [[minute, added, home, FotMob id]]} (penalties, substitutions and sendings-off, to know who was on the pitch at each penalty).
Only new finished matches are read (the file is kept between runs), and older ones without the missing players or line-ups once. Usage: python tools/fotmob_archive.py 2025-26 [2026-27 ...]"""
import gzip, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fpl_xpoints as F

OUT = Path("archive/fotmob")


def season_matches(season: str) -> list:
    start, end = season.split("-")
    lg = F._fotmob_get("leagues", {"id": F.FOTMOB_LEAGUE, "ccode3": "GBR", "season": f"{start}/{start[:2]}{end}"})
    out = []
    def walk(o):
        if isinstance(o, dict):
            if (o.get("status") or {}).get("finished") and o.get("id") and o.get("home"):
                out.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(lg)
    return list({str(m["id"]): m for m in out}.values())


def player_rows(d: dict) -> list:
    rows = []
    for p in ((d.get("content") or {}).get("playerStats") or {}).values():
        stats = {}
        for grp in p.get("stats") or []:
            for title, v in (grp.get("stats") or {}).items():
                st = (v or {}).get("stat") or {}
                key = (v or {}).get("key") or title
                if isinstance(st.get("value"), (int, float)):
                    stats[key] = st["value"]
                    if st.get("total") is not None:
                        stats[key + "_total"] = st["total"]
        rows.append([p.get("name"), p.get("teamId"), stats])
    return rows


def unavailable(d: dict) -> dict:
    lu = (d.get("content") or {}).get("lineup") or {}
    side = lambda t: [[u.get("id"), u.get("name"), (u.get("unavailability") or {}).get("type") or "", (u.get("unavailability") or {}).get("expectedReturn") or ""]
                      for u in (lu.get(t) or {}).get("unavailable") or []]
    return {"home": side("homeTeam"), "away": side("awayTeam")}


def lineup(d: dict) -> dict:
    lu = (d.get("content") or {}).get("lineup") or {}
    def side(t):
        x = lu.get(t) or {}
        return {"starters": [[p.get("id"), p.get("name"), p.get("positionId")] for p in x.get("starters") or []],
                "subs": [[p.get("id"), p.get("name"), 1 if (p.get("performance") or {}).get("substitutionEvents") else 0] for p in x.get("subs") or []]}
    return {"home": side("homeTeam"), "away": side("awayTeam")}


def match_events(d: dict) -> dict:
    c = d.get("content") or {}
    ev = ((c.get("matchFacts") or {}).get("events") or {}).get("events") or []
    num = lambda v: int(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()) else 0
    pens, subs, reds = [], [], []
    for e in ev:
        t, add, home = num(e.get("time")), num(e.get("overloadTime")), 1 if e.get("isHome") else 0
        if e.get("isPenaltyShootoutEvent"):
            continue
        if e.get("type") == "Goal" and str(e.get("goalDescriptionKey") or e.get("goalDescription") or "").lower() == "penalty" and not e.get("ownGoal"):
            pens.append([t, add, home, e.get("playerId") or (e.get("player") or {}).get("id"), e.get("nameStr") or (e.get("player") or {}).get("name"), "scored"])
        elif e.get("type") in ("MissedPenalty", "PenaltyMissed", "missedPenalty"):
            pens.append([t, add, home, e.get("playerId") or (e.get("player") or {}).get("id"), e.get("nameStr") or (e.get("player") or {}).get("name"), "missed"])
        elif e.get("type") == "Substitution" and len(e.get("swap") or []) == 2:
            subs.append([t, add, home, num(e["swap"][0].get("id")), num(e["swap"][1].get("id"))])
        elif e.get("type") == "Card" and str(e.get("card") or "").lower() in ("red", "yellowred", "secondyellow"):
            reds.append([t, add, home, e.get("playerId") or (e.get("player") or {}).get("id")])
    # missed and saved penalties are not goal events: take them from the shot map
    home_id = ((c.get("matchFacts") or {}).get("infoBox") or {}).get("homeTeamId")
    teams = d.get("header", {}).get("teams") or []
    if home_id is None and teams:
        home_id = teams[0].get("id")
    for s in (c.get("shotmap") or {}).get("shots") or []:
        if str(s.get("situation") or "").lower() != "penalty" or s.get("eventType") == "Goal" or s.get("period") == "PenaltyShootout":
            continue
        pens.append([num(s.get("min")), num(s.get("minAdded")), 1 if s.get("teamId") == home_id else 0, s.get("playerId"), s.get("playerName"), "missed"])
    seen, uniq = set(), []
    for p in pens:  # a penalty can be in the shot map twice
        k = (p[0], p[1], p[2], str(p[3]))
        if k not in seen:
            seen.add(k); uniq.append(p)
    return {"pens": uniq, "subs": subs, "reds": reds}


def has_positions(m: dict) -> bool:
    """Line-up kept with each starter's position (FotMob position id), or a match without a line-up."""
    st = ((m.get("lineup") or {}).get("home") or {}).get("starters") or []
    return not st or len(st[0]) >= 3


def run(season: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{season}.json.gz"
    store = json.loads(gzip.open(path, "rt", encoding="utf-8").read()) if path.exists() else {}
    matches = season_matches(season)
    new = 0
    for m in matches:
        mid = str(m["id"])
        if mid in store and "unavailable" in store[mid] and "lineup" in store[mid] and has_positions(store[mid]) and ("ev" in store[mid] or season != F.CURRENT_SEASON):
            continue
        try:
            d = F._fotmob_get("matchDetails", {"matchId": mid})
        except Exception as e:
            print(f"{season} match {mid} not read ({e})")
            continue
        if mid in store:  # kept before the missing players and line-ups were added: add them, leave the stats as kept
            store[mid]["unavailable"], store[mid]["lineup"], store[mid]["ev"] = unavailable(d), lineup(d), match_events(d)
        else:
            store[mid] = {"round": int(m.get("round") or 0), "home": (m.get("home") or {}).get("name"), "away": (m.get("away") or {}).get("name"),
                          "homeId": (m.get("home") or {}).get("id"), "players": player_rows(d), "unavailable": unavailable(d), "lineup": lineup(d), "ev": match_events(d)}
        new += 1
        time.sleep(0.4)
    if new:
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False, separators=(",", ":"))
    print(f"FotMob archive {season}: {len(store)} matches kept ({new} new) of {len(matches)} finished")


if __name__ == "__main__":
    for s in sys.argv[1:] or [F.CURRENT_SEASON]:
        run(s)
