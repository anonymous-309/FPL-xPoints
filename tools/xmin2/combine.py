"""Minute model page (site/minute-model.html at build time): the position model's tables, in tabs.

Called by run.py after the next gameweek's run, in the model's working folder; tabs whose file is missing are left out.
"""
import json
import os
import re
import sys


def parts(path):
    s = open(path).read()
    style = re.search(r"<style>(.*?)</style>", s, re.S).group(1)
    body = re.search(r"<body>(.*)</body>", s, re.S).group(1)
    return style, body


TABS = [("t9", "Final", "final.html", "fn"), ("t1", "Minutes by position", "usual_by_position.html", ""),
        ("t4", "Minute matrix", "minute_matrix.html", "mx"), ("t7", "Subs by match", "subs_by_match.html", "sb"),
        ("t5", "Admin positions", "admin_positions.html", "ad"), ("t6", "Rules", "rules.html", "ru")]


def main(out_path, gw, made):
    styles, buttons, bodies = [], [], []
    for i, (tid, label, f, pre) in enumerate([t for t in TABS if os.path.exists(t[2])]):
        s, b = parts(f)
        if i:
            s = s.replace("body{", f".x-unused-{tid}{{")
        if pre:
            b = re.sub(r'id="([^"]+)"', rf'id="{pre}-\1"', b)
            b = re.sub(r'href="#([^"]+)"', rf'href="#{pre}-\1"', b)
        styles.append(s)
        on = " on" if i == 0 else ""
        buttons.append(f'<button class="{on.strip()}" data-t="{tid}">{label}</button>')
        bodies.append(f'<div class="tab{on}" id="{tid}">{b}</div>')
    clubs = [cl for _, cl in json.load(open("clubs_order.json"))] if os.path.exists("clubs_order.json") else []
    H = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Minute model</title><style>{"".join(styles)}
.tabs{{position:sticky;top:0;z-index:5;background:#fff;padding:8px 0;display:flex;gap:6px;border-bottom:1px solid #e5e7eb;flex-wrap:wrap}}
.tabs button{{font:inherit;font-size:13px;padding:5px 9px;border:1px solid #d1d5db;border-radius:8px;background:#f9fafb;cursor:pointer}}
.tabs button.on{{background:#1e40af;color:#fff;border-color:#1e40af}}.tab{{display:none}}.tab.on{{display:block}}
body{{margin:10px}}.gflt{{flex-basis:100%;font-size:14px}}.gflt select{{font:inherit;padding:4px 6px;margin-left:6px}}.f-club-w{{display:none}}
.tab nav,.tab > h1{{display:none}}.tab table{{display:block;overflow-x:auto;max-width:100%}}.tab th{{position:static}}.flt{{position:static}}
.mm-head{{font-size:13px;color:#6b7280;margin:0 0 6px}}.mm-head a{{color:#1e40af}}</style></head><body>
<h1 style="font-size:20px;margin:0 0 4px">Minute model (xMin 2)</h1>
<p class="mm-head">The position model for GW{gw}, worked out {made} (UTC). The next gameweek's xMin on the site is half the formula (Minutes page) and half this model's Final column. <a href="minutes.html">Minutes</a> · <a href="index.html">xPoints</a></p>
<div class="tabs">{"".join(buttons)}<span class="gflt">Team <select id="gclub"><option value="">All</option>{"".join(f"<option>{x}</option>" for x in clubs)}</select></span></div>
{"".join(bodies)}
<script>document.querySelectorAll('.tabs button').forEach(b=>b.onclick=()=>{{document.querySelectorAll('.tabs button,.tab').forEach(x=>x.classList.remove('on'));b.classList.add('on');document.getElementById(b.dataset.t).classList.add('on');window.scrollTo(0,0);}});</script>
<script>(function(){{const g=document.getElementById('gclub');const names=[...g.options].map(o=>o.value).filter(Boolean);
const clubOf=el=>names.find(n=>el.textContent.trim().startsWith(n))||null;
g.onchange=function(){{const v=g.value;
document.querySelectorAll('.tab').forEach(tab=>{{let cur=null;
[...tab.children].forEach(el=>{{
 if(el.dataset&&el.dataset.club!==undefined){{el.style.display=(!v||el.dataset.club===v)?'':'none';return;}}
 if(el.tagName==='H2'){{cur=clubOf(el);}}
 if(el.tagName==='NAV'){{el.style.display=v?'none':'';return;}}
 if(cur!==null)el.style.display=(!v||cur===v)?'':'none';}});}});
const mc=document.querySelector('.f-club');if(mc){{mc.value=v;mc.onchange&&mc.onchange();}}
window.scrollTo(0,0);}};}})();</script>
</body></html>"""
    open(out_path, "w").write(H)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
