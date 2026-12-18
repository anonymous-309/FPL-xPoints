import json, sys, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pl_archive as P
sid = sys.argv[1]
ms = P.finished(sid, 14)
m = ms[0]
print("R match keys", sorted(m.keys()))
print("R match sample", json.dumps({k: m[k] for k in m if k not in ("homeTeam", "awayTeam")})[:800])
mid = m.get("matchId") or m.get("id")
c = P.get(f"v1/matches/{mid}/commentary", {"_limit": 200})
items = c.get("data") or c.get("commentary") or c
print("R commentary type", type(items), (list(items[0].keys()) if isinstance(items, list) and items else str(items)[:300]))
if isinstance(items, list):
    for e in items:
        s = json.dumps(e, ensure_ascii=False)
        if re.search(r"(end|half|full|period|added|stoppage)", s, re.I) and len(s) < 600:
            print("R C", s)
