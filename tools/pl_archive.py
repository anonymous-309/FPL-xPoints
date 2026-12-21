"""Line-ups, substitutions, cards and goals (with the real Opta assist) of every finished Premier League match of the
current season, from the Premier League's own match centre data (the JSON behind premierleague.com, no sign-in).
Since late 2026 FotMob's data needs a token, so this takes over the per-match parts of tools/fotmob_archive.py and
tools/fotmob_goals.py. xGOT and touches in the box still come from FPL Core Insights, as before.

archive/pl/<season>.json.gz keeps what was read: {PL match id: {"mw", "kickoff", "home", "away", "lineups", "events"}}.
Each match is read once, when it is finished. Matches FotMob did not archive are then added to
archive/fotmob/<season>.json.gz and goals_<season>.json.gz in their format (key "pl<id>", "src": "pl"), so the model
reads them as before: each starter gets the FotMob-style position id of his place in the formation (pl_pos).
Usage: python tools/pl_archive.py [2026-27]"""
import gzip, json, re, sys, time, urllib.parse, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fpl_xpoints as F

API = "https://sdp-prem-prod.premier-league-prod.pulselive.com/api"
COMP = 8  # Premier League
ROOT = Path(__file__).resolve().parent.parent / "archive"
PL_ONLY = True  # only the Premier League site's matches in the FotMob-format archives (FotMob's are dropped)
HEAD = {"User-Agent": "Mozilla/5.0 (compatible; FPL-xPoints; +https://github.com/anonymous-309/FPL-xPoints)",
        "Accept": "application/json", "Origin": "https://www.premierleague.com", "Referer": "https://www.premierleague.com/"}


def get(path: str, params: dict | None = None):
    url = f"{API}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEAD), timeout=30) as r:
                return json.loads(r.read())
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 + attempt * 3)


def finished(season_id: str, mw: int) -> list:
    out, params = [], {"_limit": 20}
    while True:
        d = get(f"v1/competitions/{COMP}/seasons/{season_id}/matchweeks/{mw}/matches", params)
        out += [m for m in d.get("data") or [] if m.get("period") == "FullTime"]
        nxt = (d.get("pagination") or {}).get("_next")
        if not nxt:
            return out
        params = {"_limit": 20, "_next": nxt}


# FotMob numbers each line of a formation 1-9 from the team's right to its left (3 = defence, 6 = holding midfield,
# 7 = central midfield, 8 = attacking midfield, 10/11 = attack); the Premier League lists the same lines, right to left.
SLOTS = {1: [5], 2: [4, 6], 3: [3, 5, 7], 4: [2, 4, 6, 8], 5: [1, 3, 5, 7, 9]}


def pl_pos(rows: list) -> dict:
    """Player id -> FotMob-style position id from the formation rows (goalkeeper first, attack last)."""
    out = {}
    if not rows:
        return out
    for i in rows[0]:
        out[str(i)] = 11
    lines = rows[1:]
    if not lines:
        return out
    back, front, mids = lines[0], lines[-1] if len(lines) > 1 else [], lines[1:-1]
    three_back = len(back) == 3
    for k, i in enumerate(back):
        if len(back) == 5:  # wing-backs on the ends of a back five
            out[str(i)] = [51, 33, 35, 37, 59][k]
        else:
            out[str(i)] = 30 + SLOTS.get(len(back), [5] * len(back))[k]
    digits = {1: [7], 2: [6, 8], 3: [6, 7, 8]}.get(len(mids), [6] + [7] * (len(mids) - 2) + [8])
    for line, d in zip(mids, digits):
        slots = SLOTS.get(len(line), [5] * len(line))
        for k, i in enumerate(line):
            if d == 6 and three_back and len(line) >= 4 and k in (0, len(line) - 1):
                out[str(i)] = 62 if k == 0 else 68  # wing-backs of a back three
            else:
                out[str(i)] = d * 10 + slots[k]
    for k, i in enumerate(front):
        out[str(i)] = 100 + (15 if len(front) == 1 else SLOTS.get(len(front), [5] * len(front))[k])
    return out


def _name(p: dict) -> str:
    return p.get("knownName") or " ".join(x for x in (p.get("firstName"), p.get("lastName")) if x)


