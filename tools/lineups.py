"""Predicted line-ups from other sites (FFScout, RotoWire, FPL Copilot, fpl.team, FF Hub, Sports Mole, FotMob), for the next gameweek -> archive/lineups/<season>/gw<N>/<source>.json and
consensus.json (each player: how many sources have him starting, of the sources that cover his team).

python tools/lineups.py [fpl_data/api_cache] [--raw DIR]

One plain request per page (robots.txt respected, nothing worked around); only the starting XIs are kept, as FPL ids.
A source is used for a team only when it is clearly about the next gameweek's match (the opponent or the gameweek
matches); otherwise it is skipped for that team. --raw DIR reads saved pages instead of fetching (for testing).
"""
import html
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

UA = "FPL-xPoints research bot (github.com/anonymous-309/FPL-xPoints; one request per page per run)"
ROOT = Path(__file__).resolve().parents[1]
RAW = None
LOG = []
_robots = {}

# club names as the sites write them -> FPL short name
TEAM_ALIASES = {
    "ARS": ["arsenal"], "AVL": ["aston villa", "villa"], "BOU": ["bournemouth", "afc bournemouth"], "BRE": ["brentford"],
    "BHA": ["brighton", "brighton & hove albion", "brighton and hove albion", "brighton hove albion"], "BUR": ["burnley"],
    "CHE": ["chelsea"], "COV": ["coventry", "coventry city"], "CRY": ["crystal palace", "palace"], "EVE": ["everton"],
    "FUL": ["fulham"], "HUL": ["hull", "hull city"], "IPS": ["ipswich", "ipswich town"], "LEE": ["leeds", "leeds united"],
    "LEI": ["leicester", "leicester city"], "LIV": ["liverpool"], "MCI": ["man city", "manchester city"],
    "MUN": ["man utd", "man united", "manchester united", "man u"], "NEW": ["newcastle", "newcastle united"],
    "NFO": ["nottingham forest", "nott'm forest", "nottm forest", "forest", "notts forest"], "SOU": ["southampton"],
    "SUN": ["sunderland"], "TOT": ["tottenham", "tottenham hotspur", "spurs"], "WHU": ["west ham", "west ham united"],
    "WOL": ["wolves", "wolverhampton", "wolverhampton wanderers"], "SHU": ["sheffield united"], "LUT": ["luton", "luton town"],
}


TRANS = str.maketrans({"ø": "o", "Ø": "O", "ı": "i", "ł": "l", "Ł": "L", "æ": "ae", "Æ": "Ae", "ß": "ss", "đ": "d", "Đ": "D", "œ": "oe"})


def norm(s):
    s = unicodedata.normalize("NFKD", html.unescape(str(s)).translate(TRANS)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s.replace("'", "").replace("’", "")).split()


def team_of(name, shorts):
    n = " ".join(norm(name))
    for t in shorts:
        if n == t.lower() or n in TEAM_ALIASES.get(t, []):
            return t
    for t in shorts:  # "AFC Bournemouth predicted lineup" and the like
        if any(re.search(rf"\b{re.escape(a)}\b", n) for a in TEAM_ALIASES.get(t, [])):
            return t
    return None


# ---------- fetching ----------

def allowed(url):
    host = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    if host not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        code, text = _get(host + "/robots.txt")
        rp.parse(text.splitlines() if code == 200 else [])
        _robots[host] = (rp, code == 200, text if code == 200 else "")
    rp, ok, _ = _robots[host]
    return rp.can_fetch(UA, url) if ok else True


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        code, text = e.code, ""
    except Exception as e:
        code, text = -1, ""
        LOG.append(f"failed {url}: {e.__class__.__name__}")
    time.sleep(1)
    return code, text


def page(url, raw_name=None):
    if RAW is not None:
        f = RAW / f"{raw_name}.html" if raw_name else None
        return f.read_text() if f and f.exists() else ""
    if not allowed(url):
        LOG.append(f"robots.txt says no: {url}")
        return ""
    code, text = _get(url)
    if code != 200:
        LOG.append(f"{code}: {url}")
    return text


def links(text, base, pat):
    out = []
    for h in re.findall(r'(?:href="|<loc>)([^"<]+)', text):
        u = urljoin(base, h.replace("&amp;", "&"))
        if re.search(pat, u, re.I) and u not in out:
            out.append(u)
    return out


# ---------- the sources: each returns {team: {"opp": team or None, "gw": int or None, "xi": [refs], "xmin": {ref: m}}} ----------
# a ref is ("code", n) (photo id = FPL code), ("id", n) (FPL element id) or ("name", text)

