"""Substitutes' output per minute against their starter rate, by FPL minutes and by real minutes (added time)."""
import gzip, io, json, sys, urllib.request
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fpl_xpoints as F
RAW = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data"
get = lambda u: pd.read_csv(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()), on_bad_lines="skip")
for season in ("2024-25", "2025-26"):
    d = get(f"{RAW}/{season}/gws/merged_gw.csv"); fx = get(f"{RAW}/{season}/fixtures.csv"); tm = get(f"{RAW}/{season}/teams.csv")
    nm = dict(zip(tm["id"], tm["name"]))
    st = json.loads(gzip.decompress(Path(f"archive/pl/stoppage_{season}.json.gz").read_bytes())).values()
    by = {(F._club(m["home"]), F._club(m["away"])): (m["h1"], m["h2"]) for m in st}
    fmap = {r.id: by.get((F._club(nm[r.team_h]), F._club(nm[r.team_a]))) for r in fx.itertuples()}
    print(f"R {season}: fixtures matched {sum(v is not None for v in fmap.values())} of {len(fmap)}")
    d = d[d["minutes"] > 0].copy()
    hh = d["fixture"].map(fmap)
    d["h1"] = hh.map(lambda v: v[0] if v else np.nan).fillna(3.5); d["h2"] = hh.map(lambda v: v[1] if v else np.nan).fillna(7.0)
    d["eff"] = F.real_minutes_90(d["minutes"], d["starts"], d["h1"], d["h2"])
    for c in ("expected_goals", "expected_assists"):
        d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0)
    d["xgi"] = d["expected_goals"] + d["expected_assists"]; d["ga"] = d["goals_scored"] + d["assists"]
    stt = d[d["starts"] == 1]
    for basis in ("minutes", "eff"):
        rate = stt.groupby("element").agg(m=(basis, "sum"), xgi=("xgi", "sum"), ga=("ga", "sum"))
        rate = rate[stt.groupby("element")["minutes"].sum() >= 900]
        sub = d[(d["starts"] == 0) & d["element"].isin(rate.index) & (d["position"] != "GKP")]
        for lab, s in (("all", sub), ("1-15", sub[sub["minutes"] <= 15]), ("16-30", sub[sub["minutes"].between(16, 30)]), ("31-59", sub[sub["minutes"].between(31, 59)])):
            ex = (s["element"].map(rate["xgi"] / rate["m"]) * s[basis]).sum(); exg = (s["element"].map(rate["ga"] / rate["m"]) * s[basis]).sum()
            print(f"R {season} by {basis:7s} subs {lab:5s} n {len(s):4d} | xGI ratio {s['xgi'].sum() / max(ex, 1e-9):.2f} | G+A ratio {s['ga'].sum() / max(exg, 1e-9):.2f}")