def _clock(period: str, t) -> tuple[int, int]:
    """PL minutes run on through added time (a 47th-minute first-half event is 45+2)."""
    t = int(t or 0)
    if period == "FirstHalf" and t > 45:
        return 45, t - 45
    if period == "SecondHalf" and t > 90:
        return 90, t - 90
    return t, 0


FPL = "https://fantasy.premierleague.com/api"


def fpl_missed() -> dict:
    """Missed penalties by match from FPL (fixtures' penalties_missed): {(home club, away club): [[home 1/0, web name]]}."""
    boot = json.loads(F._get(f"{FPL}/bootstrap-static/"))
    team = {t["id"]: t["name"] for t in boot["teams"]}
    web = {e["id"]: e["web_name"] for e in boot["elements"]}
    out = {}
    for fx in json.loads(F._get(f"{FPL}/fixtures/")):
        if not fx.get("finished"):
            continue
        pm = next((st for st in fx.get("stats") or [] if st.get("identifier") == "penalties_missed"), None)
        rows = [[1 if side == "h" else 0, web.get(x["element"], "")] for side in ("h", "a") for x in (pm or {}).get(side) or [] for _ in range(int(x.get("value") or 1))]
        out[(F._club(team[fx["team_h"]]), F._club(team[fx["team_a"]]))] = rows
    return out


def _min(txt: str) -> tuple[int, int]:
    """Commentary clock "55'" or "45'+2'"."""
    parts = [int("".join(c for c in x if c.isdigit()) or 0) for x in str(txt or "").split("+")]
    return parts[0], parts[1] if len(parts) > 1 else 0


def commentary(mid: str, home_team_id: str) -> dict:
    """From the PL live commentary (English lines): players substituted "because of an injury"
    [[minute, added, home 1/0, PL id off, name off]] and missed or saved penalties [[minute, added, home 1/0, PL id]]."""
    out, params, lines = {"v": 2, "injured": [], "missed": []}, {"_limit": 100, "lang": "en"}, []
    for _ in range(12):
        d = get(f"v1/matches/{mid}/commentary", params)
        lines += d.get("data") or []
        nxt = (d.get("pagination") or {}).get("_next")
        if not nxt:
            break
        params = {"_limit": 100, "lang": "en", "_next": nxt}
    seen = set()
    for x in lines:
        txt = str(x.get("comment") or "")
        mn, add = _min(x.get("time"))
        home = 1 if str(x.get("team1")) == str(home_team_id) else 0
        if x.get("type") == "substitution" and txt.rstrip(".").endswith("because of an injury") and x.get("player2"):
            mo = re.search(r"replaces (.+?) because of an injury", txt)
            k = ("i", mn, add, x["player2"])
            if k not in seen:
                seen.add(k)
                out["injured"].append([mn, add, home, int(x["player2"]), mo.group(1) if mo else ""])
        elif (x.get("type") in ("penalty saved", "penalty missed") or txt.startswith("Penalty missed")) and x.get("player1"):
            k = ("p", mn, add, x["player1"])
            if k not in seen:
                seen.add(k)
                out["missed"].append([mn, add, home, int(x["player1"])])
    return out


def missed_from_commentary(mid: str, home_team_id: str) -> list:
    """Missed and saved penalties of a match from the PL live commentary: [[minute, added, home 1/0, PL player id]]."""
    out, seen, params = [], set(), {"_limit": 100, "lang": "en"}
    for _ in range(10):
        d = get(f"v1/matches/{mid}/commentary", params)
        for x in d.get("data") or []:
            txt = str(x.get("comment") or "")
            if x.get("type") in ("penalty saved", "penalty missed") or txt.startswith("Penalty missed"):
                mn, add = _min(x.get("time"))
                k = (mn, add, x.get("player1"))
                if x.get("player1") and k not in seen:
                    seen.add(k)
                    out.append([mn, add, 1 if str(x.get("team1")) == str(home_team_id) else 0, int(x["player1"])])
        nxt = (d.get("pagination") or {}).get("_next")
        if not nxt:
            break
        params = {"_limit": 100, "lang": "en", "_next": nxt}
    return out


