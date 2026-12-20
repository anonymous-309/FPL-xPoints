import sys, numpy as np, pandas as pd
from pathlib import Path
sys.path.insert(0, ".")
import fpl_xpoints as fx
d = Path("fpl_data")
seasons = sorted(p.name for p in d.iterdir() if p.is_dir() and p.name[:2] == "20" and (p / "gws").exists() or (p.is_dir() and p.name == fx.CURRENT_SEASON))
print("R seasons", seasons)
frames = []
for s in seasons:
    try:
        x = fx.load_season(d, s)
        frames.append(x[[c for c in ("season", "GW", "element", "code", "name", "position", "minutes", "sel_pct", "kickoff_time") if c in x]])
    except Exception as e:
        print("R skip", s, e)
df = pd.concat(frames, ignore_index=True)
df["pid"] = df["code"] if "code" in df else df["element"]
df = df.dropna(subset=["pid"])
print("R columns", list(df.columns), "sel known", df["sel_pct"].notna().mean().round(3))
seen_min = {}  # pid -> total minutes in earlier seasons
for s in sorted(df["season"].unique()):
    x = df[df["season"] == s]
    own = x[x["sel_pct"] >= 0.01]
    ids = set(own["pid"])
    new = {p for p in ids if seen_min.get(p, 0) == 0}
    # per GW: owned rows and how many of them are new to the league that season
    g = own.drop_duplicates(["GW", "pid"]).groupby("GW")["pid"].apply(lambda v: (len(v), sum(p in new for p in v)))
    per = np.mean([a for a, b in g]) if len(g) else 0; pern = np.mean([b for a, b in g]) if len(g) else 0
    # new players with little data: minutes before each GW this season < 450 (5 x 90)
    xs = x.sort_values(["pid", "GW"]).drop_duplicates(["pid", "GW"])
    xs = xs.assign(before=xs.groupby("pid")["minutes"].cumsum() - xs["minutes"] + xs["pid"].map(seen_min).fillna(0))
    lo = xs[(xs["sel_pct"] >= 0.01) & (xs["before"] < 450)]
    print(f"R {s} | owned 1%+ in some GW: {len(ids)} players | new to the league: {len(new)} ({len(new)/max(len(ids),1):.0%}) | per GW: {per:.0f} owned, {pern:.1f} new | rows with <5 90s before: {len(lo)} of {len(own.drop_duplicates(['GW','pid']))} | GWs {x['GW'].nunique()}")
    print(f"R {s} new: " + ", ".join(sorted(own[own['pid'].isin(new)].drop_duplicates('pid')['name'].astype(str))[:80]))
    for p, m in x.groupby("pid")["minutes"].sum().items():
        seen_min[p] = seen_min.get(p, 0) + m
