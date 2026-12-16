"""Who our top 15 missed, GW6-15: this season (replays) or a backtest season (prediction dump)."""
import json, sys
import numpy as np, pandas as pd


def frame_season(live_path, dumps):
    live = {p["id"]: p for p in json.load(open(live_path))["players"]}
    rows = []
    for g in range(6, 16):
        for pid, xp, xm in json.load(open(f"{dumps}/gw{g}.json")):
            p = live.get(pid)
            if p is None:
                continue
            m = [r for r in p.get("seasonGw", []) if r[0] == g]
            rows.append(dict(GW=g, pid=pid, name=p["name"], team=p["team"], pos=p["position"], xp=xp, xmin=xm, pts=sum(r[4] for r in m), mins=sum(r[2] for r in m),
                             g=sum(r[5] for r in m), a=sum(r[6] for r in m), xgxa=sum(r[7] + r[8] for r in m), cs=sum(r[14] for r in m), bonus=sum(r[12] for r in m)))
    return pd.DataFrame(rows)


def frame_backtest(pkl):
    d = pd.read_pickle(pkl)
    d = d[(d["GW"] >= 6) & (d["GW"] <= 15)]
    num = lambda c: pd.to_numeric(d[c], errors="coerce").fillna(0) if c in d else 0
    f = pd.DataFrame({"GW": d["GW"], "pid": d["pid"], "name": d["name"], "team": d["team"], "pos": d["position"], "xp": d["xpts"], "xmin": d["xmin"],
                      "pts": num("total_points"), "mins": num("minutes"), "g": num("goals_scored"), "a": num("assists"),
                      "xgxa": num("expected_goals") + num("expected_assists"), "cs": num("clean_sheets"), "bonus": num("bonus")})
    return f.groupby(["GW", "pid"], as_index=False).agg({"name": "last", "team": "last", "pos": "last", "xp": "sum", "xmin": "sum", "pts": "sum", "mins": "sum",
                                                         "g": "sum", "a": "sum", "xgxa": "sum", "cs": "sum", "bonus": "sum"})


def review(f, tag, detail):
    hits, miss, pblank = [], [], []
    for g, x in f.groupby("GW"):
        x = x.sort_values("xp", ascending=False, kind="stable").reset_index(drop=True)
        x["rank"] = np.arange(1, len(x) + 1)
        act = x.sort_values("pts", ascending=False, kind="stable").head(15)
        pt = x.head(15)
        hits.append(len(set(act.pid) & set(pt.pid)))
        for r in act.itertuples():
            miss.append(dict(GW=g, name=r.name, team=r.team, pos=r.pos, pts=r.pts, rank=r.rank, xp=r.xp, xmin=r.xmin, mins=r.mins, g=r.g, a=r.a, cs=r.cs, xgxa=r.xgxa, bonus=r.bonus))
        for r in pt.itertuples():
            pblank.append(dict(GW=g, name=r.name, pos=r.pos, xp=r.xp, xmin=r.xmin, pts=r.pts, mins=r.mins, xgxa=r.xgxa, g=r.g, a=r.a))
        if detail:
            print(f"R {tag} GW{g} top15 hit {hits[-1]}/15, 15th real score {act.pts.min():.0f}")
            print(f"R {tag} GW{g} REAL: " + "; ".join(f"{r.name} {r.pos} {r.pts:.0f}p ({r.g:.0f}G {r.a:.0f}A{' CS' if r.cs and r.pos in ('GK','DEF') else ''}) #{r.rank} xP {r.xp:.1f} xMin {r.xmin:.0f}/{r.mins:.0f}' xGI {r.xgxa:.2f}" for r in act.itertuples()))
            print(f"R {tag} GW{g} OURS: " + "; ".join(f"{r.name} xP {r.xp:.1f} -> {r.pts:.0f}p {r.mins:.0f}' xGI {r.xgxa:.2f}" for r in pt.itertuples()))
    m, b = pd.DataFrame(miss), pd.DataFrame(pblank)
    n = len(m)
    print(f"R {tag} SUMMARY hits {np.mean(hits):.2f}/15 per GW; 15th-best real score avg {m.groupby('GW').pts.min().mean():.1f}")
    for lab, s in (("our rank 1-15", m["rank"] <= 15), ("16-30", m["rank"].between(16, 30)), ("31-60", m["rank"].between(31, 60)), ("61-150", m["rank"].between(61, 150)), ("151+", m["rank"] > 150)):
        print(f"R {tag} real top15 by our rank: {lab}: {s.sum()} ({s.mean():.0%})")
    mm = m[m["rank"] > 15]
    print(f"R {tag} misses {len(mm)}: xMin<45 but played 60+: {((mm.xmin < 45) & (mm.mins >= 60)).sum()}; "
          f"xGI that match <0.3 (scored from little): {(mm.xgxa < 0.3).sum()}; CS-led GK/DEF with no goal/assist: {((mm.pos.isin(['GK','DEF'])) & (mm.g + mm.a == 0)).sum()}; "
          f"by position GK {(mm.pos=='GK').sum()} DEF {(mm.pos=='DEF').sum()} MID {(mm.pos=='MID').sum()} FWD {(mm.pos=='FWD').sum()}")
    print(f"R {tag} hits by position: " + " ".join(f"{P} {((m.pos==P)&(m['rank']<=15)).sum()}/{(m.pos==P).sum()}" for P in ("GK", "DEF", "MID", "FWD")))
    print(f"R {tag} our top 15 (n {len(b)}): avg xP {b.xp.mean():.2f} real {b.pts.mean():.2f}; did not play {(b.mins==0).sum()}; under 60' {((b.mins>0)&(b.mins<60)).sum()}; "
          f"blank 1-3 {(b.pts.between(1,3)).sum()}; 4-9 {(b.pts.between(4,9)).sum()}; 10+ {(b.pts>=10).sum()}; their xGI that match avg {b.xgxa.mean():.2f}; by pos " + " ".join(f"{P} {(b.pos==P).sum()}" for P in ("GK", "DEF", "MID", "FWD")))
    print(f"R {tag} real top 15 (n {n}): avg pts {m.pts.mean():.1f}; xGI that match avg {m.xgxa.mean():.2f}; our xP avg {m.xp.mean():.2f}; by pos " + " ".join(f"{P} {(m.pos==P).sum()}" for P in ("GK", "DEF", "MID", "FWD")))
    big = mm.sort_values("pts", ascending=False)
    print(f"R {tag} most often missed: " + ", ".join(f"{k} {v}" for k, v in mm.groupby("name").size().sort_values(ascending=False).head(12).items()))
    print(f"R {tag} most often in our top 15 but blank (<=3): " + ", ".join(f"{k} {v}" for k, v in b[b.pts <= 3].groupby("name").size().sort_values(ascending=False).head(12).items()))


if sys.argv[1] == "season":
    review(frame_season(sys.argv[2], sys.argv[3]), "2026-27", True)
else:
    review(frame_backtest(sys.argv[2]), sys.argv[3], False)
