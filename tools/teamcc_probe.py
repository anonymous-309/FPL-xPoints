import json, sys
d = json.load(open(sys.argv[2])); g = sys.argv[1]; seen = set()
for p in d["players"]:
    b = p["byGw"].get(g)
    if not b or not b.get("cc"): continue
    for o, c in zip(b["opp"], b["cc"]):
        k = (p["team"], o)
        if k in seen: continue
        seen.add(k); print("TEAM " + json.dumps([int(g), p["team"], o, c]))