def to_fotmob(m: dict) -> tuple[dict, dict]:
    """One kept PL match in the FotMob archive's format, and its goal list in goals_<season>'s format."""
    lu, ev = m["lineups"], m["events"]
    lineup, names, side_of = {}, {}, {}
    for side, key in (("home", "home_team"), ("away", "away_team")):
        t = lu.get(key) or {}
        players = t.get("players") or []
        for p in players:
            names[str(p["id"])] = _name(p)
            side_of[str(p["id"])] = side
        form = t.get("formation") or {}
        pos = pl_pos(form.get("lineup") or [])
        starters = [i for row in form.get("lineup") or [] for i in row]
        if not starters:
            starters = [str(p["id"]) for p in players if p.get("position") != "Substitute"]
        subs = form.get("subs") or [str(p["id"]) for p in players if p.get("position") == "Substitute"]
        came_on = {str(s.get("playerOnId")) for s in ((ev.get("homeTeam" if side == "home" else "awayTeam") or {}).get("subs") or [])}
        lineup[side] = {"starters": [[int(i), names.get(str(i), ""), pos.get(str(i))] for i in starters],
                        "subs": [[int(i), names.get(str(i), ""), 1 if str(i) in came_on else 0] for i in subs]}
    pens, subs, reds, goals = [], [], [], []
    for side, key in (("home", "homeTeam"), ("away", "awayTeam")):
        home = 1 if side == "home" else 0
        t = ev.get(key) or {}
        for s in t.get("subs") or []:
            mn, add = _clock(s.get("period"), s.get("time"))
            if s.get("playerOnId") and s.get("playerOffId"):
                subs.append([mn, add, home, int(s["playerOnId"]), int(s["playerOffId"])])
        for c in t.get("cards") or []:
            if c.get("type") in ("StraightRed", "SecondYellow", "Red") and c.get("playerId"):
                mn, add = _clock(c.get("period"), c.get("time"))
                reds.append([mn, add, home, int(c["playerId"])])
        for g in t.get("goals") or []:
            mn, add = _clock(g.get("period"), g.get("time"))
            pid, aid = g.get("playerId"), g.get("assistPlayerId")
            pen, og = 1 if g.get("goalType") == "Penalty" else 0, 1 if g.get("goalType") == "Own" else 0
            goals.append([mn, add, home, int(pid) if pid else None, names.get(str(pid)), int(aid) if aid else None,
                          names.get(str(aid)) if aid else None, pen, og])
            if pen and pid:
                pens.append([mn, add, home, int(pid), names.get(str(pid)), "scored"])
    for mn, add, home, pid, name in m.get("missed") or []:
        pens.append([mn, add, home, pid, names.get(str(pid)) or name, "missed" if mn is not None else "missed (minute not known)"])
    entry = {"round": int(m.get("mw") or 0), "home": m["home"], "away": m["away"], "homeId": None, "src": "pl",
             "players": [], "unavailable": {"home": [], "away": []}, "lineup": lineup,
             "ev": {"pens": pens, "subs": subs, "reds": reds}}
    return entry, {"home": m["home"], "away": m["away"], "src": "pl", "goals": goals}


def _load(path: Path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes())) if path.exists() else {}


def _save(path: Path, d: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode()))


# Per-match player stats (Opta, as FPL Core Insights republishes them): one request per player who played.
STAT_COLS = ["code", "minutes_played", "xgot", "penalties_scored", "penalties_missed", "total_shots", "touches_opposition_box",
             "chances_created", "shots_on_target", "xg", "xa"]
STAT_BUDGET = float(__import__("os").environ.get("PL_STATS_MINUTES", "15")) * 60  # stop reading after this long; the rest next run


def _stat_row(code: int, st: dict) -> list:
    f = lambda k: float(st.get(k) or 0)
    return [code, int(f("minsPlayed")), round(f("expectedGoalsOnTarget"), 4), int(f("attPenGoal")),
            int(f("attPenMiss") + f("attPenPost") + f("attPenTarget")), int(f("totalScoringAtt")), int(f("touchesInOppBox")),
            int(f("totalAttAssist")), int(f("ontargetScoringAtt")), round(f("expectedGoals"), 4), round(f("expectedAssists"), 4)]


