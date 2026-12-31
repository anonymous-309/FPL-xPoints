"""One player's coming-gameweek prediction under different settings (each in its own site build).

python tools/exp_player.py -> archive/exp/player_<name>.txt
"""
import json
import os
import subprocess
import sys
from pathlib import Path

NAMES = ["Rogers", "Wirtz", "Palmer", "Haaland", "Semenyo"]
VARIANTS = {"today (76/24)": {}, "38/12 everywhere": {"FPL_HL_LONG": "12", "FPL_HISTORY": "38", "FPL_HL_TEAM": "12", "FPL_TEAM_HISTORY": "38", "FPL_CLUB_ROLE_N": "38"},
            "38/12 players only": {"FPL_HL_LONG": "12", "FPL_HISTORY": "38"}}


def main():
    lines = []
    for name, env in VARIANTS.items():
        out = Path(f"_exp_{len(lines)}")
        r = subprocess.run([sys.executable, "fpl_xpoints.py", "site", "--out", str(out)], env={**os.environ, "PYTHONWARNINGS": "ignore", "FPL_XMIN2_W": "0", **env},
                           capture_output=True, text=True)
        if r.returncode != 0 or not (out / "data.json").exists():
            lines.append(f"{name}: failed\n{r.stderr[-2000:]}")
            continue
        d = json.load(open(out / "data.json"))
        g0 = str(d["gws"][0])
        for p in d["players"]:
            if p["name"] in NAMES:
                bg = (p.get("byGw") or {}).get(g0) or {}
                lines.append(f"{name:20} GW{g0} {p['name']:9} {p['team']} xPts {bg.get('xpts', 0):.2f}  xG/90 {bg.get('xGoals', 0):.3f}  xA/90 {bg.get('xAssists', 0):.3f}  xMin {bg.get('xmin', 0):.0f}")
        print("\n".join(lines[-len(NAMES):]), flush=True)
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    Path("archive/exp/players_window.txt").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
