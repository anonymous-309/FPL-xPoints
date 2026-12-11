import sys, numpy as np, pandas as pd
f, tag, season = sys.argv[1:4]
d = pd.read_csv(f)
d = d[d["minutes"] > 0]
if "season" in d: d = d[d["season"] == season]
def ll(x):
    mu = x["np_g90"].clip(lower=1e-6) * x["minutes"] / 90; y = x["np_goals"].clip(lower=0).round()
    p = (1 - np.exp(-mu)).clip(1e-6, 1 - 1e-6); h = (y >= 1).astype(float)
    return -np.mean(h * np.log(p) + (1 - h) * np.log(1 - p))
print(f"RESULT {season} {tag:9} ALL={ll(d):.5f} FWD={ll(d[d.position=='FWD']):.5f} MID={ll(d[d.position=='MID']):.5f}")
