"""Backtest of the depth chart: minutes it gives each player (starter's xMin, plus what a reserve fills in) against
the model's xMin, both against the minutes he really played, GW6 to GW14 (each week only with what was known then).
Usage: python tools/depth_backtest.py live_data.json"""
import gzip
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import depth_draft as D  # noqa: E402

live = json.load(open(sys.argv[1]))
real = {}  # (player id, gw) -> minutes, one-match gameweeks only
for p in live["players"]:
    by = {}
    for r in p.get("seasonGw") or []:
        by.setdefault(int(r[0]), []).append(float(r[2] or 0))
    for g, ms in by.items():
        if len(ms) == 1:
            real[(p["id"], g)] = ms[0]
own = None  # (player id, gw) -> share of teams, when the gameweek files are given
if len(sys.argv) > 2:
    import pandas as pd
    own = {}
    for g in range(6, 15):
        f = Path(sys.argv[2]) / f"gw{g}.csv"
        if not f.exists():
            continue
        df = pd.read_csv(f).drop_duplicates("element")
        tot = df["selected"].sum() / 15
        for e, sv in zip(df["element"], df["selected"]):
            own[(int(e), g)] = sv / tot
    print(f"R ownership rows {len(own)}")
names = json.load(gzip.open(ROOT / "archive/2026-27/gw14/team_news.json.gz"))
A = ROOT / "archive" / "2026-27"
rows = []
for g in range(6, 15):
    f = A / f"gw{g}" / "data.json.gz"
    f = f if f.exists() else A / "replay" / f"gw{g}" / "data.json.gz"
    data = json.load(gzip.open(f))
    got = {}
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        D.run(data, names, cut=g, from_last=True, collect=got)
    for p in data["players"]:
        k = (p["id"], g)
        if k not in real or p["id"] not in got:
            continue
        x = float((p["byGw"].get(str(g)) or {}).get("xmin") or 0)
        if own is not None and own.get(k, 0) < 0.01:
            continue
        rows.append((g, x, got[p["id"]], real[k], p["position"]))
a = np.array([(r[0], r[1], r[2], r[3]) for r in rows])
rm = lambda e: float(np.sqrt(np.mean(e ** 2)))
print(f"R players-matches {len(a)}")
for lab, m in (("all", np.ones(len(a), bool)), ("played or predicted 1+", (a[:, 1] >= 1) | (a[:, 2] >= 1) | (a[:, 3] >= 1)), ("xMin 30+", a[:, 1] >= 30)):
    x, d, r = a[m, 1], a[m, 2], a[m, 3]
    per = [(rm(x[a[m, 0] == g] - r[a[m, 0] == g]), rm(d[a[m, 0] == g] - r[a[m, 0] == g])) for g in range(6, 15) if (a[m, 0] == g).any()]
    print(f"R {lab} | n {m.sum()} | xMin RMSE {rm(x - r):.3f} bias {np.mean(x - r):+.2f} | depth RMSE {rm(d - r):.3f} bias {np.mean(d - r):+.2f} | weekly avg xMin {np.mean([p[0] for p in per]):.3f} depth {np.mean([p[1] for p in per]):.3f}")
for g in range(6, 15):
    m = (a[:, 0] == g) & ((a[:, 1] >= 1) | (a[:, 2] >= 1) | (a[:, 3] >= 1))
    print(f"R GW{g} | xMin {rm(a[m, 1] - a[m, 3]):.2f} | depth {rm(a[m, 2] - a[m, 3]):.2f}")
