import json,gzip,sys
new=json.load(open('_rep/data.json')); old=json.load(gzip.open('archive/2026-27/replay/gw1/data.json.gz'))
o={p['id']:p for p in old['players']}
print("prevGws", new.get('prevGws'), new.get('prevSeason'))
rows=[]
for p in new['players']:
    q=o.get(p['id']); 
    if not q: continue
    a=(q['byGw'].get('1') or {}).get('xmin'); b=(p['byGw'].get('1') or {}).get('xmin')
    if a is None or b is None: continue
    rows.append((b-a,p['name'],a,b,p.get('pastMin'),p.get('pastWhy')))
rows.sort(key=lambda r:-abs(r[0]))
for r in rows[:25]: print("X",r)
for r in rows:
    if r[1] in ('Haaland','Salah','Saka','Palmer'): print("H",r)
print("changed", sum(1 for r in rows if abs(r[0])>0.05), "of", len(rows))
