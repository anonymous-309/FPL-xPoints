"""xMin 2 (the position model) for the coming gameweeks -> xmin_final.json at the repo root.

python tools/xmin2/run.py _site/data.json [n_gws]

Each coming gameweek gets its own line-up: the model (basic_pos.py and the scripts it runs) on the site data, with
every player's availability that week (his byGw figures). The history it learns from stops before the first coming
gameweek. Run by the update workflow after the site is built; the next build blends it with the formula's xMin.
"""
import gzip
import json
import os
import subprocess
import time
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def main():
    try:
        _main()
        (HERE / "last_run.txt").write_text("ok " + datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ") + "\n" + "\n".join(LOG) + "\n")
    except BaseException as e:  # kept in the repo (the workflow commits it), as the run's log is not readable from here
        import traceback
        (HERE / "last_run.txt").write_text("failed " + datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ") + "\n" + traceback.format_exc()[-4000:] + "\n" + LOG[-1][-6000:] if LOG else traceback.format_exc())
        raise


LOG = []
WORK = HERE


def _main():
    # the model writes its files where it runs: run it in a copy, so the repo stays clean for the workflow's commits
    import shutil
    import tempfile
    global WORK
    WORK = Path(tempfile.mkdtemp(prefix="xmin2_")) / "tools" / "xmin2"
    shutil.copytree(HERE, WORK)
    for name in ("archive", "injury_log.json", "injury_subs.json", "tools"):
        if name != "tools" and (ROOT / name).exists():
            os.symlink(ROOT / name, WORK.parents[1] / name)
    for f in (ROOT / "tools").glob("*.py"):  # pl_archive and friends, imported from ".."
        os.symlink(f, WORK.parent / f.name)
    src = Path(sys.argv[1]).resolve()
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 40
    d = json.load(gzip.open(src, "rt") if src.suffix == ".gz" else open(src))
    gws = [int(g) for g in d["gws"]][:n]
    first = gws[0]
    out = {}
    t0 = time.time()
    (HERE / "last_run.txt").write_text(f"started, {len(d['players'])} players, GW{gws[0]}-{gws[-1]}\n")
    for g in gws:
        players = []
        share = {}
        for p in d["players"]:
            by = (p.get("byGw") or {}).get(str(g))
            q = {k: v for k, v in p.items() if k not in ("byGw",)}
            q["by"] = by or {"xmin": 0, "mins": [], "opp": []}
            # a later week: in the line-up if the formula has him playing at all that week (a flag counts for the next
            # gameweek only, so a player back from injury is back in); his share of his usual minutes there (a first
            # match back: x0.77/0.59/0.43) then scales his xMin 2 (share below)
            us = sum((by or {}).get("us") or []) if by else 0
            if not us and by:
                us = (p.get("minUsual") or 0) * max(1, len(by.get("opp") or [1]))
            # the formula's own xMin (x0: built up week by week, before any mixing) decides it, so a mixed xMin is not fed back
            x0 = by.get("x0", by.get("xmin")) if by else 0
            if g != first and by and us > 0 and (x0 or 0) > 0:
                q["status"], q["news"] = "a", ""
                share[q["id"]] = min(1.0, (x0 or 0) / us)
            players.append(q)
        (WORK / "live_start.json").write_text(json.dumps({"gw": g, "upto": first, "players": players}))
        r = subprocess.run([sys.executable, "basic_pos.py"], cwd=WORK, capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            LOG.append(f"GW{g}: the model stopped\n{r.stdout[-1500:]}\n{r.stderr[-3000:]}")
            print(LOG[-1])
            if g == first:
                sys.exit(1)
            continue
        if g == first:  # the Minute model page, from this run's tables
            try:
                site = src.parent if src.parent.name == "_site" else None
                if site:
                    made_ = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M")
                    subprocess.run([sys.executable, str(WORK / "combine.py"), str((site / "minute-model.html").resolve()), str(g), made_], cwd=WORK, check=True, timeout=120)
                    LOG.append("Minute model page written")
            except Exception as e:
                LOG.append(f"Minute model page not written: {e}")
        fin = json.load(open(WORK / "fin_dump.json"))
        out[str(g)] = {q: round(sum(v.values()) * share.get(q, 1.0), 1) for q, v in fin.items() if sum(v.values()) * share.get(q, 1.0) >= 0.05}
        LOG.append(f"GW{g}: {len(out[str(g)])} players, {sum(out[str(g)].values()):.0f} minutes, {time.time() - t0:.0f}s")
        print(LOG[-1], flush=True)
        (HERE / "last_run.txt").write_text("running\n" + "\n".join(LOG) + "\n")  # kept even if the step is stopped
    res = {"made": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "upto": first,
           "source": "position model (xMin 2), tools/xmin2, from the site data before GW%d; each gameweek with each player's availability that week" % first,
           "gws": out}
    (ROOT / "xmin_final.json").write_text(json.dumps(res, separators=(",", ":")))
    print(f"xmin_final.json: GW{min(map(int, out))}-{max(map(int, out))}")


if __name__ == "__main__":
    main()
