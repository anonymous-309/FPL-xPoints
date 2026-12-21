"""Line-ups (places in the formation), events (substitutions, cards, goals) and the live commentary (players taken off
"because of an injury", missed penalties) of past seasons from the Premier League site, into archive/pl/<season>.json.gz,
and the line-ups into the FotMob-format archive/fotmob/<season>.json.gz the model reads for starters' roles.
Usage: pl_lineups_past.py 2023-24 2024-25 2025-26"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pl_archive as P
import fpl_xpoints as F

for season in sys.argv[1:]:
    sid = season.split("-")[0]
    path = P.ROOT / "pl" / f"{season}.json.gz"
    store = P._load(path)
    for mw in range(1, 39):
        try:
            ms = P.finished(sid, mw)
        except Exception as e:
            print(f"{season} mw {mw}: not read ({e})"); continue
        for m in ms:
            mid = str(m["matchId"])
            if mid in store:
                continue
            try:
                lineups, events = P.get(f"v3/matches/{mid}/lineups"), P.get(f"v1/matches/{mid}/events")
            except Exception as e:
                print(f"match {mid}: not read ({e})"); continue
            store[mid] = {"mw": mw, "kickoff": m.get("kickoff"), "home": (m.get("homeTeam") or {}).get("name"),
                          "away": (m.get("awayTeam") or {}).get("name"), "lineups": lineups, "events": events}
            time.sleep(0.3)
        print(f"{season} mw {mw}: {len(store)} matches")
    n_comm = n_inj = 0
    for mid, m in store.items():  # players taken off injured, from the commentary (read once per match)
        if (m.get("comm") or {}).get("v") != 2:
            try:
                m["comm"] = P.commentary(mid, str((m["lineups"].get("home_team") or {}).get("teamId") or ""))
                n_comm += 1
                time.sleep(0.3)
            except Exception as e:
                print(f"commentary {mid}: not read ({e})")
        n_inj += len((m.get("comm") or {}).get("injured") or [])
    print(f"R {season}: commentary read for {n_comm} matches; {n_inj} players taken off injured")
    P._save(path, store)
    fm_path = P.ROOT / "fotmob" / f"{season}.json.gz"
    fm = P._load(fm_path)
    have = {(F._club(v.get("home")), F._club(v.get("away"))) for k, v in fm.items() if not k.startswith("pl")}
    added = 0; nform = 0
    for mid, m in store.items():
        pair = (F._club(m["home"]), F._club(m["away"]))
        if pair in have:
            continue
        entry, _ = P.to_fotmob(m)
        fm[f"pl{mid}"] = entry
        added += 1
        nform += all(((m["lineups"].get(k) or {}).get("formation") or {}).get("lineup") for k in ("home_team", "away_team"))
    P._save(fm_path, fm)
    print(f"R {season}: {len(store)} PL matches, {added} added to the FotMob-format archive, {nform} with both formations")