def player_stats(season: str, store: dict) -> None:
    """archive/pl/stats_<season>.json.gz = {"cols": STAT_COLS, "matches": {PL match id: {"gw": FPL gameweek, "rows": [...]}},
    "complete": [FPL gameweeks whose finished matches are all read]}. FPL code from FPL's opta_code ("p" + PL id)."""
    path = ROOT / "pl" / f"stats_{season}.json.gz"
    keep = _load(path) or {"cols": STAT_COLS, "matches": {}}
    if keep.get("cols") != STAT_COLS:  # kept with other columns: keep only today's, by name
        idx = [keep["cols"].index(c) for c in STAT_COLS]
        for m in keep["matches"].values():
            m["rows"] = [[r[i] for i in idx] for r in m["rows"]]
        keep["cols"] = STAT_COLS
    boot = json.loads(F._get(f"{FPL}/bootstrap-static/"))
    code = {str(e.get("opta_code") or "").lstrip("p"): e["code"] for e in boot["elements"]}
    team = {t["id"]: t["name"] for t in boot["teams"]}
    gw_of, done_fx = {}, {}
    for fx in json.loads(F._get(f"{FPL}/fixtures/")):
        if fx.get("event"):
            pair = (F._club(team[fx["team_h"]]), F._club(team[fx["team_a"]]))
            gw_of[pair] = fx["event"]
            done_fx.setdefault(fx["event"], []).append((pair, bool(fx.get("finished"))))
    t0, n_new, n_req = time.time(), 0, 0
    for mid, m in sorted(store.items(), key=lambda kv: str(kv[1].get("kickoff"))):
        if mid in keep["matches"]:
            continue
        if time.time() - t0 > STAT_BUDGET:
            print(f"PL player stats: time budget used, the rest next run")
            break
        played = set()
        for side, key in (("home_team", "homeTeam"), ("away_team", "awayTeam")):
            form = (m["lineups"].get(side) or {}).get("formation") or {}
            played |= {str(i) for row in form.get("lineup") or [] for i in row}
            played |= {str(s.get("playerOnId")) for s in (m["events"].get(key) or {}).get("subs") or []}
        rows, ok = [], True
        played.discard("None")
        played.discard("")
        for pid in sorted(played):
            try:
                st = (get(f"v1/matches/{mid}/players/{pid}/stats") or {}).get("stats") or {}
            except Exception as e:
                print(f"PL stats {mid}/{pid} not read ({e})")
                ok = False
                break
            n_req += 1
            if pid in code and st:
                rows.append(_stat_row(code[pid], st))
            time.sleep(0.25)
        if not ok:
            continue
        keep["matches"][mid] = {"gw": gw_of.get((F._club(m["home"]), F._club(m["away"]))), "rows": rows}
        n_new += 1
    have = {(F._club(store[k]["home"]), F._club(store[k]["away"])) for k in keep["matches"] if k in store}
    keep["complete"] = sorted(gw for gw, fxs in done_fx.items() if fxs and all(f for _, f in fxs) and all(p in have for p, _ in fxs))
    keep["cols"] = STAT_COLS
    _save(path, keep)
    print(f"PL player stats {season}: {len(keep['matches'])} matches ({n_new} new, {n_req} requests); complete gameweeks {keep['complete']}")