def src_ffscout(ctx):
    t = page("https://www.fantasyfootballscout.co.uk/team-news", "ffscout_teamnews")
    out = {}
    for it in re.split(r'<li class="team-news-item" data-team-code="', t)[1:]:
        team = it[:3].upper()
        m = re.search(r"scout-picks-pitch(.*?)</div>", it, re.S)
        codes = re.findall(r"players/110x140/(\d+)\.png", m.group(1)) if m else []
        nm = re.search(r"Next Match:</strong>\s*([^<(]+)\(([HA])\)", it)
        if len(codes) >= 10:
            out[team] = {"opp": team_of(nm.group(1), ctx["shorts"]) if nm else None, "home": (nm.group(2) == "H") if nm else None,
                         "xi": [("code", int(c)) for c in codes[:11]]}
    return out


def src_rotowire(ctx):
    t = page("https://www.rotowire.com/soccer/lineups.php?league=EPL", "rotowire_epl")
    out = {}
    for blk in re.split(r'class="lineup is-soccer"', t)[1:]:
        ab = re.findall(r'lineup__mteam is-(home|visit)">\s*([^<]+?)\s*<', blk)
        if len(ab) < 2:
            continue
        teams = {side: team_of(n, ctx["shorts"]) for side, n in ab[:2]}
        for side in ("home", "visit"):
            m = re.search(rf'<ul class="lineup__list is-{side}">(.*?)</ul>', blk, re.S)
            if not m or not teams[side]:
                continue
            body = m.group(1)
            status = re.search(r"<h2>[^<]*(Confirmed|Predicted|Expected)[^<]*</h2>", body)
            if status and status.group(1) == "Confirmed":
                continue  # a match being played or played: not the next one
            body = body.split("lineup__title")[0]  # the injuries list comes after it
            names = re.findall(r'<a title="([^"]+)" href="/soccer/player/', body)
            if len(names) >= 10 and teams[side] not in out:  # the first predicted match of each club is its next one
                other = teams["visit" if side == "home" else "home"]
                out[teams[side]] = {"opp": other, "home": side == "home", "xi": [("name", n) for n in names[:11]]}
    return out


def src_copilot(ctx):
    t = page("https://fplcopilot.com/blog/premier-league-predicted-lineups", "copilot")
    out = {}
    for team, gw, opp, xi in re.findall(r"([A-Z][\w .&'’-]+?)'s predicted lineup for Gameweek (\d+) vs ([^,]+), in a [\d-]+: (.+?)\. More on", html.unescape(t)):
        tm = team_of(team, ctx["shorts"])
        names = [n.strip() for n in re.split(r"[;,]", xi) if n.strip()]
        if tm and len(names) >= 10 and tm not in out:
            out[tm] = {"opp": team_of(opp, ctx["shorts"]), "gw": int(gw), "xi": [("name", n) for n in names[:11]]}
    return out


def src_fplteam(ctx):
    t = page("https://fpl.team/lineups/", "fplteam_lineups")
    out = {}
    for blk in t.split('class="club-header"')[1:]:
        club = re.search(r"/>\s*([^<]+?)\s*</div>", blk)
        fx = re.search(r'class="fixture-header">\s*<img[^>]*/>\s*([^<(]+?)\s*\(([HA])\)', blk)
        team = team_of(club.group(1), ctx["shorts"]) if club else None
        rows = re.findall(r'<a href="/players/(\d+)/"><img alt="[^"]*" src="[^"]*/kits/[^"]*" /></a></td>\s*'
                          r'<td class="name-row">[^<]*</td>\s*<td class="text-center xmins-row[^"]*">([\d.]+)</td>', blk)
        if team and len(rows) >= 10 and team not in out:
            out[team] = {"opp": team_of(fx.group(1), ctx["shorts"]) if fx else None, "home": (fx.group(2) == "H") if fx else None,
                         "xi": [("id", int(i)) for i, _ in rows[:11]], "xmin": {f"id:{i}": float(m) for i, m in rows}}
    return out


def src_ffhub(ctx):
    t = page("https://www.fantasyfootballhub.co.uk/premier-league-predicted-lineups", "ffhub")
    t = t.replace('\\"', '"')
    out = {}
    for m in re.finditer(r'"teamShortName":"(\w+)","gameweek":(\d+),"source":"(\w+)".*?"players":\[(.*?)\]\}', t):
        team, gw, src, body = m.group(1).upper(), int(m.group(2)), m.group(3), m.group(4)
        ids = [int(i) for i, st in re.findall(r'"fplId":(\d+)[^{}]*?"isStarter":(true)', body)]
        if len(ids) >= 10 and (team not in out or gw == ctx["gw"]):
            out[team] = {"opp": None, "gw": gw, "xi": [("id", i) for i in ids[:11]]}
    return out


