"""Do substitutes score more per minute than their own rate as starters says? Seasons 2024-25 and 2025-26 (vaastav)."""
import urllib.request, io
import pandas as pd, numpy as np
for season in ("2024-25", "2025-26"):
    raw = urllib.request.urlopen(f"https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data/{season}/gws/merged_gw.csv", timeout=60).read()
    d = pd.read_csv(io.BytesIO(raw), on_bad_lines="skip")
    d = d[d["minutes"] > 0].copy()
    d["np_g"] = d["goals_scored"] - d.get("penalties_scored", 0) if "penalties_scored" in d else d["goals_scored"]
    for c in ("expected_goals", "expected_assists"):
        d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0)
    d["ga"] = d["goals_scored"] + d["assists"]
    d["xgi"] = d["expected_goals"] + d["expected_assists"]
    st = d[(d["starts"] == 1)]
    rate = st.groupby("element").agg(m=("minutes", "sum"), g=("goals_scored", "sum"), a=("assists", "sum"), xg=("expected_goals", "sum"), xa=("expected_assists", "sum"))
    rate = rate[rate["m"] >= 900]
    sub = d[(d["starts"] == 0) & d["element"].isin(rate.index) & (d["position"] != "GKP")]
    print(f"R {season}: {len(sub)} sub appearances by {sub['element'].nunique()} players with 900+ minutes as starters; avg {sub['minutes'].mean():.1f} min")
    for c, lab in (("g", "goals"), ("a", "assists"), ("xg", "xG"), ("xa", "xA")):
        col = {"g": "goals_scored", "a": "assists", "xg": "expected_goals", "xa": "expected_assists"}[c]
        exp = (sub["element"].map(rate[c] / rate["m"]) * sub["minutes"]).sum()
        act = sub[col].sum()
        print(f"R {season} {lab}: as subs {act:.1f}, expected from their starter rate x minutes {exp:.1f}, ratio {act / exp:.2f}")
    for pos in ("DEF", "MID", "FWD"):
        s = sub[sub["position"] == pos]
        exp = (s["element"].map((rate["xg"] + rate["xa"]) / rate["m"]) * s["minutes"]).sum()
        act = (s["expected_goals"] + s["expected_assists"]).sum()
        expga = (s["element"].map((rate["g"] + rate["a"]) / rate["m"]) * s["minutes"]).sum()
        print(f"R {season} {pos}: n {len(s)} | xGI ratio {act / max(exp,1e-9):.2f} | G+A ratio {s['ga'].sum() / max(expga,1e-9):.2f}")
    for lo, hi in ((1, 15), (16, 30), (31, 59)):
        s = sub[(sub["minutes"] >= lo) & (sub["minutes"] <= hi)]
        exp = (s["element"].map((rate["xg"] + rate["xa"]) / rate["m"]) * s["minutes"]).sum()
        print(f"R {season} sub {lo}-{hi} min: n {len(s)} | xGI ratio {(s['expected_goals'] + s['expected_assists']).sum() / max(exp,1e-9):.2f}")