def to_formats(season: str, store: dict, injuries: bool = True) -> None:
    """The kept PL matches into the FotMob-format archives the model reads (archive/fotmob/<season>.json.gz and
    goals_<season>.json.gz) and, this season, injury_subs.json."""
    # hand matches FotMob could not read to the FotMob-format archives the model reads
    fm_path, g_path = ROOT / "fotmob" / f"{season}.json.gz", ROOT / "fotmob" / f"goals_{season}.json.gz"
    fm, gl = _load(fm_path), _load(g_path)
    if PL_ONLY:  # Dec 2026: the Premier League site is the only source of line-ups, events and goals
        fm = {k: v for k, v in fm.items() if k.startswith("pl")}
        gl = {k: v for k, v in gl.items() if k.startswith("pl")}
    have = {(F._club(v.get("home")), F._club(v.get("away"))) for k, v in fm.items() if not k.startswith("pl")}
    have_g = {(F._club(v.get("home")), F._club(v.get("away"))) for k, v in gl.items() if not k.startswith("pl")}
    for d, h in ((fm, have), (gl, have_g)):  # FotMob read the match after all: keep one copy
        for k in [k for k, v in d.items() if k.startswith("pl") and (F._club(v.get("home")), F._club(v.get("away"))) in h]:
            del d[k]
    added, replaced = 0, 0
    fm_key = {(F._club(v.get("home")), F._club(v.get("away"))): k for k, v in fm.items() if not k.startswith("pl")}
    for mid, m in store.items():
        pair = (F._club(m["home"]), F._club(m["away"]))
        entry, goals = to_fotmob(m)
        if pair not in have:
            fm[f"pl{mid}"] = entry
            added += 1
        else:  # FotMob's match: the line-up (places) and events from the Premier League site, FotMob's stats kept
            k = fm_key[pair]
            fm[k]["lineup"], fm[k]["ev"], fm[k]["lineupSrc"] = entry["lineup"], entry["ev"], "pl"
            replaced += 1
        if pair not in have_g:
            gl[f"pl{mid}"] = goals
    # in-match injuries, starters' places, reds and substitutions for injury_subs.json (FotMob's format, key "pl<id>")
    inj_path = ROOT.parent / "injury_subs.json"
    if not injuries:  # past seasons: injury_subs.json is this season's
        _save(fm_path, fm)
        _save(g_path, gl)
        print(f"PL -> FotMob-format archive {season}: {added} matches from the PL site, {len(fm)} in all")
        return
    inj = json.loads(inj_path.read_text(encoding="utf-8")) if inj_path.exists() else {}
    if PL_ONLY:
        inj = {k: v for k, v in inj.items() if k.startswith("pl")}
    have_i = {(F._club(v.get("home")), F._club(v.get("away"))) for k, v in inj.items() if not k.startswith("pl")}
    for k in [k for k, v in inj.items() if k.startswith("pl") and (F._club(v.get("home")), F._club(v.get("away"))) in have_i]:
        del inj[k]
    for mid, m in store.items():
        if (F._club(m["home"]), F._club(m["away"])) in have_i or "comm" not in m:
            continue
        entry, _ = to_fotmob(m)
        lu = entry["lineup"]
        xs = {}
        for key in ("home_team", "away_team"):
            for row in ((m["lineups"].get(key) or {}).get("formation") or {}).get("lineup") or []:
                for k, i in enumerate(row):
                    xs[int(i)] = round((k + 0.5) / len(row), 3)
        names = {p[0]: p[1] for sd in ("home", "away") for p in lu[sd]["starters"] + lu[sd]["subs"]}
        tm = lambda mn, add: mn + add
        inj[f"pl{mid}"] = {
            "round": int(m.get("mw") or 0), "home": m["home"], "away": m["away"], "src": "pl",
            "injured": [{"name": names.get(pid) or nm, "home": bool(h), "time": tm(mn, add)} for mn, add, h, pid, nm in m["comm"]["injured"]],
            "starters": {sd: [[p[1], p[2], xs.get(p[0], 0.5)] for p in lu[sd]["starters"]] for sd in ("home", "away")},
            "reds": [{"name": names.get(pid), "home": bool(h), "time": tm(mn, add)} for mn, add, h, pid in entry["ev"]["reds"]],
            "subs": [{"in": names.get(a), "out": names.get(b), "home": bool(h), "time": tm(mn, add)} for mn, add, h, a, b in entry["ev"]["subs"]],
            "bcc": {"home": [], "away": []}}
    inj_path.write_text(json.dumps(inj, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"PL -> injury_subs.json: {sum(k.startswith('pl') for k in inj)} matches from the PL site, "
          f"{sum(len(v['injured']) for k, v in inj.items() if k.startswith('pl'))} injury substitutions")
    _save(fm_path, fm)
    _save(g_path, gl)
    print(f"PL -> FotMob-format archive {season}: {added} matches from the PL site, {replaced} FotMob matches given its line-ups and events, {len(fm)} in all")


def run(season: str) -> None:
    sid = season.split("-")[0]
    path = ROOT / "pl" / f"{season}.json.gz"
    store = _load(path)
    new = 0
    for mw in range(1, 39):
        try:
            ms = finished(sid, mw)
        except Exception as e:
            print(f"PL {season} matchweek {mw}: not read ({e})")
            continue
        for m in ms:
            mid = str(m["matchId"])
            if mid in store:
                continue
            try:
                lineups, events = get(f"v3/matches/{mid}/lineups"), get(f"v1/matches/{mid}/events")
            except Exception as e:
                print(f"PL match {mid}: not read ({e})")
                continue
            store[mid] = {"mw": mw, "kickoff": m.get("kickoff"), "home": (m.get("homeTeam") or {}).get("name"),
                          "away": (m.get("awayTeam") or {}).get("name"), "lineups": lineups, "events": events}
            new += 1
            time.sleep(0.5)
    for mid, m in store.items():  # in-match injuries (and missed penalties): the commentary, read once per match
        if (m.get("comm") or {}).get("v") == 2:  # v1 skipped English lines with accented names (Le Fée)
            continue
        try:
            m["comm"] = commentary(mid, str((m["lineups"].get("home_team") or {}).get("teamId") or ""))
            new += 1
            time.sleep(0.5)
        except Exception as e:
            print(f"PL commentary {mid} not read ({e})")
    try:  # missed penalties: FPL says which matches had one, the commentary when and by whom (read only for those)
        fm_missed = fpl_missed()
    except Exception as e:
        fm_missed = None
        print(f"FPL missed penalties not read ({e})")
    for mid, m in store.items() if fm_missed is not None else []:
        want = fm_missed.get((F._club(m["home"]), F._club(m["away"])))
        if want is None or len(m.get("missed") or []) == len(want) and "missed" in m:
            continue
        got = []
        if want:
            try:
                hid = str(((m["lineups"].get("home_team") or {}).get("teamId")) or "")
                cm = m.get("comm") or commentary(mid, hid)
                got = [[mn, add, h, pid, ""] for mn, add, h, pid in cm["missed"]]
            except Exception as e:
                print(f"PL commentary {mid} not read ({e})")
            # FPL counts more than the commentary gave: the taker by name, the minute not known
            plist = [p for k in ("home_team", "away_team") for p in (m["lineups"].get(k) or {}).get("players") or []]
            for h, wn in want[len(got):]:
                p = next((p for p in plist if F._plain(wn) and F._plain(wn).split()[-1] in F._plain(_name(p))), None)
                if p:
                    got.append([None, 0, h, int(p["id"]), _name(p)])
            time.sleep(0.5)
        m["missed"] = got
        new += 1
        if got:
            print(f"Missed penalty {m['home']} v {m['away']}: " + ", ".join(f"{x[4] or x[3]} {x[0]}'" for x in got))
    if new:
        _save(path, store)
    print(f"PL archive {season}: {len(store)} matches kept ({new} new)")
    to_formats(season, store)
    try:  # each club's last league line-up, for the likely XI on Team news (FotMob's team pages gave it before)
        last, seen = {}, {}
        for mid, m in sorted(store.items(), key=lambda kv: str(kv[1].get("kickoff"))):
            for side, key in (("home", "home_team"), ("away", "away_team")):
                t = m["lineups"].get(key) or {}
                form = t.get("formation") or {}
                rows = form.get("lineup") or []
                if not rows:
                    continue
                names = {str(p["id"]): _name(p) for p in t.get("players") or []}
                pos = pl_pos(rows)
                st = [{"name": names.get(str(i), ""), "pid": pos.get(str(i)), "x": round((k + 0.5) / len(row), 3), "y": round(0.1 + 0.8 * li / max(1, len(rows) - 1), 3)}
                      for li, row in enumerate(rows) for k, i in enumerate(row)]
                last[m[side]] = {"formation": form.get("formation"), "match": {"home": m["home"], "away": m["away"], "t": m.get("kickoff")}, "starters": st}
                for x in st:  # every place he started in this season, for the likely XI's fit (FotMob's squad positions are gone)
                    if x["name"] and x["pid"] is not None:
                        c = seen.setdefault(m[side], {}).setdefault(x["name"], {})
                        c[x["pid"]] = c.get(x["pid"], 0) + 1
        for club, lu in last.items():  # his places, most started first (FotMob's positionIds format)
            lu["roles"] = {nm: ",".join(str(k) for k, _ in sorted(c.items(), key=lambda kv: -kv[1])) for nm, c in seen.get(club, {}).items()}
        (ROOT / "pl" / "last_lineups.json").write_text(json.dumps(last, ensure_ascii=False))
    except Exception as e:
        print(f"Last line-ups not kept ({e})")
    try:
        player_stats(season, store)
    except Exception as e:
        print(f"PL player stats not read ({e})")


if __name__ == "__main__":
    for s in sys.argv[1:] or [F.CURRENT_SEASON]:
        run(s)