def src_sportsmole(ctx):
    t = page("https://www.sportsmole.co.uk/football/premier-league/", "sportsmole_list")
    urls = links(t, "https://www.sportsmole.co.uk/", r"/preview/.*-vs-.*prediction-team-news-lineups")
    out = {}
    for k, u in enumerate(urls[:40]):
        slug = re.search(r"/preview/([^/]+)-prediction-team-news-lineups", u)
        if not slug:
            continue
        h, _, a = slug.group(1).replace("-", " ").partition(" vs ")
        th, ta = team_of(h, ctx["shorts"]), team_of(a, ctx["shorts"])
        if not th or not ta or {th, ta} != {th, ctx["opp"].get(th)} or ctx["opp"].get(th) != ta:
            continue  # not a Premier League match of the next gameweek
        p = page(u, f"sportsmole_{k}")
        txt = html.unescape(re.sub(r"<[^>]+>", "\n", p))
        for team, xi in re.findall(r"([A-Z][\w .&'-]+?) possible starting lineup:\s*\n+\s*([^\n]+)", txt):
            tm = team_of(team, ctx["shorts"])
            names = [n.strip() for n in re.split(r"[;,]", xi) if n.strip()]
            if tm in (th, ta) and len(names) >= 10:
                out[tm] = {"opp": ta if tm == th else th, "xi": [("name", n) for n in names[:11]]}
    return out


def src_fotmob(ctx):
    """FotMob's public match pages (HTML) carry a predicted line-up (lineupType "predicted") before the teams are out."""
    t = page("https://www.fotmob.com/leagues/47/fixtures/premier-league", "fotmob_fixtures")
    urls = list(dict.fromkeys(re.findall(r'(/matches/[^"\\#]{5,90})', t)))
    out = {}
    done = set()
    for k, u in enumerate(urls):
        slug = re.search(r"/matches/([^/]+)-vs-([^/]+)/", u + "/")
        if not slug:
            continue
        th, ta = team_of(slug.group(1).replace("-", " "), ctx["shorts"]), team_of(slug.group(2).replace("-", " "), ctx["shorts"])
        if not th or not ta or ctx["opp"].get(th) != ta or not ctx["home"].get(th) or (th, ta) in done:
            continue
        done.add((th, ta))
        p = page("https://www.fotmob.com" + u, f"fotmob_match{k}")
        i = p.find('"lineup":{"matchId"')
        if i < 0:
            continue
        try:
            lu, _ = json.JSONDecoder().raw_decode(p[i + 9:])
        except ValueError:
            continue
        for side, tm, other in (("homeTeam", th, ta), ("awayTeam", ta, th)):
            st = (lu.get(side) or {}).get("starters") or []
            if len(st) >= 10:
                out[tm] = {"opp": other, "kind": lu.get("lineupType"), "xi": [("name", x.get("name", "")) for x in st[:11]]}
    return out


SOURCES = {"ffscout": src_ffscout, "rotowire": src_rotowire, "copilot": src_copilot, "fplteam": src_fplteam,
           "ffhub": src_ffhub, "sportsmole": src_sportsmole, "fotmob": src_fotmob}


# ---------- matching to FPL players ----------

def build_index(boot):
    teams = {t["id"]: t["short_name"] for t in boot["teams"]}
    by_team = {}
    for e in boot["elements"]:
        tm = teams.get(e["team"])
        keys = set()
        web, first, second = norm(e["web_name"]), norm(e["first_name"]), norm(e["second_name"])
        keys.add(" ".join(web))
        keys.add(" ".join(first + second))
        keys.add(" ".join(second))
        if web:
            keys.add(web[-1])
            keys.add(web[0])
            keys.add(" ".join(w for w in web if len(w) > 1))  # "A.Becker" -> "becker"
        if second:
            keys.add(second[-1])
            keys.add(second[0])
        if first:
            keys.add(first[0])  # one-name players (Rayan, Murillo, Joelinton)
            keys.add(" ".join([first[0]] + second[-1:]))
            keys.add(first[-1] + " " + second[-1] if second else first[-1])
        by_team.setdefault(tm, []).append((e, {k for k in keys if k}))
    return by_team


