"""This site's benchmark numbers (Admin > Benchmark) from the replays, as FPL Bench measures them, into site/bench.json.

python tools/bench_ours.py 1-17

- RMSE and MAE: predicted points against FPL's own points, players owned by 1%+ of managers that gameweek.
- NDCG@15 and Top 15: every player with a fixture.
- Free Hit: the replay's Free Hit squad (fhwc_log.json), real points.
Run by the replay workflow after the replays and the Free Hit picks (the admin button). Also keeps a copy of
FPL Bench's front page in archive/bench/ (once per run, nothing else read from it) for the other models' new gameweeks.
"""
import gzip
import json
import math
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

UA = {"User-Agent": "Mozilla/5.0"}


def get(url, tries=4):
    for t in range(tries):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40))
        except Exception:
            if t == tries - 1:
                raise
            time.sleep(2 + 3 * t)


def parse_gws(s):
    out = []
    for part in s.split(","):
        a, _, b = part.strip().partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def ndcg(pred, act, k=15):
    o = np.argsort(-pred, kind="stable")[:k]
    disc = 1 / np.log2(np.arange(2, k + 2))
    dcg = np.sum(act[o] * disc)
    idcg = np.sum(np.sort(act)[::-1][:k] * disc)
    return float(dcg / idcg) if idcg > 0 else None


def main():
    gws = parse_gws(sys.argv[1])
    season = next(l.split('"')[1] for l in open("fpl_xpoints.py") if l.startswith("CURRENT_SEASON"))
    boot = get("https://fantasy.premierleague.com/api/bootstrap-static/")
    code = {el["id"]: f"c{el['code']}" for el in boot["elements"]}

    def hist(eid):
        try:
            return eid, get(f"https://fantasy.premierleague.com/api/element-summary/{eid}/")["history"]
        except Exception:
            return eid, []

    pts, mins, sel = {}, {}, {}
    with ThreadPoolExecutor(8) as ex:
        for eid, h in ex.map(hist, list(code)):
            c = code[eid]
            for r in h:
                k = (c, int(r["round"]))
                pts[k] = pts.get(k, 0) + r["total_points"]
                mins[k] = mins.get(k, 0) + r["minutes"]
                sel[k] = r["selected"]
    managers = {}  # squads hold 15 players: total selections / 15 = managers
    for (c, g), v in sel.items():
        managers[g] = managers.get(g, 0) + v / 15

    fh_log = (json.load(open("fhwc_log.json")).get("entries") or {}) if Path("fhwc_log.json").exists() else {}
    bench = json.load(open("site/bench.json"))
    ours = bench["ours"]
    n = max(gws)
    for key in ("fh", "rmse", "mae", "ndcg", "top"):
        ours[key] = (list(ours.get(key) or []) + [None] * n)[:max(n, len(ours.get(key) or []))]
    live_fh = []
    for g in gws:
        f = Path(f"archive/{season}/replay/gw{g}/data.json.gz")
        if not f.exists():
            print(f"GW{g}: no replay")
            continue
        d = json.load(gzip.open(f, "rt"))
        rows = []
        for p in d["players"]:
            bg = (p.get("byGw") or {}).get(str(g))
            if not bg:
                continue
            k = (p["id"], g)
            own = sel.get(k, 0) / managers[g] if managers.get(g) else 0
            rows.append((float(bg.get("xpts") or 0), pts.get(k, 0), own))
        a = np.array(rows, float)
        m = a[:, 2] >= 0.01
        e = a[m, 0] - a[m, 1]
        ours["rmse"][g - 1] = round(math.sqrt(float(np.mean(e ** 2))), 4)
        ours["mae"][g - 1] = round(float(np.mean(np.abs(e))), 4)
        x, y = a[:, 0], a[:, 1]
        v = ndcg(x, y)
        ours["ndcg"][g - 1] = round(v, 4) if v is not None else None
        top_p = set(np.argsort(-x, kind="stable")[:15])
        top_a = set(np.argsort(-y, kind="stable")[:15])
        ours["top"][g - 1] = round(len(top_p & top_a) / 15, 4)
        fe = fh_log.get(str(g)) or {}
        act = (((fe.get("fh") or {}).get("week")) or {}).get("actual")
        if act is not None:
            ours["fh"][g - 1] = act
            if not fe.get("replay"):
                live_fh.append(g)
        print(f"GW{g}: owned 1%+ n={int(m.sum())} rmse {ours['rmse'][g-1]} mae {ours['mae'][g-1]} ndcg {ours['ndcg'][g-1]} top {ours['top'][g-1]} fh {ours['fh'][g-1]}")
    ours["liveFh"] = live_fh
    ours["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    ours["updatedGws"] = f"{min(gws)}-{max(gws)}"
    bench["gws"] = max(bench.get("gws") or 0, n)
    json.dump(bench, open("site/bench.json", "w"), separators=(",", ":"))

    # FPL Bench's front page, kept for reading the other models' new gameweeks (one request per button press)
    try:
        html = urllib.request.urlopen(urllib.request.Request("https://www.fplbench.com/", headers=UA), timeout=40).read()
        Path("archive/bench").mkdir(parents=True, exist_ok=True)
        Path("archive/bench/fplbench.html").write_bytes(html)
        print("FPL Bench page kept:", len(html), "bytes")
    except Exception as ex:
        print("FPL Bench not read:", ex)


if __name__ == "__main__":
    main()
