"""Step 1 of the depth chart: every league starter of the archived seasons with the place he started in and his
minutes. Output: role_minutes.csv (season, round, kickoff order, team, player, FotMob position id, role, minutes).

Sources: archive/fotmob/<season>.json.gz (2025-26 from FotMob, 2026-27 from the Premier League site in the same
shape). 2024-25 has no line-ups in the archive.
Minutes: FotMob's minutes played when it has them, else 90 or the minute he was taken off or sent off."""
import csv
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fpl_xpoints import ROLE_OF  # noqa: E402


def rows(season: str):
    f = ROOT / "archive" / "fotmob" / f"{season}.json.gz"
    if not f.exists():
        return
    for key, m in json.loads(gzip.decompress(f.read_bytes())).items():
        mins = {str(p[0]): (p[2] or {}).get("minutes_played") for p in m.get("players") or [] if len(p) >= 3}  # [name, team id, stats]
        ev = m.get("ev") or {}
        off = {}
        for s in ev.get("subs") or []:  # [minute, added, home, on id, off id]
            off[(int(s[2]), int(s[4]))] = min(90, int(s[0]))
        for r in ev.get("reds") or []:
            off[(int(r[2]), int(r[3]))] = min(90, int(r[0] or 0))
        for side, home in (("home", 1), ("away", 0)):
            team = m.get(side)
            for st in ((m.get("lineup") or {}).get(side) or {}).get("starters") or []:
                if len(st) < 3 or not st[1]:
                    continue
                pid, name, pos = st[0], st[1], st[2]
                mn = mins.get(str(name))
                if mn is None:
                    mn = off.get((home, int(pid or 0)), 90)
                yield [season, int(m.get("round") or 0), key, team, name, pos, ROLE_OF(pos), int(mn)]


def main():
    out = ROOT / "role_minutes.csv"
    n = 0
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["season", "round", "match", "team", "player", "pos_id", "role", "minutes"])
        for season in ("2024-25", "2025-26", "2026-27"):
            for r in rows(season):
                w.writerow(r)
                n += 1
    print(f"{n} starts written to {out}")


if __name__ == "__main__":
    main()
