"""Added time of every Premier League match (first and second half), from the Premier League match centre: the
match's final clock ("97" = 90+7) and the live commentary's half-time and full-time lines ("45'+3'").
archive/pl/stoppage_<season>.json.gz = {PL match id: {"mw", "kickoff", "home", "away", "clock", "h1", "h2", "ts"}}:
h1 / h2 = minutes added to the first / second half (None when not found), ts = the commentary's clock times of the
half starts and ends. Each finished match is read once. Usage: python tools/pl_stoppage.py 2024-25 [2025-26 ...]"""
import gzip, json, re, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pl_archive as P

ROOT = Path(__file__).resolve().parent.parent / "archive" / "pl"


def halves(mid: str) -> tuple:
    params, lines = {"_limit": 100, "lang": "en"}, []
    for _ in range(15):
        d = P.get(f"v1/matches/{mid}/commentary", params)
        lines += d.get("data") or []
        nxt = (d.get("pagination") or {}).get("_next")
        if not nxt:
            break
        params = {"_limit": 100, "lang": "en", "_next": nxt}
    h1 = h2 = None
    ts = {}
    for x in lines:
        txt = str(x.get("comment") or "")
        for key, pat in (("fh_start", r"^First Half begins"), ("fh_end", r"^First Half ends"), ("sh_start", r"^Second Half begins"),
                         ("sh_end", r"^(Second Half ends|Match ends)")):
            if re.match(pat, txt) and key not in ts:
                ts[key] = x.get("timestamp")
                if key == "fh_end":
                    h1 = P._min(x.get("time"))[1]
                if key == "sh_end":
                    h2 = P._min(x.get("time"))[1]
    return h1, h2, ts, len(lines)


def run(season: str) -> None:
    sid = season.split("-")[0]
    path = ROOT / f"stoppage_{season}.json.gz"
    store = json.loads(gzip.decompress(path.read_bytes())) if path.exists() else {}
    new = 0
    for mw in range(1, 39):
        try:
            ms = P.finished(sid, mw)
        except Exception as e:
            print(f"{season} matchweek {mw}: not read ({e})")
            continue
        for m in ms:
            mid = str(m["matchId"])
            if mid in store and store[mid].get("h1") is not None and store[mid].get("h2") is not None:
                continue
            try:
                h1, h2, ts, n = halves(mid)
            except Exception as e:
                print(f"{season} match {mid}: commentary not read ({e})")
                h1, h2, ts, n = None, None, {}, 0
            clock = m.get("clock")
            if h2 is None and clock and str(clock).isdigit():
                h2 = max(int(clock) - 90, 0)
            store[mid] = {"mw": mw, "kickoff": m.get("kickoff"), "home": (m.get("homeTeam") or {}).get("name"),
                          "away": (m.get("awayTeam") or {}).get("name"), "clock": clock, "h1": h1, "h2": h2, "ts": ts, "lines": n}
            new += 1
            time.sleep(0.3)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(store, separators=(",", ":")).encode()))
    v = list(store.values())
    ok1 = [x["h1"] for x in v if x["h1"] is not None]; ok2 = [x["h2"] for x in v if x["h2"] is not None]
    print(f"R {season}: {len(v)} matches ({new} new); first half found {len(ok1)}, avg +{sum(ok1)/max(len(ok1),1):.2f}; "
          f"second half found {len(ok2)}, avg +{sum(ok2)/max(len(ok2),1):.2f}")


if __name__ == "__main__":
    for s in sys.argv[1:]:
        run(s)