def match(ref, team, ctx):
    kind, val = ref
    if kind == "code":
        e = ctx["by_code"].get(val)
        return e["id"] if e else None
    if kind == "id":
        return val if val in ctx["by_id"] else None
    q = norm(val)
    cands = ctx["index"].get(team, [])
    exact = [e for e, _ in cands if norm(e["web_name"]) == q]
    if len(exact) == 1:
        return exact[0]["id"]
    tries = [" ".join(q), " ".join(w for w in q if len(w) > 1), q[-1] if q else "", " ".join(q[1:]) if len(q) > 1 else ""]
    for key in tries:
        if not key:
            continue
        hit = [e for e, ks in cands if key in ks]
        if len(hit) == 1:
            return hit[0]["id"]
    return None


def main():
    global RAW
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--raw" in sys.argv:
        RAW = Path(sys.argv[sys.argv.index("--raw") + 1])
        args = [a for a in args if a != str(RAW)]
    cache = Path(args[0]) if args else ROOT / "fpl_data" / "api_cache"
    boot = json.loads((cache / "bootstrap-static.json").read_text())
    fixtures = json.loads((cache / "fixtures.json").read_text()) if (cache / "fixtures.json").exists() else json.loads(_get("https://fantasy.premierleague.com/api/fixtures/")[1])
    nxt = next((ev for ev in boot["events"] if ev.get("is_next")), None) or next(ev for ev in boot["events"] if not ev.get("finished"))
    gw = int(nxt["id"])
    tshort = {t["id"]: t["short_name"] for t in boot["teams"]}
    opp, home = {}, {}
    for f in fixtures:
        if f.get("event") == gw:
            h, a = tshort[f["team_h"]], tshort[f["team_a"]]
            opp.setdefault(h, a)
            opp.setdefault(a, h)
            home.setdefault(h, True)
            home.setdefault(a, False)
    ctx = {"gw": gw, "shorts": sorted(tshort.values()), "opp": opp, "home": home, "index": build_index(boot),
           "by_code": {e["code"]: e for e in boot["elements"]}, "by_id": {e["id"]: e for e in boot["elements"]}}
    season = boot["events"][0]["deadline_time"][:4]
    season = f"{season}-{int(season[2:]) + 1:02d}"
    outdir = ROOT / "archive" / "lineups" / season / f"gw{gw}"
    outdir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    starts, cover = {}, {}
    for name, fn in SOURCES.items():
        try:
            got = fn(ctx)
        except Exception as e:
            LOG.append(f"{name}: failed ({e.__class__.__name__}: {e})")
            continue
        teams, skipped, unmatched = {}, [], []
        for team, d in got.items():
            if team not in opp:
                continue
            if (d.get("gw") and d["gw"] != gw) or (d.get("opp") and d["opp"] != opp[team]):
                skipped.append(team)
                continue
            ids = []
            for ref in d["xi"]:
                pid = match(ref, team, ctx)
                (ids.append(pid) if pid else unmatched.append(f"{team}:{ref[1]}"))
            xm = {}
            for k, v in (d.get("xmin") or {}).items():
                pid = match(("id", int(k.split(":")[1])), team, ctx)
                if pid:
                    xm[str(pid)] = v
            teams[team] = {"xi": ids, **({"xmin": xm} if xm else {})}
            for pid in ids:
                starts.setdefault(pid, []).append(name)
            cover.setdefault(team, []).append(name)
        (outdir / f"{name}.json").write_text(json.dumps({"fetched": now, "gw": gw, "teams": teams, "skipped": skipped, "unmatched": unmatched}, ensure_ascii=False))
        LOG.append(f"{name}: {len(teams)} teams for GW{gw}" + (f", skipped (another match) {','.join(skipped)}" if skipped else "")
                   + (f", unmatched {len(unmatched)}: {', '.join(unmatched[:8])}" if unmatched else ""))
    cons = {}
    for e in boot["elements"]:
        tm = tshort[e["team"]]
        n = len(cover.get(tm, []))
        if n and (e["id"] in starts):
            cons[str(e["id"])] = {"name": e["web_name"], "team": tm, "starts": len(starts[e["id"]]), "of": n, "by": starts[e["id"]]}
    (outdir / "consensus.json").write_text(json.dumps({"fetched": now, "gw": gw, "cover": cover, "players": cons}, ensure_ascii=False))
    LOG.append(f"consensus: {len(cons)} players named, teams covered: " + ", ".join(f"{t} {len(s)}" for t, s in sorted(cover.items())))
    (ROOT / "archive" / "lineups" / "last_run.txt").write_text(now + "\n" + "\n".join(LOG) + "\n")
    print("\n".join(LOG))


if __name__ == "__main__":
    main()
