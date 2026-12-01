"""Every Premier League goal of a season with its real (Opta) assist, from FotMob: who scored, who assisted, minute,
penalty, own goal. archive/fotmob/goals_<season>.json.gz = {match id: {"home", "away", "goals": [[minute, added time,
home 1/0, scorer id, scorer name, assister id, assister name, penalty 1/0, own goal 1/0]]}}.
Matches already stored are not read again, so a finished season is read once.
Usage: python tools/fotmob_goals.py 2023-24 2024-25 2025-26 2026-27"""
import gzip, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fpl_xpoints as F
from fotmob_archive import season_matches

OUT = Path(__file__).resolve().parent.parent / "archive" / "fotmob"


def goals(d: dict) -> list:
    c = d.get("content") or {}
    ev = ((c.get("matchFacts") or {}).get("events") or {}).get("events") or []
    num = lambda v: int(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()) else None
    out = []
    for e in ev:
        if e.get("type") != "Goal" or e.get("isPenaltyShootoutEvent"):
            continue
        out.append([num(e.get("time")) or 0, num(e.get("overloadTime")) or 0, 1 if e.get("isHome") else 0,
                    num(e.get("playerId")) or num((e.get("player") or {}).get("id")), e.get("nameStr") or e.get("fullName"),
                    num(e.get("assistPlayerId")), str(e.get("assistInput") or "") or None,
                    1 if str(e.get("goalDescriptionKey") or "").lower() == "penalty" else 0, 1 if e.get("ownGoal") else 0])
    return out


def main(seasons: list[str]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for season in seasons:
        path = OUT / f"goals_{season}.json.gz"
        store = json.loads(gzip.decompress(path.read_bytes())) if path.exists() else {}
        try:
            matches = season_matches(season)
        except Exception as e:
            print(f"{season}: FotMob fixtures not read ({e})")
            continue
        new = 0
        for m in matches:
            mid = str(m["id"])
            if mid in store:
                continue
            try:
                d = F._fotmob_get("matchDetails", {"matchId": mid})
            except Exception as e:
                print(f"{season} {mid}: not read ({e})")
                continue
            store[mid] = {"home": (m.get("home") or {}).get("name"), "away": (m.get("away") or {}).get("name"), "goals": goals(d)}
            new += 1
            time.sleep(0.3)
            if new % 100 == 0:
                path.write_bytes(gzip.compress(json.dumps(store, ensure_ascii=False, separators=(",", ":")).encode()))
        path.write_bytes(gzip.compress(json.dumps(store, ensure_ascii=False, separators=(",", ":")).encode()))
        print(f"{season}: {len(store)} matches ({new} new), {sum(len(v['goals']) for v in store.values())} goals, "
              f"{sum(1 for v in store.values() for g in v['goals'] if g[5] or g[6])} with an assist")


if __name__ == "__main__":
    main(sys.argv[1:] or [F.CURRENT_SEASON])
