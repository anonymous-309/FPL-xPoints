#!/usr/bin/env python3
"""FPL expected-points model.

    xPts = P(1+ min) + P(60+ min)
           + xMin/90 * (clean sheet + goals + assists + bonus - goals conceded + saves + penalty saves
                        + DEFCON - cards - penalty misses - own goals)

Goal/assist/bonus rates are Poisson GLMs on log-features: the player's long-run
xG/xA per 90, recent form, finishing, own team attack, opponent defence and
home/away. xMin is AI Minute (see ai_minute), scaled down by FPL's injury or
suspension flag.
Every feature uses only gameweeks before the one being predicted.

Usage:
    python fpl_xpoints.py download
    python fpl_xpoints.py backtest
    python fpl_xpoints.py predict --horizon 5
    python fpl_xpoints.py site --out _site

Requires: pandas, numpy, scipy, scikit-learn.
"""
from __future__ import annotations

import argparse
import os
import gzip
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import poisson
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import LogisticRegression, PoissonRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

HIST_SEASONS = ["2023-24", "2024-25", "2025-26"]
STAT_PAST_SEASONS = 2  # past seasons on the Statistics page (2025-26 and 2024-25)
CURRENT_SEASON = "2026-27"
RAW = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data"
API = "https://fantasy.premierleague.com/api"
CORE = "https://raw.githubusercontent.com/olbauday/FPL-Core-Insights/main/data"  # match stats incl. xGOT, from 2024-25
UA = {"User-Agent": "fpl-xpoints/1.0 (personal script)"}

POSITIONS = ["GK", "DEF", "MID", "FWD"]
GOAL_PTS = {"GK": 10, "DEF": 6, "MID": 5, "FWD": 4}
CS_PTS = {"GK": 4, "DEF": 4, "MID": 1, "FWD": 0}
DEFCON_THRESHOLD = {"DEF": 10, "MID": 12, "FWD": 12}
SUB_MINUTES = 25  # average minutes of an appearance under 60 (a sub on, or taken off early)
# (old) DefCon chance in m minutes = chance over a full 90 x (m / 90) ** DC_MIN_POWER: the threshold gets much harder with
# fewer minutes (2025-26, real DefCon by minutes played: 60-74 min about 1/5 of the 90-minute rate, 75-84 under 1/2)
DC_MIN_POWER = 5.5
# DefCon in m minutes: his chance over 90 is turned into an equal number of defensive actions over 90 (a negative
# binomial count with this spread, size r; smaller r = more spread), that number x m/90, then the chance of reaching
# the threshold with it. A player far above the threshold keeps more of it in fewer minutes than one near it.
DC_SIZE = 12.0  # spread of the DefCon count (negative binomial size; 0 = Poisson): sizes 3-20 tried on 2025-26 full-90 matches, 12 best; Poisson tried too: worse before the match (it leaves out how unsure his expected actions are)


def _nb_sf(thr: np.ndarray, mu: np.ndarray, r: float | None) -> np.ndarray:
    """Chance of thr or more actions when the expected number is mu."""
    from scipy.stats import nbinom
    mu = np.clip(np.asarray(mu, float), 1e-6, None)
    if r is None:
        return poisson.sf(np.asarray(thr) - 1, mu)
    return nbinom.sf(np.asarray(thr) - 1, r, r / (r + mu))


def defcon_actions90(p90: np.ndarray, thr: np.ndarray, r: float | None = None) -> np.ndarray:
    """The expected actions over 90 that give his DefCon chance over 90."""
    r = DC_SIZE if r is None else r
    r = None if not r else r
    grid = np.linspace(0.01, 60, 6000)
    out = np.zeros(len(p90))
    for t in np.unique(thr):
        k = thr == t
        sf = _nb_sf(np.full(len(grid), t), grid, r)
        out[k] = np.interp(np.clip(p90[k], sf[0], sf[-1]), sf, grid)
    return out


def defcon_at(p90: np.ndarray, thr: np.ndarray, minutes, r: float | None = None) -> np.ndarray:
    """DefCon chance in the given minutes, from his chance over 90."""
    p90, thr = np.asarray(p90, float), np.asarray(thr, float)
    mu = defcon_actions90(p90, thr, r) * np.clip(np.asarray(minutes, float), 0, 90) / 90
    rr = DC_SIZE if r is None else r
    rr = None if not rr else rr
    return np.where(np.asarray(minutes, float) > 0, _nb_sf(thr, mu, rr), 0.0) * (p90 > 0)
DEFCON_PTS = 2
PEN_SAVE_PTS = 5
PEN_MISS_PTS = -2
OWN_GOAL_PTS = -2

HL_LONG, HL_SHORT, HL_MIN_SHORT, HL_MIN_LONG, HL_TEAM = float(os.environ.get("FPL_HL_LONG", "24")), 4, 2, 8, float(os.environ.get("FPL_HL_TEAM", "24"))  # team ratings: half-life 24 over the latest 76 matches (Dec 2026; tested against 38/12, 38/19, 38/24: best on 2025-26, level on 2024-25)
K_PLAYER, K_SHORT, K_FINISH, K_TEAM, K_TEAM_GOALS, K_RED, K_PEN = 5.0, 2.0, 15.0, 4.0, 8.0, 40.0, 60.0
# team ratings' made-up matches at the league average (xG 4, real goals 8): 2/4, 4/4 and 8/16 tried (Dec 2026), each better on one of 2024-25 / 2025-26 and worse on the other
K_TEAM = float(os.environ.get("FPL_K_TEAM", K_TEAM))
K_TEAM_GOALS = float(os.environ.get("FPL_K_TEAM_GOALS", K_TEAM_GOALS))  # the same for real goals
# Midfielders are split in two by their recent touches in the opposition box per 90 for the average his goals and
# assists record is padded with: attacking (wingers, No. 10s, a midfielder playing up front) at MID_ATTACK_BOX or more,
# and the rest (holding, central, box-to-box). Each group has its own average. FPL_MID_SPLIT=0 turns it off (testing).
MID_ATTACK_BOX = float(os.environ.get("FPL_MID_BOX", "2.0"))  # 2.0, 2.5 and 3.0 tried on 2025-26: 2.0 slightly best
MID_SPLIT = os.environ.get("FPL_MID_SPLIT", "0") != "0"
# Defenders the same way: attacking (mostly full-backs and wing-backs) at DEF_ATTACK_BOX box touches per 90 or more.
DEF_ATTACK_BOX = float(os.environ.get("FPL_DEF_BOX", "2.0"))  # 1.0, 1.5 and 2.0 tried on 2025-26: 2.0 best for assists
DEF_SPLIT = os.environ.get("FPL_DEF_SPLIT", "0") != "0"
SPLIT_GROUPS = ["MIDA", "MIDD", "DEFA", "DEFD"]
# Shots and key passes per 90 (FPL Core, from 2024-25) as inputs to the goals and assists models, against his role's
# average and padded with K_SK average 90s; their weight halves every HL_SK gameweeks (goals and xG: every 12).
USE_SK = os.environ.get("FPL_SK", "1") != "0"
HL_SK = float(os.environ.get("FPL_SK_HL", "6"))
K_SK = 3.0
# The average his goals and assists record is padded with, from his own shot and key-pass volume: his role's xG per 90
# x (his shots per 90 / role's), and xA by key passes the same way (goals and assists scaled alike, so finishing is
# unchanged). Shots and key passes settle faster than xG, and one big chance does not move them.
USE_SK_PRIOR = os.environ.get("FPL_SK_PRIOR", "0") != "0"  # off: baselines from xG / xA and the position average only (2025-26: no worse)
# Players' records over their latest 76 matches, half-life 24 (Dec 2026; was 38 and 12). Dec 2026, the user's rule:
# every player's xG and xA are padded with 5 90s at his roles' average x his club's factor (team_pad), new to the
# league or not (was: xG 1, xA 5, a player new to the league up to 6). Owned 1%+ xPoints RMSE 2.8498 -> 2.8485
# (2024-25), 2.9050 -> 2.9060 (2025-26), this season's replays GW6-15 2.8910 -> 2.8908.
K_XGA = float(os.environ.get("FPL_K_XGA", "5"))  # average 90s his xA is padded with
K_NEW_FILL = float(os.environ.get("FPL_K_NEW_FILL", "0"))  # if above 0: a player with fewer 90s is padded up to this many
K_XG = float(os.environ.get("FPL_K_XG", "5"))  # average 90s his xG is padded with
# Rare events need long memory and strong pull to the role average (rare-tune, log loss on 2025-26):
# (half-life in matches, latest matches used, k). Red cards: a player's own record did not beat the role average.
RARE_MEMORY = {"yc": (1e9, 114, 20.0), "og": (1e9, 114, 200.0), "ps": (24, 76, 400.0)}
# Penalty attempts of league-average misses added to a taker's own record. On 2025-26 (92 penalties, rare-tune)
# every finite k scored worse than the league rate alone, so a taker's own record is effectively off for now;
# lower this once a few more seasons of counted penalties exist.
K_PEN_MISS = 1e6
DC_PRIOR_DEFAULT = 8.0  # defensive actions per 90 before any are counted
PROMOTED_ATT, PROMOTED_DEF = float(os.environ.get("FPL_PROMOTED_ATT", "0.70")), float(os.environ.get("FPL_PROMOTED_DEF", "1.30"))  # starting belief for newly promoted teams
# A newly promoted team starts from that belief alone: its Premier League record from before (seasons ago, another squad and
# manager) is dropped (Dec 2026)
PROMOTED_RESET = os.environ.get("FPL_PROMOTED_RESET", "1") != "0"
# ...and that belief counts as PROMOTED_K made-up matches at the start, one fewer after each real match (12 made-up and 0
# real, 18 and 1, ... 0 and 19; then real matches only). 0: the usual K_TEAM / K_TEAM_GOALS all season
PROMOTED_K = float(os.environ.get("FPL_PROMOTED_K", "19"))  # Dec 2026: 19, one dropped per real match (none left after 19), level with 12 per 2 on 2024-25, 2025-26 and GW1-15 of 2026-27, simpler
# "fade": the made-up matches fall by one per real match (above); "const": they stay at PROMOTED_K all season (the
# promotion season's record kept at the weight of a few matches, never decayed)
PROMOTED_K_MODE = os.environ.get("FPL_PROMOTED_K_MODE", "fade")
# ...but never below this many all season (the average promoted side's record keeps a small say: a promoted side
# conceding far fewer goals than its xG over a dozen matches is not taken at its word)
PROMOTED_K_MIN = float(os.environ.get("FPL_PROMOTED_K_MIN", "5"))
PROMOTED_K_STEP = float(os.environ.get("FPL_PROMOTED_K_STEP", "1"))
# "1": a promoted side's made-up matches sit in its record as its oldest matches, decayed like the real ones; the
# oldest is dropped every PROMOTED_K_STEP real matches, down to none (no PROMOTED_K_MIN)
PROMOTED_CHAIN = os.environ.get("FPL_PROMOTED_CHAIN", "1") != "0"  # on since Dec 2026 (as accurate as the floor of 5, simpler)
# "0": no made-up league-average matches for the other teams (their own record only)
ESTABLISHED_K = os.environ.get("FPL_ESTABLISHED_K", "1") != "0"
# "1": a promoted side also gets the other teams' league-average made-up matches (4 for xG, 8 for goals), on top of its own
PROMOTED_XG_ONLY = os.environ.get("FPL_PROMOTED_XG_ONLY", "1") != "0"  # a newly promoted side's ratings on xG alone (real goals too noisy on a few matches), its whole first season
PROMOTED_NOW: set = set()
TEAM_NP_XG = float(os.environ.get("FPL_TEAM_NP_XG", "0.5"))  # share of penalty xG taken out of the team ratings' xG (0 = xG, 1 = npxG, 0.5 = half xG, half npxG). Dec 2026: 0.5, with real goals 30% that is goals 30%, xG 35%, npxG 35%: a little better on 2025-26 and 2024-25
TEAM_NP_G = float(os.environ.get("FPL_TEAM_NP_G", "0"))  # the same for real goals (penalties back in through the league average); 1 was worse on 2024-25
PROMOTED_PLUS_K = os.environ.get("FPL_PROMOTED_PLUS_K", "0") != "0"  # real matches per made-up match taken away
# The starting belief: "fixed" (PROMOTED_ATT / PROMOTED_DEF for every promoted side) or "champ": half that, half the
# side's own Championship xG and xGA per match (archive/championship_xg.csv) scaled to the Premier League by the average
# drop of the sides promoted in 2024 and 2025 (xG x 0.425, xGA x 1.391; mixed half and half, which predicted their first
# season best when each was left out in turn)
PROMOTED_PRIOR = os.environ.get("FPL_PROMOTED_PRIOR", "fixed")
CHAMP_XG_FILE = Path(__file__).resolve().parent / "archive" / "championship_xg.csv"
CHAMP_ATT_F, CHAMP_DEF_F, CHAMP_MIX = 0.425, 1.391, 0.5


def promoted_belief(team: str, season: str) -> tuple[float, float]:
    """(attack, defence) starting belief of a newly promoted side, against the league average."""
    if PROMOTED_PRIOR == "champ":
        try:
            c = pd.read_csv(CHAMP_XG_FILE)
            row = c[(c["pl_season"] == season) & (c["team"].map(_club) == _club(team))]
            if len(row):
                r = row.iloc[0]
                att = CHAMP_ATT_F * float(r["xg"]) / float(r["matches"])
                dfn = CHAMP_DEF_F * float(r["xga"]) / float(r["matches"])
                return PROMOTED_ATT ** (1 - CHAMP_MIX) * att ** CHAMP_MIX, PROMOTED_DEF ** (1 - CHAMP_MIX) * dfn ** CHAMP_MIX
        except Exception as e:
            print(f"Championship xG not read ({e})")
    return PROMOTED_ATT, PROMOTED_DEF
# Team ratings adjusted for the opponents and venues faced: each match's xG and goals are divided by what the opponent
# (as rated before that match) and home or away would give an average side, so a run of hard fixtures does not make a
# side look weak. The number of passes (0: plain averages)
TEAM_ADJ = int(os.environ.get("FPL_TEAM_ADJ", "1"))
# League averages (the level every team is rated against): "all" matches since the data starts, "hl24" decayed by
# gameweek with that half-life, "w38" the latest 38 gameweeks only
LEAGUE_MODE = os.environ.get("FPL_LEAGUE_MODE", "all")
# ...used only for a newly promoted team until it has played this many matches of the season (about one against every
# side, half at home): then its plain record again. 0: every team, all the time
TEAM_ADJ_UNTIL = int(os.environ.get("FPL_TEAM_ADJ_UNTIL", "19"))
TEAM_ADJ_ALL = os.environ.get("FPL_TEAM_ADJ_ALL", "1") != "0"  # the same for every team (its first matches of each season), not only promoted ones
CONC_COEF: dict = {}
TEAM_STEPS: dict = {}  # team -> its rating's working at the latest row (see team_features)
FDR_STEPS: dict = {}  # the same working on the FDR page's shorter window (FDR_HISTORY matches, half-life FDR_HL)
FDR_HISTORY = int(os.environ.get("FPL_FDR_HISTORY", "38"))
FDR_HL = float(os.environ.get("FPL_FDR_HL", "12"))
TEAM_RESET: set = set()  # (team, season index) whose earlier record is dropped, set by team_features
LEAGUE_XG_FALLBACK = 1.35
EPS = 1e-3
TEAM_CARRY = float(os.environ.get("FPL_TEAM_CARRY", "1.0"))   # share of a team's record kept when a new season starts
# If above 0: a team's record is this season's matches plus its latest TEAM_PREV_MATCHES of the season before (not a
# fixed number of matches); older ones are dropped
TEAM_PREV_MATCHES = int(os.environ.get("FPL_TEAM_PREV_MATCHES", "0"))
TEAM_WINDOW = 0    # if above 0, use only this many latest matches, equally weighted
MAX_BAN_MATCHES = 4
HIST_PEN_SHARE = {1: 0.85, 2: 0.12, 3: 0.03}  # share of team penalties by FPL order, used for past seasons
PEN_TAKE_ON_PITCH = 1.0  # the listed taker takes every penalty while he is on the pitch (being on it is already in xMin)
PEN_CONVERSION, PEN_XG = 0.79, 0.79  # a penalty is worth 0.79 xG (FotMob / Opta), so about 21% are missed or saved
PEN_SAVE_SHARE = 0.12  # share of penalties saved, used until penalties are counted
SET_PIECE_COLS = {"penalties_order": "pen_order", "direct_freekicks_order": "fk_order", "corners_and_indirect_freekicks_order": "corner_order"}
HL_FINISH, K_XGOT, K_FINISH_XG = float(os.environ.get("FPL_HL_FINISH", str(HL_LONG))), 8.0, float(os.environ.get("FPL_K_FINISH_XG", "5"))  # 31 Dec 2026 (user): padded with 5 xG (was 15, then 10); all-player RMSE 2024-25 best at 5 (1.8899), 2025-26 level (1.8836 vs 1.8835); Real assists log loss best at 5; finishing: same half-life as the rest (24 better than 12 on 2024-25 and 2025-26, Dec 2026), shrunk by xG volume
TEAM_HISTORY = int(os.environ.get("FPL_TEAM_HISTORY", "76"))  # the team ratings' latest matches
HISTORY_MATCHES = int(os.environ.get("FPL_HISTORY", "76"))  # every decayed record uses only each player's or team's latest 38 matches
PEN_XGOT_SCORED, PEN_XGOT_MISSED = 0.95, 0.3   # rough xGOT of a scored and a missed penalty (FotMob rates each one by where it went)
HL_ROLE, ROLE_MIN_90S = 6, 3.0  # playing role from recent matches, needs about 270 recent minutes
K_VENUE = 6.0  # home or away record of a team, shrunk toward its overall record
# goals, xG, xGOT weights, and how many average xG each player's record is padded with (smaller = closer to a plain average)
GOAL_MODES = {"learned": (None, None, None, None), "equal": (1 / 3, 1 / 3, 1 / 3, 15.0), "g50": (0.5, 0.25, 0.25, 15.0), "xg40": (0.3, 0.4, 0.3, 15.0),
              "g50_k5": (0.5, 0.25, 0.25, 5.0), "g50_k2": (0.5, 0.25, 0.25, 2.0), "equal_k5": (1 / 3, 1 / 3, 1 / 3, 5.0), "equal_k2": (1 / 3, 1 / 3, 1 / 3, 2.0),
              "xg_only": (0.0, 1.0, 0.0, 15.0), "goals_only": (1.0, 0.0, 0.0, 15.0), "goals_only_k5": (1.0, 0.0, 0.0, 5.0), "goals_only_k2": (1.0, 0.0, 0.0, 2.0),
              "g50_xg50": (0.5, 0.5, 0.0, 15.0), "g75": (0.75, 0.25, 0.0, 15.0)}
# The site's finishing (the "g50" input): goals against xG to GOAL_FIN_G, xG on target against xG to GOAL_FIN_O, each side
# padded with 15. Since 31 Dec 2026 (user): goals in full, no xGOT (1, 0); was 0.5 and 0.25. 2025-26 goal log loss
# 0.22955 -> 0.22959, 2024-25 0.23679 -> 0.23671; xPoints RMSE about level.
GOAL_FIN_G = float(os.environ.get("FPL_GOAL_FIN_G", "1.0"))
GOAL_FIN_O = float(os.environ.get("FPL_GOAL_FIN_O", "0.0"))
GOAL_MODES["g50"] = (GOAL_FIN_G, 1 - GOAL_FIN_G - GOAL_FIN_O, GOAL_FIN_O, K_FINISH_XG)
CS_MODES = {"learned": None, "goals": (1.0, False), "mix90": (0.9, False), "mix70": (0.7, False), "mix60": (0.6, False), "mix50": (0.5, False), "mix40": (0.4, False), "mix30": (0.3, False), "venue70": (0.7, True)}
PAST_GWS = 38  # played gameweeks shown on the Minutes page (the whole season so far)
MINUTE_WEIGHTS = np.array([float(x) for x in os.environ.get("FPL_MINUTE_WEIGHTS", ",".join(f"{0.7 ** i:.6f}" for i in range(12))).split(",")])  # newest to oldest: 0.7 to the power 0..11 over the last 12 counted matches (30 Dec 2026: beat 6-5-4-3-2-1 on 2025-26 minutes, 24.53 vs 24.88, and on 2026-27 GW7-17 owned 1%+ xPoints, 2.9435 vs 2.9445; earlier, 14 Dec: 6-5-4-3-2-1 beat 4-3-2-1 and 5-4-3-2-1)
# The Minutes accuracy figures leave out the first and last 5 gameweeks of the season (form not yet known; end-of-season rotation)
ACC_GWS = tuple(int(x) for x in os.environ.get("FPL_ACC_GWS", "6-33").split("-"))
BURN_IN_GWS = 6

NEEDED = ["name", "position", "team", "element", "fixture", "opponent_team", "was_home",
          "kickoff_time", "minutes", "total_points", "goals_scored", "assists", "bonus", "bps",
          "saves", "yellow_cards", "red_cards", "expected_goals", "expected_assists",
          "team_h_score", "team_a_score", "value"]
NUMERIC = ["element", "fixture", "minutes", "total_points", "goals_scored", "assists", "bonus",
           "bps", "saves", "yellow_cards", "red_cards", "expected_goals", "expected_assists",
           "team_h_score", "team_a_score", "value", "starts", "defensive_contribution", "xP", "penalties_saved", "penalties_missed", "own_goals", "pen_order", "fk_order", "corner_order", "core_xgot", "core_pen_scored", "core_pen_missed", "core_shots", "core_box", "core_kp", "core_sot", "goals_conceded", "clean_sheets", "selected", "managers", "sel_pct"]


# ---------------------------------------------------------------- data access
def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def download(data_dir: Path, seasons: list[str]) -> None:
    for s in seasons:
        out = data_dir / s / "gws"
        out.mkdir(parents=True, exist_ok=True)
        if (data_dir / s / "players_raw.csv").exists() and len(list(out.glob("gw*.csv"))) >= 38:
            print(f"{s}: already downloaded")
            continue
        (data_dir / s / "players_raw.csv").write_bytes(_get(f"{RAW}/{s}/players_raw.csv"))
        got = 0
        for gw in range(1, 39):
            try:
                (out / f"gw{gw}.csv").write_bytes(_get(f"{RAW}/{s}/gws/gw{gw}.csv"))
                got += 1
            except urllib.error.HTTPError as e:
                print(f"  {s} GW{gw}: HTTP {e.code}, skipped")
            time.sleep(0.05)
        print(f"{s}: {got} gameweek files")


def _core_season(season: str) -> str:
    start, end = season.split("-")
    return f"{start}-{start[:2]}{end}"


def download_core(data_dir: Path, seasons: list[str]) -> None:
    """Per-match player stats from FPL Core Insights (xGOT, penalties), past seasons only (it starts in 2024-25), read once."""
    for s in seasons:
        if s < "2024-25" or s >= CURRENT_SEASON:
            continue
        out = data_dir / s / "core"
        out.mkdir(parents=True, exist_ok=True)
        if (out / "players.csv").exists() and len(list(out.glob("pms_gw*.csv"))) >= 38:
            print(f"{s}: Core Insights already downloaded")
            continue
        cs = _core_season(s)
        old_layout = s == "2024-25"
        players = f"{CORE}/{cs}/players/players.csv" if old_layout else f"{CORE}/{cs}/players.csv"
        (out / "players.csv").write_bytes(_get(urllib.parse.quote(players, safe=":/")))
        got = 0
        for gw in range(1, 39):
            path = f"{CORE}/{cs}/playermatchstats/GW{gw}/playermatchstats.csv" if old_layout else f"{CORE}/{cs}/By Tournament/Premier League/GW{gw}/playermatchstats.csv"
            try:
                (out / f"pms_gw{gw}.csv").write_bytes(_get(urllib.parse.quote(path, safe=":/")))
                got += 1
            except urllib.error.HTTPError:
                pass
            time.sleep(0.03)
        print(f"{s}: Core Insights {got} gameweek files")


def load_pl_stats(season: str, complete_only: bool = True) -> tuple[pd.DataFrame, list]:
    """Per-match player stats read from the Premier League site (tools/pl_archive.py), in load_core's columns, and the
    gameweeks they fully cover. The same Opta numbers FPL Core Insights republishes."""
    path = Path(__file__).resolve().parent / "archive" / "pl" / f"stats_{season}.json.gz"
    if not path.exists():
        return pd.DataFrame(), []
    keep = json.loads(gzip.decompress(path.read_bytes()))
    rows = [[m["gw"]] + r for m in keep.get("matches", {}).values() if m.get("gw") for r in m["rows"]]
    complete = [int(g) for g in keep.get("complete") or []]
    if not rows or (complete_only and not complete):
        return pd.DataFrame(), []
    d = pd.DataFrame(rows, columns=["GW"] + keep["cols"])
    d = d[(d["GW"].isin(complete) if complete_only else True) & (d["minutes_played"] > 0)]
    g = d.groupby(["GW", "code"], as_index=False).agg(core_xgot=("xgot", "sum"), core_pen_scored=("penalties_scored", "sum"),
                                                     core_pen_missed=("penalties_missed", "sum"), core_shots=("total_shots", "sum"),
                                                     core_box=("touches_opposition_box", "sum"), core_kp=("chances_created", "sum"), core_sot=("shots_on_target", "sum"))
    return g.assign(season=season), complete


def load_core(data_dir: Path, season: str) -> pd.DataFrame:
    """Per-match player stats: this season's from the Premier League site only (every match read so far), past
    seasons' from Core Insights, with the Premier League site's taking over any gameweek it has fully read."""
    if season >= CURRENT_SEASON:
        pl, gws = load_pl_stats(season, complete_only=False)
        print(f"{season}: player match stats from the Premier League site ({len(pl)} player-gameweeks)")
        return pl
    core = _load_core_insights(data_dir, season)
    pl, gws = load_pl_stats(season)
    if pl.empty:
        return core
    print(f"{season}: player match stats from the Premier League site for GW {min(gws)}-{max(gws)} ({len(gws)} gameweeks), Core Insights for the rest")
    if core.empty:
        return pl
    out = pd.concat([core[~core["GW"].isin(gws)], pl], ignore_index=True)
    if "core_cbit" in core:  # the Premier League site has no defensive actions: Core Insights' kept for every gameweek
        k = core[["GW", "code", "core_cbit", "core_rec"]].assign(code=lambda x: pd.to_numeric(x["code"], errors="coerce"), GW=lambda x: x["GW"].astype(int))
        out = out.drop(columns=["core_cbit", "core_rec"], errors="ignore").assign(code=lambda x: pd.to_numeric(x["code"], errors="coerce"), GW=lambda x: x["GW"].astype(int))
        out = out.merge(k, on=["GW", "code"], how="left")
    return out


DC_FROM_CORE = os.environ.get("FPL_DC_FROM_CORE", "1") != "0"  # Dec 2026: DefCon for 2024-25 rebuilt from Core Insights


def _load_core_insights(data_dir: Path, season: str) -> pd.DataFrame:
    folder = data_dir / season / "core"
    if not (folder / "players.csv").exists():
        return pd.DataFrame()
    codes = _read_csv(folder / "players.csv")[["player_id", "player_code"]].drop_duplicates("player_id")
    frames = []
    for f in folder.glob("pms_gw*.csv"):
        d = _read_csv(f)
        if "xgot" not in d or d.empty:
            continue
        d["GW"] = int(re.findall(r"\d+", f.stem)[0])
        frames.append(d)
    if not frames:
        return pd.DataFrame()
    d = pd.concat(frames, ignore_index=True)
    for c in ["minutes_played", "xgot", "penalties_scored", "penalties_missed", "total_shots", "shots_on_target", "touches_opposition_box", "chances_created",
              "tackles", "clearances", "blocks", "interceptions", "recoveries"]:
        d[c] = pd.to_numeric(d.get(c), errors="coerce")
    d["cbit"] = d[["tackles", "clearances", "blocks", "interceptions"]].sum(axis=1, min_count=4)
    d = d[d["minutes_played"].fillna(0) > 0].merge(codes, on="player_id", how="inner")
    g = d.groupby(["GW", "player_code"], as_index=False).agg(core_xgot=("xgot", "sum"), core_pen_scored=("penalties_scored", "sum"),
                                                          core_pen_missed=("penalties_missed", "sum"), core_shots=("total_shots", "sum"),
                                                          core_box=("touches_opposition_box", "sum"), core_kp=("chances_created", "sum"), core_sot=("shots_on_target", "sum"),
                                                          core_cbit=("cbit", "sum"), core_rec=("recoveries", "sum"))
    return g.rename(columns={"player_code": "code"}).assign(season=season)


def add_core(df: pd.DataFrame, data_dir: Path, seasons: list[str]) -> pd.DataFrame:
    core = [load_core(data_dir, s) for s in seasons]
    core = [c for c in core if len(c)]
    df = df.copy()
    df["code"] = pd.to_numeric(df["code"], errors="coerce")
    if not core:
        for col in ["core_xgot", "core_pen_scored", "core_pen_missed", "core_shots", "core_box", "core_kp", "core_sot"]:
            df[col] = np.nan
        df["has_core"] = False
        return df
    c = pd.concat(core, ignore_index=True)
    c["code"] = pd.to_numeric(c["code"], errors="coerce")
    df = df.merge(c, on=["season", "GW", "code"], how="left")
    # a double gameweek is one Core Insights row per match but one per gameweek here: split by minutes
    mins = pd.to_numeric(df["minutes"], errors="coerce").fillna(0)
    share = mins / mins.groupby([df["season"], df["GW"], df["code"]]).transform("sum").replace(0, np.nan)
    for col in ["core_xgot", "core_pen_scored", "core_pen_missed", "core_shots", "core_box", "core_kp", "core_sot", "core_cbit", "core_rec"]:
        if col in df:
            df[col] = df[col] * share.fillna(0)
    df["has_core"] = df["core_xgot"].notna() & (mins > 0)
    # DefCon before FPL counted it (2024-25): rebuilt from Core Insights' tackles + clearances + blocks + interceptions,
    # + recoveries for midfielders and forwards (FPL's own rule). Checked on 2025-26: the DefCon hit agrees in 99.6% of matches
    if DC_FROM_CORE and "core_cbit" in df:
        dc = df["defensive_contribution"] if "defensive_contribution" in df else pd.Series(np.nan, index=df.index)
        dc = pd.to_numeric(dc, errors="coerce")
        pos = df["position"].astype(str).str.upper()
        rebuilt = (df["core_cbit"] + np.where(pos.isin(["MID", "FWD", "AM"]), df["core_rec"].fillna(0), 0)).round()
        fill = dc.isna() & df["core_cbit"].notna() & (mins > 0) & (df["season"] < "2025-26")
        df["defensive_contribution"] = dc.where(~fill, rebuilt)
        print(f"DefCon rebuilt from Core Insights for {int(fill.sum())} player-matches before 2025-26")
    return df


def _read_csv(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path, encoding="utf-8", low_memory=False)
    except UnicodeDecodeError:
        return pd.read_csv(path, encoding="latin-1", low_memory=False)


def load_season(data_dir: Path, season: str) -> pd.DataFrame:
    folder = data_dir / season / "gws"
    files = sorted(folder.glob("gw*.csv"), key=lambda p: int(re.findall(r"\d+", p.stem)[0]))
    if not files:
        raise FileNotFoundError(f"No gameweek files in {folder}. Run: python fpl_xpoints.py download")
    frames = [_read_csv(f).assign(GW=int(re.findall(r"\d+", f.stem)[0])) for f in files]
    df = pd.concat(frames, ignore_index=True)
    missing = [c for c in NEEDED if c not in df.columns]
    if missing:
        raise ValueError(f"{season}: missing columns {missing}")
    df["season"] = season
    df["element"] = pd.to_numeric(df["element"], errors="coerce")
    if "selected" in df:  # ownership: his teams that gameweek over all teams (every team has 15 players: the sum / 15)
        df["selected"] = pd.to_numeric(df["selected"], errors="coerce")
        teams = df.drop_duplicates(["GW", "element"]).groupby("GW")["selected"].sum() / 15
        df["managers"] = df["GW"].map(teams)
        df["sel_pct"] = df["selected"] / df["managers"]
    raw = data_dir / season / "players_raw.csv"
    if raw.exists():
        raw_df = _read_csv(raw)
        keep = ["id", "code"] + [c for c in SET_PIECE_COLS if c in raw_df]
        ids = raw_df[keep].rename(columns={"id": "element", **SET_PIECE_COLS})
        df = df.merge(ids, on="element", how="left")
    else:
        df["code"] = np.nan
    return df


def clean(df: pd.DataFrame, seasons_order: list[str]) -> pd.DataFrame:
    df = df.copy()
    for c in NUMERIC:
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
    df = df[df["position"].isin(POSITIONS)].copy()
    df["was_home"] = df["was_home"].astype(str).str.lower().isin(["true", "1"]).astype(int)
    df["kickoff_time"] = pd.to_datetime(df["kickoff_time"], utc=True, errors="coerce")
    names = df["name"].astype(str).str.lower().str.replace(r"[^a-z]", "", regex=True)
    has_code = df["code"].notna()
    df["pid"] = "n" + names
    df.loc[has_code, "pid"] = "c" + df.loc[has_code, "code"].astype("int64").astype(str)
    df["season_idx"] = df["season"].map({s: i for i, s in enumerate(seasons_order)})
    df["t"] = df["season_idx"] * 100 + df["GW"]
    if "future" not in df:
        df["future"] = False
    df["future"] = df["future"].fillna(False).astype(bool)
    return add_teams(df).sort_values(["pid", "t", "fixture"]).reset_index(drop=True)


def add_teams(df: pd.DataFrame) -> pd.DataFrame:
    """Takes the majority team per fixture side: historic team labels can be wrong after a transfer."""
    mode = lambda s: s.value_counts().index[0]
    side = df.groupby(["season", "fixture", "was_home"], sort=False)["team"].agg(mode).reset_index()
    home = side[side["was_home"] == 1].rename(columns={"team": "home_team"})[["season", "fixture", "home_team"]]
    away = side[side["was_home"] == 0].rename(columns={"team": "away_team"})[["season", "fixture", "away_team"]]
    df = df.merge(home, on=["season", "fixture"], how="left").merge(away, on=["season", "fixture"], how="left")
    h = df["was_home"] == 1
    df["team"] = np.where(h, df["home_team"], df["away_team"])
    df["opp"] = np.where(h, df["away_team"], df["home_team"])
    df["gf"] = np.where(h, df["team_h_score"], df["team_a_score"])
    df["ga"] = np.where(h, df["team_a_score"], df["team_h_score"])
    return df.dropna(subset=["team", "opp"]).drop(columns=["home_team", "away_team"])


# ---------------------------------------------------------------- features
def decayed_pre(keys: np.ndarray, x: np.ndarray, half_life: float, cap: int | None = None) -> np.ndarray:
    """Exponentially decayed sum of *earlier* rows of each key over the latest cap rows; the current row is excluded."""
    cap = cap or HISTORY_MATCHES
    d = 0.5 ** (1 / half_life)
    tail = d ** cap
    out = np.zeros(len(x))
    s, prev, hist = 0.0, object(), []
    for i, (k, v) in enumerate(zip(keys, x)):
        if k != prev:
            s, prev, hist = 0.0, k, []
        out[i] = s
        hist.append(v)
        s = s * d + v
        if len(hist) > cap:
            s -= hist[-cap - 1] * tail
    return out


# Players who changed club (experiment, Dec 2026): matches at another club than the one he plays for in the row being
# predicted count MOVER_W each (1 = as today) and their attacking numbers (goals, assists, npxG, xA, real assists) are
# moved by (new club's attack / old club's attack) ** MOVER_ATT (0 = as today), both clubs' attack ratios as known then.
# 31 Dec 2026: on at 1/3 (an old-club match counts as 30 minutes; 2024-25 and 2025-26 movers RMSE 2.4369 -> 2.4328, 2.9255 -> 2.9225, all players level or a hair better; 0.5 a little less, the attack ratio worse)
MOVER_W = float(os.environ.get("FPL_MOVER_W", "0.1111"))  # 31 Dec 2026 later (user): 10 minutes (1/9); was 30 (1/3)
MOVER_ATT = float(os.environ.get("FPL_MOVER_ATT", "0"))
MOVER_ATT_COLS = ("g", "a", "xg", "xa", "ra")


def decayed_pre_mover(keys, teams, att, X: np.ndarray, half_life: float, scale: np.ndarray, cap: int | None = None,
                      w: float | None = None, alpha: float | None = None) -> np.ndarray:
    """decayed_pre for several columns at once (X: rows x columns), earlier rows at another club than the row's own
    weighted MOVER_W and, for columns with scale True, moved by (att_row / att_then) ** MOVER_ATT."""
    cap = cap or HISTORY_MATCHES
    w = MOVER_W if w is None else w
    alpha = MOVER_ATT if alpha is None else alpha
    d = 0.5 ** (1 / half_life)
    tail = d ** cap
    n, k = X.shape
    out = np.zeros((n, k))
    att = np.where(np.isfinite(att) & (att > 0), att, 1.0)
    prev = object()
    for i in range(n):
        if keys[i] != prev:
            prev, A, B, hist = keys[i], {}, {}, []
        t, a_i = teams[i], att[i]
        same = A.get(t)
        o = np.zeros(k) if same is None else same.copy()
        oth = np.zeros(k)
        for tt, b in B.items():
            if tt != t:
                oth += b
        out[i] = o + w * np.where(scale, a_i ** alpha, 1.0) * oth
        v = X[i]
        vb = np.where(scale, v * att[i] ** -alpha, v)
        for tt in A:
            A[tt] *= d
            B[tt] *= d
        A[t] = A.get(t, np.zeros(k)) + v
        B[t] = B.get(t, np.zeros(k)) + vb
        hist.append((t, v, vb))
        if len(hist) > cap:
            t0, v0, vb0 = hist[-cap - 1]
            A[t0] -= v0 * tail
            B[t0] -= vb0 * tail
    return out


def opp_def_from_xgc(df: pd.DataFrame):
    """Experiment (user, 1 Jan 2027): each side's defence from its players instead of the team's record. A player's
    expected goals conceded per 90 (FPL's xGC, while he is on the pitch) on the npxG chain: his latest HISTORY_MATCHES
    gameweeks at his current club (other clubs' left out), half-life HL_LONG, then his club's latest CHAIN_CLUB matches
    and CHAIN_LEAGUE league-average matches, each counted as CHAIN_MATCH_MIN minutes. A side's xGC per match = its
    players' rates weighted by their expected minutes (min_long), against the league's average then. Returns that ratio
    per row for the opponent's side (NaN where not known)."""
    need = {"expected_goals_conceded", "minutes", "fixture", "team", "opp", "season", "pid", "tf", "min_long", "future"}
    if not need <= set(df.columns):
        print(f"xGC defence: missing {sorted(need - set(df.columns))}")
        return None
    d = 0.5 ** (1 / HL_LONG)
    hist = ~df["future"].astype(bool)
    xgc = pd.to_numeric(df["expected_goals_conceded"], errors="coerce")
    mins = pd.to_numeric(df["minutes"], errors="coerce").fillna(0.0)
    if os.environ.get("FPL_XGC_NORM") and {"opp_att", "was_home"} <= set(df.columns):
        # as the team ratings do: in each side's first TEAM_ADJ_UNTIL matches of a season, each match's xGC is divided by
        # the opponent's attack (rated before the match) and the venue (an away side lets in more)
        fx_ = df[["season", "team", "fixture", "tf"]].drop_duplicates(["season", "team", "fixture"]).sort_values("tf")
        fx_["k"] = fx_.groupby(["season", "team"]).cumcount()
        early = pd.MultiIndex.from_arrays([df["season"], df["team"], df["fixture"]]).map(fx_.set_index(["season", "team", "fixture"])["k"].to_dict().get)
        early = pd.Series(early, index=df.index).fillna(99) < TEAM_ADJ_UNTIL
        h_ = df["was_home"].astype(float)
        ok90 = hist & (mins >= 90) & xgc.notna()
        mh, ma = float(xgc[ok90 & (h_ == 1)].mean()), float(xgc[ok90 & (h_ == 0)].mean())
        venue = np.where(h_ == 1, mh, ma) / ((mh + ma) / 2)
        oa = pd.to_numeric(df["opp_att"], errors="coerce").fillna(1.0).clip(0.4, 2.5)
        xgc = xgc.where(~early, xgc / (oa * venue))
    full = pd.DataFrame({"season": df["season"], "fixture": df["fixture"], "team": df["team"].astype(str), "tf": df["tf"], "x": xgc})[hist & (mins >= 90) & xgc.notna()]
    full = full.groupby(["season", "fixture", "team"], as_index=False).agg(tf=("tf", "first"), x=("x", "first")).sort_values("tf")
    team_tf, team_x = {}, {}
    for t, g in full.groupby("team"):
        team_tf[t], team_x[t] = g["tf"].to_numpy(), g["x"].to_numpy(float)
    ltf = full["tf"].to_numpy()
    lcum = np.cumsum(full["x"].to_numpy(float))
    def league(tf):
        k = np.searchsorted(ltf, tf, side="left")
        return lcum[k - 1] / k if k > 0 else 1.4
    m90 = CHAIN_MATCH_MIN / 90
    rate = np.full(len(df), np.nan)
    order = np.lexsort((df["tf"].to_numpy(), df["pid"].to_numpy()))
    pidv, tfv, teamv = df["pid"].to_numpy(), df["tf"].to_numpy(), df["team"].astype(str).to_numpy()
    histv, xv, nv = hist.to_numpy(), xgc.fillna(0.0).to_numpy(float), (mins / 90).to_numpy(float)
    prev, own = None, []
    for i in order:
        if pidv[i] != prev:
            prev, own = pidv[i], []
        t, tf = teamv[i], tfv[i]
        mine = [r for r in own if r[0] == t][-HISTORY_MATCHES:][::-1]
        N = X = 0.0
        for k, (_, n, x) in enumerate(mine):
            w = d ** k
            N += w * n
            X += w * x
        mm = len(mine)
        tt = team_tf.get(t)
        cq = 0
        if tt is not None:
            j = np.searchsorted(tt, tf, side="left")
            cx = team_x[t][max(0, j - CHAIN_CLUB):j][::-1]
            cq = len(cx)
            w = d ** (mm + np.arange(cq))
            N += float(w.sum()) * m90
            X += float(w @ cx) * m90
        lw = float((d ** (mm + cq + np.arange(CHAIN_LEAGUE))).sum())
        N += lw * m90
        X += lw * league(tf) * m90
        rate[i] = X / N if N > 0 else np.nan
        if histv[i] and nv[i] > 0:
            own.append((t, nv[i], xv[i]))
    side = pd.DataFrame({"season": df["season"], "fixture": df["fixture"], "team": df["team"].astype(str), "tf": df["tf"],
                         "r": rate, "w": pd.to_numeric(df["min_long"], errors="coerce").fillna(0.0).clip(lower=0)})
    side = side[side["w"] > 0]
    side["rw"] = side["r"] * side["w"]
    agg = side.groupby(["season", "fixture", "team"], as_index=False).agg(rw=("rw", "sum"), w=("w", "sum"), tf=("tf", "first"))
    agg["ratio"] = agg["rw"] / agg["w"] / agg["tf"].map(league)
    key = agg.set_index(["season", "fixture", "team"])["ratio"]
    kd = key.to_dict()
    out = pd.Series(pd.MultiIndex.from_arrays([df["season"], df["fixture"], df["opp"].astype(str)]).map(kd.get), index=df.index, dtype=float)
    own = pd.Series(pd.MultiIndex.from_arrays([df["season"], df["fixture"], df["team"].astype(str)]).map(kd.get), index=df.index, dtype=float)
    print(f"xGC defence: {int(out.notna().sum())} rows, ratio median {np.nanmedian(out):.2f}, 10-90% {np.nanpercentile(out, 10):.2f}-{np.nanpercentile(out, 90):.2f}")
    return out, own


CS_PLAYERS_BT = os.environ.get("FPL_CS_PLAYERS_BT", "0") != "0"  # experiment: backtest clean sheets from the other side's players
LINEUP_BETA = float(os.environ.get("FPL_OPPDEF_LINEUP_BETA", "0"))  # experiment (user, Jan 2027): 0 = off
LINEUP_GOAL_W = 0.3   # a player's defence: 30% goals conceded, 70% xGC (half of it non-penalty), on the log scale, as the team's
LINEUP_CLIP = (0.85, 1.15)
LINEUP_LAST = 12      # his share of starts in defensive places: the club's latest 12 matches


def lineup_def_ratio(df: pd.DataFrame):
    """Experiment (user, 1-2 Jan 2027): how the line-up a side is expected to field defends against its usual line-up.
    Each player's rate r (before the match): ln r = 0.3 ln(goals conceded per 90) + 0.7 ln(xGC per 90, half of the
    penalty xG taken out), each on the npxG chain (his latest HISTORY_MATCHES matches at the club, half-life HL_LONG;
    then the club's latest CHAIN_CLUB matches, then CHAIN_LEAGUE league-average matches, CHAIN_MATCH_MIN minutes each for
    xGC and twice that for goals). A promoted club (not in the league the season before): this season only.
    R_next = his r x min_long x his share of starts in defensive places (GK, full-back, centre-back, wing-back, holding
    or central midfield) over the club's latest LINEUP_LAST matches, over the side's players.
    R_avg = r x minutes of the starters in defensive places (as placed in each match's line-up), over the club's latest
    HISTORY_MATCHES matches, the match HL_TEAM matches back weighted a half; players gone keep their last r.
    Returns R_next / R_avg per (season, fixture, team)."""
    need = {"expected_goals_conceded", "minutes", "fixture", "team", "opp", "season", "pid", "tf", "min_long", "future", "ga"}
    if not need <= set(df.columns):
        print(f"Line-up defence: missing {sorted(need - set(df.columns))}")
        return None
    d = 0.5 ** (1 / HL_LONG)
    dt = 0.5 ** (1 / HL_TEAM)
    hist = ~df["future"].astype(bool)
    mins = pd.to_numeric(df["minutes"], errors="coerce").fillna(0.0)
    xgc = pd.to_numeric(df["expected_goals_conceded"], errors="coerce")
    gc = pd.to_numeric(df["goals_conceded"], errors="coerce") if "goals_conceded" in df else pd.Series(np.nan, index=df.index)
    key3 = ["season", "fixture", "team"]
    # penalties the other side took (Core Insights, from 2024-25; else the league's rate per match)
    if "core_pen_scored" in df:
        pk = (df["core_pen_scored"].fillna(0) + df["core_pen_missed"].fillna(0))
        has = df["has_core"].astype(bool) if "has_core" in df else df["core_pen_scored"].notna()
        t_pk = pd.DataFrame({"season": df["season"], "fixture": df["fixture"], "team": df["team"].astype(str), "pk": pk, "h": has}).groupby(key3, as_index=False).agg(pk=("pk", "sum"), h=("h", "max"))
        rate_pk = float(t_pk.loc[t_pk["h"], "pk"].mean()) if t_pk["h"].sum() > 100 else 0.12
        t_pk["pk"] = np.where(t_pk["h"], t_pk["pk"], rate_pk)
        kd_pk = t_pk.set_index(key3)["pk"].to_dict()
        pk_against = pd.Series(pd.MultiIndex.from_arrays([df["season"], df["fixture"], df["opp"].astype(str)]).map(lambda k: kd_pk.get(k, rate_pk)), index=df.index, dtype=float)
    else:
        pk_against = pd.Series(0.12, index=df.index)
    on = (mins.clip(upper=90) / 90)
    xgc_np = (xgc - 0.5 * PEN_XG * pk_against * on).clip(lower=0)      # half xGC, half npxGC
    # the club's matches (from a 90-minute player): xGC (half np) and goals conceded
    tm = pd.DataFrame({"season": df["season"], "fixture": df["fixture"], "team": df["team"].astype(str), "tf": df["tf"],
                       "x": (xgc - 0.5 * PEN_XG * pk_against).clip(lower=0), "g": pd.to_numeric(df["ga"], errors="coerce")})[hist & (mins >= 90) & xgc.notna()]
    tm = tm.groupby(key3, as_index=False).agg(tf=("tf", "first"), x=("x", "first"), g=("g", "first")).sort_values("tf")
    tm["g"] = tm["g"].fillna(tm["g"].mean())
    seasons = sorted(df["season"].astype(str).unique())
    teams_of = {s_: set(df.loc[df["season"].astype(str) == s_, "team"].astype(str)) for s_ in seasons}
    promoted = {(s_, t_) for i_, s_ in enumerate(seasons) if i_ > 0 for t_ in teams_of[s_] if t_ not in teams_of[seasons[i_ - 1]]}
    team_rows = {t_: g_ for t_, g_ in tm.groupby("team")}
    ltf = tm["tf"].to_numpy()
    lx, lg = np.cumsum(tm["x"].to_numpy(float)), np.cumsum(tm["g"].to_numpy(float))
    def league(tf):
        k = np.searchsorted(ltf, tf, side="left")
        return (lx[k - 1] / k, lg[k - 1] / k) if k > 0 else (1.4, 1.4)
    m90 = CHAIN_MATCH_MIN / 90
    r_all = np.full(len(df), np.nan)
    order = np.lexsort((df["tf"].to_numpy(), df["pid"].to_numpy()))
    pidv, tfv, teamv, seav = df["pid"].to_numpy(), df["tf"].to_numpy(), df["team"].astype(str).to_numpy(), df["season"].astype(str).to_numpy()
    histv, xv, gv, nv = hist.to_numpy(), xgc_np.fillna(0.0).to_numpy(float), gc.to_numpy(float), (mins / 90).to_numpy(float)
    prev, own = None, []
    for i in order:
        if pidv[i] != prev:
            prev, own = pidv[i], []
        t, tf, se = teamv[i], tfv[i], seav[i]
        pro = (se, t) in promoted
        mine = [r for r in own if r[0] == t and (not pro or r[1] == se)][-HISTORY_MATCHES:][::-1]
        N = X = G = NG = 0.0
        for k, (_, _, n, x, g) in enumerate(mine):
            w = d ** k
            N += w * n
            X += w * x
            if np.isfinite(g):
                NG += w * n
                G += w * g
        mm = len(mine)
        cq = 0
        tr = team_rows.get(t)
        if tr is not None:
            trs = tr[tr["season"].astype(str) == se] if pro else tr
            j = np.searchsorted(trs["tf"].to_numpy(), tf, side="left")
            cx = trs["x"].to_numpy(float)[max(0, j - CHAIN_CLUB):j][::-1]
            cg = trs["g"].to_numpy(float)[max(0, j - CHAIN_CLUB):j][::-1]
            cq = len(cx)
            w = d ** (mm + np.arange(cq))
            N += float(w.sum()) * m90
            X += float(w @ cx) * m90
            NG += float(w.sum()) * 2 * m90
            G += float(w @ cg) * 2 * m90
        lw = float((d ** (mm + cq + np.arange(CHAIN_LEAGUE))).sum())
        lxa, lga = league(tf)
        N += lw * m90
        X += lw * lxa * m90
        NG += lw * 2 * m90
        G += lw * lga * 2 * m90
        if N > 0 and NG > 0 and X > 0 and G > 0:
            r_all[i] = np.exp(LINEUP_GOAL_W * np.log(G / NG) + (1 - LINEUP_GOAL_W) * np.log(X / N))
        if histv[i] and nv[i] > 0:
            own.append((t, se, nv[i], xv[i], gv[i] if np.isfinite(gv[i]) else np.nan))
    # places in each match's line-up (the Premier League site's), defensive or not
    try:
        place = fm_start_positions(df)
    except Exception as e:
        print(f"Line-up defence: places not read ({e})")
        return None
    DEFR = {"GK", "RB", "LB", "CB", "RWB", "LWB", "DM", "CM"}
    is_def = place.map(lambda v: (role_base(ROLE_OF(v)) in DEFR) if pd.notna(v) else np.nan)
    posv = df["position"].astype(str).to_numpy() if "position" in df else np.array(["MID"] * len(df))
    frame = pd.DataFrame({"season": seav, "fixture": df["fixture"].to_numpy(), "team": teamv, "tf": tfv, "pid": pidv, "r": r_all,
                          "mins": mins.to_numpy(float), "start": place.notna().to_numpy(), "isdef": is_def.to_numpy(object),
                          "ml": pd.to_numeric(df["min_long"], errors="coerce").fillna(0.0).clip(lower=0).to_numpy(float),
                          "pos": posv, "hist": histv})
    out = {}
    last_r = {}                 # (pid, team) -> his latest r at the club
    starts_any = {}             # pid -> [(tf, defensive)]
    club_hist = {}              # team -> [(season, {pid: (defensive, minutes)})], oldest first
    groups = sorted(frame.groupby(["season", "fixture", "team"]), key=lambda kv: kv[1]["tf"].iloc[0])
    for (se, fxid, t), g in groups:
        for p_, r_ in zip(g["pid"], g["r"]):
            if np.isfinite(r_):
                last_r[(p_, t)] = r_
        pro = (se, t) in promoted
        ch = [m for m in club_hist.get(t, []) if not pro or m[0] == se]
        win = ch[::-1][:HISTORY_MATCHES]
        na = da = 0.0
        for age, (_, st) in enumerate(win):
            w = dt ** age
            for p_, (dfl, mn) in st.items():
                r_ = last_r.get((p_, t))
                if dfl and mn > 0 and r_ is not None:
                    na += w * r_ * mn
                    da += w * mn
        last12 = ch[::-1][:LINEUP_LAST]
        nn = dn = 0.0
        for p_, r_, ml, ps in zip(g["pid"], g["r"], g["ml"], g["pos"]):
            if ml <= 0 or not np.isfinite(r_):
                continue
            st = [m[1][p_][0] for m in last12 if p_ in m[1]]
            if not st:
                st = [x for _, x in starts_any.get(p_, [])][-LINEUP_LAST:]
            sh = (sum(st) / len(st)) if st else (1.0 if ps in ("GK", "DEF") else 0.0)
            nn += r_ * ml * sh
            dn += ml * sh
        if da > 0 and dn > 0:
            out[(se, fxid, t)] = (nn / dn) / (na / da)
        if g["hist"].any():
            st_ = {p_: (bool(dfl), mn) for p_, s_, dfl, mn in zip(g["pid"], g["start"], g["isdef"], g["mins"]) if s_ and dfl is not None and dfl == dfl}
            if st_:
                club_hist.setdefault(t, []).append((se, st_))
                for p_, (dfl, _) in st_.items():
                    starts_any.setdefault(p_, []).append((g["tf"].iloc[0], dfl))
    vals = np.array(list(out.values()), float)
    if len(vals):
        print(f"Line-up defence: {len(vals)} side-matches, ratio median {np.median(vals):.3f}, 10-90% {np.percentile(vals, 10):.3f}-{np.percentile(vals, 90):.3f}")
    return out


def ai_minute_detail(history: list[float]) -> tuple[float, float, float]:
    """Expected minutes and the chance of 1+ and 60+ minutes, from per-match minutes, oldest first (0 = did not play).

    The last 12 counted matches weighted 0.7^0 .. 0.7^11 from newest to oldest (MINUTE_WEIGHTS); fewer matches use the first weights.
    The chances are the weighted share of the same matches with 1+ and 60+ minutes.
    """
    if not history:
        return np.nan, np.nan, np.nan
    window = np.array(history[::-1][:len(MINUTE_WEIGHTS)], dtype=float)
    weights = MINUTE_WEIGHTS[:len(window)]
    total = weights.sum()
    return (float(np.dot(window, weights) / total), float(np.dot(window > 0, weights) / total),
            float(np.dot(window >= 60, weights) / total))


def ai_minutes_60(history: list[float]) -> float:
    """His minutes in the same matches where he played 60+, weighted the same way (nan if none)."""
    window = np.array(history[::-1][:len(MINUTE_WEIGHTS)], dtype=float)
    w = MINUTE_WEIGHTS[:len(window)] * (window >= 60)
    return float(np.dot(window, w) / w.sum()) if len(window) and w.sum() > 0 else np.nan


def ai_minutes_short(history: list[float]) -> float:
    """His minutes in the same matches where he played 1-59, weighted the same way (nan if none)."""
    window = np.array(history[::-1][:len(MINUTE_WEIGHTS)], dtype=float)
    w = MINUTE_WEIGHTS[:len(window)] * ((window > 0) & (window < 60))
    return float(np.dot(window, w) / w.sum()) if len(window) and w.sum() > 0 else np.nan


def ai_minutes_full(history: list[float]) -> tuple[float, float]:
    """PlayFull and Min6089: the weighted share of his 60+ matches in the same 6 that he played in full (90), and his
    minutes in the ones he did not (60-89); nan when there is none. A full match gets added time on top, a 60-89 one
    only the first half's, so the two are counted apart (FULL_SPLIT)."""
    window = np.array(history[::-1][:len(MINUTE_WEIGHTS)], dtype=float)
    w = MINUTE_WEIGHTS[:len(window)]
    w60, wfull = w * (window >= 60), w * (window >= 89.5)
    wpart = w60 - wfull
    share = float(wfull.sum() / w60.sum()) if len(window) and w60.sum() > 0 else np.nan
    part = float(np.dot(window, wpart) / wpart.sum()) if len(window) and wpart.sum() > 0 else np.nan
    return share, part


def ai_minutes_60_on_return(history: list[float]) -> float:
    end = len(history)
    while end > 0 and history[end - 1] == 0:
        end -= 1
    return ai_minutes_60(history[:end]) if end else np.nan


def ai_minute(history: list[float]) -> float:
    return ai_minute_detail(history)[0]


def ai_minute_on_return(history: list[float]) -> tuple[float, float, float]:
    """AI Minute for a player coming back from an injury or ban: the matches he is missing right now are left out,
    so the 6-5-4-3-2-1 formula runs on the matches before the absence."""
    end = len(history)
    while end > 0 and history[end - 1] == 0:
        end -= 1
    return ai_minute_detail(history[:end]) if end else (np.nan, np.nan, np.nan)


# "Rotate" (user's rule, 30 Dec 2026): after ROTATE_STREAK starts in a row among the matches the formula counts, the
# next match he is on the bench for (on as a sub or not) is a rest, not a drop: red, left out of the minutes formula.
# Off since 30 Dec 2026: worse on both tests (2026-27 GW7-17 owned 1%+ xPoints RMSE 2.9420 -> 2.9567, 2025-26 minutes
# RMSE 24.77 -> 24.92): a first bench match after a long run of starts is often a real drop (new keeper, new manager).
ROTATE_STREAK = int(os.environ.get("FPL_ROTATE", "10"))  # 0 = off
# On again 31 Dec 2026 (user), narrowed: a midfielder or forward (FPL position), his usual minutes 80+ before the match,
# in the busy gameweeks 17-20 (Christmas). 2025-26 minutes RMSE 24.766 -> 24.781 (6 matches that season), about level.
ROTATE_MIN_USUAL = float(os.environ.get("FPL_ROTATE_USUAL", "80"))
ROTATE_GWS = tuple(int(x) for x in os.environ.get("FPL_ROTATE_GWS", "17-20").split("-"))
ROTATE_POS = tuple(os.environ.get("FPL_ROTATE_POS", "MID,FWD").split(","))


def rotate_skip(df: pd.DataFrame) -> pd.DataFrame:
    df["rotate_skip"] = False
    if not ROTATE_STREAK:
        return df
    sk = skipped(df)
    past = ~df["future"].fillna(False).astype(bool) & df["minutes"].notna()
    o = df[past].sort_values(["pid", "season", "kickoff_time", "fixture"])
    st = o["starts"].fillna((o["minutes"] >= 60).astype(float)) if "starts" in o else (o["minutes"] >= 60).astype(float)
    flag = []
    w = np.array([MINUTE_WEIGHTS_BASE ** k for k in range(12)]) if "MINUTE_WEIGHTS_BASE" in globals() else np.array([0.7 ** k for k in range(12)])
    for pid, g in o.groupby("pid", sort=False):
        run, season_, counted = 0, None, []
        for i, s_ in zip(g.index, st[g.index]):
            if sk[i]:
                continue  # out of the squad, an absence or another red match: neither a start nor a bench match
            if g.at[i, "season"] != season_:
                season_, run = g.at[i, "season"], 0  # the run of starts is counted within a season
            m_ = float(g.at[i, "minutes"] or 0)
            if s_ >= 1:
                run += 1
            else:
                last = counted[-12:][::-1]
                usual = float(np.dot(w[:len(last)], last) / w[:len(last)].sum()) if last else 0.0
                gw_ = int(g.at[i, "GW"]) if pd.notna(g.at[i, "GW"]) else 0
                if (run >= ROTATE_STREAK and usual >= ROTATE_MIN_USUAL and ROTATE_GWS[0] <= gw_ <= ROTATE_GWS[-1]
                        and str(g.at[i, "position"]) in ROTATE_POS):
                    flag.append(i)
                    run = 0
                    continue  # left out: not one of his counted matches
                run = 0
            counted.append(m_)
    df.loc[flag, "rotate_skip"] = True
    print(f"Rotate (a bench match after {ROTATE_STREAK}+ starts in a row, GW{ROTATE_GWS[0]}-{ROTATE_GWS[-1]}, {'/'.join(ROTATE_POS)}, usual {ROTATE_MIN_USUAL:g}+): {len(flag)} matches left out of the minutes formula")
    return df


def ai_minutes(keys: np.ndarray, mins: np.ndarray, matches: np.ndarray, reds: np.ndarray, banned: np.ndarray | None = None) -> tuple[np.ndarray, ...]:
    """AI Minute and the chance of 1+ and 60+ minutes before each row of each key, the same three figures for a
    player returning from an absence (ai_minute_on_return), and the latest minutes as text.

    A match with a red card and the suspension straight after it say nothing about his role, so they are left out,
    and so are matches he missed through a yellow-card ban (banned: how many of the row's matches, see yellow_bans).
    """
    out = np.full((len(mins), 6), np.nan)
    m60 = np.full((len(mins), 5), np.nan)  # minutes in his 60+ matches, normal and on return; in his 1-59 matches (MinU60); PlayFull, Min6089
    banned = np.zeros(len(mins)) if banned is None else banned
    recent: list[str] = []
    hist: list[float] = []
    raw: list[float] = []
    ban_left = 0
    prev = object()
    for i, (k, v, n, r, b) in enumerate(zip(keys, mins, matches, reds, banned)):
        if k != prev:
            hist, raw, ban_left, prev = [], [], 0, k
        out[i] = ai_minute_detail(hist) + ai_minute_on_return(hist)
        m60[i] = (ai_minutes_60(hist), ai_minutes_60_on_return(hist), ai_minutes_short(hist)) + ai_minutes_full(hist)
        recent.append(",".join("out" if m < 0 else str(int(round(m))) for m in raw[-8:]))
        if n > 0 and b >= n:
            raw.append(-1.0)  # shown as "out" in the log (ban or injury)
        elif n > 0:
            minutes = float(v) / (n - b)  # v: minutes of the matches kept (a double gameweek can have one left out)
            raw.append(minutes)
            if r > 0:
                ban_left = MAX_BAN_MATCHES
                # sent off: left out, unless he had already played his usual minutes (then it can only raise them)
                if hist and minutes >= ai_minute_detail(hist)[0]:
                    hist.append(minutes)
            elif ban_left > 0 and minutes == 0:
                ban_left -= 1
            else:
                ban_left = 0
                hist.append(minutes)
    return out[:, 0], out[:, 1], out[:, 2], out[:, 3], out[:, 4], out[:, 5], recent, m60[:, 0], m60[:, 1], m60[:, 2], m60[:, 3], m60[:, 4]


def _start_detail(history: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Chance he starts (the last 6 matches weighted 6-5-4-3-2-1, newest first), and his average minutes in the starts
    and in the other matches of the same 6, from (minutes, started) per match, oldest first."""
    if not history:
        return np.nan, np.nan, np.nan
    win = history[::-1][:len(MINUTE_WEIGHTS)]
    w = MINUTE_WEIGHTS[:len(win)]
    st = np.array([x[1] for x in win], float)
    mins = np.array([x[0] for x in win], float)
    rate = float(np.dot(st, w) / w.sum())
    ms = float(np.dot(mins * st, w) / np.dot(st, w)) if np.dot(st, w) > 0 else np.nan
    mb = float(np.dot(mins * (1 - st), w) / np.dot(1 - st, w)) if np.dot(1 - st, w) > 0 else np.nan
    return rate, ms, mb


def ai_starts(keys: np.ndarray, mins: np.ndarray, starts: np.ndarray, matches: np.ndarray, reds: np.ndarray, banned: np.ndarray) -> tuple[np.ndarray, ...]:
    """The Start figure (the chance he starts, 6-5-4-3-2-1 over the last 6 matches) before each row of each key, with the
    same matches left out as in ai_minutes, and his minutes when starting and when not; then the same three for a
    player coming back from an absence (the zero-minute matches at the end left out)."""
    out = np.full((len(mins), 8), np.nan)
    hist: list[tuple[float, float]] = []
    ban_left = 0
    prev = object()
    for i, (k, v, st, n, r, b) in enumerate(zip(keys, mins, starts, matches, reds, banned)):
        if k != prev:
            hist, ban_left, prev = [], 0, k
        end = len(hist)
        while end > 0 and hist[end - 1][0] == 0:
            end -= 1
        out[i] = (_start_detail(hist) + (_start_detail(hist[:end]) if end else (np.nan, np.nan, np.nan))
                  + (hist[-1][1] if hist else np.nan, hist[end - 1][1] if end else np.nan))
        if n > 0 and b >= n:
            continue
        if n > 0:
            minutes = float(v) / (n - b)
            if r > 0:
                ban_left = MAX_BAN_MATCHES
                if hist and minutes >= ai_minute_detail([m for m, _ in hist])[0]:
                    hist.append((minutes, min(1.0, float(st) / (n - b))))  # as in ai_minutes
            elif ban_left > 0 and minutes == 0:
                ban_left -= 1
            else:
                ban_left = 0
                hist.append((minutes, min(1.0, float(st) / (n - b))))
    return tuple(out[:, j] for j in range(8))


def team_pre(keys: np.ndarray, x: np.ndarray, periods: np.ndarray) -> np.ndarray:
    """A team's record before each row: decayed with a season reset factor, or a plain recent window."""
    out = np.zeros(len(x))
    if TEAM_WINDOW > 0:
        hist: list[float] = []
        prev = object()
        for i, (k, v) in enumerate(zip(keys, x)):
            if k != prev:
                hist, prev = [], k
            out[i] = sum(hist[-TEAM_WINDOW:])
            hist.append(v)
        return out
    d = 0.5 ** (1 / HL_TEAM)
    s, prev, prev_period, hist, qs = 0.0, object(), None, [], []
    for i, (k, v, q) in enumerate(zip(keys, x, periods)):
        if k != prev:
            s, prev, prev_period, hist, qs = 0.0, k, q, [], []
        if q != prev_period:
            s *= TEAM_CARRY
            hist = [h * TEAM_CARRY for h in hist]
            if (k, int(q)) in TEAM_RESET:
                s, hist, qs = 0.0, [], []
            if TEAM_PREV_MATCHES > 0:  # last season's latest matches only; older seasons dropped
                keep = [j for j, p_ in enumerate(qs) if p_ == prev_period][-TEAM_PREV_MATCHES:]
                hist, qs = [hist[j] for j in keep], [qs[j] for j in keep]
                s = sum(h * d ** j for j, h in enumerate(reversed(hist)))
            prev_period = q
        out[i] = s
        hist.append(v)
        qs.append(q)
        if TEAM_PREV_MATCHES <= 0:
            hist, qs = hist[-TEAM_HISTORY:], qs[-TEAM_HISTORY:]
        s = sum(h * d ** j for j, h in enumerate(reversed(hist)))
    return out


ASSIST_BLEND = os.environ.get("FPL_ASSIST_BLEND", "0") != "0"  # assists baseline from xA and xG (see build_features)
REAL_SPLIT = os.environ.get("FPL_REAL_SPLIT", "1") != "0"  # fantasy assists = real assists (own model) + FAssist (by kind); 2025-26: about level, a little closer on average
# Real assists leave out recent form (Dec 2026): a little better on 2024-25 and 2025-26 without it, as for goals.
# Real assists against xA (creat_r) stays: without it, worse on both (assist log loss 0.24995 -> 0.25053, 0.25247 -> 0.25261).
# Team goals against xG (gap_team_att) out too (Dec 2026, with the 76/24 records): a little better on both seasons without it;
# the team's attack stays (without both team inputs: better on 2025-26, worse on 2024-25).
REAL_FEATS = ["l_xa", "creat_r", "l_team_att", "l_opp_def", "gap_opp_def", "was_home"]  # + PDUM below
REAL_FEATS = [f for f in REAL_FEATS if f not in os.environ.get("FPL_REAL_DROP", "").split(",")]  # experiments
# Experiment (Dec 2026, user): real assists modelled step for step like goals: one baseline (xA x real assists against xA,
# padded with 15) damped against his position's average, then his team's attack, the opponent's defence, home or away.
# On since 30 Dec 2026 (user's choice): about level with the older inputs on 2025-26 (assist log loss 0.25201 -> 0.25205,
# xPoints RMSE 1.88349 -> 1.88347), read the same way as goals. FPL_AST_LIKE_GOALS=0: xA, Real assists against xA (padded
# with K_XGA 90s, weight learnt), team, opponent, opponent's goals against xG, home.
AST_LIKE_GOALS = os.environ.get("FPL_AST_LIKE_GOALS", "1") != "0"
# his Real assists against xA (each side padded with 15 xA) to this power: 1.0 since 31 Dec 2026 (was 0.5): better on both
# seasons (assist log loss 0.24779 -> 0.24772 on 2024-25, 0.25205 -> 0.25199 on 2025-26; xPoints RMSE regulars a little lower)
AST_FIN_W = float(os.environ.get("FPL_AST_FIN_W", "1.0"))
if AST_LIKE_GOALS:
    REAL_FEATS = ["blend_a50", "l_team_att", "l_opp_def", "was_home"]
FASSIST = os.environ.get("FPL_FASSIST", "0") != "0"  # fantasy assists that are not real assists, by kind (predict); 2025-26: a little worse (0.036 -> 0.035), off
FA_MIX = float(os.environ.get("FPL_FA_MIX", "0.25"))  # FAssist: share handed out by minutes alone, the rest by his figure; 0.25 better than 0.5 and 0.75 on 2024-25 and 2025-26 (Dec 2026)
FA_SHOT_BY = os.environ.get("FPL_FA_SHOT_BY", "xg")  # what the shot kind of FAssist follows: "xg" (2025-26: a little better) or "unconv"  # the part handed out by minutes alone
# FAssist per 90 by FPL position, 2025-26 (deflected pass or cross, earned penalty, shot): tools/fa_by_pos.py
FA_RATES = {"DEF": (0.0101, 0.0066, 0.0044), "MID": (0.0175, 0.0093, 0.0130), "FWD": (0.0071, 0.0142, 0.0142)}
FA_POS_ALL = {"GK": (0.0066, 0.0053), "DEF": (0.0748, 0.0515), "MID": (0.1671, 0.1223), "FWD": (0.1269, 0.0878)}  # fantasy, real assists per 90
FA_PASS, FA_PEN, FA_SHOT = 104 / 942, 67 / 942, 74 / 942  # shares of all fantasy assists, 2025-26 (tools/assist_types.py)
GLM_POS_MEAN: dict = {}  # "g" / "r": {position: average baseline (log) in the training rows}
GLM_PARAMS: dict = {}  # "g" / "a": {input: [training mean, spread, weight]}, set by predict for steps.json
GK_W = float(os.environ.get("FPL_GK_W", "0"))  # shot-stopping: clean sheets and goals conceded x (goals conceded / xGOT faced)^GK_W (0 = off)
GK_K = float(os.environ.get("FPL_GK_K", "20"))  # ... that ratio padded with GK_K league-average matches
TEAM_XGOT = float(os.environ.get("FPL_TEAM_XGOT", "0"))  # xGOT share of the team ratings (0.25, 0.5, 1 tried on 2025-26: clean sheets worse)


def team_features(df: pd.DataFrame) -> pd.DataFrame:
    hist = df[~df["future"]]
    hist = hist.assign(dc_x=hist["defensive_contribution"] if "defensive_contribution" in hist else np.nan,
                       xo_x=hist["core_xgot"].fillna(0.0) if "core_xgot" in hist else 0.0)
    hist = hist.assign(sot_np=(hist["core_sot"].fillna(0) - hist["core_pen_scored"].fillna(0) - hist["core_pen_missed"].fillna(0)).clip(lower=0)
                       if "core_sot" in hist else 0.0, has_c=hist["has_core"].astype(float) if "has_core" in hist else 0.0)
    hist = hist.assign(pk_x=(hist["core_pen_scored"].fillna(0) + hist["core_pen_missed"].fillna(0)) if "core_pen_scored" in hist else 0.0,
                       pg_x=hist["core_pen_scored"].fillna(0) if "core_pen_scored" in hist else 0.0)
    fx = (hist.groupby(["season", "fixture", "team", "opp", "tf"], as_index=False)
          .agg(xg=("expected_goals", "sum"), gf=("gf", "first"), sot=("sot_np", "sum"), ns=("has_c", "max"), xo=("xo_x", "sum"),
               dcm=("dc_x", lambda x: x.sum(min_count=1)), pk=("pk_x", "sum"), pg=("pg_x", "sum")))
    if TEAM_NP_XG or TEAM_NP_G:  # penalties out: counted where Core Insights has them (from 2024-25), else the league's average per match
        kn = fx["ns"] > 0
        rate = float(fx.loc[kn, "pk"].mean()) if kn.sum() > 100 else 0.12
        conv = float(fx.loc[kn, "pg"].sum() / max(fx.loc[kn, "pk"].sum(), 1)) if kn.sum() > 100 else PEN_CONVERSION
        fx["xg"] = (fx["xg"] - TEAM_NP_XG * np.where(kn, fx["pk"], rate) * PEN_XG).clip(lower=0)
        fx["gf"] = (fx["gf"].fillna(0.0) - TEAM_NP_G * np.where(kn, fx["pg"], rate * conv)).clip(lower=0)
    fx["nd"] = fx["dcm"].notna().astype(float)
    fx["dcm"] = fx["dcm"].fillna(0.0)
    fx["gf"] = fx["gf"].fillna(0.0)
    against = fx[["season", "fixture", "team", "xg", "gf", "sot", "dcm", "xo"]].rename(columns={"team": "opp", "xg": "xga", "gf": "ga", "sot": "sota", "dcm": "dca", "xo": "xoa"})
    fx = fx.merge(against, on=["season", "fixture", "opp"], how="left")
    home = df.drop_duplicates(["season", "fixture", "team"])[["season", "fixture", "team", "was_home"]]
    fx = fx.merge(home, on=["season", "fixture", "team"], how="left")
    fx["sota"] = fx["sota"].fillna(0.0) * fx["ns"]
    fx["sot"] = fx["sot"] * fx["ns"]
    fx["xoa"] = fx["xoa"].fillna(0.0) * fx["ns"]
    fx["ga_k"] = fx["ga"].fillna(0.0) * fx["ns"]  # goals conceded in the matches whose xGOT faced is known
    fx["xo"] = fx["xo"] * fx["ns"]
    fx["xg_raw"], fx["xga_raw"], fx["gf_raw"], fx["ga_raw"] = fx["xg"], fx["xga"], fx["gf"], fx["ga"]
    t = fx.groupby(["team", "tf"], as_index=False).agg(n=("xg", "size"), xg=("xg", "sum"), xga=("xga", "sum"), gf=("gf", "sum"), ga=("ga", "sum"),
                                                     sot=("sot", "sum"), sota=("sota", "sum"), ns=("ns", "sum"), xo=("xo", "sum"), xoa=("xoa", "sum"), ga_k=("ga_k", "sum"),
                                                     dcm=("dcm", "sum"), dca=("dca", lambda x: x.fillna(0).sum()), nd=("nd", "sum"))
    pairs = pd.concat([df[["team", "tf"]], df[["opp", "tf"]].rename(columns={"opp": "team"})]).drop_duplicates()
    t = pairs.merge(t, on=["team", "tf"], how="left").fillna(0.0).sort_values(["team", "tf"])

    per_t = t.groupby("tf")[["n", "xg", "gf", "sot", "ns", "dcm", "nd", "xo"]].sum().sort_index()
    if LEAGUE_MODE.startswith("hl"):  # league averages decayed by gameweek, recent ones counting more
        dd = 0.5 ** (1 / float(LEAGUE_MODE[2:]))
        acc, rows_ = np.zeros(per_t.shape[1]), []
        for vals in per_t.to_numpy(float):
            rows_.append(acc.copy())
            acc = acc * dd + vals
        by_t = pd.DataFrame(rows_, index=per_t.index, columns=per_t.columns)
    elif LEAGUE_MODE.startswith("w"):  # only the latest gameweeks
        by_t = per_t.rolling(int(LEAGUE_MODE[1:]), min_periods=1).sum().shift(1).fillna(0.0)
    else:
        by_t = per_t.cumsum().shift(1).fillna(0.0)
    lg_xo = (by_t["xo"] / by_t["ns"].replace(0, np.nan)).fillna(LEAGUE_XG_FALLBACK)
    t["league_xo"] = t["tf"].map(lg_xo).replace(0, LEAGUE_XG_FALLBACK)
    lg_dc = (by_t["dcm"] / by_t["nd"].replace(0, np.nan)).fillna(60.0)
    t["league_dc"] = t["tf"].map(lg_dc).replace(0, 60.0)
    lg_sot = (by_t["sot"] / by_t["ns"].replace(0, np.nan)).fillna(4.0)
    t["league_sot"] = t["tf"].map(lg_sot).replace(0, 4.0)
    lg = (by_t["xg"] / by_t["n"].replace(0, np.nan)).fillna(LEAGUE_XG_FALLBACK)
    lg_goals = (by_t["gf"] / by_t["n"].replace(0, np.nan)).fillna(LEAGUE_XG_FALLBACK)
    t["league"] = t["tf"].map(lg).replace(0, LEAGUE_XG_FALLBACK)
    t["league_g"] = t["tf"].map(lg_goals).replace(0, LEAGUE_XG_FALLBACK)

    seen = {i: set(g) for i, g in df.groupby("season_idx")["team"]}
    def promoted(team: str, tf: int) -> bool:
        i = int(tf // 100)
        return i > 0 and i - 1 in seen and team not in seen[i - 1]
    prom = np.array([promoted(a, b) for a, b in zip(t["team"], t["tf"])])
    TEAM_RESET.clear()
    if PROMOTED_RESET:
        TEAM_RESET.update((a, int(b // 100)) for a, b, p in zip(t["team"], t["tf"], prom) if p)

    keys = t["team"].to_numpy()
    periods = (t["tf"].to_numpy() // 100)
    sn = team_pre(keys, t["n"].to_numpy(float), periods)
    # made-up matches at the belief: a newly promoted team's fall by one with each real match this season
    played = t.groupby([t["team"], periods])["n"].cumsum().to_numpy(float) - t["n"].to_numpy(float)
    kxe, kge = (K_TEAM, K_TEAM_GOALS) if ESTABLISHED_K else (0.0, 0.0)
    if PROMOTED_K > 0 and PROMOTED_CHAIN:
        dch = 0.5 ** (1 / HL_TEAM)
        kv = np.maximum(PROMOTED_K - np.floor(played / PROMOTED_K_STEP), 0.0)
        # weights of the made-up entries, older than the real ones: positions played .. played + kv - 1
        vw = dch ** played * (1 - dch ** kv) / (1 - dch)
        kx = np.where(prom, vw, kxe)
        kg = np.where(prom, vw, kge)
    elif PROMOTED_K > 0 and PROMOTED_K_MODE == "const":
        kx = np.where(prom, PROMOTED_K, kxe)
        kg = np.where(prom, PROMOTED_K, kge)
    elif PROMOTED_K > 0:
        kx = np.where(prom, np.maximum(PROMOTED_K - played / PROMOTED_K_STEP, PROMOTED_K_MIN), kxe)
        kg = np.where(prom, np.maximum(PROMOTED_K - played / PROMOTED_K_STEP, PROMOTED_K_MIN), kge)
    else:
        kx, kg = np.full(len(t), K_TEAM), np.full(len(t), K_TEAM_GOALS)
    safe = lambda a: np.where(a > 0, a, np.nan)
    def rate(col, k, lg, belief):
        pre = team_pre(keys, t[col].to_numpy(float), periods)
        t[f"pre_{col}"] = pre
        return np.nan_to_num(((pre + k * t[lg] * belief) / safe(sn + k)) / t[lg], nan=1.0)
    sname = df.groupby("season_idx")["season"].first().to_dict()
    belief = {}
    for a, b, p in zip(t["team"], t["tf"], prom):
        if p and (a, int(b // 100)) not in belief:
            belief[(a, int(b // 100))] = promoted_belief(a, sname.get(int(b // 100), ""))
    b_att = np.array([belief.get((a, int(b // 100)), (1.0, 1.0))[0] if p else 1.0 for a, b, p in zip(t["team"], t["tf"], prom)])
    b_def = np.array([belief.get((a, int(b // 100)), (1.0, 1.0))[1] if p else 1.0 for a, b, p in zip(t["team"], t["tf"], prom)])
    if PROMOTED_PLUS_K:  # league-average ones added: one pool of made-up matches at the mixed level
        ex, eg = np.where(prom, K_TEAM, 0.0), np.where(prom, K_TEAM_GOALS, 0.0)
        mix_lvl = lambda kk, e, bb: np.where(kk + e > 0, (kk * bb + e) / np.maximum(kk + e, 1e-9), 1.0)
        bxa, bxd, bga, bgd = mix_lvl(kx, ex, b_att), mix_lvl(kx, ex, b_def), mix_lvl(kg, eg, b_att), mix_lvl(kg, eg, b_def)
        kx, kg = kx + ex, kg + eg
    else:
        bxa, bxd, bga, bgd = b_att, b_def, b_att, b_def
    def all_ratios():
        t["att_ratio"] = rate("xg", kx, "league", bxa)
        t["def_ratio"] = rate("xga", kx, "league", bxd)
        t["att_g_ratio"] = rate("gf", kg, "league_g", bga)
        t["def_g_ratio"] = rate("ga", kg, "league_g", bgd)
    all_ratios()
    if TEAM_ADJ > 0:
        # home and away scoring against the league average, from matches before each gameweek
        hx = fx.assign(h=fx["was_home"].astype(float))
        hb = hx.groupby("tf").apply(lambda g: pd.Series({"hx": (g["xg_raw"] * g["h"]).sum(), "ax": (g["xg_raw"] * (1 - g["h"])).sum(),
                                                         "hg": (g["gf_raw"] * g["h"]).sum(), "ag": (g["gf_raw"] * (1 - g["h"])).sum(),
                                                         "hn": g["h"].sum(), "an": (1 - g["h"]).sum()}), include_groups=False)
        hb = hb.reindex(sorted(set(hb.index) | set(t["tf"]))).fillna(0.0).cumsum().shift(1).fillna(0.0)
        tot = lambda h, a: (hb[h] + hb[a]) / (hb["hn"] + hb["an"]).replace(0, np.nan)
        venue = {"hx": (hb["hx"] / hb["hn"].replace(0, np.nan) / tot("hx", "ax")).fillna(1.0).clip(0.7, 1.4),
                 "ax": (hb["ax"] / hb["an"].replace(0, np.nan) / tot("hx", "ax")).fillna(1.0).clip(0.7, 1.4),
                 "hg": (hb["hg"] / hb["hn"].replace(0, np.nan) / tot("hg", "ag")).fillna(1.0).clip(0.7, 1.4),
                 "ag": (hb["ag"] / hb["an"].replace(0, np.nan) / tot("hg", "ag")).fillna(1.0).clip(0.7, 1.4)}
        home_f = fx["was_home"].astype(bool).to_numpy()
        vx_for = np.where(home_f, fx["tf"].map(venue["hx"]), fx["tf"].map(venue["ax"]))
        vx_against = np.where(home_f, fx["tf"].map(venue["ax"]), fx["tf"].map(venue["hx"]))
        vg_for = np.where(home_f, fx["tf"].map(venue["hg"]), fx["tf"].map(venue["ag"]))
        vg_against = np.where(home_f, fx["tf"].map(venue["ag"]), fx["tf"].map(venue["hg"]))
        plain = t[["att_ratio", "def_ratio", "att_g_ratio", "def_g_ratio", "pre_xg", "pre_xga", "pre_gf", "pre_ga"]].copy()
        raw_sums = t[["xg", "xga", "gf", "ga"]].copy()
        for _ in range(TEAM_ADJ):
            r = t.set_index(["team", "tf"])[["att_ratio", "def_ratio", "att_g_ratio", "def_g_ratio"]]
            o = r.reindex(pd.MultiIndex.from_arrays([fx["opp"], fx["tf"]])).to_numpy()
            o = np.where(np.isfinite(o) & (o > 0), o, 1.0).clip(0.4, 2.5)
            adj = pd.DataFrame({"team": fx["team"], "tf": fx["tf"],
                                "xg": fx["xg_raw"] / (o[:, 1] * vx_for), "xga": fx["xga_raw"].fillna(0.0) / (o[:, 0] * vx_against),
                                "gf": fx["gf_raw"] / (o[:, 3] * vg_for), "ga": fx["ga_raw"].fillna(0.0) / (o[:, 2] * vg_against)})
            # kept at the league's level: each gameweek's adjusted totals scaled back to its real totals
            for c, rc in (("xg", "xg_raw"), ("xga", "xga_raw"), ("gf", "gf_raw"), ("ga", "ga_raw")):
                f = fx.groupby("tf")[rc].transform(lambda x: x.fillna(0.0).sum()) / adj.groupby("tf")[c].transform("sum").replace(0, np.nan)
                adj[c] = adj[c] * f.fillna(1.0).to_numpy()
            s_ = adj.groupby(["team", "tf"])[["xg", "xga", "gf", "ga"]].sum()
            s_ = s_.reindex(pd.MultiIndex.from_arrays([t["team"], t["tf"]])).fillna(0.0).to_numpy()
            t["xg"], t["xga"], t["gf"], t["ga"] = s_[:, 0], s_[:, 1], s_[:, 2], s_[:, 3]
            all_ratios()
        if TEAM_ADJ_UNTIL > 0:  # adjusted only for a promoted side's first matches
            keep = ~((prom | TEAM_ADJ_ALL) & (played < TEAM_ADJ_UNTIL))
            for c in plain:
                t.loc[keep, c] = plain.loc[keep, c]
            t["adjusted"] = ~keep
        t[["xg", "xga", "gf", "ga"]] = raw_sums
    # shots on target (no penalties) for and against, where FPL Core Insights has the match: for the saves model
    sns = team_pre(keys, t["ns"].to_numpy(float), periods)
    # xG on target for and against (Core Insights matches, from 2024-25), padded toward the team's xG rating; the
    # attack and defence ratings become xG and xGOT mixed (TEAM_XGOT: the xGOT share)
    if TEAM_XGOT > 0:
        xo_att = (team_pre(keys, t["xo"].to_numpy(float), periods) + K_TEAM * t["league_xo"] * t["att_ratio"]) / (sns + K_TEAM) / t["league_xo"]
        xo_def = (team_pre(keys, t["xoa"].to_numpy(float), periods) + K_TEAM * t["league_xo"] * t["def_ratio"]) / (sns + K_TEAM) / t["league_xo"]
        t["att_ratio"] = t["att_ratio"] ** (1 - TEAM_XGOT) * xo_att ** TEAM_XGOT
        t["def_ratio"] = t["def_ratio"] ** (1 - TEAM_XGOT) * xo_def ** TEAM_XGOT
    t["sot_att"] = ((team_pre(keys, t["sot"].to_numpy(float), periods) + K_TEAM * t["league_sot"]) / (sns + K_TEAM)) / t["league_sot"]
    t["sot_def"] = ((team_pre(keys, t["sota"].to_numpy(float), periods) + K_TEAM * t["league_sot"]) / (sns + K_TEAM)) / t["league_sot"]
    # DefCon actions: those his side makes (dc_made) and those opponents make against it (dc_allowed), per match, over
    # the league average; only matches with DefCon counts (from 2025-26)
    snd = team_pre(keys, t["nd"].to_numpy(float), periods)
    t["dc_made"] = ((team_pre(keys, t["dcm"].to_numpy(float), periods) + K_TEAM * t["league_dc"]) / (snd + K_TEAM)) / t["league_dc"]
    t["dc_allowed"] = ((team_pre(keys, t["dca"].to_numpy(float), periods) + K_TEAM * t["league_dc"]) / (snd + K_TEAM)) / t["league_dc"]
    PROMOTED_NOW.clear()
    PROMOTED_NOW.update((a, int(b // 100)) for a, b, p in zip(t["team"], t["tf"], prom) if p)
    if PROMOTED_XG_ONLY:  # goals ratios set to the xG ones: every real goals / xG mix of this side is then xG alone
        t["att_g_ratio"] = np.where(prom, t["att_ratio"], t["att_g_ratio"])
        t["def_g_ratio"] = np.where(prom, t["def_ratio"], t["def_g_ratio"])
    # shot-stopping: goals conceded against the xGOT faced (decayed like the ratings), padded with GK_K league-average matches
    pga, pxo = team_pre(keys, t["ga_k"].to_numpy(float), periods), team_pre(keys, t["xoa"].to_numpy(float), periods)
    t["gk_ratio"] = ((pga + GK_K * t["league_xo"]) / (pxo + GK_K * t["league_xo"])).clip(0.5, 2.0)
    out = t[["team", "tf", "att_ratio", "def_ratio", "att_g_ratio", "def_g_ratio", "league_g", "sot_att", "sot_def", "dc_made", "dc_allowed", "gk_ratio"]]
    # each team's working at its latest row (the rating its next match uses), for the Team odds page's Steps tab
    TEAM_STEPS.clear()
    t["_sn"], t["_kx"], t["_kg"], t["_ba"], t["_bd"], t["_played"], t["_prom"] = sn, kx, kg, b_att, b_def, played, prom
    for _, r in t.sort_values("tf").groupby("team").tail(1).iterrows():
        TEAM_STEPS[r["team"]] = {k: (round(float(r[c]), 4) if c not in ("_prom", "adjusted") else bool(r[c])) for k, c in (
            ("realWeight", "_sn"), ("fakeX", "_kx"), ("fakeG", "_kg"), ("beliefAtt", "_ba"), ("beliefDef", "_bd"), ("played", "_played"),
            ("promoted", "_prom"), ("leagueXg", "league"), ("leagueGoals", "league_g"), ("sumXg", "pre_xg"), ("sumXga", "pre_xga"),
            ("sumGf", "pre_gf"), ("sumGa", "pre_ga"), ("att", "att_ratio"), ("def", "def_ratio"), ("attG", "att_g_ratio"), ("defG", "def_g_ratio"),
            ("adjusted", "adjusted")) if c in t}
    return out, venue_ratings(df, fx, out)


def venue_ratings(df: pd.DataFrame, fx: pd.DataFrame, overall: pd.DataFrame) -> pd.DataFrame:
    """Each team's goals scored and conceded at home and away, shrunk toward its overall goal record."""
    home = df.drop_duplicates(["season", "fixture", "team"])[["season", "fixture", "team", "was_home"]]
    v = fx.drop(columns=["was_home"], errors="ignore").merge(home, on=["season", "fixture", "team"], how="left").rename(columns={"was_home": "home"})
    v = v.groupby(["team", "home", "tf"], as_index=False).agg(n=("gf_raw", "size"), gf=("gf_raw", "sum"), ga=("ga_raw", "sum"))
    sides = pd.concat([df[["team", "was_home", "tf"]].rename(columns={"was_home": "home"}),
                       df[["opp", "was_home", "tf"]].rename(columns={"opp": "team"}).assign(home=lambda x: 1 - x["was_home"]).drop(columns="was_home")])
    sides = sides.drop_duplicates()
    v = sides.merge(v, on=["team", "home", "tf"], how="left").fillna(0.0).sort_values(["team", "home", "tf"])
    v = v.merge(overall[["team", "tf", "att_g_ratio", "def_g_ratio", "league_g"]], on=["team", "tf"], how="left")
    keys = (v["team"].astype(str) + "|" + v["home"].astype(int).astype(str)).to_numpy()
    periods = v["tf"].to_numpy() // 100
    sn = team_pre(keys, v["n"].to_numpy(float), periods)
    lg = v["league_g"].fillna(LEAGUE_XG_FALLBACK)
    v["att_gv"] = (team_pre(keys, v["gf"].to_numpy(float), periods) + K_VENUE * lg * v["att_g_ratio"].fillna(1.0)) / (sn + K_VENUE) / lg
    v["def_gv"] = (team_pre(keys, v["ga"].to_numpy(float), periods) + K_VENUE * lg * v["def_g_ratio"].fillna(1.0)) / (sn + K_VENUE) / lg
    return v[["team", "home", "tf", "att_gv", "def_gv"]]


YELLOW_BANS = [(5, 19, 1), (10, 32, 2), (15, 38, 3)]  # Premier League: yellows reached by the club's Nth league match -> matches banned


def club_match_no(df: pd.DataFrame) -> pd.Series:
    """Each row's match number in its club's league season (1 = the club's first match), by kickoff: the yellow-card
    cut-offs count the club's matches (19th, 32nd), not gameweeks, so postponed matches move them."""
    k = df[["season", "team", "fixture", "kickoff_time"]].drop_duplicates(["season", "team", "fixture"]).copy()
    k["_t"] = pd.to_datetime(k["kickoff_time"], errors="coerce", utc=True)
    k = k.sort_values(["season", "team", "_t", "fixture"])
    k["no"] = k.groupby(["season", "team"]).cumcount() + 1
    return df[["season", "team", "fixture"]].merge(k[["season", "team", "fixture", "no"]], on=["season", "team", "fixture"], how="left").set_index(df.index)["no"]


def yellow_bans(df: pd.DataFrame) -> pd.DataFrame:
    """Flags matches a player missed through a yellow-card ban ("yellow_ban").

    Counts his Premier League yellows through each season; reaching 5 by GW19, 10 by GW32 or 15 means a ban of
    1, 2 or 3 matches, served in the team's next matches. Only the zero-minute ones among them are flagged."""
    df = df.copy()
    df["yellow_ban"] = False
    df["_club_no"] = club_match_no(df)
    obs = df[~df["future"] & df["minutes"].notna()].sort_values(["pid", "season", "kickoff_time", "fixture"])
    for _, g in obs.groupby(["pid", "season"], sort=False):
        total, owed = 0, 0
        for i, y, mins, gw in zip(g.index, g["yellow_cards"].fillna(0), g["minutes"], g["_club_no"].fillna(g["GW"])):
            if owed > 0:
                if mins == 0:
                    df.at[i, "yellow_ban"] = True
                owed -= 1
                continue
            before, total = total, total + int(y)
            for count, by_gw, matches in YELLOW_BANS:
                if before < count <= total and gw <= by_gw:
                    owed = matches
    print(f"Matches missed through a yellow-card ban: {int(df['yellow_ban'].sum())}")
    return df.drop(columns="_club_no")


# 30 Dec 2026 (user's rule): the matches left out of the minutes formula (red on the Minutes page) are only
#   - out of the matchday squad (absent), every season, this one included
#   - an absence the admin set by hand
#   - and, only where they would pull his usual minutes down: a match he was taken off injured in, a sent-off match,
#     Beach (GW34-38 of last season).
# Everything else (injury-log zeros, yellow-card bans, recovery matches, goalkeeper cover, doubtful cut, the zeros of a
# current absence) is no longer left out. FPL_RED_SIMPLE=0 brings the old rules back.
RED_SIMPLE = os.environ.get("FPL_RED_SIMPLE", "1") != "0"


def skipped(df: pd.DataFrame) -> pd.Series:
    """Matches left out of the minutes formula: yellow-card bans and injury absences (this season's from the injury
    log, past seasons' from archive/injuries)."""
    out = pd.Series(False, index=df.index)
    for col in (("inj_skip", "hist_skip", "beach_skip", "rotate_skip") if RED_SIMPLE else ("yellow_ban", "inj_skip", "hist_skip", "beach_skip", "rotate_skip")):
        if col in df:
            out |= df[col].fillna(False).astype(bool)
    if RED_SIMPLE and "squad_out" in df:
        out |= df["squad_out"].fillna(False).astype(bool) & (df["minutes"].fillna(0) == 0)
    return out


NAILED_MIN = float(os.environ.get("FPL_NAILED_MIN", "60"))  # xMin from which the unforeseen-absence cut applies
NAILED_CUT = float(os.environ.get("FPL_NAILED_CUT", "0"))  # off: xMin and xPoints are left as they are (the Planner counts a 3% floor instead)
BEACH_FROM_GW = int(os.environ.get("FPL_BEACH_FROM", "34"))  # "Beach": GW34-38 of past seasons, a match under the xMin he was given before it is left out (his rule, Dec 2026); 0 = off
BEACH_MIN_USUAL = float(os.environ.get("FPL_BEACH_MIN_USUAL", "0"))  # only players whose usual minutes reach this (regulars)


XMIN_ARCHIVE = Path(__file__).resolve().parent / "archive" / "xmin"  # xMin before each match of a tested season (backtest)


def save_xmin(pred: pd.DataFrame, season: str) -> None:
    """Keeps the backtest's xMin of every match of a finished season (archive/xmin/<season>.json.gz:
    {pid: [[gameweek, fixture, xMin]]}), for the on-the-beach rule of the next season."""
    d = pred[pred["season"] == season] if "season" in pred else pred
    d = d[d["xmin"].notna()]
    out = {str(pid): [[int(r.GW), int(r.fixture), round(float(r.xmin), 1)] for r in g.itertuples()] for pid, g in d.groupby("pid")}
    XMIN_ARCHIVE.mkdir(parents=True, exist_ok=True)
    (XMIN_ARCHIVE / f"{season}.json.gz").write_bytes(gzip.compress(json.dumps(out, separators=(",", ":")).encode()))
    print(f"xMin of {season} kept: {sum(len(v) for v in out.values())} matches")


def beach_skip(df: pd.DataFrame) -> pd.DataFrame:
    """"Beach": in the last gameweeks of a finished season (BEACH_FROM_GW-38) a match whose minutes lower his
    xMin at the end of that season (it pulls his xMin down) is left out of the minutes formula, so end-of-season rotation
    does not carry into the next season; any other run-in match counts as normal."""
    df["beach_skip"] = False
    if not BEACH_FROM_GW:
        return df
    sk = skipped(df)
    past = (df["season"] < CURRENT_SEASON) & ~df["future"] & df["minutes"].notna()
    o = df[past & ~sk].sort_values(["pid", "season", "kickoff_time", "fixture"])
    flag = []
    # His rule (Dec 2026): a run-in match is left out only if it pulls his xMin down. At the end of each past season his
    # xMin (weighted last 6 counted matches, older seasons filling in) is worked out with and without each run-in match,
    # lowest minutes first; a match goes only if leaving it out raises his xMin. Any other run-in match counts as normal.
    w_ = MINUTE_WEIGHTS

    def xm_(mins: list) -> float:
        last = np.array(mins[::-1][:len(w_)], float)
        return float(np.dot(last, w_[:len(last)]) / w_[:len(last)].sum()) if len(last) else 0.0

    for pid, g in o.groupby("pid", sort=False):
        idx, mins, seas, gws = list(g.index), list(g["minutes"].astype(float)), list(g["season"]), list(g["GW"].astype(int))
        for season in dict.fromkeys(seas):
            end = max(i for i, s_ in enumerate(seas) if s_ == season)
            keep = [i for i in range(end + 1) if not (idx[i] in flag)]
            late = sorted((i for i in keep if seas[i] == season and gws[i] >= BEACH_FROM_GW), key=lambda i: mins[i])
            changed = True
            while changed:
                changed = False
                base = xm_([mins[i] for i in keep])
                for i in late:
                    if i in keep and mins[i] < base:
                        trial = [k for k in keep if k != i]
                        if xm_([mins[k] for k in trial]) > base + 1e-9:
                            keep, changed = trial, True
                            flag.append(idx[i])
                            break
    if os.environ.get("FPL_BEACH_DEBUG"):
        for pid, g in o[o["pid"].astype(str).isin(os.environ["FPL_BEACH_DEBUG"].split(","))].groupby("pid"):
            print("BEACHDBG", pid, [(s_, int(gw), float(m), i in flag) for i, s_, gw, m in zip(g.index, g["season"], g["GW"], g["minutes"])][-14:])
    df.loc[flag, "beach_skip"] = True
    print(f"Beach (GW{BEACH_FROM_GW}-38 of past seasons, left out only where they pull xMin down): {len(flag)} matches left out of the minutes formula")
    return df


REPLAY_GW: int | None = None  # set by `site --as-of N`: rebuild the site as it would have been before GW N's deadline
INJURY_LOG = Path("injury_log.json")  # kept in the repo; the update workflow commits it after each build
OUT_STATUS = {"i": "Injury", "s": "Suspended", "d": "Doubtful", "n": "Unavailable"}


def update_injury_log(df: pd.DataFrame, first: int, path: Path = INJURY_LOG, now: str | None = None) -> list[dict]:
    """Adds to the injury log: one record per absence, never deleted.

    A player FPL flags (injured, suspended, doubtful, unavailable) gets a record with the gameweek it started (the
    first of his zero-minute matches in a row up to now, else the gameweek the news came out) and the gameweek he is
    expected back (from the return date in the news). Each change of news or expected return is added to its
    updates. When FPL no longer flags him, the record is closed with the gameweek he played again."""
    now = now or pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%MZ")
    log = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    fut = df[df["future"]].sort_values(["GW", "kickoff_time"]).drop_duplicates("pid")
    played = df[~df["future"] & (df["season"] == CURRENT_SEASON) & df["minutes"].notna()].sort_values(["kickoff_time", "fixture"])
    matches = {pid: list(zip(g["GW"].astype(int), g["minutes"].astype(float))) for pid, g in played.groupby("pid")}
    open_by_pid = {r["pid"]: r for r in log if r["status"] == "out" and r.get("season") == CURRENT_SEASON}
    added = changed = closed = 0
    for r in fut.itertuples(index=False):
        status = r.status if isinstance(r.status, str) else "a"
        rec = open_by_pid.get(r.pid)
        if status in OUT_STATUS:
            news = r.news if isinstance(r.news, str) else ""
            back = None if pd.isna(r.return_gw) else int(r.return_gw)
            when = return_date(news, r.news_added if isinstance(r.news_added, str) else None)
            chance = None if pd.isna(r.chance) else int(r.chance)
            if rec is None:
                m = matches.get(r.pid, [])
                k = len(m)
                while k > 0 and m[k - 1][1] == 0:
                    k -= 1
                start, source = (m[k][0], "matches") if k < len(m) else (int(r.news_gw), "news")
                rec = {"id": f"{r.pid}-{CURRENT_SEASON}-GW{start}", "season": CURRENT_SEASON, "pid": r.pid, "name": r.web_name,
                       "team": r.team_short, "position": r.position, "startGw": start, "startFrom": source, "firstSeen": now,
                       "status": "out", "returnedGw": None, "updates": []}
                log.append(rec)
                open_by_pid[r.pid] = rec
                added += 1
            now_state = {"type": OUT_STATUS[status], "news": news, "chance": chance, "expectedReturnGw": back,
                         "expectedReturnDate": None if when is None else when.strftime("%Y-%m-%d")}
            last = rec["updates"][-1] if rec["updates"] else {}
            if any(last.get(k) != v for k, v in now_state.items()):
                rec["updates"].append({"gw": first, "at": now, **now_state})
                changed += 1
            rec.update(now_state, team=r.team_short, lastSeen=now)
        elif rec is not None:
            # back from his first match with minutes or the first deadline with no flag, whichever comes first: a bench
            # match once the flag is gone says how the coach sees him (Saliba GW11-12), so it is not part of the absence
            back_gw = min(next((gw for gw, mins in matches.get(r.pid, []) if gw >= rec["startGw"] and mins > 0), first), first)
            rec.update(status="back" if status == "a" else "left", returnedGw=back_gw, closedAt=now)
            closed += 1
    # players with no upcoming fixture left in the data (left the league): close what is open
    gone = set(open_by_pid) - set(fut["pid"])
    for pid in gone:
        if open_by_pid[pid]["status"] == "out":
            open_by_pid[pid].update(status="left", closedAt=now)
    log.sort(key=lambda r: (r["status"] != "out", -r["startGw"], r["name"]))
    path.write_text(json.dumps(log, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Injury log: {added} new, {changed} updated, {closed} back, {sum(r['status'] == 'out' for r in log)} out now, {len(log)} in total")
    return log


ADMIN_INJURIES = Path("admin_injuries.json")  # set on the Admin page: {"manual": [...], "startOverrides": {id: gw}}


def load_admin_injuries(path: Path = ADMIN_INJURIES) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError as e:
        print(f"{path} not read ({e}); admin injuries ignored")
        data = {}
    return {"manual": list(data.get("manual", [])), "startOverrides": dict(data.get("startOverrides", {}))}


def merged_injuries(log: list[dict], admin: dict) -> list[dict]:
    """The logged absences with the admin's start gameweeks, plus the absences the admin added by hand."""
    out = []
    for r in log:
        r = dict(r)
        if r["id"] in admin["startOverrides"]:
            r["startGwAuto"], r["startGw"], r["startFrom"] = r["startGw"], int(admin["startOverrides"][r["id"]]), "admin"
        out.append(r)
    for m in admin["manual"]:
        end = m.get("endGw")
        out.append({"id": m["id"], "season": m.get("season", CURRENT_SEASON), "pid": m["pid"], "name": m.get("name", m["pid"]),
                    "team": m.get("team", ""), "position": m.get("position", ""), "type": m.get("type") or "Injury", "manual": True,
                    "startGw": int(m["startGw"]), "endGw": None if end is None else int(end), "startFrom": "admin",
                    "status": "out" if end is None else "back", "returnedGw": None if end is None else int(end) + 1,
                    "news": m.get("note", ""), "expectedReturnGw": None, "expectedReturnDate": None, "chance": None, "updates": []})
    out.sort(key=lambda r: (r["status"] != "out", -r["startGw"], r["name"]))
    return out


def manual_absences(target: pd.DataFrame, admin: dict) -> pd.DataFrame:
    """An absence the admin added by hand (injury, illness, ban, manager's discipline...) that covers an upcoming
    gameweek: 0 minutes until End GW, then his usual minutes from before it (the absence is left out of the formula)."""
    target = target.copy()
    for m in admin.get("manual", []):
        if m.get("season", CURRENT_SEASON) != CURRENT_SEASON:
            continue
        start, end = int(m["startGw"]), m.get("endGw")
        end = 99 if end is None else int(end)
        rows = (target["pid"] == m["pid"]) & target["GW"].between(start, end)
        if not rows.any():
            continue
        kind = m.get("type") or "Injury"
        target.loc[rows, "avail"] = 0.0
        target.loc[rows, "min_note"] = f"{kind} (admin), out until " + ("further notice" if end == 99 else f"GW{end}")
        target.loc[target["pid"] == m["pid"], "return_gw"] = None if end == 99 else end + 1
    return target


# ---------------------------------------------------------------- substitutions for injury (Premier League match centre)
# the Premier League match centre mark a substitution made because the player going off was hurt ("injuredPlayerOut"). Each
# finished match is read once and kept in INJURY_SUBS (in the repo; the update workflow commits it).
INJURY_SUBS = Path("injury_subs.json")
TACTICAL: dict = {}  # (pid, gameweek) -> note: taken off for a defender just after a team-mate's red card
RED_TACTICAL_BEFORE, RED_TACTICAL_WINDOW = 70, 20  # a red card before this minute; the sub within this many minutes after it
OOP_LAST = 5          # a defender's last league starts (FotMob places) give the share of time he plays further forward
RED_HALFLIFE_TF = 19  # gameweeks (about half a season) for a red card's weight in the position average to halve
OOP_MIN_SHARE = 0.10  # at or below this share he counts as a plain defender
OOP_KNOWN = 3  # with at least this many league starts known to FotMob, his places decide (not his stats)
OOP_MID_ROLES = {"AM", "RM", "LM", "RW", "LW", "ST"}  # wing, wide or attacking midfield (not holding/central midfield, not wing-back)
FM_SHARE: dict = {}  # pid -> share of recent starts further forward
FM_PLACES: dict = {}  # pid -> roles in his last league starts, for defenders playing further forward (filled each run)
FOTMOB_API = "https://www.fotmob.com/api/data"
FOTMOB_LEAGUE = 47  # Premier League
FOTMOB_TEAMS = {"AFC Bournemouth": "Bournemouth", "Brighton & Hove Albion": "Brighton", "Manchester City": "Man City", "Manchester United": "Man Utd",
                "Tottenham Hotspur": "Spurs", "Nottingham Forest": "Nott'm Forest", "Newcastle United": "Newcastle", "Leeds United": "Leeds",
                "Coventry City": "Coventry", "Hull City": "Hull", "Ipswich Town": "Ipswich", "Wolverhampton Wanderers": "Wolves",
                "West Ham United": "West Ham", "Leicester City": "Leicester", "Sunderland AFC": "Sunderland", "Brentford FC": "Brentford"}


def _fotmob_get(path: str, params: dict) -> dict:
    if os.environ.get("FPL_FOTMOB", "0") != "1":  # FotMob needs a token since late 2026: not asked at all (FPL_FOTMOB=1 to try)
        raise RuntimeError("FotMob is off")
    url = f"{FOTMOB_API}/{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
                                               "Accept": "application/json", "Referer": "https://www.fotmob.com/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _name_key(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z ]", "", re.sub(r"[-.']", " ", s)).split())


def injury_subs(cache: Path, offline: bool, boot: dict) -> tuple[set, set]:
    """(pid, gameweek) of every player taken off injured in a finished league match this season, and the gameweeks
    whose matches were all read. Empty if FotMob cannot be read."""
    folder = cache / "fotmob"
    folder.mkdir(parents=True, exist_ok=True)
    idx = folder / "league.json"
    try:
        if offline or (idx.exists() and time.time() - idx.stat().st_mtime < 6 * 3600):
            league = json.loads(idx.read_text())
        else:
            league = _fotmob_get("leagues", {"id": FOTMOB_LEAGUE, "ccode3": "GBR"})
            idx.write_text(json.dumps({"fixtures": league.get("fixtures"), "matches": league.get("matches")}))
            league = json.loads(idx.read_text())
    except Exception as e:  # never stop the site for this: use the kept matches (FotMob's and the PL site's)
        print(f"FotMob not read ({e}); using the kept injury substitutions (injury_subs.json, the PL site's)")
        league, offline = None, True
    if league is None:
        kept = json.loads(INJURY_SUBS.read_text(encoding="utf-8")) if INJURY_SUBS.exists() else {}
        matches = [{"id": k, "status": {"finished": True}, "round": v.get("round"), "home": {"name": v.get("home")}, "away": {"name": v.get("away")}} for k, v in kept.items()]
    else:
        matches = ((league.get("fixtures") or {}).get("allMatches") or (league.get("matches") or {}).get("allMatches") or [])
        kept = json.loads(INJURY_SUBS.read_text(encoding="utf-8")) if INJURY_SUBS.exists() else {}
        matches = matches + [{"id": k, "status": {"finished": True}, "round": v.get("round")} for k, v in kept.items() if k.startswith("pl")]  # from the PL site
    teams = {t["name"]: t["id"] for t in boot["teams"]}
    by_team = {}
    for p in boot["elements"]:
        by_team.setdefault(p["team"], []).append(p)

    def find(name: str, team: str):
        tid = teams.get(FOTMOB_TEAMS.get(team, team)) or next((i for nm, i in teams.items() if _name_key(nm).split()[0] == _name_key(team).split()[0]), None)
        n = _name_key(name)
        pool = by_team.get(tid, [])
        full = lambda p: _name_key(f'{p["first_name"]} {p["second_name"]}')
        for test in (lambda p: full(p) == n, lambda p: _name_key(p["web_name"]) == n, lambda p: set(n.split()) <= set(full(p).split()),
                     lambda p: set(_name_key(p["web_name"]).split()) <= set(n.split()), lambda p: n.split()[-1] == _name_key(p["second_name"]).split()[-1],
                     lambda p: n.split()[-1] in full(p).split()):  # "Yeremi Pino" is Yeremy Pino Santos
            hit = [p for p in pool if test(p)]
            if len(hit) == 1:
                return hit[0]
        return None

    def find_any(name: str):
        """The same name anywhere in FPL (a player FotMob lists at a club FPL does not, yet)."""
        n = _name_key(name)
        hit = [p for p in boot["elements"] if _name_key(f'{p["first_name"]} {p["second_name"]}') == n or n.split()[-1] in _name_key(p["second_name"]).split() and n.split()[0][:3] == _name_key(p["first_name"])[:3]]
        return hit[0] if len(hit) == 1 else None

    store = json.loads(INJURY_SUBS.read_text(encoding="utf-8")) if INJURY_SUBS.exists() else {}
    hurt, done, missing, fetched = set(), {}, [], 0
    for m in matches:
        if not (m.get("status") or {}).get("finished"):
            continue
        rnd = int(m.get("round") or 0)
        if str(m["id"]) in store:
            got = store[str(m["id"])]
        elif offline:
            done[rnd] = False
            continue
        else:
            try:
                d = _fotmob_get("matchDetails", {"matchId": m["id"]})
                ev = (((d.get("content") or {}).get("matchFacts") or {}).get("events") or {}).get("events") or []
                lu = (d.get("content") or {}).get("lineup") or {}
                side = lambda tm: [[x.get("name"), x.get("positionId"), (x.get("verticalLayout") or {}).get("x")] for x in (lu.get(tm) or {}).get("starters") or []]
                got = {"round": rnd, "home": m["home"]["name"], "away": m["away"]["name"],
                       "injured": [{"name": e["swap"][1]["name"] if len(e.get("swap") or []) > 1 else None, "home": e.get("isHome"), "time": e.get("time")}
                                   for e in ev if e.get("type") == "Substitution" and e.get("injuredPlayerOut")],
                       # each starter's place (FotMob position id and side), for the roles players actually play
                       "starters": {"home": side("homeTeam"), "away": side("awayTeam")},
                       # red cards (straight or second yellow) and every player taken off, with the minute
                       "reds": [{"name": (e.get("player") or {}).get("name") or e.get("nameStr"), "home": e.get("isHome"), "time": e.get("time")}
                                for e in ev if e.get("type") == "Card" and str(e.get("card") or "") in ("Red", "YellowRed")],
                       # every substitution: who came on, who went off, the minute
                       "subs": [{"in": (e.get("swap") or [{}])[0].get("name"), "out": e["swap"][1]["name"] if len(e.get("swap") or []) > 1 else None,
                                 "home": e.get("isHome"), "time": e.get("time")} for e in ev if e.get("type") == "Substitution"]}
                store[str(m["id"])] = got
                fetched += 1
                time.sleep(0.4)
            except Exception as e:
                print(f"FotMob match {m['id']} not read ({e})")
                done[rnd] = False
                continue
        done.setdefault(rnd, True)
        for x in got["injured"]:
            team = got["home"] if x["home"] else got["away"]
            p = find(x["name"], team) if x["name"] else None
            if p:
                hurt.add((f"c{p['code']}", rnd))
            else:
                missing.append(f"{x['name']} ({team})")
    if fetched:
        INJURY_SUBS.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    covered = {r for r, ok in done.items() if ok}
    # Team red card, tactical sub: a defensive player (keeper, defender or central midfielder) sent off before the 70th minute,
    # and the club's first change after it (within 20 minutes) takes an attacking player (winger, attacking midfielder
    # or striker) off for a defensive one. That match says nothing of the attacking player's role.
    TACTICAL.clear()
    roles_of = {}  # each player's FotMob places in his league starts (by name)
    for got in store.values():
        for k in ("home", "away"):
            for name, pid, _ in (got.get("starters") or {}).get(k) or []:
                if name:
                    roles_of.setdefault(_name_key(name), []).append(role_base(ROLE_OF(pid)))
    BACK, HOLD, ATTACK = ("CB", "RB", "LB", "RWB", "LWB"), ("DM", "CM"), ("RW", "LW", "RM", "LM", "AM", "ST")
    def kind(name, q, roles_now):
        """'defensive' or 'attacking': his place in this match if he started it, else his FPL position (a midfielder
        by where he usually starts)."""
        r = roles_now.get(_name_key(name))
        if r:
            return "defensive" if r in ("GK",) + BACK + HOLD else "attacking" if r in ATTACK else None
        q = q or find_any(name)
        usual = roles_of.get(_name_key(name), [])
        most = lambda roles: usual and sum(x in roles for x in usual) * 2 > len(usual)
        if (q and q["element_type"] in (1, 2)) or (not q and most(("GK",) + BACK)):
            return "defensive"
        if q and q["element_type"] == 4:
            return "attacking"
        if (not q or q["element_type"] == 3) and most(HOLD):
            return "defensive"
        if (not q or q["element_type"] == 3) and most(ATTACK):
            return "attacking"
        return None
    for got in store.values():
        for k, team in (("home", got.get("home")), ("away", got.get("away"))):
            home = k == "home"
            roles_now = {_name_key(n): role_base(ROLE_OF(pid)) for n, pid, _ in (got.get("starters") or {}).get(k) or [] if n}
            for rc in got.get("reds") or []:
                t = rc.get("time")
                if rc.get("home") != home or t is None or t >= RED_TACTICAL_BEFORE or not rc.get("name"):
                    continue
                if kind(rc["name"], find(rc["name"], team), roles_now) != "defensive":
                    continue
                after = [sb for sb in got.get("subs") or [] if sb.get("home") == home and sb.get("time") is not None and t <= sb["time"] <= t + RED_TACTICAL_WINDOW]
                if not after:
                    continue
                first = min(sb["time"] for sb in after)  # the first change after the red card (a double change counts as one)
                for sb in (x for x in after if x["time"] == first):
                    if not sb.get("out") or not sb.get("in"):
                        continue
                    p_out = find(sb["out"], team)
                    if not p_out or kind(sb["out"], p_out, roles_now) != "attacking" or kind(sb["in"], find(sb["in"], team), {}) != "defensive":
                        continue
                    TACTICAL[(f"c{p_out['code']}", got.get("round") or 0)] = (f"Tactical sub (team red card): taken off at {first}' for {sb['in']} "
                                                                         f"after {rc['name']} was sent off at {t}'")
    if TACTICAL:
        print("Tactical subs (team red card): " + "; ".join(f"{k[0]} GW{k[1]}: {v}" for k, v in sorted(TACTICAL.items(), key=lambda kv: kv[0][1])))
    # Where each player started his last league matches (FotMob places): a defender in FPL who started in midfield or
    # on a wing in most of his last OOP_LAST starts plays out of position.
    starts = {}
    for got in store.values():
        for k, team in (("home", got.get("home")), ("away", got.get("away"))):
            line = (got.get("starters") or {}).get(k) or []
            front = sum(1 for _, pid, _ in line if int(pid or 0) >= 100)
            for name, pid, x in line:
                q = find(name, team) if name else None
                if not q:
                    continue
                r = ROLE_OF(pid)
                if r == "ST" and front >= 3 and x is not None:
                    r = "RW" if x < 0.35 else "LW" if x > 0.65 else "ST"
                starts.setdefault(f"c{q['code']}", []).append((got.get("round") or 0, r))
    pos_of = {f"c{q['code']}": q["element_type"] for q in boot["elements"]}
    fm_oop = {}
    for pid, lst in starts.items():
        last = [r for _, r in sorted(lst)[-OOP_LAST:]]
        if pos_of.get(pid) != 2 or len(last) < OOP_KNOWN:
            continue
        # share of his recent starts further forward, the newest weighted most (5-4-3-2-1)
        w = list(range(1, len(last) + 1))
        share = sum(wi for wi, r in zip(w, last) if role_base(r) in OOP_MID_ROLES) / sum(w)
        share = share if share > OOP_MIN_SHARE else 0.0  # too little to matter: a plain defender
        fm_oop[pid] = {"share": round(share, 3), "last": last}  # share 0: a plain defender, whatever his stats say
    print(f"FotMob places: {len(starts)} players; defenders starting in midfield or on a wing: "
          + ", ".join(f"{pid} {v['share']:.0%}" for pid, v in fm_oop.items() if v["share"] > 0))
    print(f"FotMob: {fetched} new matches read; {len(hurt)} players taken off injured in GW{min(covered, default=0)}-{max(covered, default=0)}"
          + (f"; not matched to FPL: {', '.join(missing[:10])}" if missing else ""))
    return hurt, covered, fm_oop


# ---------------------------------------------------------------- every club's fixtures in all competitions
# League matches come from FPL (its gameweek and kickoff); every other competition from FotMob's team pages.
CLUB_COMPS = {"Champions League": "UCL", "Europa League": "UEL", "Conference League": "UECL", "EFL Cup": "EFL",
              "FA Cup": "FAC",
              # qualifying rounds count as the competition itself
              "Champions League Qualification": "UCL", "Europa League Qualification": "UEL",
              "Conference League Qualification": "UECL"}
CUP_CODES = {"UCL", "UEL", "UECL", "EFL", "FAC"}


_CLUB_FILLER = {"fc", "ac", "as", "sc", "cf", "fk", "sk", "afc", "real", "club", "athletic", "olympique", "rb", "us", "ss", "ssc", "vfb", "vfl", "bayer", "borussia", "fsv", "tsg", "sv", "ogc", "rc", "rcd", "cd", "ud", "sd", "kv", "krc", "rsc", "royal"}


def _club_short(name: str) -> str:
    """Three letters for a club outside the league: "Real Madrid" MAD, "Paris Saint-Germain" PSG, "Sabah FK" SAB."""
    words = _name_key(name).split()
    if not words:
        return "TBC"
    fixed = {"paris saint": "PSG", "atletico madrid": "ATM", "union st": "USG", "inter": "INT", "ac milan": "MIL", "psv eindhoven": "PSV", "sporting cp": "SCP"}
    for k, v in fixed.items():
        if " ".join(words).startswith(k):
            return v
    rest = [w for w in words if w not in _CLUB_FILLER] or words
    return rest[0][:3].upper()


CUP_MINUTES = Path("cup_minutes.json")  # FotMob minutes of Premier League players in cup and European matches, kept in the repo


def fdr_steps(df: pd.DataFrame) -> None:
    """The team ratings again on the FDR page's own window (latest 38 matches, half-life 12): recent form counts more
    there than on Team odds (76 matches, half-life 24). Team odds and xPoints keep their own ratings."""
    global HL_TEAM, TEAM_HISTORY
    keep, saved = (HL_TEAM, TEAM_HISTORY), dict(TEAM_STEPS)
    FDR_STEPS.clear()
    if (FDR_HL, FDR_HISTORY) == (HL_TEAM, TEAM_HISTORY):  # same window as Team odds: its ratings as they are
        return
    try:
        HL_TEAM, TEAM_HISTORY = FDR_HL, FDR_HISTORY
        team_features(df)
        FDR_STEPS.update(TEAM_STEPS)
    except Exception as e:
        print(f"FDR ratings ({FDR_HISTORY}/{FDR_HL:g}) not worked out ({e}); the FDR uses the Team odds ratings")
    finally:
        HL_TEAM, TEAM_HISTORY = keep
        TEAM_STEPS.clear()
        TEAM_STEPS.update(saved)


def fdr_table(res: pd.DataFrame, df: pd.DataFrame | None = None) -> dict:
    """Fixture difficulty from our own model, per club and coming match: goals it is expected to score (the other
    side's expected goals conceded) and to concede, and its clean sheet chance. For reference only."""
    t = res.groupby(["GW", "fixture", "team"], as_index=False).agg(
        short=("team_short", "first"), opp=("opp_short", "first"), home=("was_home", "first"), conc=("conc90", "first"), cs=("p_cs", "first"),
        kick=("kickoff_time", "first") if "kickoff_time" in res else ("GW", "first"))
    other = t[["fixture", "team", "conc"]].rename(columns={"team": "opp_team", "conc": "scored"})
    t["opp_team"] = t.groupby("fixture")["team"].transform(lambda x: x.iloc[::-1].to_numpy() if len(x) == 2 else x.to_numpy())
    t = t.merge(other, on=["fixture", "opp_team"], how="left")
    out = {}
    for _, r in t.sort_values(["GW", "kick"]).iterrows():
        out.setdefault(str(r["short"]), {}).setdefault(str(int(r["GW"])), []).append({
            "opp": str(r["opp"]).upper() if r["home"] else str(r["opp"]).lower(), "home": bool(r["home"]),
            "xgf": round(float(r["scored"]), 3) if pd.notna(r["scored"]) else None, "xga": round(float(r["conc"]), 3), "cs": round(float(r["cs"]), 4)})
    payload = {"gws": sorted(int(g) for g in res["GW"].unique()), "teams": out, "names": dict(zip(res["team_short"].astype(str), res["team"].astype(str)))}
    # each club's own strength from the team ratings (as Team odds but on its own window, latest 38 matches, half-life 12; real goals
    # and xG mixed, opponents and venue put level), against an average side: the FDR ranking uses these, so a club's
    # coming opponents do not colour its own strength
    try:
        w = CS_MODES.get(_csm, (0.3, False))[0]
        short = dict(zip(res["team"].astype(str), res["team_short"].astype(str)))
        rat = {}
        steps = FDR_STEPS or TEAM_STEPS
        for team, T in steps.items():
            if str(team) in short and T.get("attG") and T.get("att"):
                rat[short[str(team)]] = {"att": round(T["attG"] ** w * T["att"] ** (1 - w), 4), "def": round(T["defG"] ** w * T["def"] ** (1 - w), 4)}
        if rat:
            lg = float(np.mean([T["leagueGoals"] for T in steps.values() if T.get("leagueGoals")]))
            payload["ratings"] = rat
            payload["ratingLeague"] = round(lg, 3)
            payload["ratingHome"] = round(float(np.exp(-CONC_COEF.get("home", -0.18) / 2)), 4)  # half the home edge each way
            payload["ratingMix"] = w
            payload["ratingWindow"] = [FDR_HISTORY, FDR_HL] if FDR_STEPS else [TEAM_HISTORY, HL_TEAM]
    except Exception as e:
        print(f"FDR ratings not added ({e})")
    if df is not None:
        try:
            payload.update(fdr_strength(df, res))
        except Exception as e:  # the page falls back to the model's coming matches
            print(f"FDR strength not added ({e})")
    return payload


def fdr_strength(df: pd.DataFrame, res: pd.DataFrame) -> dict:
    """Each club's season so far, per match: real goals and xG, for and against, and the league's home advantage
    (real goals and xG mixed half and half). The FDR page ranks the clubs on this mix."""
    hist = df[~df["future"] & (df["season"] == CURRENT_SEASON) & df["minutes"].notna()]
    fx = hist.groupby(["fixture", "team", "opp"], as_index=False).agg(xg=("expected_goals", "sum"), gf=("gf", "first"), home=("was_home", "first"))
    fx["gf"] = fx["gf"].fillna(0.0)
    fx = fx.merge(fx[["fixture", "team", "xg", "gf"]].rename(columns={"team": "opp", "xg": "xga", "gf": "ga"}), on=["fixture", "opp"], how="left")
    short = dict(zip(res["team"].astype(str), res["team_short"].astype(str)))
    teams = {}
    for team, g in fx.groupby("team"):
        if str(team) in short:
            teams[short[str(team)]] = {"n": int(len(g)), "gf": round(float(g["gf"].mean()), 3), "ga": round(float(g["ga"].mean()), 3),
                                        "xg": round(float(g["xg"].mean()), 3), "xga": round(float(g["xga"].mean()), 3)}
    mix = 0.5 * fx["gf"] + 0.5 * fx["xg"]
    home_adv = float(mix[fx["home"] == 1].mean() / mix[fx["home"] == 0].mean())
    return {"strength": teams, "homeAdv": round(home_adv, 3), "mixGoals": 0.5}


def cup_minutes(fx: dict, offline: bool) -> dict:
    """{FotMob match id: {"teams": {team name: {player name: minutes}}}} for every finished cup or European match of a
    Premier League club, read once from FotMob's player stats and kept in CUP_MINUTES. For reference on the Minutes
    page only: the minutes formula does not use them."""
    store = json.loads(CUP_MINUTES.read_text(encoding="utf-8")) if CUP_MINUTES.exists() else {}
    want = {str(m["mid"]) for t in fx["teams"] for m in t["matches"] if m["comp"] in CUP_CODES and m.get("score") is not None and m.get("mid")}
    lg = {str(m["mid"]): m.get("lg") for t in fx["teams"] for m in t["matches"] if m.get("mid")}
    fetched = 0
    for mid in sorted(want - set(store)):
        if offline:
            break
        if mid.startswith("e"):  # an ESPN match
            try:
                store[mid] = {"teams": espn_match_minutes(lg.get(mid) or "", mid[1:])}
                fetched += 1
            except Exception as e:
                print(f"ESPN match {mid} not read ({e})")
            time.sleep(0.3)
            continue
        try:
            d = _fotmob_get("matchDetails", {"matchId": mid})
        except Exception as e:
            print(f"FotMob match {mid} not read ({e})")
            continue
        teams = {}
        for ps in ((d.get("content") or {}).get("playerStats") or {}).values():
            mins = None
            for blk in ps.get("stats") or []:
                v = ((blk.get("stats") or {}).get("Minutes played") or {}).get("stat", {}).get("value")
                if v is not None:
                    mins = int(v)
                    break
            if mins is not None and ps.get("name"):
                teams.setdefault(ps.get("teamName") or "", {})[ps["name"]] = mins
        store[mid] = {"teams": teams}
        fetched += 1
        time.sleep(0.4)
    if fetched:
        CUP_MINUTES.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"Cup minutes: {len(want)} finished cup matches, {fetched} read now")
    return store


def gw_of_time(t, gws: list[dict]) -> int | None:
    """The gameweek whose window (its deadline up to the next one) a kick-off falls in."""
    if not t:
        return None
    k = pd.Timestamp(t)
    k = k.tz_localize("UTC") if k.tzinfo is None else k
    dl = [(g["gw"], pd.Timestamp(g["deadline"])) for g in sorted(gws, key=lambda g: g["gw"])]
    for (g, d), nxt in zip(dl, dl[1:] + [(None, None)]):
        if k >= d and (nxt[1] is None or k < nxt[1]):
            return g
    return None


INTL_MINUTES = Path("intl_minutes.json")  # FotMob national-team matches of Premier League players, kept in the repo
INTL_BATCH, INTL_AGE_H, INTL_FROM = 160, 20, "2026-07-01"


def intl_minutes(cache: Path, offline: bool) -> dict:
    """{FotMob player id: {name, club, fetched, matches: {match id: [kick-off, opponent, minutes, competition, nation]}}}:
    national-team matches from each player's FotMob page (its recent matches), refreshed a batch at a time (the
    players read longest ago first) and kept in INTL_MINUTES, since a page only lists the last few matches. For
    reference on the Minutes page only."""
    store = json.loads(INTL_MINUTES.read_text(encoding="utf-8")) if INTL_MINUTES.exists() else {}
    mf = cache / "fotmob" / "members.json"
    members = json.loads(mf.read_text()) if mf.exists() else {}
    now = time.time()
    todo = []
    for club, ms in members.items():
        for name, fid, nat, cname in ms:
            rec = store.setdefault(str(fid), {"name": name, "club": club, "fetched": 0, "matches": {}})
            rec.update(name=name, club=club, nat=nat)
            if now - rec["fetched"] > INTL_AGE_H * 3600:
                todo.append(str(fid))
    todo.sort(key=lambda k: store[k]["fetched"])
    fetched = 0
    for fid in todo[:INTL_BATCH]:
        if offline:
            break
        if fid.startswith("e"):  # an ESPN player
            try:
                store[fid]["matches"].update(espn_intl(cache, fid[1:], store[fid].get("nat") or ""))
                store[fid]["fetched"] = now
                fetched += 1
            except Exception as e:
                print(f"ESPN player {fid} not read ({e})")
            continue
        try:
            d = _fotmob_get("playerData", {"id": fid})
        except Exception as e:
            print(f"FotMob player {fid} not read ({e})")
            continue
        rec = store[fid]
        nat = rec.get("nat")
        for m in d.get("recentMatches") or []:
            t = (m.get("matchDate") or {}).get("utcTime") or ""
            if t < INTL_FROM or not m.get("id"):
                continue
            if not ((nat and m.get("teamId") == nat) or (not nat and "national" in str(m.get("leagueName", "")).lower())):
                continue
            rec["matches"][str(m["id"])] = [t, m.get("opponentTeamName") or "", int(m.get("minutesPlayed") or 0), m.get("leagueName") or "", m.get("teamName") or ""]
        rec["fetched"] = now
        fetched += 1
        time.sleep(0.35)
    if fetched or todo:
        INTL_MINUTES.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"International minutes: {len(store)} players, {fetched} read now, {max(0, len(todo) - fetched)} left for later runs")
    return store


def _fm_find(p: dict, names: dict):
    """The value for this FPL player in a {FotMob name: value} map of his club, or None."""
    full = _name_key(p.get("fullName") or p["name"])
    # exact full name first, then first and last name, then the web name inside the FotMob name; a loose match
    # counts only when it fits one player alone (Conor Bradley is not Bradley Barcola)
    for test in (lambda n: _name_key(n) == full,
                 lambda n: _name_key(n).split()[-1:] == full.split()[-1:] and _name_key(n).split()[:1] == full.split()[:1],
                 # every word of the FotMob name is in his full name, and his web name is in it: "Gabriel Magalhães"
                 lambda n: set(_name_key(n).split()) <= set(full.split()) and set(_name_key(p["name"]).split()) <= set(_name_key(n).split())):
        hits = [n for n in names if test(n)]
        if len(hits) == 1:
            return names[hits[0]]
        if len(hits) > 1:
            return None
    return None


def intl_tables(store: dict, players: dict) -> dict:
    """Per player, his national-team matches this season: [[nation, opponent, minutes, kick-off, competition]]."""
    by_club = {}
    for rec in store.values():  # every squad member, so a name is matched against the whole squad
        by_club.setdefault(rec.get("club"), {})[rec["name"]] = rec.get("matches") or {}
    out = {}
    for p in players.values():
        ms = _fm_find(p, by_club.get(p["team"], {}))
        if ms:
            out[p["id"]] = sorted(([nat, _club_short(opp), mins, t, comp] for t, opp, mins, comp, nat in ms.values()), key=lambda x: x[3])
    return out


def cup_tables(fx: dict, store: dict, boot: dict, players: dict) -> tuple[dict, dict]:
    """Per player, cup and European minutes in each past gameweek window ([competition, opponent, minutes, kick-off]); per
    club, cup and European matches still to come in each gameweek window ([competition, opponent, kick-off])."""
    by_name = {t["name"]: t for t in boot["teams"]}
    squads = {}
    for p in players.values():
        squads.setdefault(p["team"], []).append(p)
    past, nxt = {}, {}
    for t in fx["teams"]:
        squad = squads.get(t["short"], [])
        for m in t["matches"]:
            if m["comp"] not in CUP_CODES:  # league, friendlies, Community Shield, Super Cup
                continue
            gw = gw_of_time(m.get("t"), fx["gws"])
            if gw is None and m.get("t") and fx["gws"] and pd.Timestamp(m["t"]) < pd.Timestamp(min(fx["gws"], key=lambda g: g["gw"])["deadline"]):
                gw = 0  # before the first deadline: European qualifiers in the summer
            if gw is None:
                continue
            opp = m["oppShort"].upper() if m["home"] else m["oppShort"].lower()
            if m.get("score") is None:
                nxt.setdefault(t["short"], {}).setdefault(str(gw), []).append([m["comp"], opp, m.get("t")])
                continue
            rec = store.get(str(m.get("mid"))) or {}
            # this club's side in FotMob's names: the one whose players match the squad best
            sides = rec.get("teams") or {}
            def hits(names):
                return sum(1 for p in squad for n in names if _name_key(n).split()[-1:] == _name_key(p.get("fullName") or p["name"]).split()[-1:])
            side = max(sides.values(), key=hits, default={}) if sides else {}
            for p in squad:
                mins = _fm_find(p, side) or 0  # not in the match squad (or a name that fits two players): 0
                past.setdefault(p["id"], {}).setdefault(str(gw), []).append([m["comp"], opp, int(mins), m.get("t")])
    return past, nxt


# ---------------------------------------------------------------- ESPN (public JSON of espn.com), since FotMob needs a token
ESPN_SITE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
ESPN_WEB = "https://site.web.api.espn.com/apis/site/v2/sports/soccer"
ESPN_COMPS = {"uefa.champions": "UCL", "uefa.champions_qual": "UCL", "uefa.europa": "UEL", "uefa.europa_qual": "UEL",
              "uefa.europa.conf": "UECL", "uefa.europa.conf_qual": "UECL", "eng.league_cup": "EFL", "eng.fa": "FAC"}
ESPN_AGE_H = 6  # club schedules and squads are read again after this long


def _espn(url: str) -> dict:
    return json.loads(_get(url))


def espn_clubs(cache: Path, boot: dict, offline: bool) -> dict:
    """{FPL team id: {"espn": id, "fixtures": [ESPN events, past and to come, every competition], "roster": [[ESPN
    athlete id, name, citizenship]]}} for the 20 Premier League clubs, kept 6 hours in the cache."""
    f = cache / "espn" / "clubs.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists() and (offline or time.time() - f.stat().st_mtime < ESPN_AGE_H * 3600):
        return {int(k): v for k, v in json.loads(f.read_text()).items()}
    if offline:
        return {}
    out = {}
    try:
        teams = [t["team"] for t in _espn(f"{ESPN_SITE}/eng.1/teams")["sports"][0]["leagues"][0]["teams"]]
    except Exception as e:
        print(f"ESPN teams not read ({e})")
        return {}
    by_key = {_club(t["name"]): t for t in boot["teams"]}
    by_key.update({_club(t["short_name"]): t for t in boot["teams"]})
    for et in teams:
        ft = by_key.get(_club(et.get("displayName") or "")) or by_key.get(_club(et.get("shortDisplayName") or "")) or by_key.get(_club(et.get("name") or ""))
        if not ft:
            print(f"ESPN team {et.get('displayName')}: no FPL club")
            continue
        rec = {"espn": et["id"], "fixtures": [], "roster": []}
        for fixture in ("false", "true"):
            try:
                rec["fixtures"] += _espn(f"{ESPN_WEB}/all/teams/{et['id']}/schedule?fixture={fixture}").get("events") or []
            except Exception as e:
                print(f"ESPN schedule {et.get('displayName')} not read ({e})")
            time.sleep(0.3)
        try:
            rec["roster"] = [[a["id"], a.get("displayName"), (a.get("citizenship") or (a.get("citizenshipCountry") or {}).get("name") or "")]
                             for a in _espn(f"{ESPN_SITE}/eng.1/teams/{et['id']}/roster").get("athletes") or []]
        except Exception as e:
            print(f"ESPN roster {et.get('displayName')} not read ({e})")
        out[ft["id"]] = rec
        time.sleep(0.3)
    if out:
        f.write_text(json.dumps(out, ensure_ascii=False))
    print(f"ESPN: {len(out)} clubs, {sum(len(v['fixtures']) for v in out.values())} matches, {sum(len(v['roster']) for v in out.values())} players")
    return out


def espn_fixture_rows(rec: dict, espn_id: str, key_short: dict) -> list:
    """Cup and European matches of one club from its ESPN schedule, in club_fixtures' form."""
    rows, seen = [], set()
    for e in rec.get("fixtures") or []:
        lg = e.get("league") if isinstance(e.get("league"), dict) else {}
        comp = ESPN_COMPS.get(lg.get("slug") or "")
        if not comp or e.get("id") in seen:
            continue
        seen.add(e.get("id"))
        c = (e.get("competitions") or [{}])[0]
        sides = c.get("competitors") or []
        me = next((x for x in sides if str((x.get("team") or {}).get("id")) == str(espn_id)), None)
        opp = next((x for x in sides if x is not me), None)
        if not me or not opp:
            continue
        st = ((c.get("status") or e.get("status") or {}).get("type") or {})
        done = bool(st.get("completed"))
        sc = lambda x: (x.get("score") or {}).get("displayValue") if isinstance(x.get("score"), dict) else x.get("score")
        home = me.get("homeAway") == "home"
        h, a = (me, opp) if home else (opp, me)
        name = (opp.get("team") or {}).get("displayName") or "TBC"
        rows.append({"t": e.get("date"), "comp": comp, "opp": name, "oppShort": key_short.get(_euro_key(name)) or _club_short(name), "home": home,
                     "score": f"{sc(h)} - {sc(a)}" if done else None, "stage": (c.get("type") or {}).get("abbreviation") or "", "mid": f"e{e['id']}",
                     "lg": lg.get("slug")})
    return rows


ESPN_CLUB_SLUGS = ("eng.", "uefa.champions", "uefa.europa", "club.", "friendly.", "esp.", "ita.", "ger.", "fra.", "ned.", "por.", "sco.", "usa.", "ksa.", "tur.")
ESPN_INTL_NAMES = {"fifa.friendly": "Friendly", "uefa.nations": "Nations League", "fifa.world": "World Cup", "uefa.euro": "Euro",
                   "fifa.worldq.uefa": "WC qualifier", "uefa.euroq": "Euro qualifier"}


def espn_summary(cache: Path, slug: str, eid: str, want_pos: bool = False) -> dict:
    """An ESPN match: {"t": kick-off, "done": finished, "teams": {team: {athlete id: [name, minutes]}}}, kept in the cache once finished."""
    f = cache / "espn" / f"ev_{eid}.json"
    if f.exists():
        old = json.loads(f.read_text())
        if "pos" in old or not want_pos:
            return old
    d = _espn(f"{ESPN_SITE}/{slug}/summary?event={eid}")
    comp = ((d.get("header") or {}).get("competitions") or [{}])[0]
    st = (comp.get("status") or {}).get("type") or {}
    detail = str(st.get("detail") or "")
    end = 120 if any(k in detail.upper() for k in ("AET", "PEN", "EXTRA")) else 90
    out = {"t": comp.get("date"), "done": bool(st.get("completed")), "teams": {}}
    for r in d.get("rosters") or []:
        team = (r.get("team") or {}).get("displayName") or ""
        out["teams"][team] = {str((p.get("athlete") or {}).get("id")): [(p.get("athlete") or {}).get("displayName"), _espn_mins(p, end)] for p in r.get("roster") or [] if p.get("athlete")}
        # starters' places (ESPN's slot names, read with the formation), for the likely XI
        out.setdefault("pos", {})[str((r.get("team") or {}).get("id"))] = {
            (p.get("athlete") or {}).get("displayName"): [(p.get("position") or {}).get("abbreviation"), r.get("formation")]
            for p in r.get("roster") or [] if p.get("starter") and p.get("athlete")}
    if out["done"]:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(out, ensure_ascii=False))
    return out


def espn_place(abbr: str | None, formation: str | None) -> int | None:
    """An ESPN starter's slot (G, RB, CD-L, LM, AM-R, CF-L, F...) as a FotMob position id. ESPN names midfield slots by
    the formation: in a 4-2-3-1 its LM and RM are the two holding midfielders, in a 4-3-3 the side central ones, in a
    back three the wing-backs."""
    a, fm = str(abbr or ""), str(formation or "")
    base = {"G": 11, "RB": 32, "CD-R": 34, "CD": 35, "CD-L": 36, "LB": 38, "RWB": 51, "LWB": 59, "DM": 65, "DM-R": 64, "DM-L": 66,
            "RM": 71, "CM-R": 73, "CM": 75, "CM-L": 77, "LM": 79, "RW": 83, "AM-R": 84, "AM": 85, "AM-L": 86, "LW": 87,
            "RF": 83, "LF": 87, "CF-R": 104, "CF": 115, "F": 115, "CF-L": 106}
    if a not in base:
        return None
    parts = [int(x) for x in fm.split("-") if x.isdigit()]
    if parts and parts[0] == 5 and a in ("RB", "LB"):
        return 51 if a == "RB" else 59
    if parts and parts[0] == 3 and a in ("RM", "LM"):
        return 51 if a == "RM" else 59
    if len(parts) >= 3 and parts[0] == 3 and parts[1] == 4 and a in ("CM-R", "CM-L"):  # 3-4-x: the central pair
        return 64 if a == "CM-R" else 66
    if fm.startswith("3-4-2") and a in ("CF-R", "CF-L"):  # the two behind the striker
        return 84 if a == "CF-R" else 86
    if fm.startswith("4-2-3") and a in ("RM", "LM"):
        return 64 if a == "RM" else 66
    if fm.startswith("4-2-3") and a in ("AM-R", "AM-L"):  # the wide men of the three behind the striker
        return 83 if a == "AM-R" else 87
    if fm in ("4-3-3", "4-1-2-3", "4-2-1-3") and a in ("RM", "LM", "CM"):
        return {"RM": 73, "LM": 77, "CM": 65}[a]
    return base[a]


def _espn_mins(p: dict, end: int) -> int:
    sub = None
    for pl in p.get("plays") or []:
        if pl.get("substitution"):
            m = re.match(r"(\d+)", str((pl.get("clock") or {}).get("displayValue") or ""))
            if m:
                sub = min(end, int(m.group(1)))
                break
    if p.get("starter"):
        return sub if p.get("subbedOut") and sub is not None else end
    if p.get("subbedIn") and sub is not None:
        return max(1, end - sub)
    return 0


def espn_intl(cache: Path, aid: str, nat: str) -> dict:
    """A player's national-team matches since INTL_FROM from his ESPN event log: {"e<id>": [kick-off, opponent,
    minutes, competition, nation]}."""
    d = _espn(f"https://sports.core.api.espn.com/v2/sports/soccer/athletes/{aid}/eventlog?limit=100")
    out = {}
    for it in (d.get("events") or {}).get("items") or []:
        m = re.search(r"/leagues/([^/]+)/events/(\d+)", str((it.get("event") or {}).get("$ref") or ""))
        if not m or m.group(1).startswith(ESPN_CLUB_SLUGS):
            continue
        slug, eid = m.groups()
        try:
            ev = espn_summary(cache, slug, eid)
        except Exception as e:
            print(f"ESPN match {eid} not read ({e})")
            continue
        if not ev.get("done") or str(ev.get("t") or "") < INTL_FROM:
            continue
        mine = next(((team, row) for team, row in ev["teams"].items() if str(aid) in row), None)
        if not mine:
            continue
        team, row = mine
        opp = next((t for t in ev["teams"] if t != team), "")
        out[f"e{eid}"] = [ev["t"], opp, int(row[str(aid)][1] or 0), ESPN_INTL_NAMES.get(slug, slug), team or nat]
        time.sleep(0.2)
    return out


def espn_match_minutes(slug: str, eid: str) -> dict:
    """{team name: {player name: minutes}} of a finished match from ESPN's summary: a starter plays to the end or his
    substitution, a substitute from his. 120 minutes when it went to extra time."""
    d = _espn(f"{ESPN_SITE}/{slug}/summary?event={eid}")
    detail = str((((d.get("header") or {}).get("competitions") or [{}])[0].get("status") or {}).get("type", {}).get("detail") or "")
    end = 120 if any(k in detail.upper() for k in ("AET", "PEN", "EXTRA")) else 90
    def minute(p):
        for pl in p.get("plays") or []:
            if pl.get("substitution"):
                v = str((pl.get("clock") or {}).get("displayValue") or "")
                m = re.match(r"(\d+)", v)
                if m:
                    return min(end, int(m.group(1)))
        return None
    out = {}
    for r in d.get("rosters") or []:
        team = (r.get("team") or {}).get("displayName") or ""
        mins = {}
        for p in r.get("roster") or []:
            name = (p.get("athlete") or {}).get("displayName")
            if not name:
                continue
            m = minute(p)
            if p.get("starter"):
                mins[name] = m if p.get("subbedOut") and m is not None else end
            elif p.get("subbedIn") and m is not None:
                mins[name] = max(1, end - m)
            else:
                mins[name] = 0
        out[team] = mins
    return out


def club_fixtures(cache: Path, offline: bool) -> dict:
    """{"gws": [{gw, deadline}], "teams": [{name, short, matches: [{t, comp, opp, oppShort, home, score, gw, stage}]}]}"""
    boot = _api("bootstrap-static/", cache, offline)
    fpl_fx = _api("fixtures/", cache, offline)
    teams = {t["id"]: t for t in boot["teams"]}
    by_name = {t["name"]: t for t in boot["teams"]}
    key_short = {_euro_key(t["name"]): t["short_name"] for t in boot["teams"]}
    key_short.update({_euro_key(k): by_name[v]["short_name"] for k, v in EURO_ALIASES.items() if v in by_name})
    key_short.update({_euro_key(k): by_name[v]["short_name"] for k, v in FOTMOB_TEAMS.items() if v in by_name})
    out = {t["id"]: [] for t in boot["teams"]}
    for f in fpl_fx:
        for side, opp, home in (("team_h", "team_a", True), ("team_a", "team_h", False)):
            o = teams[f[opp]]
            score = f"{f['team_h_score']} - {f['team_a_score']}" if f.get("finished") and f.get("team_h_score") is not None else None
            out[f[side]].append({"t": f.get("kickoff_time"), "comp": "PL", "opp": o["name"], "oppShort": o["short_name"], "home": home,
                                 "score": score, "gw": f.get("event")})
    folder = cache / "fotmob"
    folder.mkdir(parents=True, exist_ok=True)
    note = ""
    try:
        idx = folder / "league_table.json"
        if offline or (idx.exists() and time.time() - idx.stat().st_mtime < 6 * 3600):
            table = json.loads(idx.read_text())
        else:
            table = [(t["id"], t["name"]) for t in _fotmob_get("leagues", {"id": FOTMOB_LEAGUE, "ccode3": "GBR"})["table"][0]["data"]["table"]["all"]]
            idx.write_text(json.dumps(table))
    except Exception as e:
        table, note = [], f"FotMob not read ({e}): only league matches are shown"
        print(note)
    missed, lineups, members = [], {}, {}
    for fm_id, fm_name in table:
        t = by_name.get(FOTMOB_TEAMS.get(fm_name, fm_name)) or next((x for x in boot["teams"] if _name_key(x["name"]).split()[0] == _name_key(fm_name).split()[0]), None)
        if not t:
            missed.append(fm_name)
            continue
        f = folder / f"team_{fm_id}.json"
        data = None
        if offline or (f.exists() and time.time() - f.stat().st_mtime < 6 * 3600):
            data = json.loads(f.read_text()) if f.exists() else None
        else:
            try:
                d = _fotmob_get("teams", {"id": fm_id, "ccode3": "GBR"})
                fxs = ((d.get("fixtures") or {}).get("allFixtures") or {}).get("fixtures") or []
                data = {"fixtures": fxs, "lineup": None,
                        "roles": {m["name"]: m.get("positionIds") or "" for g in ((d.get("squad") or {}).get("squad") or []) for m in g.get("members") or [] if m.get("name")},
                        "members": [[m["name"], m.get("id"), m.get("nationalTeamId"), m.get("cname")] for g in ((d.get("squad") or {}).get("squad") or [])
                                    for m in g.get("members") or [] if m.get("name") and m.get("id") and (m.get("role") or {}).get("key") != "coach"]}
                # the line-up of the club's last league match (a cup side is often rotated)
                lm = [m for m in fxs if (m.get("tournament") or {}).get("name") == "Premier League" and (m.get("status") or {}).get("finished")]
                if lm:
                    lm = lm[-1]
                    md = _fotmob_get("matchDetails", {"matchId": lm["id"]})
                    lu = ((md.get("content") or {}).get("lineup") or {})
                    side = next((x for x in (lu.get("homeTeam"), lu.get("awayTeam")) if x and x.get("id") == fm_id), None)
                    if side and side.get("starters"):
                        data["lineup"] = {"formation": side.get("formation"),
                                          "match": {"home": (lm.get("home") or {}).get("name"), "away": (lm.get("away") or {}).get("name"), "t": (lm.get("status") or {}).get("utcTime")},
                                          "starters": [{"name": x.get("name"), "pid": x.get("positionId"), "x": (x.get("verticalLayout") or {}).get("x"),
                                                        "y": (x.get("verticalLayout") or {}).get("y")} for x in side["starters"]]}
                    time.sleep(0.4)
                f.write_text(json.dumps(data))
                time.sleep(0.4)
            except Exception as e:
                print(f"FotMob team {fm_name} not read ({e})")
                data = json.loads(f.read_text()) if f.exists() else None
                if data is None:
                    missed.append(fm_name)
        if isinstance(data, dict):
            members[t["short_name"]] = data.get("members") or []
            if (data.get("lineup") or {}).get("starters"):
                lineups[t["short_name"]] = dict(data["lineup"], roles=data.get("roles") or {})
            data = data.get("fixtures")
        for m in data or []:
            tour = (m.get("tournament") or {}).get("name") or ""
            st = m.get("status") or {}
            if tour in ("Premier League", "Community Shield", "Club Friendlies") or st.get("cancelled"):
                continue
            home = (m.get("home") or {}).get("id") == fm_id
            opp = (m.get("away") if home else m.get("home")) or {}
            name = opp.get("name") or "TBC"
            short = key_short.get(_euro_key(name)) or _club_short(name)
            out[t["id"]].append({"t": st.get("utcTime"), "comp": CLUB_COMPS.get(tour, tour), "opp": name, "oppShort": short, "home": home,
                                 "score": st.get("scoreStr") if st.get("finished") else None, "stage": (m.get("tournament") or {}).get("stage") or "", "mid": m.get("id")})
    if not table:  # FotMob not readable: cup and European matches, squads from ESPN
        clubs = espn_clubs(cache, boot, offline)
        for tid, rec in clubs.items():
            if tid in out:
                out[tid] += espn_fixture_rows(rec, rec["espn"], key_short)
                members[teams[tid]["short_name"]] = [[name, f"e{aid}", nat, nat] for aid, name, nat in rec.get("roster") or []]
        if clubs:
            note = ""
            missed = [t["name"] for i, t in teams.items() if i not in clubs]
        # each club's last league line-up from the Premier League site (tools/pl_archive.py)
        llf = Path(__file__).resolve().parent / "archive" / "pl" / "last_lineups.json"
        if llf.exists():
            by_key = {_club(t["name"]): t for t in boot["teams"]}
            for club, lu in json.loads(llf.read_text(encoding="utf-8")).items():
                t = by_key.get(_club(club))
                if t and lu.get("starters"):
                    lineups[t["short_name"]] = dict(lu, roles=lu.get("roles") or {})
        # their places in this season's cup and European matches (ESPN), after the league ones
        for tid, rec in clubs.items():
            short = teams[tid]["short_name"]
            if short not in lineups:
                continue
            cup, used, ncup = {}, {}, 0
            for e in rec.get("fixtures") or []:
                lg = e.get("league") if isinstance(e.get("league"), dict) else {}
                slug = lg.get("slug") or ""
                c = (e.get("competitions") or [{}])[0]
                done = bool((((c.get("status") or e.get("status") or {}).get("type")) or {}).get("completed"))
                if slug not in ESPN_COMPS or not done or str(e.get("date") or "") < f"{CURRENT_SEASON[:4]}-07-01":
                    continue
                try:
                    sm = espn_summary(cache, slug, str(e["id"]), want_pos=not offline)
                except Exception as ex:
                    print(f"ESPN line-up {e.get('id')} not read ({ex})")
                    continue
                starts = (sm.get("pos") or {}).get(str(rec["espn"])) or {}
                for nm, (abbr, fm) in starts.items():
                    pid = espn_place(abbr, fm)
                    if nm and pid:
                        cc = cup.setdefault(nm, {})
                        cc[pid] = cc.get(pid, 0) + 1
                # each player's cup minutes: [matches played, starts, minutes, minutes in his starts]
                side = next((v for v in (sm.get("teams") or {}).values() if set(starts) & {x[0] for x in v.values()}), None)
                if side:
                    ncup += 1
                    for nm, mins in side.values():
                        if nm and mins:
                            u = used.setdefault(nm, [0, 0, 0, 0])
                            u[0] += 1
                            u[2] += mins
                            if nm in starts:
                                u[1] += 1
                                u[3] += mins
            lineups[short]["cup"] = {"n": ncup, "players": used}
            rl = lineups[short].setdefault("roles", {})
            for nm, cc in cup.items():
                have = [x for x in str(rl.get(nm) or "").split(",") if x]
                more = [str(k) for k, _ in sorted(cc.items(), key=lambda kv: -kv[1]) if str(k) not in have]
                rl[nm] = ",".join(have + more)
            if cup:
                print(f"Likely XI {short}: places from {len(cup)} players' cup starts")
    if missed:
        print(f"Club fixtures: no cup matches for {', '.join(missed)}")
    for ms in out.values():
        ms.sort(key=lambda m: m["t"] or "9999")
    (folder / "lineups.json").write_text(json.dumps(lineups, ensure_ascii=False))
    (folder / "members.json").write_text(json.dumps(members, ensure_ascii=False))
    n = sum(len(v) for v in out.values())
    print(f"Club fixtures: {n} matches for {len(out)} teams, " + ", ".join(f"{c} {sum(m['comp'] == c for v in out.values() for m in v)}" for c in ["PL", *dict.fromkeys(CLUB_COMPS.values())]))
    return {"updatedAt": int(time.time() * 1000), "note": note,
            "gws": [{"gw": e["id"], "deadline": e["deadline_time"], "current": bool(e.get("is_current")), "next": bool(e.get("is_next"))} for e in boot["events"]],
            "teams": [{"name": t["name"], "short": t["short_name"], "matches": out[t["id"]]} for t in sorted(boot["teams"], key=lambda t: t["name"])]}


# ---------------------------------------------------------------- team news (FPL's own player news)
YELLOW_LIMITS = ((19, 5), (32, 10), (38, 15))  # yellow cards by the end of these gameweeks that bring a ban


XI_KEEP = 45  # a player from the last line-up keeps his place if we expect at least this many minutes from him
XI_SWAP = 10
# FotMob position ids -> role. Ids on the pitch from the keeper out: 32 right back ... 38 left back, 51-59 / 62, 68
# wing-backs, 63-67 holding midfield, 71-72 right midfield, 73-77 central midfield, 78-79 left midfield, 82-83 right
# wing, 84-86 attacking midfield, 87-88 left wing, 100+ strikers.


def ROLE_OF(pid) -> str:
    """FotMob position id -> role, with the side for central places (RCB/CB/LCB, RDM/DM/LDM, RCM/CM/LCM, RAM/AM/LAM,
    RST/ST/LST): FotMob numbers each line from the team's right to its left."""
    pid = int(pid or 0)
    if pid <= 11:
        return "GK"
    if pid < 40:
        return {32: "RB", 33: "RCB", 34: "RCB", 35: "CB", 36: "LCB", 37: "LCB", 38: "LB"}.get(pid, "CB")
    if pid < 70:
        if pid in (51, 52, 62):
            return "RWB"
        if pid in (58, 59, 68):
            return "LWB"
        return {63: "RDM", 64: "RDM", 65: "DM", 66: "LDM", 67: "LDM"}.get(pid, "DM")
    if pid < 80:
        return {71: "RM", 72: "RM", 73: "RCM", 74: "RCM", 75: "CM", 76: "LCM", 77: "LCM", 78: "LM", 79: "LM"}.get(pid, "CM")
    if pid < 100:
        return {81: "RW", 82: "RW", 83: "RW", 84: "RAM", 85: "AM", 86: "LAM", 87: "LW", 88: "LW", 89: "LW"}.get(pid, "AM")
    return {104: "RST", 106: "LST"}.get(pid, "ST")


SIDE_BASE = {"RCB": "CB", "LCB": "CB", "RDM": "DM", "LDM": "DM", "RCM": "CM", "LCM": "CM", "RAM": "AM", "LAM": "AM", "RST": "ST", "LST": "ST"}


def role_base(r: str) -> str:
    """The role without its side (RCB -> CB); full-backs and wingers keep theirs."""
    return SIDE_BASE.get(r, r)


ROLE_NEAR = {"RB": ("RWB",), "RWB": ("RB", "RM"), "LB": ("LWB",), "LWB": ("LB", "LM"), "DM": ("CM",), "CM": ("DM", "AM"),
             "AM": ("CM",), "RM": ("RW", "RWB"), "LM": ("LW", "LWB"), "RW": ("RM", "LW"), "LW": ("LM", "RW")}


def slot_pos_role(role: str) -> str:
    return {"GK": "GK", "RB": "DEF", "LB": "DEF", "CB": "DEF", "RWB": "DEF", "LWB": "DEF", "ST": "FWD"}.get(role_base(role), "MID")  # a player outside it comes in for a starter of his position we expect at least this many fewer minutes from


_PREV_ROLES: dict | None = None
XI_CUP_WEIGHT = 0.5  # likely XI: share of his cup minutes per club cup match added to his expected minutes
XI_FLOOR_MIN = 10.0  # likely XI: minutes counted for a fit player with 0 expected minutes, at a place he has played


def prev_roles() -> dict:
    """Name key -> {FotMob position id: starts} from earlier seasons' line-ups in the archive (2025-26 so far; FotMob's
    squad positions are no longer read, and the 2024-25 archive has no line-ups)."""
    global _PREV_ROLES
    if _PREV_ROLES is None:
        _PREV_ROLES = {}
        root = Path(__file__).resolve().parent / "archive" / "fotmob"
        for season in HIST_SEASONS:
            f = root / f"{season}.json.gz"
            if not f.exists():
                continue
            try:
                for m in json.loads(gzip.decompress(f.read_bytes())).values():
                    for side in ((m.get("lineup") or {}).get("home") or {}, (m.get("lineup") or {}).get("away") or {}):
                        for st in side.get("starters") or []:
                            if len(st) >= 3 and st[1] and st[2]:
                                c = _PREV_ROLES.setdefault(_name_key(st[1]), {})
                                c[int(st[2])] = c.get(int(st[2]), 0) + 1
            except Exception as e:
                print(f"Earlier line-ups {season} not read ({e})")
    return _PREV_ROLES


def _prev_roles_of(p: dict) -> list[str]:
    """His roles from earlier seasons, most started first: his name matched as in likely_xi (one clear match only)."""
    pr = prev_roles()
    if not pr:
        return []
    full, short = _name_key(p.get("fullName") or p["name"]), _name_key(p["name"])
    hit = pr.get(full) or pr.get(short)
    if hit is None:
        # every word of the earlier name in his full name, and his short name in the earlier name (so that "João Pedro"
        # is not Costinha, João Pedro Loureiro da Costa)
        fw, sw = set(full.split()), {w for w in short.split() if len(w) > 1}
        ms = [k for k in pr if k and set(k.split()) <= fw and sw <= set(k.split())]
        hit = pr[ms[0]] if len(ms) == 1 else None
    out = []
    for pid, _ in sorted((hit or {}).items(), key=lambda kv: -kv[1]):
        r = ROLE_OF(pid)
        if r not in out:
            out.append(r)
    return out


_ROLE_HIST = None
ROLE_GROUP = {"RB": "RB", "RWB": "RB", "LB": "LB", "LWB": "LB", "RCB": "CB", "CB": "CB", "LCB": "CB",
              "RDM": "CM", "DM": "CM", "LDM": "CM", "RCM": "CM", "CM": "CM", "LCM": "CM", "RAM": "AM", "AM": "AM", "LAM": "AM",
              "RW": "RW", "RM": "RW", "LW": "LW", "LM": "LW", "RST": "ST", "ST": "ST", "LST": "ST", "GK": "GK"}


def role_history() -> dict:
    """Club -> its league matches in the archive, oldest first: each {starter's name key: (role, minutes)} (FotMob
    line-ups for 2025-26, the Premier League site's for this season; tools/role_minutes.py writes the same as a csv)."""
    global _ROLE_HIST
    if _ROLE_HIST is None:
        _ROLE_HIST = {}
        root = Path(__file__).resolve().parent / "archive" / "fotmob"
        for season in sorted(set(HIST_SEASONS) | {CURRENT_SEASON}):
            f = root / f"{season}.json.gz"
            if not f.exists():
                continue
            try:
                ms = json.loads(gzip.decompress(f.read_bytes()))
            except Exception as e:
                print(f"Line-ups {season} not read ({e})")
                continue
            for m in sorted(ms.values(), key=lambda m: int(m.get("round") or 0)):
                mins = {str(p[0]): (p[2] or {}).get("minutes_played") for p in m.get("players") or [] if len(p) >= 3}
                ev = m.get("ev") or {}
                off = {(int(x[2]), int(x[4])): min(90, int(x[0])) for x in ev.get("subs") or [] if len(x) >= 5}
                off |= {(int(x[2]), int(x[3])): min(90, int(x[0] or 0)) for x in ev.get("reds") or [] if len(x) >= 4}
                for side, home in (("home", 1), ("away", 0)):
                    sts = ((m.get("lineup") or {}).get(side) or {}).get("starters") or []
                    if not sts or not m.get(side):
                        continue
                    one = {}
                    for st in sts:
                        if len(st) >= 3 and st[1]:
                            mn = mins.get(str(st[1]))
                            one[_name_key(st[1])] = (ROLE_OF(st[2]), int(mn if mn is not None else off.get((home, int(st[0] or 0)), 90)))
                    _ROLE_HIST.setdefault(_club(m[side]), []).append(one)
    return _ROLE_HIST


def likely_xi(squad: list[dict], lineup: dict | None, gw: int, club: str | None = None) -> tuple[list[dict], str | None, dict | None]:
    """The club's last league line-up (FotMob: formation and each starter's place), every place filled with the
    players that make expected minutes times fit for the place add up to the most. Without a line-up: the keeper and
    ten outfield players with the most expected minutes, in rows by position."""
    xmin = lambda p: float((p["byGw"].get(str(gw)) or {}).get("xmin") or 0)
    full = lambda p: _name_key(p.get("fullName") or p["name"])

    def find(name):
        n = _name_key(name)
        for test in (lambda p: full(p) == n, lambda p: _name_key(p["name"]) == n, lambda p: set(n.split()) <= set(full(p).split()),
                     lambda p: set(_name_key(p["name"]).split()) <= set(n.split()) and n.split()[-1] in full(p).split(),
                     lambda p: n.split()[-1] == full(p).split()[-1], lambda p: n.split()[-1] in full(p).split()):  # "Yeremi Pino" is Yeremy Pino Santos
            hit = [p for p in squad if test(p)]
            if len(hit) == 1:
                return hit[0]
        # spelling differs: the closest whole name or surname (not any one word: "Gabriel Martinelli" is not Gabriel)
        import difflib
        best = max(((max(difflib.SequenceMatcher(None, a, b).ratio() for a in (_name_key(p["name"]), full(p), full(p).split()[-1]) for b in (n, n.split()[-1])), p) for p in squad), key=lambda x: x[0], default=(0, None))
        return best[1] if best[0] >= 0.8 else None

    row = lambda p, x, y, new, was=None: {"name": p["name"], "pos": p["position"], "xmin": round(xmin(p)), "x": x, "y": y, "new": new, "for": was}
    if not lineup or not lineup.get("starters"):
        order = {"GK": 0, "DEF": 1, "MID": 2, "FWD": 3}
        gk = sorted((p for p in squad if p["position"] == "GK"), key=xmin, reverse=True)[:1]
        rest = sorted((p for p in squad if p["position"] != "GK"), key=xmin, reverse=True)[:10]
        pick = sorted(gk + rest, key=lambda p: (order[p["position"]], -xmin(p)))
        out = []
        for pos, y in (("GK", .1), ("DEF", .32), ("MID", .58), ("FWD", .84)):
            line = [p for p in pick if p["position"] == pos]
            out += [row(p, (i + .5) / len(line), y, False) for i, p in enumerate(line)]
        return out, None, None
    # Roles from FotMob's squad list (each player's positions, best first), matched to FPL players by name.
    roles = {}
    for nm, ids in (lineup.get("roles") or {}).items():
        q = find(nm)
        if q:  # one player under two spellings: his places from both
            rs = roles.setdefault(q["id"], [])
            rs += [r for r in (ROLE_OF(int(x)) for x in str(ids).split(",") if x.strip().isdigit()) if r not in rs]
    def slot_role(st):
        """The role of a place in the line-up. FotMob gives wide forwards in a front three a striker's id, so in the
        front line the place's side decides: FotMob's x runs from the team's right (0) to its left (1)."""
        r = ROLE_OF(st["pid"])
        front = sum(1 for o in lineup["starters"] if int(o.get("pid") or 0) >= 100)
        if role_base(r) == "ST" and st.get("x") is not None:
            if front >= 3:
                return "RW" if st["x"] < 0.35 else "LW" if st["x"] > 0.65 else "ST"
            if front == 2:
                return "RST" if st["x"] < 0.5 else "LST"
        return r

    # then his places in earlier seasons, after this season's
    for q in squad:
        rs = roles.get(q["id"])
        prev = _prev_roles_of(q)
        if prev:
            roles[q["id"]] = (rs or []) + [r for r in prev if r not in (rs or [])]
    starters = [(st, find(st["name"] or "")) for st in lineup["starters"]]
    for st, q in starters:  # what he played last time is a role of his too
        if q:
            roles.setdefault(q["id"], [])
            if slot_role(st) not in roles[q["id"]]:
                roles[q["id"]].append(slot_role(st))

    last_slot = {q["id"]: slot_role(st) for st, q in starters if q}

    def fit(q, role):
        """How well he suits a place: 1 for his main FotMob position, a little less for each later one, 0.6 for a
        neighbouring role (RB and RWB, CM and DM...), 0 for none; without FotMob positions, 0.5 for any place of his FPL
        position. A little more for the very place he played last time."""
        rs = roles.get(q["id"])
        if rs is None:
            f = 0.5 if slot_pos_role(role) == q["position"] else 0  # unknown to FotMob: only when no one suits better
        elif role in rs:
            f = max(0.75, 1 - 0.07 * rs.index(role))
        elif any(role_base(r) == role_base(role) for r in rs):
            # the same place on the other side, or in the middle (a left centre back playing on the right)
            k = next(i for i, r in enumerate(rs) if role_base(r) == role_base(role))
            f = 0.9 * max(0.75, 1 - 0.07 * k)
        else:
            f = 0.6 if any(role_base(role) in ROLE_NEAR.get(role_base(r), ()) for r in rs) else 0
        if role == "GK" or q["position"] == "GK":
            f = f if role == "GK" and q["position"] == "GK" else 0
        elif f <= 0:  # never a place left empty: when no one has played it, a player of its FPL position, else anyone
            f = 0.25 if slot_pos_role(role) == q["position"] else 0.1
        return f * (1.08 if last_slot.get(q["id"]) == role else 1)

    # The XI: every place of the last line-up filled so that expected minutes times fit add up to the most (an
    # assignment problem), so a centre back's injury can move the right back inside and bring in another right back.
    from scipy.optimize import linear_sum_assignment
    # a fit player our minutes leave at 0 (no league minutes lately, like a centre back who plays only the cups)
    # still counts as 10 minutes where he suits the place: he comes in when the regulars there are out, rather
    # than a full-back moved inside
    fit_now = lambda q: (q.get("status") or "a") == "a" and q["position"] != "GK"
    # this season's cup minutes (ESPN): the squad players a club turns to in the cups are those it turns to when
    # its regulars are out
    cupd = lineup.get("cup") or {}
    cup_n, cup = int(cupd.get("n") or 0), {}
    for nm, u in (cupd.get("players") or {}).items():
        q = find(nm)
        if q:
            c = cup.setdefault(q["id"], [0, 0, 0, 0])
            for i in range(4):
                c[i] += u[i]
    cup_share = lambda q: (cup.get(q["id"], [0, 0, 0, 0])[2] / cup_n) if cup_n else 0.0
    cands = [q for q in squad if xmin(q) > 0 or (fit_now(q) and (q["id"] in roles or q["id"] in cup))]
    slot_roles = [slot_role(st) for st, _ in starters]
    def worth(q, r):
        f = fit(q, r)
        m = xmin(q)
        if fit_now(q):
            m += XI_CUP_WEIGHT * cup_share(q)  # his cup minutes per cup match, half weight
            if m < XI_FLOOR_MIN and q["id"] in roles and f >= 0.75:
                m = XI_FLOOR_MIN
        return m * f
    value = np.array([[worth(q, r) for q in cands] for r in slot_roles]) if cands else np.zeros((len(slot_roles), 0))
    out = []
    if value.size:
        rows_i, cols_i = linear_sum_assignment(-value)
        pick = dict(zip(rows_i, cols_i))
        before = {q["id"] for _, q in starters if q}
        for k, (st, q) in enumerate(starters):
            j = pick.get(k)
            if j is None or value[k, j] <= 0:
                continue
            c = cands[j]
            o = dict(row(c, st["x"], st["y"], c["id"] not in before, None), role=slot_roles[k])
            u = cup.get(c["id"])
            if o["new"] and xmin(c) < 45 and u and u[1]:  # a stand-in: shown with his minutes in his cup starts
                o.update(xmin=min(90, round(u[3] / u[1])), cupMin=True, cupStarts=u[1])
            out.append(o)
    chosen = {o["name"] for o in out}
    # Each place's next two in line (a depth chart from the club's line-ups): his minutes started in that place over
    # the club's last 10 league matches, weighted 10-9-...-1 newest first (a start in a place of the same kind, RCB for
    # LCB, counts half), rank the rest of the fit squad (doubtful players too). The minutes the starter leaves (90 minus
    # his xMin) go to the first in line up to his own figure for the place over the last 6 matches (6-5-4-3-2-1, times
    # his chance of playing when doubtful), the rest to the second the same way; 0 minutes is not shown.
    # For the Team news page only; xMin and xPoints are not changed.
    hist = role_history().get(_club(club)) if club else None
    if hist and out:
        names = {q["id"]: {full(q), _name_key(q["name"])} for q in squad}
        seen: dict = {}

        def who(k):  # a line-up name -> the squad player (or None)
            if k not in seen:
                seen[k] = next((q for q in squad if k in names[q["id"]]), None) or find(k)
            return seen[k]

        recent = [{who(k)["id"]: v for k, v in one.items() if who(k)} for one in reversed(hist[-10:])]  # newest first

        def role_x(q, role, n):
            g = ROLE_GROUP.get(role, role)
            w = np.arange(n, 0, -1, dtype=float)[:len(recent[:n])]
            val = 0.0
            for wi, one in zip(w, recent[:n]):
                x = one.get(q["id"])
                if x:
                    val += wi * x[1] * (1.0 if x[0] == role else 0.5 if ROLE_GROUP.get(x[0], x[0]) == g else 0.0)
            return val / w.sum() if len(w) else 0.0

        def chance(q):
            if (q.get("status") or "a") == "a":
                return 1.0
            mt = re.search(r"(\d+)% chance", q.get("news") or "")
            return int(mt.group(1)) / 100 if mt else 0.5

        pool = [q for q in squad if q["name"] not in chosen and (q.get("status") or "a") in ("a", "d")]
        cap = {}  # one player in line for two places: no more in all than his starts in any place over the last 6
        for q in pool:
            w6 = np.arange(6, 0, -1, dtype=float)[:len(recent[:6])]
            cap[q["id"]] = (sum(wi * (one.get(q["id"]) or (None, 0))[1] for wi, one in zip(w6, recent[:6])) / w6.sum() if len(w6) else 0.0) * chance(q)
        for o in out:
            role = o.get("role") or ""
            ranked = [(v, q) for v, q in sorted(((role_x(q, role, 10), q) for q in pool), key=lambda x: -x[0]) if v > 0][:2]
            left = max(0.0, 90.0 - float(o["xmin"]))
            bench = []
            for v10, q in ranked:
                x6 = role_x(q, role, 6) * chance(q)
                give = min(left, x6, cap[q["id"]])
                left -= give
                cap[q["id"]] -= give
                if round(give) >= 1:
                    bench.append({"name": q["name"], "pos": q["position"], "xmin": round(give), "own": round(xmin(q)), "x6": round(x6), "x10": round(v10),
                                  "doubt": (q.get("status") or "a") == "d"})
            o["bench"] = bench
    gone = [q["name"] if q else st["name"] for st, q in starters if (q["name"] if q else st["name"]) not in chosen]
    m = lineup.get("match") or {}
    return out, lineup.get("formation"), {"home": m.get("home"), "away": m.get("away"), "t": m.get("t"), "out": gone}


def team_news(cache: Path, offline: bool, players: dict, first_gw: int) -> dict:
    """Per club: next match, a likely XI from our xMin, and FPL's news for every flagged player (out, doubtful,
    banned), plus players one yellow card away from a ban."""
    boot = _api("bootstrap-static/", cache, offline)
    fx = _api("fixtures/", cache, offline)
    teams = {t["id"]: t for t in boot["teams"]}
    by_code = {f"c{p['code']}": p for p in boot["elements"]}
    pos = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
    limit = next(((gw, n) for gw, n in YELLOW_LIMITS if first_gw <= gw), None)
    lf = cache / "fotmob" / "lineups.json"
    lineups = json.loads(lf.read_text(encoding="utf-8")) if lf.exists() else {}
    out = []
    for tid, t in sorted(teams.items(), key=lambda x: x[1]["name"]):
        nxt = sorted((f for f in fx if not f.get("finished") and f.get("event") and f["event"] >= first_gw and tid in (f["team_h"], f["team_a"])),
                     key=lambda f: (f["event"], f.get("kickoff_time") or ""))
        nm = [{"gw": f["event"], "t": f.get("kickoff_time"), "home": f["team_h"] == tid,
               "opp": teams[f["team_a"] if f["team_h"] == tid else f["team_h"]]["short_name"]} for f in nxt if f["event"] == (nxt[0]["event"] if nxt else None)]
        squad = [p for p in players.values() if p["team"] == t["short_name"]]
        xmin = lambda p: float((p["byGw"].get(str(first_gw)) or {}).get("xmin") or 0)
        xi, formation, last = likely_xi(squad, lineups.get(t["short_name"]), first_gw, t["name"])
        news, watch = [], []
        for e in boot["elements"]:
            if e["team"] != tid or e.get("status") == "u":
                continue
            item = {"name": e["web_name"], "pos": pos[e["element_type"]], "status": e.get("status"), "news": e.get("news") or "",
                    "added": e.get("news_added"), "chance": e.get("chance_of_playing_next_round"), "xmin": round(xmin(players[f"c{e['code']}"])) if f"c{e['code']}" in players else None}
            mine = players.get(f"c{e['code']}") or {}
            if e.get("status") in ("i", "d") and mine.get("status") == "a" and str(mine.get("news", "")).startswith("Played"):
                # played a full match since FPL's flag: taken as fit, listed under other news with the reason
                item.update(status="a", chance=None, news=mine["news"])
            if item["status"] in ("i", "n", "s", "d") or (item["news"] and item["status"] == "a"):
                news.append(item)
            if limit and e.get("yellow_cards", 0) == limit[1] - 1 and e.get("status") != "s":
                watch.append({"name": e["web_name"], "pos": pos[e["element_type"]], "yellows": e["yellow_cards"]})
        news.sort(key=lambda x: x["added"] or "", reverse=True)
        out.append({"name": t["name"], "short": t["short_name"], "next": nm, "xi": xi, "formation": formation, "lastXi": last, "news": news, "watch": watch,
                    "lastNews": max((x["added"] for x in news if x["added"]), default=None)})
    nev = next((e for e in boot["events"] if e["id"] == first_gw), None)
    print(f"Team news: {sum(len(t['news']) for t in out)} flagged players, {sum(len(t['watch']) for t in out)} one yellow from a ban")
    return {"updatedAt": int(time.time() * 1000), "gw": first_gw, "deadline": nev["deadline_time"] if nev else None,
            "yellowLimit": {"gw": limit[0], "cards": limit[1]} if limit else None, "teams": out}


def gw_span(a, b) -> str:
    return f"GW{a}" if int(a) == int(b) else f"GW{a}-GW{b}"


def absence_news(r: dict) -> str:
    """FPL's news for an absence, for the reasons on the Minutes page; absences filled in from Sofascore's record have
    no FPL news kept."""
    news = str(r.get("news") or "").strip()
    if not news:
        return ""
    if "from sofascore" in news.lower():
        return " (from Sofascore's injury record)"
    return f" (FPL: {news})"


INJ_EXT = os.environ.get("FPL_INJ_EXT", "1") != "0"  # recovery rule also after an injury flagged doubtful (Dec 2026)


def mark_injuries(df: pd.DataFrame, log: list[dict], admin: dict | None = None, hurt: set | None = None, covered: set | None = None) -> pd.DataFrame:
    """Flags matches inside each absence ("inj_skip"), so the formula leaves them out: the zero-minute ones for a
    logged absence, every match for one the admin added by hand (he may have gone off injured early), and for a
    logged injury the match just before it if he did not play all of it ("inj_hurt": he got hurt in it), and his
    recovery matches ("inj_rest": inside the return rule's window, under his usual minutes from before the injury)"""
    df = df.copy()
    df["inj_skip"] = False
    df["inj_hurt"] = False
    df["inj_rest"] = False
    df["inj_tac"] = False
    df["inj_note"] = ""  # what the absence was, for the reason shown on the Minutes page
    season = ~df["future"] & (df["season"] == CURRENT_SEASON) & df["minutes"].notna()
    manual_rows = set()  # matches inside an absence the admin set by hand: always left out
    # every zero-minute match inside any logged absence, or out of the matchday squad: not part of "his usual minutes before it"
    absent_rows = set()
    if INJ_EXT:
        for r0 in merged_injuries(log, admin or {"manual": [], "startOverrides": {}}):
            if r0.get("season") != CURRENT_SEASON:
                continue
            e0 = r0["endGw"] if r0.get("manual") and r0.get("endGw") is not None else (r0["returnedGw"] - 1) if r0.get("returnedGw") else 99
            absent_rows.update(df.index[season & (df["pid"] == r0["pid"]) & df["GW"].between(r0["startGw"], e0) & (df["minutes"] == 0)])
        if "squad_out" in df:
            absent_rows.update(df.index[season & df["squad_out"].fillna(False).astype(bool) & (df["minutes"] == 0)])
    for r in merged_injuries(log, admin or {"manual": [], "startOverrides": {}}):
        if r.get("season") != CURRENT_SEASON:
            continue
        end = r["endGw"] if r.get("manual") and r.get("endGw") is not None else (r["returnedGw"] - 1) if r.get("returnedGw") else 99
        rows = season & (df["pid"] == r["pid"]) & df["GW"].between(r["startGw"], end)
        if r.get("manual") and not ADMIN_ABS_SKIP:
            continue  # 30 Dec 2026 (user's rule): an absence the admin set by hand no longer takes matches out of the formula
        if r.get("manual") or not RED_SIMPLE:
            df.loc[rows if r.get("manual") else rows & (df["minutes"] == 0), "inj_skip"] = True
        if r.get("manual"):
            manual_rows.update(df.index[rows])
        span = gw_span(r["startGw"], end) if r.get("returnedGw") or (r.get("manual") and r.get("endGw") is not None) else f"GW{r['startGw']} on, not back yet"
        if r.get("manual"):  # the admin's own type and note
            admin_note = str(r.get("news") or "").strip()
            note = f"{str(r.get('type') or 'Absence')} (set by the admin), {span}" + (f": {admin_note}" if admin_note else "")
        else:
            note = f"{str(r.get('type') or 'Absence')}, {span}" + absence_news(r)
        df.loc[(rows if r.get("manual") else rows & (df["minutes"] == 0)) & (df["inj_note"].eq("") | bool(r.get("manual"))), "inj_note"] = note
        # The match he got hurt in: his last match before an injury absence, if he did not play all of it, is left out too.
        if not r.get("manual") and str(r.get("type") or "Injury").lower().startswith("injur"):
            before = df.index[season & (df["pid"] == r["pid"]) & (df["GW"] < r["startGw"])]
            if len(before):
                last = df.loc[before].sort_values(["GW", "kickoff_time"]).index[-1]
                # with the Premier League match centre for that gameweek, only a substitution for injury counts (below)
                if int(df.at[last, "GW"]) not in (covered or set()) and 0 < float(df.at[last, "minutes"]) < 90:
                    df.at[last, "inj_skip"] = True
                    df.at[last, "inj_hurt"] = True
                    df.at[last, "inj_note"] = (f"Played {int(df.at[last, 'minutes'])} minutes, his last match before the injury absence from GW{r['startGw']}"
                                               + absence_news(r) + ": taken to be the match he got hurt in")
        # Recovery: his matches back inside the return rule's window (RETURN_RULES: the first match, or up to 14 or 28
        # days after it, by how long he was out) count in the formula only when he played at least his usual minutes
        # from before the injury; a lower figure is the recovery, not his place, and is left out. Once he has played
        # his usual minutes again the recovery is over.
        # An injury flagged as doubtful (FPL's 75% after a long injury) counts too, and he is back from his first
        # match played after missing at least one, even with the flag still on (João Pedro, Dec 2026).
        typed_inj = str(r.get("type") or "Injury").lower().startswith(("injur", "ill")) if INJ_EXT else str(r.get("type") or "Injury").lower().startswith("injur")
        is_inj = typed_inj or "injur" in str(r.get("news") or "").lower()
        ret_gw, extended = r.get("returnedGw"), False
        if INJ_EXT and not r.get("manual") and is_inj and not typed_inj:  # doubtful with injury news: back at his first match after 2+ missed
            seq = df.loc[season & (df["pid"] == r["pid"]) & (df["GW"] >= r["startGw"])].sort_values(["GW", "kickoff_time"])
            zeros = 0
            for _, rr in seq.iterrows():
                if float(rr["minutes"]) == 0:
                    zeros += 1
                elif zeros >= 2:
                    g_ = int(rr["GW"])
                    if not ret_gw or g_ < int(ret_gw):
                        ret_gw, extended = g_, True
                    break
                else:
                    break
        if not r.get("manual") and is_inj and ret_gw and not RED_SIMPLE:
            mine = (df["pid"] == r["pid"]) & ~df["future"] & df["minutes"].notna()
            post = df.loc[season & mine & (df["GW"] >= ret_gw)].sort_values(["GW", "kickoff_time"])
            missed = df.loc[season & mine & df["GW"].between(r["startGw"], int(ret_gw) - 1), "kickoff_time"]
            if len(post):
                k0 = pd.to_datetime(post["kickoff_time"].iloc[0], utc=True)
                out_days = (k0 - pd.to_datetime(missed, utc=True).min()).days if len(missed) else 7
                pre = df.loc[mine & (pd.to_datetime(df["kickoff_time"], utc=True) < (pd.to_datetime(missed, utc=True).min() if len(missed) else k0))
                             & ~df["inj_skip"] & ~df["yellow_ban"].fillna(False).astype(bool)
                             & ~(df.index.isin(absent_rows) if INJ_EXT else False)].sort_values("kickoff_time")["minutes"].tail(len(MINUTE_WEIGHTS)).to_numpy(float)[::-1]
                w = np.array(MINUTE_WEIGHTS[:len(pre)], float)
                usual_pre = float(np.dot(pre, w) / w.sum()) if len(pre) else 0.0
                if extended and usual_pre < 60:  # only a regular starter's return (a backup's zeros are not an injury)
                    post = post.iloc[0:0]
                window = return_window(out_days)
                for i, row in post.iterrows():
                    since = (pd.to_datetime(row["kickoff_time"], utc=True) - k0).days
                    if i != post.index[0] and since > window:
                        break
                    if float(row["minutes"]) >= usual_pre:
                        break  # back to his usual minutes: the recovery is over, later matches count as normal
                    if float(row["minutes"]) < usual_pre:
                        df.at[i, "inj_skip"] = True
                        df.at[i, "inj_rest"] = True
                        df.at[i, "inj_note"] = (f"Reduced minutes after injury: {int(row['minutes'])} minutes "
                                                f"{'in his first match back' if i == post.index[0] else f'{since} days after his first match back'} "
                                                f"from {out_days} days out ({gw_span(r['startGw'], int(ret_gw) - 1)}), under his usual {round(usual_pre)} before it"
                                                + absence_news(r))
    # gameweeks whose matches FotMob's events cover (there, only a substitution for injury counts as getting hurt)
    df["fm_cov"] = season & df["GW"].isin(list(covered or []))
    # Taken off injured (FotMob): that match is left out, whatever came after.
    if hurt:
        keys = pd.Series(list(zip(df["pid"], df["GW"].fillna(-1).astype(int))), index=df.index)
        rows = season & keys.isin(hurt)
        df.loc[rows, "inj_skip"] = True
        df.loc[rows, "inj_hurt"] = True
        df.loc[rows, "inj_note"] = "Taken off injured after " + df.loc[rows, "minutes"].fillna(0).astype(int).astype(str) + " minutes (the Premier League match centre)"
    if TACTICAL and not RED_SIMPLE:
        keys = pd.Series(list(zip(df["pid"], df["GW"].fillna(-1).astype(int))), index=df.index)
        for (pid, gw), txt in TACTICAL.items():
            rows = season & (keys == (pid, gw)) & ~df["inj_skip"]
            df.loc[rows, ["inj_skip", "inj_tac"]] = True
            df.loc[rows, "inj_note"] = txt
    # A goalkeeper who came on for his injured team-mate: that part match says nothing of his role, left out too.
    df["gk_cover"] = False
    if "position" in df and df["inj_hurt"].any() and not RED_SIMPLE:
        gk = season & (df["position"] == "GK")
        hurt_fx = set(zip(df.loc[gk & df["inj_hurt"], "fixture"], df.loc[gk & df["inj_hurt"], "team"]))
        cover = gk & ~df["inj_hurt"] & (df["minutes"] > 0) & (df["minutes"] < 90) & pd.Series(list(zip(df["fixture"], df["team"])), index=df.index).isin(hurt_fx)
        df.loc[cover, "inj_skip"] = True
        df.loc[cover, "gk_cover"] = True
        df.loc[cover, "inj_note"] = "Came on for the injured starting goalkeeper and played " + df.loc[cover, "minutes"].fillna(0).astype(int).astype(str) + " minutes"
    # A match he got hurt in or a recovery match is left out only if it would pull his usual minutes down. Where he
    # played at least the usual minutes the formula gives without it (6-5-4-3-2-1 of his 6 counted matches before it),
    # keeping it can only raise them, so it counts as normal and is not flagged.
    cand = df.index[season & (df["inj_hurt"] | df["inj_rest"] | df["inj_tac"]) & ~df["gk_cover"] & (df["minutes"] > 0) & ~df.index.isin(list(manual_rows))]
    kept = 0
    for pid in df.loc[cand, "pid"].unique():
        g = df.loc[(df["pid"] == pid) & ~df["future"] & df["minutes"].notna()].sort_values("kickoff_time")
        for i in g.index:
            if i not in cand:
                continue
            prev = g.loc[:i].iloc[:-1]
            prev = prev.loc[~skipped(df.loc[prev.index]), "minutes"].tail(len(MINUTE_WEIGHTS)).to_numpy(float)[::-1]
            if not len(prev):
                continue
            w = MINUTE_WEIGHTS[:len(prev)]
            usual = float(np.dot(prev, w) / w.sum())
            if float(df.at[i, "minutes"]) >= usual:
                df.loc[i, ["inj_skip", "inj_hurt", "inj_rest", "inj_tac"]] = False
                df.at[i, "inj_note"] = ""
                kept += 1
    if kept:
        print(f"Hurt or recovery matches kept in the formula, at or above his usual minutes without them: {kept}")
    print(f"Matches left out as injury absences: {int(df['inj_skip'].sum())}, of them matches he got hurt in: {int(df['inj_hurt'].sum())}, recovery matches under his usual: {int(df['inj_rest'].sum())}")
    return df


def real_assists(df: pd.DataFrame) -> pd.Series:
    """Real (Opta) assists of each match row, from FotMob's goal list (archive/fotmob/goals_<season>.json.gz,
    tools/fotmob_goals.py). NaN where the match is not in the archive."""
    out = pd.Series(np.nan, index=df.index)
    web = _web_names(df)
    for season in sorted(df["season"].dropna().unique()):
        path = Path(__file__).resolve().parent / "archive" / "fotmob" / f"goals_{season}.json.gz"
        if not path.exists():
            continue
        s = df[(df["season"] == season) & ~df["future"]]
        sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
        if 0 not in sides or 1 not in sides:
            continue
        fx = {(_club(h), _club(a)): f for f, h, a in zip(sides.index, sides[1], sides[0])}
        for m in json.loads(gzip.decompress(path.read_bytes())).values():
            f = fx.get((_club(m.get("home")), _club(m.get("away"))))
            if f is None:
                continue
            rows_f = s[s["fixture"] == f]
            out.loc[rows_f.index] = out.loc[rows_f.index].fillna(0.0)
            for g in m.get("goals") or []:
                if not g[6]:
                    continue
                rows = rows_f[rows_f["was_home"] == g[2]]
                i = _one_web(g[6], rows, web)
                if i is not None:
                    out.at[i] = out.at[i] + 1
    print(f"Real assists: {int(out.notna().sum())} rows known, {int(out.sum())} assists")
    return out


def oop_from_archive(df: pd.DataFrame) -> dict:
    """Out-of-position defenders from the FotMob line-up archive, for when FotMob itself cannot be read: the same
    share as injury_subs (his last OOP_LAST league starts, newest weighted most, in a wide or attacking place)."""
    cur = df[(df["season"] == CURRENT_SEASON) & ~df["future"]]
    if cur.empty:
        return {}
    pos = fm_start_positions(cur)
    st = cur.assign(_r=pos.map(lambda v: ({103: "RW", 107: "LW"}.get(int(v)) or ROLE_OF(v)) if pd.notna(v) else None), _k=pd.to_datetime(cur["kickoff_time"], errors="coerce", utc=True))
    st = st[st["_r"].notna() & (st["position"] == "DEF")].sort_values(["pid", "_k"])
    out = {}
    for pid, g in st.groupby("pid"):
        last = list(g["_r"])[-OOP_LAST:]
        if len(last) < OOP_KNOWN:
            continue
        w = list(range(1, len(last) + 1))
        share = sum(wi for wi, r in zip(w, last) if role_base(r) in OOP_MID_ROLES) / sum(w)
        out[pid] = {"share": round(share if share > OOP_MIN_SHARE else 0.0, 3), "last": last}
    print(f"Starting places from the archive (Premier League line-ups): {len(out)} defenders; in midfield or on a wing: "
          + ", ".join(f"{k} {v['share']:.0%}" for k, v in out.items() if v["share"] > 0))
    return out


def build_features(df: pd.DataFrame, fm_oop: dict | None = None) -> pd.DataFrame:
    df = df.copy()
    if not fm_oop and df["future"].any():  # FotMob not readable: its line-ups from the archive
        try:
            fm_oop = oop_from_archive(df)
        except Exception as e:
            print(f"FotMob places from the archive not read ({e})")
    if REAL_SPLIT:
        df["real_a"] = real_assists(df)
    last_hist = df.loc[~df["future"], "t"].max()
    df["tf"] = np.where(df["future"], last_hist + 1, df["t"])  # future GWs all see the same history

    ratings, venue = team_features(df)
    fdr_steps(df)
    ratings = ratings.drop(columns="league_g")
    df = df.merge(ratings.rename(columns={"att_ratio": "team_att", "def_ratio": "team_def", "att_g_ratio": "team_att_g", "def_g_ratio": "team_def_g",
                                          "sot_att": "team_sot_att", "sot_def": "team_sot_def", "dc_made": "team_dc_made", "dc_allowed": "team_dc_allowed", "gk_ratio": "team_gk"}), on=["team", "tf"], how="left")
    df = df.merge(ratings.rename(columns={"team": "opp", "att_ratio": "opp_att", "def_ratio": "opp_def", "att_g_ratio": "opp_att_g", "def_g_ratio": "opp_def_g",
                                          "sot_att": "opp_sot_att", "sot_def": "opp_sot_def", "dc_made": "opp_dc_made", "dc_allowed": "opp_dc_allowed", "gk_ratio": "opp_gk"}), on=["opp", "tf"], how="left")
    df["home_i"] = df["was_home"].astype(int)
    df = df.merge(venue[["team", "home", "tf", "def_gv"]].rename(columns={"home": "home_i", "def_gv": "team_def_gv"}), on=["team", "home_i", "tf"], how="left")
    df["opp_home_i"] = 1 - df["home_i"]
    df = df.merge(venue[["team", "home", "tf", "att_gv"]].rename(columns={"team": "opp", "home": "opp_home_i", "att_gv": "opp_att_gv"}), on=["opp", "opp_home_i", "tf"], how="left")

    obs = ~df["future"]
    mins = df["minutes"].where(obs, 0).fillna(0)
    # Penalties: rate players on non-penalty xG and goals. Core Insights counts penalties from 2024-25; before that,
    # each match's penalties are estimated from the season's FPL penalty order.
    known = df["has_core"].fillna(False).astype(bool) & obs if "has_core" in df else pd.Series(False, index=df.index)
    teams_matches = df.loc[known].drop_duplicates(["season", "fixture", "team"]).shape[0]
    taken = (df["core_pen_scored"].fillna(0) + df["core_pen_missed"].fillna(0)).where(known, 0)
    # Each taker's penalties and misses where they are counted, for his own miss rate.
    df["pen_taken_k"], df["pen_missed_k"] = taken, df["core_pen_missed"].fillna(0).where(known, 0)
    df["league_pen_miss"] = 1 - PEN_CONVERSION  # the long-run rate: a few hundred penalties are too few to measure it better
    # Share of penalties the goalkeeper saves, where penalties are counted.
    saved = df.loc[known & (df["position"] == "GK"), "penalties_saved"].fillna(0).sum()
    df["league_pen_save"] = float(np.clip(saved / taken.sum(), 0.05, 0.3)) if taken.sum() > 200 else PEN_SAVE_SHARE
    if teams_matches > 100:
        # recent seasons count most (half the weight a season back): penalties per match have been rising
        kt = pd.to_datetime(df.loc[known, "kickoff_time"], errors="coerce", utc=True)
        tm = pd.DataFrame({"season": df.loc[known, "season"], "fixture": df.loc[known, "fixture"], "team": df.loc[known, "team"],
                           "t": taken[known], "w": 0.5 ** ((kt.max() - kt).dt.days.fillna(0) / 365.0)})
        tm = tm.groupby(["season", "fixture", "team"]).agg(t=("t", "sum"), w=("w", "first"))
        rate = float((tm["t"] * tm["w"]).sum() / tm["w"].sum())
    else:
        teams_matches = df.loc[obs].drop_duplicates(["season", "fixture", "team"]).shape[0]
        rate = df.loc[obs, "penalties_missed"].fillna(0).sum() / (1 - PEN_CONVERSION) / max(teams_matches, 1)
    df["league_pen_rate"] = float(np.clip(rate, 0.08, 0.2))
    df["pen_share_hist"] = pd.to_numeric(df["pen_order"], errors="coerce").map(HIST_PEN_SHARE).fillna(0.0)
    expected_pens = df["pen_share_hist"] * df["league_pen_rate"] * mins / 90
    pens_taken = taken.where(known, expected_pens)
    pen_goals = df["core_pen_scored"].fillna(0).where(known, expected_pens * PEN_CONVERSION)
    df["np_xg"] = (df["expected_goals"] - pens_taken * PEN_XG).clip(lower=0)
    df["np_goals"] = (df["goals_scored"] - pen_goals).clip(lower=0)
    pen_xgot = df["core_pen_scored"].fillna(0) * PEN_XGOT_SCORED + df["core_pen_missed"].fillna(0) * PEN_XGOT_MISSED
    df["np_xgot"] = (df["core_xgot"] - pen_xgot).clip(lower=0).where(known, 0.0)
    df["np_xg_known"] = df["np_xg"].where(known, 0.0)
    dc = df["defensive_contribution"]
    thr = df["position"].map(DEFCON_THRESHOLD)
    can_defcon = obs & dc.notna() & thr.notna() & (mins >= 60)
    if "starts" in df and df["starts"].notna().any():
        started = df["starts"].fillna((mins >= 60).astype(float))
    else:
        started = (mins >= 60).astype(float)

    n90_rates = mins / 90
    if REAL_MIN:
        h1, h2 = stoppage_of(df)
        if ADDED_BY_SEASON:
            df["exp_h1"], df["exp_h2"] = expected_added(df, h1, h2)
            h1, h2 = h1.fillna(df["exp_h1"]), h2.fillna(df["exp_h2"])
        else:
            h1, h2 = h1.fillna(h1.mean() if h1.notna().any() else ADD_H1), h2.fillna(h2.mean() if h2.notna().any() else ADD_H2)
        df["eff_min"] = real_minutes_90(mins, started, h1, h2)
        n90_rates = pd.Series(df["eff_min"].to_numpy(), index=df.index).where(obs, 0).fillna(0) / 90
    roll = pd.DataFrame({
        "pid": df["pid"], "tf": df["tf"], "position": df["position"], "future": df["future"], "team": df["team"],
        "mins": mins, "n90": n90_rates, "g": df["np_goals"], "a": df["assists"],
        "ra": (df["real_a"].fillna(df["assists"] * 0.73) if "real_a" in df else df["assists"] * 0.73),
        "xg": df["np_xg"], "xa": df["expected_assists"], "bon": df["bonus"], "bps": df["bps"],
        "sv": df["saves"], "yc": df["yellow_cards"], "rc": df["red_cards"], "xgot": df["np_xgot"], "xgk": df["np_xg_known"], "ps": df["penalties_saved"], "pm": df["penalties_missed"], "og": df["own_goals"], "pts": df["total_points"],
        "ptk": df["pen_taken_k"], "pmk": df["pen_missed_k"],
        "box": df["core_box"].fillna(0),
        # non-penalty shots: penalties taken (scored or missed) out
        "shots": (df["core_shots"].fillna(0) - df["core_pen_scored"].fillna(0) - df["core_pen_missed"].fillna(0)).clip(lower=0) if "core_shots" in df else 0.0,
        "kp": df["core_kp"].fillna(0) if "core_kp" in df else 0.0, "boxn90": (mins / 90).where(df["has_core"].fillna(False).astype(bool), 0),
        "st": started.where(obs, 0), "n": obs.astype(float),
        "ban": (skipped(df) & obs).astype(float),
        "mins_k": mins.where(~skipped(df), 0), "st_k": started.where(obs & ~skipped(df), 0),
        "dh": (can_defcon & (dc >= thr)).astype(float), "do": can_defcon.astype(float),
        # defensive actions where FPL counts them (from 2025-26), any minutes
        "dcs": dc.where(obs & dc.notna() & (mins > 0), 0).fillna(0), "dcn": ((df["eff_min"] / 90) if DC_REAL and "eff_min" in df else (mins / 90)).where(obs & dc.notna() & (mins > 0), 0),
    })
    stat = ["mins", "n90", "g", "a", "ra", "xg", "xa", "bon", "bps", "sv", "yc", "rc", "xgot", "xgk", "ps", "pm", "og", "pts", "box", "shots", "kp", "boxn90", "st", "n", "dh", "do", "ban", "mins_k", "st_k", "ptk", "pmk", "dcs", "dcn"]
    roll[stat] = roll[stat].where(obs, 0).fillna(0.0)
    p = roll.groupby(["pid", "tf"], as_index=False, sort=True)[stat].sum()
    keys = p["pid"].to_numpy()
    n90 = p["n90"].to_numpy(float)
    for c in ["n90", "g", "a", "xg", "xa", "bon", "bps", "sv", "yc", "rc", "ps", "pm", "og", "xgot", "xgk"]:  # xgot/xgk: shown only
        p[f"L_{c}"] = decayed_pre(keys, p[c].to_numpy(float), HL_LONG)
        p[f"S_{c}"] = decayed_pre(keys, p[c].to_numpy(float), HL_SHORT)
    tinfo = pd.DataFrame({"pid": df["pid"], "tf": df["tf"], "team": df["team"].astype(str),
                          "att": df["team_att"] if "team_att" in df else np.nan}).groupby(["pid", "tf"]).first()
    tinfo = tinfo.reindex(pd.MultiIndex.from_frame(p[["pid", "tf"]]))
    mv_team, mv_att = tinfo["team"].to_numpy(object), tinfo["att"].to_numpy(float)
    # share of his record (90s, long memory) played at another club than this row's (reports)
    same90 = decayed_pre_mover(keys, mv_team, mv_att, n90[:, None], HL_LONG, np.array([False]), w=0.0, alpha=0.0)[:, 0]
    tot = p["L_n90"].to_numpy(float)
    p["mv_share"] = np.where(tot > 0, 1 - same90 / np.where(tot > 0, tot, 1), 0.0).clip(0, 1)
    _sh = MOVER_W != 1 or MOVER_ATT != 0
    if _sh:
        cols_ = ["n90", "g", "a", "xg", "xa", "bon", "bps", "sv", "yc", "rc", "ps", "pm", "og", "xgot", "xgk"]
        sc = np.array([c in MOVER_ATT_COLS for c in cols_])
        for hl, tag in ((HL_LONG, "L"), (HL_SHORT, "S")):
            M = decayed_pre_mover(keys, mv_team, mv_att, p[cols_].to_numpy(float), hl, sc)
            for j, c in enumerate(cols_):
                p[f"{tag}_{c}"] = M[:, j]
    p["L_cnt"] = decayed_pre(keys, np.ones(len(p)), 1e9)  # his matches in the record (up to HISTORY_MATCHES)
    p["L_dcs"], p["L_dcn"] = decayed_pre(keys, p["dcs"].to_numpy(float), HL_DC), decayed_pre(keys, p["dcn"].to_numpy(float), HL_DC)
    for c in ("box", "boxn90", "ra"):  # touches in the opposition box (FAssist: earned penalties); real assists
        p[f"L_{c}"] = decayed_pre(keys, p[c].to_numpy(float), HL_LONG)
    if _sh:
        p["L_ra"] = decayed_pre_mover(keys, mv_team, mv_att, p[["ra"]].to_numpy(float), HL_LONG, np.array([True]))[:, 0]
    for c in ("ptk", "pmk"):  # penalties taken and missed, equal weights over the latest 114 matches
        p[f"Q_{c}"] = decayed_pre(keys, p[c].to_numpy(float), 1e9, 114)
    for c, (hl, cap, _) in RARE_MEMORY.items():
        p[f"Q_{c}"] = decayed_pre(keys, p[c].to_numpy(float), hl, cap)
        p[f"Q_n90_{c}"] = decayed_pre(keys, p["n90"].to_numpy(float), hl, cap)
    for c, hl, tag in [("mins", HL_MIN_SHORT, "ms"), ("n", HL_MIN_SHORT, "ns"), ("st", HL_MIN_SHORT, "ss"),
                       ("mins", HL_MIN_LONG, "ml"), ("n", HL_MIN_LONG, "nl"), ("dh", HL_LONG, "dh"), ("do", HL_LONG, "do")]:
        p[f"X_{tag}"] = decayed_pre(keys, p[c].to_numpy(float), hl)
    g = p.groupby("pid")
    p["min_last"] = g["mins"].shift(1) / g["n"].shift(1).replace(0, np.nan)
    p["pts4"] = (g["pts"].transform(lambda s: s.shift(1).rolling(4, min_periods=1).sum())
                 / g["n"].transform(lambda s: s.shift(1).rolling(4, min_periods=1).sum()).replace(0, np.nan))
    p["ppg_all"] = g["pts"].transform(lambda s: s.shift(1).expanding().sum()) / g["n"].transform(lambda s: s.shift(1).expanding().sum()).replace(0, np.nan)
    p["n_hist"] = g["n"].transform(lambda s: s.shift(1).fillna(0).cumsum())
    for c in ["g", "xg", "xgot", "xgk", "ra", "xa"]:
        p[f"F_{c}"] = decayed_pre(keys, p[c].to_numpy(float), HL_FINISH)
    p["w5_min"], p["w5_p1"], p["w5_p60"], p["ret_min"], p["ret_p1"], p["ret_p60"], p["recent_mins"], p["w5_m60"], p["ret_m60"], p["w5_m1"], p["w5_pf"], p["w5_m6089"] = ai_minutes(keys, p["mins_k"].to_numpy(float), p["n"].to_numpy(float), p["rc"].to_numpy(float), p["ban"].to_numpy(float))
    p["w5_st"], p["w5_ms"], p["w5_mb"], p["ret_st"], p["ret_ms"], p["ret_mb"], p["w5_last"], p["ret_last"] = ai_starts(keys, p["mins_k"].to_numpy(float), p["st_k"].to_numpy(float), p["n"].to_numpy(float), p["rc"].to_numpy(float), p["ban"].to_numpy(float))
    for c in ["n90", "xg", "xa", "box", "boxn90"]:
        p[f"R_{c}"] = decayed_pre(keys, p[c].to_numpy(float), HL_ROLE)
    for c in ["shots", "kp", "boxn90"]:  # shots and key passes: a shorter memory than goals and xG
        p[f"SK_{c}"] = decayed_pre(keys, p[c].to_numpy(float), HL_SK)
    p = p.drop(columns=stat)
    p["min_short"] = p["X_ms"] / p["X_ns"].replace(0, np.nan)
    p["min_long"] = p["X_ml"] / p["X_nl"].replace(0, np.nan)
    p["start_rate"] = p["X_ss"] / p["X_ns"].replace(0, np.nan)

    # Playing role: a player listed in one position but playing a more attacking one (out of position, OOP).
    # Uses recent touches in the opposition box and non-penalty xG + xA per 90, against the medians of each position.
    prow = roll.groupby(["pid", "tf"], as_index=False).agg(position=("position", "first"))
    p = p.merge(prow, on=["pid", "tf"], how="left")
    p["role_box90"] = p["R_box"] / p["R_boxn90"].where(p["R_boxn90"] >= ROLE_MIN_90S)
    p["role_xgi90"] = (p["R_xg"] + p["R_xa"]) / p["R_n90"].where(p["R_n90"] >= ROLE_MIN_90S)
    known = p[p["role_box90"].notna() & p["role_xgi90"].notna()]
    med = known.groupby("position")[["role_box90", "role_xgi90"]].median()
    p["role"] = p["position"]
    for listed, played in (("DEF", "MID"),):  # only defenders playing in midfield or attack
        if played in med.index:
            up = (p["position"] == listed) & (p["role_box90"] >= med.at[played, "role_box90"]) & (p["role_xgi90"] >= med.at[played, "role_xgi90"])
            p.loc[up, "role"] = played
    # Where FotMob's line-ups know his recent places, they decide instead (coming gameweeks): the share below.
    if fm_oop:
        fut_tfs = df.loc[df["future"], "tf"].unique()  # every coming gameweek, not only the last one
        if len(fut_tfs):
            p.loc[(p["position"] == "DEF") & p["pid"].isin(list(fm_oop)) & p["tf"].isin(fut_tfs), "role"] = "DEF"
    for played in ("MID", "FWD"):
        for c in ("role_box90", "role_xgi90"):
            p[f"med_{c}_{played}"] = med.at[played, c] if played in med.index else np.nan
    # the group for the goals and assists average: the role, with midfielders split attacking / other by box touches
    p["grp"] = p["role"]
    if MID_SPLIT:
        mid = p["role"] == "MID"
        p.loc[mid & (p["role_box90"] >= MID_ATTACK_BOX), "grp"] = "MIDA"
        p.loc[mid & (p["role_box90"] < MID_ATTACK_BOX), "grp"] = "MIDD"
    if DEF_SPLIT:
        dfn = p["role"] == "DEF"
        p.loc[dfn & (p["role_box90"] >= DEF_ATTACK_BOX), "grp"] = "DEFA"
        p.loc[dfn & (p["role_box90"] < DEF_ATTACK_BOX), "grp"] = "DEFD"
    p = p.drop(columns="position")
    roll = roll.merge(p[["pid", "tf", "role", "grp"]], on=["pid", "tf"], how="left")
    roll["role"] = roll["role"].fillna(roll["position"])
    roll["grp"] = roll["grp"].fillna(roll["role"])

    def priors(group: str, values=POSITIONS) -> pd.DataFrame:
        cols = ["n90", "g", "a", "xg", "xa", "bon", "bps", "sv", "yc", "rc", "ps", "pm", "og", "dh", "do", "dcs", "dcn"]
        t = roll[~roll["future"]].groupby([group, "tf"], as_index=False)[cols].sum()
        idx = pd.MultiIndex.from_product([list(values), sorted(df["tf"].unique())], names=[group, "tf"])
        t = t.set_index([group, "tf"]).reindex(idx, fill_value=0.0).sort_index()
        raw = t.copy()
        t = t.groupby(group).cumsum().groupby(group).shift(1).fillna(0.0)
        for c in ["g", "a", "xg", "xa", "bon", "bps", "sv", "yc", "rc", "ps", "pm", "og"]:
            t[f"p_{c}"] = (t[c] / t["n90"].replace(0, np.nan)).fillna(EPS)
        # Red cards: newer seasons count more (each season back about half as much), as the rate has been falling.
        ew = lambda c: raw[c].groupby(level=0).transform(lambda x: x.ewm(halflife=RED_HALFLIFE_TF, adjust=True).mean()).groupby(level=0).shift(1)
        t["p_rc"] = (ew("rc") / ew("n90").replace(0, np.nan)).fillna(t["p_rc"]).replace(0, EPS)
        t["p_dh"] = (t["dh"] / t["do"].replace(0, np.nan)).fillna(0.0)
        t["p_dc"] = (t["dcs"] / t["dcn"].replace(0, np.nan)).fillna(DC_PRIOR_DEFAULT)
        return t[[c for c in t.columns if c.startswith("p_")]].reset_index()

    df = df.merge(p, on=["pid", "tf"], how="left")
    df["role"] = df["role"].fillna(df["position"])
    by_role = priors("role").drop(columns="p_dh").rename(columns={"role": "role"})
    by_position = priors("position")[["position", "tf", "p_dh"]]  # noqa: keep p_dc from role  # DefCon thresholds follow the FPL position
    df = df.merge(by_role, on=["role", "tf"], how="left").merge(by_position, on=["position", "tf"], how="left")
    if MID_SPLIT or DEF_SPLIT:
        # goals and assists averages of the split groups (a player with too few box-touch data keeps his role's)
        by_grp = priors("grp", SPLIT_GROUPS)[["grp", "tf", "p_g", "p_a", "p_xg", "p_xa"]]
        last_tf = by_grp["tf"].max()
        print("Goals and assists averages per 90 by group: " + "; ".join(
            f'{r["grp"]} xG {r["p_xg"]:.3f} xA {r["p_xa"]:.3f}' for _, r in by_grp[by_grp["tf"] == last_tf].iterrows())
            + "; " + "; ".join(f'{r["role"]} xG {r["p_xg"]:.3f} xA {r["p_xa"]:.3f}' for _, r in by_role[by_role["tf"] == last_tf].iterrows()))
        df["grp"] = df["grp"].fillna(df["role"])
        df = df.merge(by_grp.rename(columns={c: f"{c}_grp" for c in ("p_g", "p_a", "p_xg", "p_xa")}), on=["grp", "tf"], how="left")
        for c in ("p_g", "p_a", "p_xg", "p_xa"):
            ok = df["grp"].isin(SPLIT_GROUPS) & (df[f"{c}_grp"] > EPS)
            df.loc[ok, c] = df.loc[ok, f"{c}_grp"]
        df = df.drop(columns=[f"{c}_grp" for c in ("p_g", "p_a", "p_xg", "p_xa")])
    # Partly out of position (FotMob line-ups, coming gameweeks only): a defender who starts some matches in midfield or
    # on a wing gets the defender and midfielder averages mixed by that share (his own record is used as for anyone).
    df["oop_share"] = 0.0
    if fm_oop:
        rows = df["future"] & (df["position"] == "DEF") & (df["role"] == "DEF") & df["pid"].isin(list(fm_oop))
        if rows.any():
            sh = df.loc[rows, "pid"].map(lambda q: fm_oop[q]["share"]).astype(float)
            mid = by_role[by_role["role"] == "MID"].set_index("tf")
            # goals and assists: the attacking or the other midfield average, by his own box touches (as any midfielder)
            if MID_SPLIT or DEF_SPLIT:
                grp_mid = np.where(df.loc[rows, "role_box90"].to_numpy(float) >= MID_ATTACK_BOX, "MIDA",
                                   np.where(df.loc[rows, "role_box90"].notna().to_numpy(), "MIDD", "MID"))
                by_g = by_grp.set_index(["grp", "tf"])
            for c in [c for c in by_role.columns if c.startswith("p_")]:
                m = df.loc[rows, "tf"].map(mid[c]).astype(float).to_numpy()
                if (MID_SPLIT or DEF_SPLIT) and c in ("p_g", "p_a", "p_xg", "p_xa"):
                    alt = np.array([by_g[c].get((g_, t_), np.nan) if g_ != "MID" else np.nan
                                    for g_, t_ in zip(grp_mid, df.loc[rows, "tf"])], dtype=float)
                    m = np.where(np.isfinite(alt) & (alt > EPS), alt, m)
                df.loc[rows, c] = (1 - sh) * df.loc[rows, c] + sh * m
            df.loc[rows, "oop_share"] = sh

    if ROLE6:
        role6_mix(df, roll)
    if TEAM_PAD_K > 0:
        team_pad(df, roll)
    if USE_SK_PRIOR and "SK_shots" in df:
        den = df["SK_boxn90"].fillna(0.0)
        hist = ~df["future"] & (den >= 1)
        for c, pair in (("shots", ("g", "xg")), ("kp", ("a", "xa"))):
            num = df[f"SK_{c}"].fillna(0.0)
            avg = num[hist].groupby(df.loc[hist, "role"]).sum() / den[hist].groupby(df.loc[hist, "role"]).sum()
            ra = df["role"].map(avg).astype(float)
            # a defender partly playing further forward has the defender and midfielder averages mixed (see above):
            # his shots and key passes are judged against the same mix
            sh = df["oop_share"].fillna(0.0)
            if (sh > 0).any() and "DEF" in avg and "MID" in avg:
                ra = ra.where(sh <= 0, (1 - sh) * avg["DEF"] + sh * avg["MID"])
            fac = (((num + K_SK * ra) / (den + K_SK)) / ra).where(ra > 0).fillna(1.0).clip(0.1, 5.0)
            df[f"sk_factor_{c}"] = fac
            for q in pair:
                df[f"p_{q}"] = df[f"p_{q}"] * fac
    for c in ["g", "a", "xg", "xa", "bon", "bps", "sv", "yc", "rc", "ps", "pm", "og"]:
        k = K_RED if c == "rc" else K_PEN if c in ("ps", "pm", "og") else K_FINISH if c in ("g", "a") else K_XG if c == "xg" else K_XGA if c == "xa" else K_PLAYER
        if c == "rc":
            df["r_rc"] = df["p_rc"]
        elif c in RARE_MEMORY:
            k = RARE_MEMORY[c][2]
            df[f"r_{c}"] = (df[f"Q_{c}"] + k * df[f"p_{c}"]) / (df[f"Q_n90_{c}"] + k)
        else:
            if c in ("xg", "xa") and K_NEW_FILL > 0:  # experiments: a player new to the league padded up to K_NEW_FILL 90s
                k = np.maximum(k, K_NEW_FILL - df["L_n90"].fillna(0.0))
            df[f"r_{c}"] = (df[f"L_{c}"] + k * df[f"p_{c}"]) / (df["L_n90"] + k)
            if c in ("xg", "xa") and os.environ.get("FPL_CHAIN_DUMP"):
                sel = df.index[df["name"].astype(str).str.contains(os.environ["FPL_CHAIN_DUMP"], case=False) & df["future"]]
                if len(sel):
                    i0 = df.loc[sel, "tf"].idxmin()
                    print(f"D now (5 90s at the club's role average): {c}/90 {df.at[i0, f'r_{c}']:.3f} (padding average {df.at[i0, f'p_{c}']:.3f})")
            if c in ("xg", "xa") and CHAIN and "chain_n" in df:  # the chain: his record, then his club's, then the league's
                ch = df["chain_n"].notna()
                df.loc[ch, f"r_{c}"] = (df.loc[ch, f"L_{c}"] + df.loc[ch, f"chain_{c}"]) / (df.loc[ch, "L_n90"] + df.loc[ch, "chain_n"])
        df[f"f_{c}"] = (df[f"S_{c}"] + K_SHORT * df[f"r_{c}"]) / (df["S_n90"] + K_SHORT)
    df["defcon_rate"] = (df["X_dh"] + K_PLAYER * df["p_dh"]) / (df["X_do"] + K_PLAYER)
    # Defensive actions per 90 (the DefCon count), shrunk to the role average.
    if DC_SPLIT:
        # defenders split by where they start (FotMob places): centre-backs (CB) and full-backs / wing-backs (FB);
        # a player's place is his usual one among his starts that season (else the season before)
        pos = fm_start_positions(df)
        cls = pd.Series(np.where(pos.between(33, 37), "CB", np.where(pos.isin([32, 38, 51, 52, 58, 59, 62, 68, 71, 72, 78, 79]), "FB", None)), index=df.index)
        ok = cls.notna() & (df["position"] == "DEF")
        if DC_MID_SPLIT:
            # midfielders: central (holding and central places) or other (wide, attacking, up front)
            mcls = pd.Series(np.where(pos.between(63, 67) | pos.between(73, 77), "CM", np.where(pos.notna() & (pos > 11), "OM", None)), index=df.index)
            mid = (df["position"] == "MID") & mcls.notna()
            cls = cls.where(~mid, mcls)
            ok = ok | mid
        maj = cls[ok].groupby([df.loc[ok, "pid"], df.loc[ok, "season"]]).agg(lambda x: x.value_counts().idxmax())
        key_now = list(zip(df["pid"], df["season"]))
        seasons = sorted(df["season"].dropna().unique())
        prev = {s_: seasons[i - 1] if i else None for i, s_ in enumerate(seasons)}
        md = maj.to_dict()
        place = [md.get((p_, s_)) or md.get((p_, prev.get(s_))) for p_, s_ in key_now]
        placed = pd.Series(place, index=df.index)
        df["dc_role"] = np.where(df["position"] == "DEF", placed.fillna("DEF"),
                                 np.where((df["position"] == "MID") & DC_MID_SPLIT, placed.fillna("MID"), df["role"]))
        roll["dc_role"] = df["dc_role"].to_numpy()
        n_cb, n_fb = int((df["dc_role"] == "CB").sum()), int((df["dc_role"] == "FB").sum())
        print(f"DefCon roles: {n_cb} centre-back rows, {n_fb} full-back rows, {int(((df['dc_role'] == 'DEF')).sum())} defenders unplaced")
        # league average per 90 in each of these roles, before each gameweek
        lr = roll[~roll["future"]].groupby(["dc_role", "tf"])[["dcs", "dcn"]].sum().sort_index()
        lr = lr.groupby(level=0).cumsum().groupby(level=0).shift(1).fillna(0.0)
        lr["p"] = (lr["dcs"] / lr["dcn"].replace(0, np.nan))
        lr = lr.reset_index()[["dc_role", "tf", "p"]].dropna()
        lr["tf"] = lr["tf"].astype(float)
        k2 = df[["dc_role", "tf"]].reset_index().assign(tf=lambda x: x["tf"].astype(float)).sort_values("tf")
        m2 = pd.merge_asof(k2, lr.sort_values("tf"), on="tf", by="dc_role", direction="backward").set_index("index").reindex(df.index)
        df["p_dc"] = m2["p"].fillna(df["p_dc"])
        last = lr[lr["tf"] == lr["tf"].max()]
        print("DefCon averages per 90 by role now: " + ", ".join(f"{r_} {v:.2f}" for r_, v in zip(last["dc_role"], last["p"])))
    if ROLE6 and "p6_dc" in df:  # DefCon average from the six roles' mix replaces the split above where known
        ok6 = df["p6_dc"].notna() & (df["position"] != "GK")
        df.loc[ok6, "p_dc"] = df.loc[ok6, "p6_dc"]
        df.loc[ok6, "dc_role"] = df.loc[ok6, "role6"]
    grp_col = "dc_role" if DC_SPLIT else "role"
    if DC_TEAM_PRIOR:
        # the DefCon average to pad with: his club's players in his role (decayed by gameweek, half-life HL_DC),
        # padded with K_DC_TEAM 90s at the league's role average
        tr = roll[~roll["future"]].groupby(["team", grp_col, "tf"])[["dcs", "dcn"]].sum().reset_index().rename(columns={grp_col: "rk"}).sort_values("tf")
        d = 0.5 ** (1 / HL_DC)
        rows = []
        for (tm, rl), g in tr.groupby(["team", "rk"]):
            s_ = n_ = 0.0
            for tf_, a, b in zip(g["tf"], g["dcs"], g["dcn"]):
                rows.append((tm, rl, tf_, s_, n_))  # before this gameweek
                s_, n_ = d * s_ + a, d * n_ + b
            rows.append((tm, rl, np.inf, s_, n_))  # after the last one
        tp = pd.DataFrame(rows, columns=["team", "rk", "tf", "ts", "tn"]).sort_values("tf")
        key = df[["team", grp_col, "tf"]].rename(columns={grp_col: "rk"}).reset_index().assign(tf=lambda x: x["tf"].astype(float)).sort_values("tf")
        tp["tf"] = tp["tf"].astype(float)
        tp["tf"] = tp["tf"].replace(np.inf, 1e12)
        m = pd.merge_asof(key, tp, on="tf", by=["team", "rk"], direction="forward", allow_exact_matches=True)
        m = m.set_index("index").reindex(df.index)
        base = df["p_dc"].fillna(DC_PRIOR_DEFAULT)
        df["p_dc_team"] = ((m["ts"].fillna(0) + K_DC_TEAM * base) / (m["tn"].fillna(0) + K_DC_TEAM)).fillna(base)
        prior = df["p_dc_team"]
    else:
        prior = df["p_dc"].fillna(DC_PRIOR_DEFAULT)
    df["r_dc"] = (df["L_dcs"].fillna(0) + K_DC * prior) / (df["L_dcn"].fillna(0) + K_DC)
    if DC_CHAIN and "chain_dcn" in df:  # his chain (own record, club's role matches, league's role average) replaces the padding
        okc = df["chain_dcn"].notna()
        df.loc[okc, "r_dc"] = (df.loc[okc, "L_dcs"].fillna(0) + df.loc[okc, "chain_dcs"]) / (df.loc[okc, "L_dcn"].fillna(0) + df.loc[okc, "chain_dcn"])
        print(f"DefCon chain: {int(okc.sum())} rows")
    df["l_dc"] = np.log(df["r_dc"].clip(lower=0.1))
    # Bonus goes to the top 3 BPS in a match: his BPS rate against the best 3 regulars in the same fixture.
    top3 = (df[df["min_long"].fillna(0) >= 60].groupby(["season", "fixture"])["r_bps"]
            .apply(lambda s: s.nlargest(3).mean()))
    best = pd.MultiIndex.from_arrays([df["season"], df["fixture"]]).map(top3.to_dict().get)
    df["rel_bps"] = (np.log(df["r_bps"].clip(lower=EPS)) - np.log(pd.Series(best, index=df.index, dtype=float).clip(lower=EPS))).fillna(0.0)
    lm = df["league_pen_miss"] if "league_pen_miss" in df else 1 - PEN_CONVERSION
    df["pen_miss_rate"] = (df["Q_pmk"].fillna(0) + K_PEN_MISS * lm) / (df["Q_ptk"].fillna(0) + K_PEN_MISS)

    ln = lambda s: np.log(s.clip(lower=EPS))
    df["l_xg"], df["l_xa"] = ln(df["r_xg"]), ln(df["r_xa"])
    if ASSIST_BLEND:
        # fantasy assists' baseline from what each kind goes with: real assists 73% and deflected passes 11% by xA,
        # earned penalties 7% by xG, shots 8% by (xG + xA) / 2
        df["l_xa"] = ln(0.73 * df["r_xa"] + 0.07 * df["r_xg"] + 0.11 * df["r_xa"] + 0.08 * (df["r_xg"] + df["r_xa"]) / 2)
    # shots and key passes per 90 against his role's average (0 = average, or no data), shrunk by K_SK 90s
    for c in ("shots", "kp"):
        df[f"l_{c}"] = 0.0
        if USE_SK and f"SK_{c}" in df:
            num, den = df[f"SK_{c}"].fillna(0.0), df["SK_boxn90"].fillna(0.0)
            hist = ~df["future"] & (den >= 1)
            avg = num[hist].groupby(df.loc[hist, "role"]).sum() / den[hist].groupby(df.loc[hist, "role"]).sum()
            ra = df["role"].map(avg).astype(float)
            rate = (num + K_SK * ra) / (den + K_SK)
            df[f"l_{c}"] = np.log((rate / ra).where(ra > 0).clip(0.05, 20)).fillna(0.0)
    df["form_xg"], df["form_xa"] = ln(df["f_xg"]) - ln(df["r_xg"]), ln(df["f_xa"]) - ln(df["r_xa"])
    df["finish"], df["creat"] = ln(df["r_g"]) - ln(df["r_xg"]), ln(df["r_a"]) - ln(df["r_xa"])
    # real assists against xA, both padded with 10 90s at his role's xA (real assists run about level with xA)
    df["creat_r"] = ln(df["L_ra"] + K_XGA * df["p_xa"]) - ln(df["L_xa"] + K_XGA * df["p_xa"]) if "L_ra" in df else 0.0
    # Long-run finishing over several seasons: non-penalty goals and xGOT against non-penalty xG, shrunk by xG volume.
    df["finish_goals"] = np.log((df["F_g"] + K_FINISH_XG) / (df["F_xg"] + K_FINISH_XG))
    df["finish_xgot"] = np.log((df["F_xgot"] + K_XGOT) / (df["F_xgk"] + K_XGOT))
    # Fixed-weight blends of a player's goals, xG and xGOT rates (log scale); the xG weight is what is left over.
    for mode, (w_goals, w_xg, w_xgot, k) in GOAL_MODES.items():
        if mode != "learned":
            fg = np.log((df["F_g"] + k) / (df["F_xg"] + k))
            fo = np.log((df["F_xgot"] + k) / (df["F_xgk"] + k))
            df[f"blend_{mode}"] = df["l_xg"] + w_goals * fg + w_xgot * fo
    # Real assists built like goals (AST_LIKE_GOALS): his xA baseline x his real assists against xA, each side padded
    # with 15 xA, to the power 0.5 (goals: goals against xG to 0.5; there is no "xA on target" for the xGOT part)
    if "F_ra" in df:
        df["blend_a50"] = df["l_xa"] + AST_FIN_W * np.log((df["F_ra"] + K_FINISH_XG) / (df["F_xa"] + K_FINISH_XG))
        # his baseline's weight by position (experiments): the baseline again for forwards and for defenders only
    _pc = "role" if "role" in df else "position"
    if _pc in df:
        for pos_ in ("FWD", "DEF"):
            df[f"blend_g50_x_{pos_.lower()}"] = df["blend_g50"] * (df[_pc] == pos_).astype(float)
    df["l_bon"], df["l_bps"], df["form_bps"] = ln(df["r_bon"]), ln(df["r_bps"]), ln(df["f_bps"]) - ln(df["r_bps"])
    df["l_sv"], df["l_yc"] = ln(df["r_sv"]), ln(df["r_yc"])
    for c in ("opp_sot_att", "team_sot_def", "opp_dc_allowed", "team_dc_made"):
        df[f"l_{c}"] = ln(df[c].fillna(1.0)) if c in df else 0.0
    for c in ["team_att", "team_def", "opp_att", "opp_def"]:
        df[f"l_{c}"] = ln(df[c].fillna(1.0))
        df[f"gap_{c}"] = ln(df[f"{c}_g"].fillna(1.0)) - df[f"l_{c}"]  # real goals relative to xG
    # Experiment (Dec 2026, user): the team's attack (and the opponent's defence) from real goals mixed with xG, as the
    # clean sheets do: ln(goals ratio) x w + ln(xG ratio) x (1 - w). FPL_ATT_GOAL_W (his team's attack),
    # FPL_OPPDEF_GOAL_W (the opponent's goals let in). 0 = xG alone (today).
    w_x = float(os.environ.get("FPL_OPPDEF_XGC_W", "0"))  # experiment: the opponent's defence from its players' xGC
    if w_x > 0 or os.environ.get("FPL_XGC_COLS"):
        got_ = opp_def_from_xgc(df)
        r_ = None
        if got_ is not None:
            r_, own_ = got_
            df["xgc_def_opp"], df["xgc_def_own"] = r_, own_
        if r_ is not None and w_x > 0:
            ok_ = r_.notna() & (r_ > 0)
            df.loc[ok_, "l_opp_def"] = w_x * ln(r_[ok_]) + (1 - w_x) * df.loc[ok_, "l_opp_def"]
    # Jan 2027 (user): the opponent's defence mixed as the clean sheets' (30% real goals, 35% xG, 35% npxG):
    # 2024-25 RMSE 1.8899 -> 1.8901, 2025-26 1.8837 -> 1.8834; clean sheets (from the other side's players) a little better both
    for c, env in (("team_att", "FPL_ATT_GOAL_W"), ("opp_def", "FPL_OPPDEF_GOAL_W")):
        w_ = float(os.environ.get(env, "0.3" if c == "opp_def" else "0"))
        if w_ > 0:
            df[f"l_{c}"] = w_ * ln(df[f"{c}_g"].fillna(1.0)) + (1 - w_) * df[f"l_{c}"]
    if TS_RATINGS:   # experiment: goals and assists take the Team strength tab's ratings (before each match)
        try:
            tr_ = ts_match_ratings(df)
            ks_ = df["season"].astype(str)
            a_ = pd.Series(pd.MultiIndex.from_arrays([ks_, df["fixture"], df["team"].astype(str)]).map(lambda k: tr_.get(k, (np.nan, np.nan))[0]), index=df.index, dtype=float)
            d_ = pd.Series(pd.MultiIndex.from_arrays([ks_, df["fixture"], df["opp"].astype(str)]).map(lambda k: tr_.get(k, (np.nan, np.nan))[1]), index=df.index, dtype=float)
            df["ts_team_att"] = np.log(a_.where(a_ > 0)).fillna(df["l_team_att"])
            df["ts_opp_def"] = np.log(d_.where(d_ > 0)).fillna(df["l_opp_def"])
        except Exception as e:
            print(f"Team strength ratings not built ({e})")
            df["ts_team_att"], df["ts_opp_def"] = df["l_team_att"], df["l_opp_def"]
    if LINEUP_BETA > 0:   # experiment: the opponent's defence x (its expected line-up / its usual line-up)^beta
        lr_ = lineup_def_ratio(df)
        if lr_:
            rr = pd.Series(pd.MultiIndex.from_arrays([df["season"].astype(str), df["fixture"], df["opp"].astype(str)]).map(lr_.get), index=df.index, dtype=float)
            adj = (LINEUP_BETA * np.log(rr.where(rr > 0))).clip(np.log(LINEUP_CLIP[0]), np.log(LINEUP_CLIP[1])).fillna(0.0)
            df["lineup_adj"] = np.exp(adj)
            df["l_opp_def"] = df["l_opp_def"] + adj
    # Clean sheet inputs: real goals and xG blended with fixed weights, optionally from the venue-specific goal record.
    for mode, cfg in CS_MODES.items():
        if cfg is None:
            continue
        w, venue_only = cfg
        dg = df["team_def_gv"] if venue_only else df["team_def_g"]
        ag = df["opp_att_gv"] if venue_only else df["opp_att_g"]
        df[f"cs_def_{mode}"] = w * ln(dg.fillna(1.0)) + (1 - w) * df["l_team_def"]
        df[f"cs_att_{mode}"] = w * ln(ag.fillna(1.0)) + (1 - w) * df["l_opp_att"]
    for pos_name in POSITIONS[1:]:
        df[f"is_{pos_name}"] = (df["role"] == pos_name).astype(float)  # how he plays; points still follow the FPL position
    df["is_DEF"] -= df["oop_share"]
    df["is_MID"] += df["oop_share"]
    df["pos_code"] = df["position"].map({p: i for i, p in enumerate(POSITIONS)})
    return df


# Goals a team concedes: Poisson by default; with CONC_K > 0 a negative binomial of that size (same mean, more 0s and
# more heavy defeats), which moves the clean-sheet chance and the goals-conceded deduction.
CONC_K = float(os.environ.get("FPL_CONC_K", "0"))


def cs_prob(mu):
    """Chance of conceding 0 when mu goals are expected."""
    mu = np.clip(np.asarray(mu, float), 0, None)
    return np.exp(-mu) if CONC_K <= 0 else (1 + mu / CONC_K) ** (-CONC_K)


def conc_floor_half(mu):
    """E[floor(G/2)]: the expected goals-conceded deduction (one point per 2 goals) when mu goals are expected."""
    mu = np.clip(np.asarray(mu, float), 0, None)
    if CONC_K <= 0:
        return (mu - (1 - np.exp(-2 * mu)) / 2) / 2
    from scipy.stats import nbinom
    pr = CONC_K / (CONC_K + np.maximum(mu, 1e-12))
    return sum(nbinom.sf(2 * j - 1, CONC_K, pr) for j in range(1, 16))


# ---------------------------------------------------------------- model
PDUM = ["is_DEF", "is_MID", "is_FWD"]
GLMS = {
    # Goals: one blend of the player's goals 50%, xG 25%, xGOT 25% (log scale, padded with 15 average xG), then form, team, opponent and venue.
    "goals": ("np_goals", ["blend_g50", "form_xg", "l_shots", "l_kp", "l_team_att", "gap_team_att", "l_opp_def", "gap_opp_def", "was_home"] + PDUM),
    "assists": ("assists", ["l_xa", "form_xa", "creat", "l_kp", "l_shots", "l_team_att", "gap_team_att", "l_opp_def", "gap_opp_def", "was_home"] + PDUM),
    "bonus": ("bonus", ["l_bon", "l_bps", "form_bps", "rel_bps", "l_team_att", "gap_team_att", "l_opp_def", "gap_opp_def", "l_opp_att", "gap_opp_att", "was_home"] + PDUM),
    "yellow": ("yellow_cards", ["l_yc", "was_home"] + PDUM),
}
# Goals use only his goals, xG and xGOT; assists only his xA and fantasy assists: shots and key passes (chances created)
# carry the same information, and with all of them in, the weights pulled against each other (shots raised assists and
# lowered goals). On 2025-26 leaving them out was as good or a little better (assists skill 0.035 -> 0.036).
_ad = [x for x in os.environ.get("FPL_AST_DROP", "l_shots,l_kp").split(",") if x]
GLMS["assists"] = (GLMS["assists"][0], [f for f in GLMS["assists"][1] if f not in _ad])
# Goals leave out recent form too (Dec 2026): his baseline already counts his latest matches most, and the form input
# came out with a negative weight; without it, a little better on 2024-25 and 2025-26 (score log loss 0.23812 -> 0.23800,
# 0.23002 -> 0.23001). The baseline's weight learnt apart by position (FPL_GOAL_POS_SLOPE) was better on 2024-25, worse on 2025-26.
# The two "goals against xG" inputs (his team's, the opponent's) out too (Dec 2026, 76/24 records): level on 2024-25,
# a little better on 2025-26 without them.
_gd = [x for x in os.environ.get("FPL_GOAL_DROP", "l_shots,l_kp,form_xg,gap_team_att,gap_opp_def").split(",") if x]  # goal inputs left out (experiments)
_gb = os.environ.get("FPL_GOAL_BLEND", "")  # goal blend (GOAL_MODES), experiments
GLMS["goals"] = (GLMS["goals"][0], [(f"blend_{_gb}" if (f == "blend_g50" and _gb) else f) for f in GLMS["goals"][1] if f not in _gd])
if os.environ.get("FPL_GOAL_POS_SLOPE", "0") != "0":  # experiments: the baseline's weight learnt apart for FWD and DEF
    GLMS["goals"] = (GLMS["goals"][0], GLMS["goals"][1] + ["blend_g50_x_fwd", "blend_g50_x_def"])
if os.environ.get("FPL_TS_RATINGS", "0") != "0":   # experiment: Team strength ratings in goals and assists
    _sw = {"l_team_att": "ts_team_att", "l_opp_def": "ts_opp_def"}
    for _k in ("goals", "assists"):
        GLMS[_k] = (GLMS[_k][0], [_sw.get(f_, f_) for f_ in GLMS[_k][1]])
    REAL_FEATS = [_sw.get(f_, f_) for f_ in REAL_FEATS]
TEAM_FEATS_LEARNED = ["l_team_def", "gap_team_def", "l_opp_att", "gap_opp_att", "was_home"]
# Clean sheets and goals conceded: real goals weighted 70%, xG 30%, with one home/away factor for all teams.
_csm = os.environ.get("FPL_CS_MODE", "mix30")  # 30% real goals, 70% xG (Dec 2026; was mix70): better on 2024-25 and 2025-26
TEAM_FEATS_DEFAULT = [f"cs_def_{_csm}", f"cs_att_{_csm}", "was_home"]
TEAM_FEATS = TEAM_FEATS_DEFAULT
# Expected BPS and defensive actions per 90 (shown on Chance 90min; they feed bonus and DefCon%).
BPS_FEATS = ["l_bps", "form_bps", "rel_bps", "l_team_att", "gap_team_att", "l_team_def", "gap_team_def", "l_opp_att", "gap_opp_att", "l_opp_def", "gap_opp_def", "was_home"] + PDUM
DC_FEATS = ["l_dc", "l_opp_att", "gap_opp_att", "l_team_att", "gap_team_att", "was_home", "is_MID", "is_FWD"]
# Opponent for DefCon: how many DefCon actions sides make against him (a side that keeps the ball, like Arsenal, gets
# more made against it; Sunderland fewer). "add": beside the xG inputs; "swap": in place of the opponent's xG inputs.
_dcs = os.environ.get("FPL_DC_SIMPLE", "0.5")  # opponent pull; 0, 0.25, 0.5, 0.75, 1 tried on 2025-26: all within 0.002, 0.5 kept
DC_SIMPLE = float(_dcs) if _dcs else None  # set: DefCon per 90 = own rate x opponent ratio ** this, no fitted model
DC_OPP = os.environ.get("FPL_DC_OPP", "swap")  # none, add and swap tried on 2025-26: swap best
if DC_OPP == "add":
    DC_FEATS = DC_FEATS + ["l_opp_dc_allowed"]
elif DC_OPP == "swap":
    DC_FEATS = ["l_dc", "l_opp_dc_allowed", "l_team_att", "gap_team_att", "was_home", "is_MID", "is_FWD"]
DC_MIN_ROWS = 800  # counted matches needed before the DefCon count model is used
SAVE_FEATS = ["l_sv", "l_opp_att", "gap_opp_att", "l_team_def", "gap_team_def", "was_home"]
if os.environ.get("FPL_SAVE_SOT", "0") != "0":  # tried on 2025-26: slightly worse, so off. The other side's shots on target, and his own side's allowed
    SAVE_FEATS = SAVE_FEATS + ["l_opp_sot_att", "l_team_sot_def"]


def _glm():
    return make_pipeline(StandardScaler(), PoissonRegressor(alpha=1e-4, max_iter=2000))


# Yellow cards in a short match: his rate over 90 x (minutes + YC_EXTRA x (1 - minutes / 90)) / 90, so a full match
# counts 90 and a substitute's late minutes, when cards are more common, count more each (0 = in proportion).
# 22 from 2025-26: cards in 1-29 minutes came 2.2 times, in 30-59 minutes 1.24 times the in-proportion figure.
YC_EXTRA = float(os.environ.get("FPL_YC_EXTRA", "22"))


def card_minutes(m):
    m = np.clip(np.asarray(m, float), 0, 90)
    return np.where(m > 0, m + YC_EXTRA * (1 - m / 90), 0.0)


# DefCon actions per 90: padded with K_DC 90s at the role average (dozens of actions a match, so a player's own
# record settles fast)
K_DC = float(os.environ.get("FPL_K_DC", "1"))  # 5, 2, 1 and 0.3 tried on 2025-26: 1 and 2 about level, 1 fits 40-60% chances better
HL_DC = float(os.environ.get("FPL_HL_DC", str(HL_LONG)))  # half-life of his DefCon record, in matches (6 and 8 tried: worse)
# Baselines from six roles mixed by his latest starts (role6_mix), for goals and assists (assists since Dec 2026, with
# the 5-90s padding); DefCon keeps its older averages.
ROLE6 = os.environ.get("FPL_ROLE6", "1") != "0"
ROLE6_FOR = [c for c in os.environ.get("FPL_ROLE6_FOR", "g,xg,a,xa").split(",") if c]
# Dec 2026 (user's choice): where FotMob roles are known, xG and xA are padded at his club's own npxG / xA per 90 by
# role (latest 76 gameweeks, padded with 10 90s at the league's role average) instead of the league's role average x
# club factor. About level: 2025-26 RMSE 2.9060 -> 2.9056, this season GW6-15 2.8908 -> 2.8908, GW10-15 2.9704 -> 2.9710.
CLUB_ROLE_N = float(os.environ.get("FPL_CLUB_ROLE_N", "76"))  # gameweeks of the club's record (0: off)
CLUB_ROLE_K = float(os.environ.get("FPL_CLUB_ROLE_K", "10"))
CLUB_ROLE_HL = float(os.environ.get("FPL_CLUB_ROLE_HL", "0"))  # if above 0: the club's gameweeks weighted by age (this half-life)
CLUB_ROLE_TAIL = float(os.environ.get("FPL_CLUB_ROLE_TAIL", "10"))  # ... and this many league-average gameweeks after them  # 90s at the league's role average the club's record is padded with
ROLE6_LAST = int(os.environ.get("FPL_ROLE6_LAST", "5"))  # starts the mix is taken from
ROLE6_MIN90 = 30.0  # 90s a role needs before its average is used (else the older average stays)
ROLES6 = ["GK", "CB", "FB", "DM", "AM", "FWD"]
DC_MID_SPLIT = os.environ.get("FPL_DC_MIDSPLIT", "1") != "0"  # midfielders' DefCon average by central / other (2025-26: skill 0.124 -> 0.126)
DC_SPLIT = os.environ.get("FPL_DC_SPLIT", "1") != "0"  # defenders' DefCon average by centre-back / full-back (tried on 2025-26: better)
DC_TEAM_PRIOR = os.environ.get("FPL_DC_TEAM", "0") != "0"  # pad with his club's average in his role (tried on 2025-26: slightly worse, off)
K_DC_TEAM = float(os.environ.get("FPL_K_DC_TEAM", "5"))


# Rates per "real" minute (on since Dec 2026). FPL credits a starter 90 and a substitute on at 80' 10 minutes, but the match runs
# on into added time (Premier League match centre, archive/pl/stoppage_<season>.json.gz). His real minutes: FPL's,
# plus the first half's added time if he was on at half-time, plus the second half's if he was on at the end; put back
# on a 90-minute scale by the match's length (a full match is still 90). Off: FPL minutes as before.
REAL_MIN = os.environ.get("FPL_REAL_MIN", "1") != "0"  # xPoints RMSE 2.8512 -> 2.8491 (2024-25), 2.9063 -> 2.9032 (2025-26)
ADD_H1, ADD_H2 = float(os.environ.get("FPL_ADD_H1", "4.0")), float(os.environ.get("FPL_ADD_H2", "7.3"))  # added minutes expected in a coming match (2024-25 and 2025-26: +3.9-4.2 and +7.2-7.5; 3/6 and 3.5/6.5 tried, a little worse)


def stoppage_of(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """First- and second-half added minutes of each past match row (season averages where not found)."""
    h1, h2 = pd.Series(np.nan, index=df.index), pd.Series(np.nan, index=df.index)
    for season in sorted(df["season"].dropna().unique()):
        path = Path(__file__).resolve().parent / "archive" / "pl" / f"stoppage_{season}.json.gz"
        if not path.exists():
            continue
        s = df[(df["season"] == season) & ~df["future"]]
        sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
        if 0 not in sides or 1 not in sides:
            continue
        fx = {(_club(h), _club(a)): f for f, h, a in zip(sides.index, sides[1], sides[0])}
        by_fx = {}
        for m in json.loads(gzip.decompress(path.read_bytes())).values():
            f = fx.get((_club(m.get("home")), _club(m.get("away"))))
            if f is not None:
                by_fx[f] = (m.get("h1"), m.get("h2"))
        rows = s.index
        a = s["fixture"].map(lambda f: (by_fx.get(f) or (None, None))[0])
        b = s["fixture"].map(lambda f: (by_fx.get(f) or (None, None))[1])
        h1.loc[rows] = pd.to_numeric(a, errors="coerce").to_numpy()
        h2.loc[rows] = pd.to_numeric(b, errors="coerce").to_numpy()
        print(f"Added time {season}: {int(h1.loc[rows].notna().sum())} of {len(rows)} rows matched; avg +{h1.loc[rows].mean():.2f} / +{h2.loc[rows].mean():.2f}")
    return h1, h2


DC_REAL = os.environ.get("FPL_DC_REAL", "1") != "0"  # DefCon per 90 of real minutes (added time counted), like goals and assists
FULL_SPLIT = os.environ.get("FPL_FULL_SPLIT", "1") != "0"  # real minutes of a 60+ match from PlayFull and Min6089 (off: 90 only if his average is 90)
ADDED_BY_SEASON = os.environ.get("FPL_ADDED_SEASON", "1") != "0"  # expected added time from the season so far (off: ADD_H1 / ADD_H2 always)
K_ADDED = 30.0  # matches of last season's average added time a season's own average is padded with


def expected_added(df: pd.DataFrame, h1: pd.Series, h2: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Added time expected in each row's match, from what was known before its gameweek: this season's matches so
    far, padded with K_ADDED matches at last season's average (ADD_H1 / ADD_H2 before any season is known). Used for
    coming matches, and for past ones the archive missed."""
    played = pd.DataFrame({"season": df["season"], "GW": df["GW"], "fixture": df["fixture"], "h1": h1, "h2": h2})
    played = played[h1.notna() & h2.notna() & ~df["future"]].drop_duplicates(["season", "fixture"])
    e1, e2 = pd.Series(ADD_H1, index=df.index), pd.Series(ADD_H2, index=df.index)
    prev = (ADD_H1, ADD_H2)
    for season in sorted(df["season"].dropna().unique()):
        m = played[played["season"] == season].sort_values("GW")
        rows = df.index[df["season"] == season]
        for gw in sorted(df.loc[rows, "GW"].dropna().unique()):
            before = m[m["GW"] < gw]
            n = len(before)
            a1 = (before["h1"].sum() + K_ADDED * prev[0]) / (n + K_ADDED)
            a2 = (before["h2"].sum() + K_ADDED * prev[1]) / (n + K_ADDED)
            idx = rows[df.loc[rows, "GW"].to_numpy() == gw]
            e1.loc[idx], e2.loc[idx] = a1, a2
        if len(m):
            prev = (float(m["h1"].mean()), float(m["h2"].mean()))
    return e1, e2


def real_minutes_90(mins, started, h1, h2):
    """FPL minutes to real minutes on a 90-minute scale (see REAL_MIN)."""
    mins, started, h1, h2 = (np.asarray(x, float) for x in (mins, started, h1, h2))
    full = mins >= 89.5
    on_ht = np.where(started > 0.5, mins > 45, mins > 45)  # a starter still on at half-time / a sub on before it
    on_ft = np.where(started > 0.5, full, mins > 0)          # a starter who played on / any substitute who came on
    real = mins + h1 * on_ht + h2 * on_ft
    return np.where(mins > 0, np.clip(real * 90 / (90 + h1 + h2), 0, 90), 0.0)


def _fit_rate(train: pd.DataFrame, target: str, feats: list[str], cards: bool = False):
    d = train[train["minutes"] > 0]
    e = d["minutes"] / 90  # (cards too: fitted in proportion to minutes, the extra for short matches is added when predicting)
    if REAL_MIN and not cards and "eff_min" in d:
        e = d["eff_min"].where(d["eff_min"] > 0, d["minutes"]) / 90
    return _glm().fit(d[feats], (d[target].fillna(0) / e).to_numpy(), poissonregressor__sample_weight=e.to_numpy())


def usual_minutes(df: pd.DataFrame) -> dict[str, np.ndarray]:
    """Minutes and chances of 1+ and 60+ minutes when he is available, before any injury or ban is applied."""
    ret = df["from_return"].fillna(False).astype(bool).to_numpy() if ("from_return" in df and not RED_SIMPLE) else np.zeros(len(df), bool)
    out = {}
    for key, w5, r in (("min", "w5_min", "ret_min"), ("p1", "w5_p1", "ret_p1"), ("p60", "w5_p60", "ret_p60"), ("m60", "w5_m60", "ret_m60"), ("m1", "w5_m1", "w5_m1"),
                       ("pf", "w5_pf", "w5_pf"), ("m6089", "w5_m6089", "w5_m6089"),
                       ("st", "w5_st", "ret_st"), ("ms", "w5_ms", "ret_ms"), ("mb", "w5_mb", "ret_mb"), ("last", "w5_last", "ret_last")):
        if w5 not in df:
            out[key] = np.full(len(df), np.nan)
            continue
        normal = df[w5].fillna(np.nan if key in ("st", "ms", "mb", "last", "m60", "m1", "pf", "m6089") else 0.0).to_numpy(float)
        back = df[r].to_numpy(float) if r in df else np.full(len(df), np.nan)
        out[key] = np.where(ret & ~np.isnan(back), back, normal)
    return out


BPS_GOAL = {"GK": 12, "DEF": 12, "MID": 18, "FWD": 24}
BPS_ASSIST, BPS_CS, BPS_CONCEDED = 9, 12, -2  # FPL: -4 per 2 goals conceded for GK and DEF, so about -2 a goal
BONUS_SIM_SHARE = 0.5
BONUS_SIM_SD = 6.0
ASSISTED_GOALS = 0.93  # share of goals with an FPL assist (2023-26)


def simulate_bonus(d: pd.DataFrame, sd: float = 6.0, sims: int = 2000, seed: int = 7) -> np.ndarray:
    """Expected bonus for a full 90, from simulating each match: team goals from the other side's expected goals
    conceded, each goal to a scorer by expected goals and an assister by expected assists, clean sheets for GK and
    DEF, the rest of his BPS from expected BPS plus noise; then the top 3 BPS get 3, 2 and 1.

    Needs per row: season, fixture, team, position, g90, a90, p_cs, conc90, bps90, p_60 (chance he plays 60+,
    used as the chance he is on the pitch in a simulation). Returns bonus per row, given he plays."""
    rng = np.random.default_rng(seed)
    out = np.full(len(d), np.nan)
    pos_all = d["position"].to_numpy()
    for _, idx in d.groupby(["season", "fixture"], sort=False).indices.items():
        g = d.iloc[idx]
        teams = g["team"].unique()
        if len(teams) != 2 or len(g) < 4:
            continue
        P = len(g)
        pos = pos_all[idx]
        defn = np.isin(pos, ["GK", "DEF"])
        g90, a90 = g["g90"].to_numpy(float).clip(0), g["a90"].to_numpy(float).clip(0)
        conc = g["conc90"].to_numpy(float)
        team = g["team"].to_numpy()
        on = rng.random((sims, P)) < g["p_60"].fillna(0).to_numpy(float).clip(0.02, 1)
        goal_pts = np.array([BPS_GOAL.get(p, 18) for p in pos], float)
        expected_events = goal_pts * g90 + BPS_ASSIST * a90 + defn * (BPS_CS * g["p_cs"].to_numpy(float) + BPS_CONCEDED * conc)
        bps = (g["bps90"].to_numpy(float) - expected_events)[None, :] + rng.normal(0, sd, (sims, P))
        def credit(weights: np.ndarray, pts: np.ndarray, live: np.ndarray, side: np.ndarray) -> None:
            """Give one event per live simulation to a player of this side on the pitch, picked by weight."""
            w = np.where(on & side[None, :], weights[None, :], 0.0)
            tot = w.sum(1)
            rows = np.where(live & (tot > 0))[0]
            if not len(rows):
                return
            cum = np.cumsum(w[rows] / tot[rows, None], 1)
            pick = (cum < rng.random((len(rows), 1))).sum(1).clip(0, P - 1)
            bps[rows, pick] += pts[pick]

        assist_pts = np.full(P, float(BPS_ASSIST))
        for t in teams:
            mine = team == t
            goals = rng.poisson(float(conc[~mine][0]), sims)  # his team scores what the other side is expected to concede
            for k in range(int(goals.max())):
                live = goals > k
                credit(g90, goal_pts, live, mine)
                credit(a90, assist_pts, live & (rng.random(sims) < ASSISTED_GOALS), mine)
            other_def = ~mine & defn
            bps[:, other_def] += np.where(goals[:, None] == 0, BPS_CS, BPS_CONCEDED * goals[:, None])
        bps = np.where(on, bps, -np.inf)
        top = np.argsort(-bps, axis=1)[:, :3]
        bonus = np.zeros((sims, P))
        for rank, pts in enumerate((3, 2, 1)):
            ok = np.isfinite(np.take_along_axis(bps, top[:, rank:rank + 1], 1))[:, 0]
            bonus[np.where(ok)[0], top[ok, rank]] = pts
        played = on.sum(0)
        out[idx] = np.where(played > 0, (bonus * on).sum(0) / np.maximum(played, 1), np.nan)
    return out


BONUS_CTX_FEATS = ["ctx_rank", "ctx_log_xbps", "ctx_gap_best", "ctx_gap_3rd", "ctx_share_top3", "ctx_n", "l_bon", "is_DEF", "is_MID", "is_FWD"]
BONUS_MODE = "blend"  # "context": learned from each player's BPS place in the match; "blend": model + simulation


def bonus_context(frame: pd.DataFrame, bps90: np.ndarray, mins: np.ndarray) -> pd.DataFrame:
    """Each player's expected BPS place among everyone in the same match, both teams.

    Expected BPS for the match = BPS per 90 x expected minutes / 90. Features: his rank, his BPS (log), the gap to
    the best other player, the gap to the 3rd best, his share of the top-3 total, and how many are expected to play."""
    x = pd.Series(np.clip(bps90 * np.clip(mins, 0, 90) / 90, 0, None), index=frame.index)
    key = [frame["season"], frame["fixture"]]
    g = x.groupby(key)
    rank = g.rank(ascending=False, method="first")
    first = g.transform("max")
    second = g.transform(lambda s: s.nlargest(2).iloc[-1] if len(s) > 1 else s.max())
    third = g.transform(lambda s: s.nlargest(3).iloc[-1] if len(s) > 2 else s.min())
    top3 = g.transform(lambda s: s.nlargest(3).sum())
    own = pd.Series(np.clip(bps90, 0, None), index=frame.index)  # his BPS if he plays the full match
    best_other = np.where(rank == 1, second, first)
    n = (x > 1).groupby(key).transform("sum")
    pos = frame["position"]
    return pd.DataFrame({
        "ctx_rank": rank.to_numpy(float), "ctx_log_xbps": np.log1p(own).to_numpy(float),
        "ctx_gap_best": (own - best_other).to_numpy(float), "ctx_gap_3rd": (own - third).to_numpy(float),
        "ctx_share_top3": (own / top3.replace(0, np.nan)).fillna(0).to_numpy(float), "ctx_n": n.to_numpy(float),
        "l_bon": frame["l_bon"].to_numpy(float) if "l_bon" in frame else np.zeros(len(frame)),
        "is_DEF": (pos == "DEF").to_numpy(float), "is_MID": (pos == "MID").to_numpy(float), "is_FWD": (pos == "FWD").to_numpy(float),
    }, index=frame.index)


def own_bps(df: pd.DataFrame, model_bps: np.ndarray) -> np.ndarray:
    """His own BPS record per 90 (shrunk a little to his role), falling back to the BPS model."""
    return df["r_bps"].fillna(pd.Series(model_bps, index=df.index)).to_numpy(float) if "r_bps" in df else model_bps


# Players' goals made to agree with their team's: in each match, the team's expected goals (the other side's expected
# goals conceded, from the clean sheet model) over the sum of its players' expected goals (at their expected minutes),
# against the same ratio's average over all teams; open-play goals and assists are scaled by that ratio to the power
# TEAM_SCALE (0 = off), so the split between team-mates stays as it is.
# Dec 2026: 0, 0.25, 0.5, 0.75, 1 tried on 2024-25 and 2025-26 with today's models: 0 best for goals and assists on both
# (goal log loss 0.23800 -> 0.23779, 0.23001 -> 0.22990; 1 worst). The players' own models already weigh their team and the
# opponent; scaling to the team's expected goals on top counted the match twice. Off.
TEAM_SCALE = float(os.environ.get("FPL_TEAM_SCALE", "0"))


def pen_match_factor(df: pd.DataFrame, conc: np.ndarray, fallback: np.ndarray) -> np.ndarray:
    """The goals a team is expected to score in this match (the other side's expected goals conceded) over the
    average of every team-match in the frame: how many more or fewer penalties than usual it should win."""
    if not PEN_BY_MATCH or not {"fixture", "team", "opp"} <= set(df.columns):
        return fallback
    key = (df["season"].astype(str) + "|" if "season" in df else "") + df["fixture"].astype(str)
    tkey, okey = key + "|" + df["team"].astype(str), key + "|" + df["opp"].astype(str)
    team_conc = pd.Series(conc, index=df.index).groupby(tkey).first()
    exp = okey.map(team_conc).astype(float)
    avg = float(exp[~tkey.duplicated()].mean())
    if not np.isfinite(avg) or avg <= 0:
        return fallback
    f = (exp / avg).to_numpy(float)
    return np.where(np.isfinite(f) & (f > 0), np.clip(f, 0.3, 3.0), fallback)


PEN_BY_MATCH = os.environ.get("FPL_PEN_BY_MATCH", "1") != "0"


def team_goal_scale(df: pd.DataFrame, conc: np.ndarray, player_goals: np.ndarray) -> np.ndarray:
    if not {"fixture", "team", "opp"} <= set(df.columns):
        return np.ones(len(df))
    key = (df["season"].astype(str) + "|" if "season" in df else "") + df["fixture"].astype(str)
    tkey, okey = key + "|" + df["team"].astype(str), key + "|" + df["opp"].astype(str)
    team_conc = pd.Series(conc, index=df.index).groupby(tkey).first()
    team_exp = okey.map(team_conc).astype(float)  # goals this team is expected to score
    psum = pd.Series(player_goals, index=df.index).groupby(tkey).transform("sum")
    r = team_exp / psum
    ok = r.notna() & np.isfinite(r) & (psum > 0.3)
    if not ok.any():
        return np.ones(len(df))
    one = ~tkey.duplicated() & ok
    rbar = float(np.exp(np.log(r[one]).mean()))
    f = ((r / rbar) ** TEAM_SCALE).where(ok, 1.0).clip(0.5, 2.0)
    if os.environ.get("FPL_TRACE") and "web_name" in df:
        hit = df["web_name"].astype(str).str.contains(os.environ["FPL_TRACE"]) & df["future"]
        for i in np.where(hit.to_numpy())[0][:2]:
            print(f"TRACE team scale {df['web_name'].iloc[i]}: team expected {team_exp.iloc[i]:.2f}, players' sum {psum.iloc[i]:.2f}, ratio {r.iloc[i]:.2f}, average ratio {rbar:.2f}, factor {f.iloc[i]:.3f}")
    print(f"Team goal scale: average ratio {rbar:.2f}, factor 10-90% {np.percentile(f[one], 10):.2f}-{np.percentile(f[one], 90):.2f}")
    return f.to_numpy(float)


# xMin Final (the position model's minutes, each club's 11 places x 90) for one gameweek, made outside the run and
# kept in xmin_final.json: {"gws": {"18": {"c<code>": minutes}, ...}}. Only for clean sheets and goals conceded: each
# side's expected goals = the sum over its players of goals per 90 x xMin Final / 90 (owned 1%+ GKs and defenders,
# GW6-16 of 2026-27: clean sheet log loss 0.5653 -> 0.5556, goals conceded RMSE 1.088 -> 1.076). Players' own xMin,
# goals, assists and bonus are left as they are. Off: FPL_XMIN_FINAL_CS=0, or no file, or another gameweek.
XMIN_FINAL_FILE = Path(__file__).resolve().parent / "xmin_final.json"
XMIN0B_FILE = Path(__file__).resolve().parent / "xmin_0b.json"
XMIN_FINAL_CS = os.environ.get("FPL_XMIN_FINAL_CS", "1") != "0"  # clean sheets / goals conceded from players' minutes
# 31 Dec 2026 (user): xMin 0B (tools/xmin0b.py -> xmin_0b.json) in place of xMin 2 for clean sheets; "xmin2" for the old file
CS_MINUTES = os.environ.get("FPL_CS_MINUTES", "0b")


def conc_from_xmin_final(df: pd.DataFrame, conc: np.ndarray, g90: np.ndarray) -> np.ndarray:
    """Goals each row's side is expected to concede, from the other side's players (xMin Final) where the file covers
    the match; the team model's figure elsewhere."""
    src = XMIN0B_FILE if CS_MINUTES == "0b" else XMIN_FINAL_FILE
    if not XMIN_FINAL_CS or not src.exists() or not {"fixture", "team", "opp", "GW", "pid"} <= set(df.columns):
        return conc
    try:
        d = json.loads(src.read_text())
        # {"gws": {"18": {"c<code>": minutes}, ...}}, or one gameweek {"gw": 18, "players": {...}}
        per = d["gws"] if "gws" in d else {str(d["gw"]): d["players"]}
        per = {int(g): {str(k): float(v) for k, v in pl.items()} for g, pl in per.items()}
    except Exception as e:
        print(f"xMin Final: file not read ({e})")
        return conc
    gwcol = df["GW"].astype(float).to_numpy()
    m = np.isin(gwcol, list(per))
    if "future" in df:
        m = m & df["future"].to_numpy(bool)
    if "season" in df:
        m = m & (df["season"].astype(str) == CURRENT_SEASON).to_numpy()
    if not m.any():
        return conc
    key = df["fixture"].astype(str)
    tkey, okey = key + "|" + df["team"].astype(str), key + "|" + df["opp"].astype(str)
    pids = df["pid"].astype(str).to_numpy()
    fm = np.array([per.get(int(g), {}).get(q, 0.0) if ok_ else 0.0 for g, q, ok_ in zip(gwcol, pids, m)], float)
    contrib = pd.Series(np.where(m, np.nan_to_num(g90) * fm / 90, 0.0), index=df.index)
    side = contrib[m].groupby(tkey[m]).sum()
    covered = pd.Series(fm, index=df.index)[m].groupby(tkey[m]).sum()   # minutes the file gives the side
    side = side[covered >= 900]   # only sides the file covers (11 x 90 = 990)
    lam = okey.map(side).to_numpy(float)
    ok = m & np.isfinite(lam)
    out = np.where(ok, lam, conc)
    if ok.any():
        print(f"{src.name} clean sheets GW{min(per)}-{max(per)}: {int((~tkey[ok].duplicated()).sum())} side-matches, conceded {np.mean(conc[ok]):.3f} -> {np.mean(out[ok]):.3f}")
    return out


class XPointsModel:
    def fit(self, train: pd.DataFrame) -> "XPointsModel":
        train = train[~train["future"] & train["minutes"].notna()]
        # the first GWs of the data have no position priors or player history yet
        train = train[train["t"] >= train["t"].min() + BURN_IN_GWS]
        self.rates = {k: _fit_rate(train, tgt, f, k == "yellow") for k, (tgt, f) in GLMS.items()}
        self.rate_real = None
        if REAL_SPLIT and "real_a" in train:
            rt = train[train["real_a"].notna()]
            if len(rt) > 5000:
                self.rate_real = _fit_rate(rt, "real_a", REAL_FEATS + PDUM)
                print(f"Real assists model: {len(rt)} rows")
        # each position's average baseline in the training rows (log scale), so that Step by step can damp a player
        # towards his own position's average (the same figure as the model's, written another way)
        try:
            gb = GLMS["goals"][1][0]
            GLM_POS_MEAN["g"] = {k_: float(v_) for k_, v_ in train.groupby("position")[gb].mean().items()}
            if self.rate_real is not None:
                GLM_POS_MEAN["r"] = {k_: float(v_) for k_, v_ in rt.groupby("position")[REAL_FEATS[0]].mean().items()}
        except Exception as e:
            print(f"Position baselines not worked out ({e})")
        for k in ("goals", "assists"):
            pipe = self.rates[k]
            try:
                sc, glm = pipe.steps[0][1], pipe.steps[-1][1]
                raw = glm.coef_ / sc.scale_
                print(f"{k} model, change in log rate per unit of each input: " + ", ".join(f"{n} {c:+.3f}" for n, c in zip(GLMS[k][1], raw)))
            except Exception:
                pass
        gk = train[train["position"] == "GK"]
        self.saves = _fit_rate(gk, "saves", SAVE_FEATS)
        self.bps = _fit_rate(train.assign(bps_pos=train["bps"].clip(lower=0)), "bps_pos", BPS_FEATS)
        # Bonus in match context: learned from past matches, his expected BPS place among everyone in the match
        # (pre-match figures only) against the bonus he got when he played 60+ minutes.
        self.bonus_ctx = None
        if {"season", "fixture"} <= set(train.columns):
            ctx = bonus_context(train, own_bps(train, self.bps.predict(train[BPS_FEATS])), train["w5_min"].fillna(0).to_numpy(float))
            rows = (train["minutes"] >= 60).to_numpy()
            if rows.sum() > 2000:
                self.bonus_ctx = HistGradientBoostingRegressor(loss="poisson", max_iter=300, learning_rate=0.05, max_leaf_nodes=15,
                                                               min_samples_leaf=80, random_state=0).fit(ctx[rows][BONUS_CTX_FEATS], train.loc[rows, "bonus"].fillna(0))
        # DefCon: count of defensive actions per 90, then the chance of reaching the threshold from that count and
        # his own record of reaching it, fitted on matches where FPL counts them.
        outf = train[(train["position"] != "GK") & train["defensive_contribution"].notna() & (train["minutes"] > 0)]
        self.dc, self.dc_combine = None, None
        if len(outf) >= DC_MIN_ROWS:
            self.dc = _fit_rate(outf, "defensive_contribution", DC_FEATS)
            full = outf[outf["minutes"] >= 60]
            X = self._dc_x(full, self.dc.predict(full[DC_FEATS]))
            hit = (full["defensive_contribution"] >= full["position"].map(DEFCON_THRESHOLD)).astype(int)
            if hit.nunique() == 2:
                self.dc_combine = LogisticRegression(C=1.0, max_iter=1000).fit(X, hit)
        tm = train.dropna(subset=["ga"]).groupby(["season", "fixture", "team"], as_index=False).first()
        self.conceded = _glm().fit(tm[TEAM_FEATS], tm["ga"].to_numpy())
        try:  # goals conceded = exp(a + b1 x ln(defence) + b2 x ln(opponent attack) + b3 x home), for the Steps tab
            sc, reg = self.conceded[0], self.conceded[-1]
            b = reg.coef_ / sc.scale_
            CONC_COEF.update({"a": float(reg.intercept_ - (b * sc.mean_).sum()), "def": float(b[0]), "att": float(b[1]),
                              "home": float(b[2]) if len(b) > 2 else 0.0, "feats": list(TEAM_FEATS)})
        except Exception:
            pass
        return self

    @staticmethod
    def _dc_x(df: pd.DataFrame, dc90: np.ndarray) -> np.ndarray:
        rate = df["defcon_rate"].clip(0.01, 0.99).to_numpy(float)
        thr = df["position"].map(DEFCON_THRESHOLD).fillna(12).to_numpy(float)
        return np.column_stack([np.log(rate / (1 - rate)), np.log(np.clip(dc90, 0.1, None) / thr)])

    def predict(self, df: pd.DataFrame, availability: pd.Series | None = None) -> pd.DataFrame:
        # xMin = weighted last-5 minutes, reduced by the FPL availability flag. FPL thresholds apply to that figure.
        # A player back from an injury or ban plays his usual minutes from before the absence (see minute_plan).
        avail = np.ones(len(df)) if availability is None else availability.fillna(1.0).to_numpy()
        base = usual_minutes(df)
        # Even a regular misses some matches nobody saw coming (a knock in training or the warm-up, a late rest):
        # NAILED_CUT off every player whose xMin is NAILED_MIN or more (2025-26 backtest: those started 95%, played
        # 6 minutes under their xMin; 3% off xMin 60+ took xPoints RMSE 1.8749 -> 1.8726 per match).
        pre = np.clip(base["min"] * avail, 0, 90)
        avail = avail * np.where(pre >= NAILED_MIN, 1 - NAILED_CUT, 1.0)
        xmin = np.clip(base["min"] * avail, 0, 90)
        p_play = np.clip(base["p1"] * avail, 0, 1)
        p_60 = np.clip(base["p60"] * avail, 0, 1)
        pos = df["position"]
        n90 = xmin / 90
        # Minutes in a match where he plays 60+. Clean sheets, goals conceded and DefCon count only the minutes he is
        # on the pitch.
        p_sub = np.clip(p_play - p_60, 0, 1)
        # his real minutes in the recent matches where he played 60+ (same 6 matches and weights as xMin); if he
        # has none, worked back from xMin
        est = np.where(p_60 > 0.01, np.clip((xmin - p_sub * SUB_MINUTES) / np.maximum(p_60, 0.01), 60, 90), 90.0)
        m60 = np.where(np.isnan(base["m60"]), est, np.clip(np.nan_to_num(base["m60"], nan=90.0), 60, 90))
        # PlayFull (share of his 60+ matches played in full) and Min6089 (his minutes in the other 60+ ones); with no
        # record, worked back from m60 (assuming 80 in a 60-89 match)
        pf_raw, m6089_raw = np.asarray(base.get("pf", np.full(len(df), np.nan)), float), np.asarray(base.get("m6089", np.full(len(df), np.nan)), float)
        m6089 = np.where(np.isnan(m6089_raw), np.where(m60 >= 89.5, 80.0, m60), np.clip(np.nan_to_num(m6089_raw, nan=80.0), 60, 89))
        pfull = np.where(np.isnan(pf_raw), np.clip((m60 - m6089) / np.maximum(90 - m6089, 1e-6), 0, 1), np.clip(np.nan_to_num(pf_raw), 0, 1))
        rate90 = {k: self.rates[k].predict(df[f]) for k, (_, f) in GLMS.items()}
        # Penalties on top of open-play goals: his share of team penalties while on the pitch x team penalties per match.
        pen_cond = df["pen_cond"].to_numpy(float) if "pen_cond" in df else df["pen_share_hist"].fillna(0).to_numpy(float)
        pen_cond = np.nan_to_num(pen_cond)
        # Team penalties in this match: the league rate times the goals the team is expected to score in it over an
        # average team's (opponent and venue included; 2025-26: log-likelihood +3.9 per 1000 matches against +1.5 with
        # the team's attack rating alone). No goals model yet: the attack rating.
        team_pens = df["league_pen_rate"].to_numpy(float) * pen_match_factor(df, self.conceded.predict(df[TEAM_FEATS]), df["team_att"].fillna(1.0).to_numpy(float))
        pen90 = pen_cond * team_pens  # penalties he takes in a full 90
        # His own miss rate over recent seasons, pulled to the league's (a saved penalty counts as a miss).
        miss = df["pen_miss_rate"].fillna(1 - PEN_CONVERSION).to_numpy(float) if "pen_miss_rate" in df else np.full(len(df), 1 - PEN_CONVERSION)
        conc = self.conceded.predict(df[TEAM_FEATS])
        g_glm, a_glm = rate90["goals"].copy(), rate90["assists"].copy()  # before the team scale (Accuracy, step by step)
        tscale = np.ones(len(df))
        if TEAM_SCALE > 0:
            f = team_goal_scale(df, conc, rate90["goals"] * n90 + pen90 * (1 - miss) * n90)
            tscale = np.asarray(f, float)
            rate90["goals"], rate90["assists"] = rate90["goals"] * f, rate90["assists"] * f
        # Each model input's factor (one player, step by step, on the Accuracy tab): the model's start for an average
        # player, times exp(coefficient x his standardised value) for every input; their product is the model figure.
        contrib = {}
        models_ = [(self.rates["goals"], GLMS["goals"][1], "g"), (self.rates["assists"], GLMS["assists"][1], "a")]
        if getattr(self, "rate_real", None) is not None:
            models_.append((self.rate_real, REAL_FEATS + PDUM, "r"))
        for glm, feats, tag in models_:
            steps_ = glm.named_steps if hasattr(glm, "named_steps") else {}
            reg = steps_.get("poissonregressor")
            sc = next((v for n_, v in steps_.items() if n_ != "poissonregressor"), None)
            if reg is None:
                continue
            z = sc.transform(df[feats]) if sc is not None and hasattr(sc, "transform") else df[feats].to_numpy(float)
            contrib[f"{tag}_int"] = np.full(len(df), float(np.exp(reg.intercept_)))
            # each input's average and spread in the training data and its learnt weight (How it works, step by step)
            mu = getattr(sc, "mean_", np.zeros(len(feats))); sd = getattr(sc, "scale_", np.ones(len(feats)))
            GLM_PARAMS[tag] = {c: [float(mu[j]), float(sd[j]), float(reg.coef_[j])] for j, c in enumerate(feats)}
            for j, c in enumerate(feats):
                contrib[f"{tag}c_{c}"] = np.exp(np.asarray(z)[:, j] * reg.coef_[j])
        fa90 = np.zeros(len(df))
        fa_parts = {}
        if FASSIST or (REAL_SPLIT and getattr(self, "rate_real", None) is not None):
            # Fantasy assists that are not real assists (2025-26: 27%), handed out by what goes with each kind:
            # a deflected pass or cross by xA, an earned penalty by touches in the box, a shot turned into an own goal
            # or scored on the rebound by xG; a quarter by minutes alone (FA_MIX), the rest by his figure.
            outf = (df["position"] != "GK").to_numpy()
            pos_a = df["position"].astype(str).to_numpy()
            nL = df["L_n90"].to_numpy(float)
            La, Lxa, Lxg, Lg = (df[c].to_numpy(float) for c in ("L_a", "L_xa", "L_xg", "L_g"))
            Lbox, Lbn = np.nan_to_num(df["L_box"].to_numpy(float)), np.nan_to_num(df["L_boxn90"].to_numpy(float))
            unc = np.clip(Lxg - Lg, 0, None)
            fa_parts = {k: np.zeros(len(df)) for k in ("fa_lg", "fa_rpass", "fa_rpen", "fa_rshot", "fa_xa", "fa_xalg", "fa_box", "fa_boxlg", "fa_unc", "fa_unclg",
                                                        "fa_pass", "fa_pen", "fa_shot")}
            fa90 = np.zeros(len(df))
            for ps, (r_pass, r_pen, r_shot) in FA_RATES.items():
                # his position's FAssist per 90 of each kind, times his figure against his position's average
                m_ = pos_a == ps
                W = m_ & (nL > 0)
                if not W.any():
                    continue
                lg = lambda a, b: float(np.nansum(a[W]) / max(np.nansum(b[W]), 1e-9))
                xa_lg, box_lg = lg(Lxa, nL), lg(Lbox, Lbn)
                box_p = (Lbox + K_XGA * box_lg) / (Lbn + K_XGA)
                if FA_SHOT_BY == "xg":
                    sh_p, sh_lg = df["r_xg"].to_numpy(float), lg(Lxg, nL)
                else:
                    unc_lg = lg(unc, nL); sh_p, sh_lg = (unc + K_XGA * unc_lg) / (nL + K_XGA), unc_lg
                rel = lambda x, l: FA_MIX + (1 - FA_MIX) * np.nan_to_num(x / max(l, 1e-9), nan=1.0)
                rp, re_, rs = rel(df["r_xa"].to_numpy(float), xa_lg), rel(box_p, box_lg), rel(sh_p, sh_lg)
                for k, v in (("fa_rpass", rp), ("fa_rpen", re_), ("fa_rshot", rs), ("fa_xa", df["r_xa"].to_numpy(float)), ("fa_xalg", np.full(len(df), xa_lg)),
                             ("fa_box", box_p), ("fa_boxlg", np.full(len(df), box_lg)), ("fa_unc", sh_p), ("fa_unclg", np.full(len(df), sh_lg)),
                             ("fa_pass", np.full(len(df), r_pass)), ("fa_pen", np.full(len(df), r_pen)), ("fa_shot", np.full(len(df), r_shot))):
                    fa_parts[k] = np.where(m_, v, fa_parts[k])
                fa90 = np.where(m_, r_pass * rp + r_pen * re_ + r_shot * rs, fa90)
            ctx = np.ones(len(df))  # the match: his team, the opponent, home or away (the assists model's own factors)
            for c in ("l_team_att", "gap_team_att", "l_opp_def", "gap_opp_def", "was_home"):
                if f"ac_{c}" in contrib:
                    ctx = ctx * contrib[f"ac_{c}"]
            fa90 = fa90 * ctx * tscale * outf
            fa_parts["fa_ctx"] = ctx
            if REAL_SPLIT and getattr(self, "rate_real", None) is not None:
                # part 1: real assists, their own model (his xA, his real assists against xA, the match); part 2: FAssist
                real_glm = self.rate_real.predict(df[REAL_FEATS + PDUM])
                real90 = real_glm * tscale
                fa_parts["real_glm"], fa_parts["real90"] = real_glm, real90
                rate90["assists"] = real90 + fa90
            else:
                rate90["assists"] = (1 - FA_PASS - FA_PEN - FA_SHOT) * rate90["assists"] + fa90
        rate90["goals"] = rate90["goals"] + pen90 * (1 - miss)
        n90r = n90
        if REAL_MIN:  # expected real minutes: added time after a full match, or after he comes on (see REAL_MIN)
            a1 = df["exp_h1"].to_numpy(float) if ADDED_BY_SEASON and "exp_h1" in df else np.full(len(df), ADD_H1)
            a2 = df["exp_h2"].to_numpy(float) if ADDED_BY_SEASON and "exp_h2" in df else np.full(len(df), ADD_H2)
            kk = 90 / (90 + a1 + a2)
            m1r = np.where(np.isnan(base["m1"]), float(SUB_MINUTES), np.clip(np.nan_to_num(base["m1"], nan=SUB_MINUTES), 1, 59))
            if FULL_SPLIT:  # PlayFull of his 60+ matches get 90 real minutes, the rest Min6089 + first-half added time
                e60 = pfull * 90.0 + (1 - pfull) * (m6089 + a1) * kk
            else:
                e60 = np.where(m60 >= 89.5, 90.0, (m60 + a1) * kk)
            esub = np.clip((m1r + a2 + a1 * (m1r > 45)) * kk, 0, 90)
            n90r = (p_60 * e60 + p_sub * esub) / 90
        lam = {k: rate90[k] * (n90 if k == "yellow" else n90r) for k in rate90}
        red90 = df["r_rc"].to_numpy(float)
        conc_goals = conc  # goals, bonus and penalties keep the plain figure; the shot-stopping factor is for clean sheets alone
        if GK_W and "team_gk" in df:
            conc = conc * df["team_gk"].fillna(1.0).to_numpy(float) ** GK_W
        conc = conc_from_xmin_final(df, conc, rate90["goals"])   # xMin Final, clean sheets and conceded only
        if CS_PLAYERS_BT and {"season", "fixture", "team", "opp"} <= set(df.columns):
            # experiment (backtests): past matches' clean sheets as the site works out the next ones: the other side's
            # goals per 90 x its players' xMin, minutes scaled to 11 x 90
            past_ = ~df["future"].to_numpy(bool) if "future" in df else np.ones(len(df), bool)
            k_ = pd.MultiIndex.from_arrays([df["season"].astype(str), df["fixture"], df["team"].astype(str)])
            sd_ = pd.DataFrame({"gm": np.nan_to_num(rate90["goals"]) * xmin, "m": xmin}, index=k_).groupby(level=[0, 1, 2]).sum()
            lam_ = (sd_["gm"] / sd_["m"].replace(0, np.nan) * 990 / 90).to_dict()
            ko_ = pd.MultiIndex.from_arrays([df["season"].astype(str), df["fixture"], df["opp"].astype(str)])
            ps_ = np.array([lam_.get(k) for k in ko_], float)
            ok_ = past_ & np.isfinite(ps_)
            conc = np.where(ok_, ps_, conc)
        pcs = cs_prob(conc)
        is_gkdef = pos.isin(["GK", "DEF"]).to_numpy()

        pts_app = p_play + p_60  # FPL: 1 point for 1+ minutes, another for 60+
        pts_goal = lam["goals"] * pos.map(GOAL_PTS).to_numpy()
        pts_ast = lam["assists"] * 3
        # FPL gives clean-sheet points and the goals-conceded deduction only to players with 60+ minutes.
        floor_half = lambda g: -1.0 * is_gkdef * conc_floor_half(g)  # -E[floor(G/2)] (Poisson, or CONC_K's negative binomial)
        on = conc * m60 / 90  # goals conceded while he is on (60+ minutes)
        pcs_on = cs_prob(on)
        pts_cs = p_60 * pcs_on * pos.map(CS_PTS).to_numpy()
        full_conc = floor_half(conc)  # over 90
        pts_conc = floor_half(on) * p_60
        gk = (pos == "GK").to_numpy()
        full_save = np.zeros(len(df))
        if gk.any():
            mu = self.saves.predict(df.loc[gk, SAVE_FEATS])
            full_save[gk] = sum(poisson.sf(3 * j - 1, mu) for j in range(1, 11))  # E[floor(S/3)] over 90
        pts_save = full_save * n90
        dc90 = self.dc.predict(df[DC_FEATS]) if self.dc is not None else df["r_dc"].to_numpy(float)
        if DC_SIMPLE is not None:
            # simple form: his own DefCon per 90 (decayed, padded with the role average when he has little data),
            # times the opponent's DefCon-allowed ratio to the power DC_SIMPLE
            opp = df["opp_dc_allowed"].astype(float).fillna(1.0).clip(0.5, 2.0).to_numpy() if "opp_dc_allowed" in df else np.ones(len(df))
            dc90 = df["r_dc"].astype(float).to_numpy() * opp ** DC_SIMPLE
            tr = os.environ.get("FPL_TRACE")
            if tr and "web_name" in df:
                for nm in tr.split("|"):
                    for i in np.where((df["web_name"].astype(str).str.contains(nm) & df["future"]).to_numpy())[0][:1]:
                        r = df.iloc[i]
                        print(f"TRACE dcs {r['web_name']} {r.get('team')} {r.get('dc_role', r.get('role'))} GW{r.get('GW')} v {r.get('opp')}: own {float(r['L_dcs']) / max(float(r['L_dcn']), 1e-9):.2f} over {float(r['L_dcn']):.1f}, "
                              f"league role avg {float(r['p_dc']):.2f}, club role avg {float(r.get('p_dc_team', np.nan)):.2f}, K {K_DC} -> {float(r['r_dc']):.2f}; x{opp[i] ** DC_SIMPLE:.3f} -> {dc90[i]:.2f}")
        # DefCon: his expected defensive actions over 90 x his minutes / 90, then the chance of reaching 10 (DEF) or 12
        # with that many (a Poisson count), for a match of 60+ (m60 minutes) and a short one (m1 minutes)
        thr = pos.map(DEFCON_THRESHOLD).fillna(12).to_numpy(float)
        m1 = np.where(np.isnan(base["m1"]), float(SUB_MINUTES), np.clip(np.nan_to_num(base["m1"], nan=SUB_MINUTES), 1, 59))
        dc_at = lambda mins: _nb_sf(thr, np.clip(dc90, 1e-6, None) * mins / 90, DC_SIZE or None)
        p_def, p_def60, p_defsub = dc_at(90.0), dc_at(m60), dc_at(m1)
        if REAL_MIN and DC_REAL:  # real minutes (added time counted, see REAL_MIN): full match, 60-89 match, short one
            p_def60 = (pfull * p_def + (1 - pfull) * dc_at((m6089 + a1) * kk)) if FULL_SPLIT else dc_at(e60)
            p_defsub = dc_at(esub)
        dc_mu90 = dc90
        pts_def = (~gk) * (p_60 * p_def60 + p_sub * p_defsub) * DEFCON_PTS
        saves90 = np.zeros(len(df))
        if gk.any():
            saves90[gk] = mu
        # Penalty saves: penalties the opponent is expected to win (league rate x their attack) x share saved.
        # the other side's penalties, the same way: the goals his team is expected to concede over the average
        oa = df["opp_att"].fillna(1.0).to_numpy(float)
        if PEN_BY_MATCH and {"fixture", "team"} <= set(df.columns):
            key_ = (df["season"].astype(str) + "|" if "season" in df else "") + df["fixture"].astype(str) + "|" + df["team"].astype(str)
            cs_ = pd.Series(conc, index=df.index)
            avg_ = float(cs_[~key_.duplicated()].mean())
            oa = np.where(np.isfinite(conc) & (avg_ > 0), np.clip(conc / max(avg_, 1e-9), 0.3, 3.0), oa)
        opp_pens = df["league_pen_rate"].to_numpy(float) * oa
        save_share = df["league_pen_save"].to_numpy(float) if "league_pen_save" in df else np.full(len(df), PEN_SAVE_SHARE)
        ps90 = gk * opp_pens * save_share
        full_pensave = ps90 * PEN_SAVE_PTS
        pts_pensave = full_pensave * n90
        pm90, og90 = pen90 * miss, df["r_og"].to_numpy(float)
        full_penmiss, full_own = pm90 * PEN_MISS_PTS, og90 * OWN_GOAL_PTS
        pts_penmiss, pts_own = full_penmiss * n90, full_own * n90
        if YC_EXTRA:
            m1c = np.where(np.isnan(base["m1"]), float(SUB_MINUTES), np.clip(np.nan_to_num(base["m1"], nan=SUB_MINUTES), 1, 59))
            lam["yellow"] = rate90["yellow"] * (p_60 * card_minutes(m60) + p_sub * card_minutes(m1c)) / 90
        pts_card = -lam["yellow"] - 3 * red90 * n90
        out = pd.DataFrame({
            "xmin": xmin, "p_play": p_play, "p_60": p_60, "xg": lam["goals"], "xa": lam["assists"],
            "xbonus": lam["bonus"], "p_cs": pcs, "g90": rate90["goals"], "a90": rate90["assists"], "g90_glm": g_glm, "a90_glm": a_glm, "y90": rate90["yellow"], "r90": red90, "bonus90": rate90["bonus"], "pen90": pen90, "pen_cond_used": pen_cond, "team_pens": team_pens, "pts_app": pts_app, "pts_goal": pts_goal, "pts_ast": pts_ast,
            "pts_bonus": lam["bonus"], "pts_cs": pts_cs, "pts_conc": pts_conc, "pts_save": pts_save, "pts_pensave": pts_pensave, "pts_penmiss": pts_penmiss, "pts_own": pts_own, "pm90": pm90, "og90": og90, "saves90": saves90, "conc90": conc_goals, "concs90": conc, "ps90": ps90,
            "pts_defcon": pts_def, "pts_card": pts_card,
        }, index=df.index)
        goal_pts, cs_pts = pos.map(GOAL_PTS).to_numpy(), pos.map(CS_PTS).to_numpy()
        # Value of each component if he plays a full 90, so the site can rescale when xMin is edited.
        out["full_goal"], out["full_assist"], out["full_bonus"] = rate90["goals"] * goal_pts, rate90["assists"] * 3, rate90["bonus"]
        out["full_cs"], out["full_conceded"], out["full_saves"] = pcs * cs_pts, full_conc, full_save
        out["full_pensave"], out["full_penmiss"], out["full_own"] = full_pensave, full_penmiss, full_own
        out["full_defcon"] = (~gk) * p_def * DEFCON_PTS
        out["full_cards"] = -rate90["yellow"] - 3 * red90
        out["p_defcon"] = (~gk) * p_def  # if he plays the full 90
        out["p_defcon_60"] = (~gk) * p_def60  # in a match where he plays 60+ (his usual minutes then)
        out["m60"], out["p_cs_on"], out["dc_mu90"] = m60, pcs_on, (~gk) * dc_mu90
        out["tscale"] = tscale
        out["lam_y"] = lam["yellow"]
        out["fa90"] = fa90
        for k_, v_ in fa_parts.items():
            out[k_] = v_
        for k_, v_ in contrib.items():
            out[k_] = v_
        out["m1"] = m1
        out["p_full"], out["m6089"] = p_60 * pfull, m6089  # PlayFull (chance of the full 90) and Min6089
        out["m6089_raw"] = m6089_raw
        out["m60_raw"], out["m1_raw"] = base["m60"], base["m1"]
        out["p60_usual"], out["p1_usual"] = base["p60"], base["p1"]
        out["dc90"], out["bps90"] = (~gk) * dc90, self.bps.predict(df[BPS_FEATS])
        # Bonus: half the per-player model, half a simulation of each match, where he competes for the top 3 BPS with
        # everyone on the pitch, both teams (Accuracy page: best correlation of the versions tried).
        if {"season", "fixture", "team"} <= set(df.columns):
            out["bonus90_glm"] = out["bonus90"]
            # His BPS in the simulation is his own BPS record per 90 (r_bps), which keeps players like Bruno or
            # Gabriel, who earn BPS beyond goals, above the average more than the BPS model does.
            frame = pd.concat([df[["season", "fixture", "team", "position"]], out], axis=1)
            if "r_bps" in df:
                frame["bps90"] = df["r_bps"].fillna(out["bps90"]).to_numpy(float)
            sim = simulate_bonus(frame, sd=BONUS_SIM_SD)
            b90 = np.where(np.isnan(sim), out["bonus90"], BONUS_SIM_SHARE * sim + (1 - BONUS_SIM_SHARE) * out["bonus90"])
            out["bonus90_blend"] = b90
            if self.bonus_ctx is not None:
                ctx = bonus_context(df, own_bps(df, out["bps90"].to_numpy(float)), xmin)
                out["bonus90_ctx"] = self.bonus_ctx.predict(ctx[BONUS_CTX_FEATS])
                if BONUS_MODE == "context":
                    b90 = out["bonus90_ctx"].to_numpy(float)
            out["bonus90"], out["full_bonus"], out["xbonus"] = b90, b90, b90 * n90
            out["pts_bonus"] = b90 * n90
        out["xpts"] = out[[c for c in out.columns if c.startswith("pts_")]].sum(axis=1)
        return out

    def explain(self) -> pd.DataFrame:
        rows = []
        models = {k: (self.rates[k], f) for k, (_, f) in GLMS.items()} | {"saves": (self.saves, SAVE_FEATS), "conceded": (self.conceded, TEAM_FEATS)}
        for name, (m, feats) in models.items():
            coef = m[-1].coef_ / m[0].scale_
            rows += [{"target": name, "feature": f, "coef": round(float(c), 3)} for f, c in zip(feats, coef)]
        return pd.DataFrame(rows)


# ---------------------------------------------------------------- backtest
def load_history(data_dir: Path, seasons: list[str]) -> pd.DataFrame:
    raw = pd.concat([load_season(data_dir, s) for s in seasons], ignore_index=True)
    return rotate_skip(beach_skip(historic_absences(yellow_bans(clean(add_core(raw, data_dir, seasons), seasons)))))


INJURY_ARCHIVE = Path(__file__).resolve().parent / "archive" / "injuries"


def _plain(s) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z ]", "", re.sub(r"[-.']", " ", s)).split())


def _club_full(s) -> str:
    """A club's name as FPL and FotMob can both give it: "Manchester United" and "Man Utd" are "man utd"."""
    s = _plain(s).replace("afc ", "").replace(" fc", "")
    alias = {"manchester city": "man city", "manchester united": "man utd", "tottenham hotspur": "spurs", "tottenham": "spurs",
             "nottingham forest": "nottm forest", "brighton hove albion": "brighton", "wolverhampton wanderers": "wolves",
             "newcastle united": "newcastle", "west ham united": "west ham", "leeds united": "leeds", "leicester city": "leicester",
             "ipswich town": "ipswich", "nott m forest": "nottm forest"}
    return alias.get(s, s)


def _club(s) -> str:
    s = _plain(s).replace("afc ", "").replace(" fc", "")
    alias = {"manchester city": "man city", "manchester united": "man utd", "tottenham hotspur": "spurs", "nottingham forest": "nottm forest",
             "brighton hove albion": "brighton", "wolverhampton wanderers": "wolves", "nott m forest": "nottm forest"}
    v = alias.get(s, s)
    return v if v.startswith("man ") else v.split()[0]  # the two Manchester clubs stay apart


def _one_web(name: str, rows: pd.DataFrame, web: pd.Series | None = None) -> int | None:
    """Like _one, trying FPL's short name first: FotMob writes some players by one name ("Gabriel", "Murillo"),
    which several full names contain. web: short names by row (past seasons have none: taken from the player's id)."""
    n = _plain(name)
    if web is not None:
        hit = [i for i, w in zip(rows.index, web.reindex(rows.index)) if isinstance(w, str) and _plain(w) == n]
        if len(hit) == 1:
            return hit[0]
    return _one(name, list(zip(rows.index, rows["name"])))


def _web_names(df: pd.DataFrame) -> pd.Series:
    """Each row's FPL short name, from any season that has it for the same player."""
    if "web_name" not in df:
        return pd.Series(np.nan, index=df.index, dtype=object)
    by = df.dropna(subset=["web_name"]).groupby("pid")["web_name"].last()
    return df["web_name"].where(df["web_name"].notna(), df["pid"].map(by))


def _one(name: str, pool: list) -> int | None:
    """The row in pool [(index, full name)] that a FotMob name means, or None when unsure."""
    n = _plain(name)
    tests = (lambda r: _plain(r) == n,
             lambda r: _plain(r).split()[-1:] == n.split()[-1:] and _plain(r).split()[:1] == n.split()[:1],
             lambda r: set(n.split()) <= set(_plain(r).split()),
             lambda r: n.split()[-1:] == _plain(r).split()[-1:])
    for t in tests:
        hit = [i for i, r in pool if t(r)]
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            return None
    return None


# Past seasons whose matchday squads (FotMob line-ups, archive/fotmob) mark who was absent: a player of the club who
# was in one of its squads earlier and in one later that season, but in neither the starters nor the substitutes of
# this match, counts as out for it (reason not known: not an injury). Not used for the current season.
# Dec 2026 (user's rule): this season's injuries only from official sources (FPL's news, the admin's input), so
# matchday-squad absences count for past seasons only (FPL_SQUAD_NOW=1 brings them back for this season's GW1-9)
SQUAD_ABSENT_SEASONS = tuple(x for x in os.environ.get("FPL_SQUAD_ABSENT", "2023-24,2024-25,2025-26").split(",") if x)
# Dec 2026 (user's rule): past seasons' absences only from the Premier League site's matchday squads (not in the
# starting XI or on the bench: absent, left out of the minutes formula); FotMob's injury lists and Soccerway's injury
# spells are no longer read (FPL_PAST_INJ=1 brings them back)
PAST_INJ_RECORDS = os.environ.get("FPL_PAST_INJ", "0") != "0"
FPL_NEWS_PAST = os.environ.get("FPL_NEWS_PAST", "0") != "0"  # past seasons: FPL's own pre-deadline flags (archive/injuries/fpl_news_*) in place of nothing; off: 2025-26 backtest 2.9493 vs 2.9061 with the matchday squads (Dec 2026)
SQUAD_ABSENT_NOW = os.environ.get("FPL_SQUAD_NOW", "1" if os.environ.get("FPL_RED_SIMPLE", "1") != "0" else "0") != "0"  # this season too: out of the matchday squad = absent
SQUAD_NOW_MAX_GW = int(os.environ.get("FPL_SQUAD_NOW_MAX_GW", "99" if os.environ.get("FPL_RED_SIMPLE", "1") != "0" else "9"))  # this season: only up to this gameweek (the injury log covers the rest)
SQUAD_TO_END = os.environ.get("FPL_SQUAD_TO_END", "1") != "0"  # ... also after his last matchday squad so far
SQUAD_SKIP = os.environ.get("FPL_SQUAD_SKIP", "1") != "0"  # out of the matchday squad: "absent", left out of the formula (kept, user 30 Dec 2026)
ADMIN_ABS_SKIP = os.environ.get("FPL_ADMIN_ABS_SKIP", "1") != "0"  # an admin's absence: its matches left out of the formula


WIDE_FWD_AM = os.environ.get("FPL_WIDE_AM", "1") != "0"


def role6_of(pos: pd.Series) -> pd.Series:
    """Six roles from FotMob's starting place: goalkeeper, centre-back, full-back or wing-back, holding / central /
    box-to-box midfielder, attacking midfielder or winger, forward."""
    p = pos.to_numpy(float)
    # the wide places of a front three (103 and 107, as in 4-3-3) are wingers: attacking midfield, not forward
    wide = np.isin(p, [101, 102, 103, 107, 108, 109]) if WIDE_FWD_AM else np.zeros(len(p), bool)
    out = np.select([p == 11, (p >= 33) & (p <= 37), np.isin(p, [32, 38, 51, 52, 58, 59, 62, 68]),
                     ((p >= 63) & (p <= 67)) | ((p >= 73) & (p <= 77)), np.isin(p, [71, 72, 78, 79]) | ((p >= 81) & (p <= 89)) | wide, p >= 100],
                    ROLES6, default="")
    return pd.Series(np.where(out == "", None, out), index=pos.index, dtype=object)


TEAM_PAD_K = float(os.environ.get("FPL_TEAM_PAD_K", "20"))  # 90s of league average a club's own record is padded with (0: off; 60 tried, about level)


def team_pad(df: pd.DataFrame, roll: pd.DataFrame) -> None:
    """The average a player's xG and xA are padded with is moved to his club's: xG and xA per 90 of every
    player who played for that club in that FPL position (all seasons before the gameweek), against the league's for
    the position; the club's record padded with TEAM_PAD_K 90s at the league's. p_xg and p_xa are multiplied by it."""
    hist = ~df["future"] & df["position"].isin(["DEF", "MID", "FWD"])
    st = pd.DataFrame({"n90": roll["n90"], "xg": roll["xg"], "xa": roll["xa"]}, index=df.index)[hist.to_numpy()]
    tfs = sorted(df["tf"].unique())
    team = df["team"].astype(str)
    pos = df["position"].astype(str)
    lg = st.groupby([pos[hist], df.loc[hist, "tf"]]).sum()
    lg = lg.reindex(pd.MultiIndex.from_product([["DEF", "MID", "FWD"], tfs]), fill_value=0.0)
    lg = lg.groupby(level=0).cumsum().groupby(level=0).shift(1).fillna(0.0)
    tm = st.groupby([team[hist] + "|" + pos[hist], df.loc[hist, "tf"]]).sum()
    keys_ = sorted(set(team + "|" + pos))
    tm = tm.reindex(pd.MultiIndex.from_product([keys_, tfs]), fill_value=0.0)
    tm = tm.groupby(level=0).cumsum().groupby(level=0).shift(1).fillna(0.0)
    row_key = pd.MultiIndex.from_arrays([team + "|" + pos, df["tf"]])
    row_lg = pd.MultiIndex.from_arrays([pos, df["tf"]])
    for c in ("xg", "xa"):
        L = (lg[c] / lg["n90"].where(lg["n90"] > 0)).reindex(row_lg).to_numpy(float)
        S, N = tm[c].reindex(row_key).to_numpy(float), tm["n90"].reindex(row_key).to_numpy(float)
        f = ((np.nan_to_num(S) + TEAM_PAD_K * L) / (np.nan_to_num(N) + TEAM_PAD_K)) / L
        f = np.where(np.isfinite(f) & (df["position"] != "GK").to_numpy(), np.clip(f, 0.3, 3.0), 1.0)
        if "club_direct" in df:  # rows padded with the club's own role averages already
            f = np.where(df["club_direct"].to_numpy(bool), 1.0, f)
        df[f"p_{c}"] = df[f"p_{c}"] * f
        df[f"team_pad_{c}"] = f
    print("Club padding: factor xG " + ", ".join(f"{q}={df.loc[df['future'], 'team_pad_xg'].quantile(q):.2f}" for q in (0.1, 0.5, 0.9)))


# Dec 2026 (user's choice): on. His own matches, then his club's 38 in his roles, then 38 at the league's role average,
# each club or league match counted as 10 minutes; one half-life 24 over the whole chain. About level with the 5-90s
# padding: 2.7936 / 2.9038 against 2.7931 / 2.9041, this season GW6-15 2.8875 against 2.8869.
CHAIN = os.environ.get("FPL_CHAIN", "1") != "0"
DC_CHAIN = os.environ.get("FPL_DC_CHAIN", "1") != "0"  # DefCon from the same chain as npxG/xA (Dec 2026: level with the K_DC padding on 2024-25, 2025-26 and GW6-15)
CHAIN_ONE90 = os.environ.get("FPL_CHAIN_ONE90", "1") != "0"  # each club or league match in the chain counts as one 90
CHAIN_CLUB, CHAIN_LEAGUE = int(os.environ.get("FPL_CHAIN_CLUB", "38")), int(os.environ.get("FPL_CHAIN_LEAGUE", "38"))
CHAIN_INTERLEAVE = os.environ.get("FPL_CHAIN_INTERLEAVE", "0") != "0"  # club and league matches take turns in the chain
CHAIN_MATCH_MIN = float(os.environ.get("FPL_CHAIN_MATCH_MIN", "10"))  # minutes each club or league match counts as (the user's sheet: 10)


def chain_baseline(df, stats, r6, hist, avg, w, tfs, tf_idx) -> None:
    """The user's chain (Dec 2026): a player's npxG and xA per 90 from one record, newest first, weighted by age with
    half-life HL_LONG: his own latest HISTORY_MATCHES matches, then his club's latest CHAIN_CLUB gameweeks in his roles
    (every club player who started there), then CHAIN_LEAGUE made-up gameweeks at the league's role average. A player
    with a long record barely touches the club's and league's part (it sits at the far end); a new signing leans on what
    his club's players in his role did; a new player at a promoted club starts from the league's role average.
    Sets chain_n, chain_xg, chain_xa: the club and league parts, already weighted, to add to L_n90, L_xg, L_xa."""
    d = 0.5 ** (1 / HL_LONG)
    team = df["team"].astype(str)
    ct = stats[["n90", "xg", "xa"]].groupby([team[hist] + "|" + r6[hist], df.loc[hist, "tf"]]).sum()
    keys_ = sorted(set(team[hist] + "|" + r6[hist]))
    ct = ct.reindex(pd.MultiIndex.from_product([keys_, tfs]), fill_value=0.0)
    res = {}  # (key, tf) -> (n90, xg, xa, count) of the club's gameweeks before tf, newest weighted 1
    res_dc = {}  # (key, tf) -> (dcs, dcn) the same for DefCon (only gameweeks with DefCon counts)
    cdc = stats[["dcs", "dcn"]].groupby([team[hist] + "|" + r6[hist], df.loc[hist, "tf"]]).sum().reindex(pd.MultiIndex.from_product([keys_, tfs]), fill_value=0.0)
    for k in keys_:
        a = ct.loc[k][["n90", "xg", "xa"]].to_numpy(float)
        b = cdc.loc[k][["dcs", "dcn"]].to_numpy(float)
        seen, seen_dc = [], []
        for t_i, tf_ in enumerate(tfs):
            if seen and CHAIN_CLUB > 0:
                h = np.array(seen[-CHAIN_CLUB:][::-1])
                wt = d ** ((2 if CHAIN_INTERLEAVE else 1) * np.arange(len(h)))  # interleaved: every other place
                res[(k, tf_)] = (*(wt @ h), len(h))
            if seen_dc and CHAIN_CLUB > 0:
                h = np.array(seen_dc[-CHAIN_CLUB:][::-1])
                res_dc[(k, tf_)] = (*(d ** np.arange(len(h)) @ h), len(h))
            if a[t_i, 0] > 0:  # one club match counts as one match: its players in the role, scaled to one 90
                seen.append(a[t_i] / a[t_i, 0] * CHAIN_MATCH_MIN / 90 if CHAIN_ONE90 else a[t_i])
            if b[t_i, 1] > 0:
                seen_dc.append(b[t_i] / b[t_i, 1] * CHAIN_MATCH_MIN / 90)
    # a club's usual 90s in a role per gameweek (league, before the gameweek)
    lg_n = stats["n90"].groupby([r6[hist], df.loc[hist, "tf"]]).sum().reindex(pd.MultiIndex.from_product([ROLES6, tfs]), fill_value=0.0)
    n_gw = lg_n.groupby(level=1).sum().gt(0).astype(float).cumsum().shift(1).fillna(0.0)
    per_gw = lg_n.groupby(level=0).cumsum().groupby(level=0).shift(1).fillna(0.0).unstack(0).div(20 * n_gw.replace(0, np.nan), axis=0)
    per_gw = per_gw.reindex(index=tfs, columns=ROLES6).reindex(tf_idx).to_numpy(float)
    tail = float((d ** np.arange(CHAIN_LEAGUE)).sum())
    if CHAIN_ONE90:
        per_gw = np.where(np.isfinite(per_gw), CHAIN_MATCH_MIN / 90, np.nan)
    m = np.minimum(df["L_cnt"].fillna(0.0).to_numpy(float), HISTORY_MATCHES) if "L_cnt" in df else np.zeros(len(df))
    Lxg = avg["xg"].reindex(index=tfs, columns=ROLES6).reindex(tf_idx).to_numpy(float)
    Lxa = avg["xa"].reindex(index=tfs, columns=ROLES6).reindex(tf_idx).to_numpy(float)
    Ldc = avg["dc"].reindex(index=tfs, columns=ROLES6).reindex(tf_idx).to_numpy(float) if "dc" in avg else np.full((len(df), len(ROLES6)), np.nan)
    out = np.zeros((len(df), 3)); ok = np.ones(len(df), bool)
    out_dc = np.zeros((len(df), 2)); ok_dc = np.ones(len(df), bool)
    tfv = df["tf"].to_numpy()
    for j, r in enumerate(ROLES6):
        use = w[:, j] > 0
        if not use.any():
            continue
        kk = (team + "|" + r).to_numpy()
        C = np.array([res.get((k, t), (0.0, 0.0, 0.0, 0)) for k, t in zip(kk, tfv)], float)
        tn = tail * per_gw[:, j]
        T = np.stack([tn, tn * Lxg[:, j], tn * Lxa[:, j]], axis=1)
        if CHAIN_INTERLEAVE:
            # club and league matches take turns (club 1, league 1, club 2, league 2, ...); once the club's run out,
            # the league's go on alone: league match j sits at place j + min(j + 1, club matches) after his own
            jj = np.arange(CHAIN_LEAGUE)
            tw = np.array([(d ** (jj + np.minimum(jj + 1, c_))).sum() for c_ in range(CHAIN_CLUB + 1)])
            T2 = T / tail * tw[np.clip(C[:, 3].astype(int), 0, CHAIN_CLUB)][:, None]
            part = (d ** m)[:, None] * (C[:, :3] + T2)
        else:
            part = (d ** m)[:, None] * C[:, :3] + (d ** (m + C[:, 3]))[:, None] * T
        ok &= ~use | np.isfinite(part).all(axis=1)
        out += np.where(use[:, None], w[:, [j]] * np.nan_to_num(part), 0.0)
        # DefCon: the same chain (his own record, then the club's role matches, then the league's role average)
        Cd = np.array([res_dc.get((k, t), (0.0, 0.0, 0)) for k, t in zip(kk, tfv)], float)
        tnd = tail * CHAIN_MATCH_MIN / 90
        Td = np.stack([np.full(len(df), tnd) * Ldc[:, j], np.full(len(df), tnd)], axis=1)
        pd_ = (d ** m)[:, None] * Cd[:, :2] + (d ** (m + Cd[:, 2]))[:, None] * Td
        ok_dc &= ~use | np.isfinite(pd_).all(axis=1)
        out_dc += np.where(use[:, None], w[:, [j]] * np.nan_to_num(pd_), 0.0)
    good = ok & (df["position"] != "GK").to_numpy() & (out[:, 0] > 0)
    dump = os.environ.get("FPL_CHAIN_DUMP")
    if dump:  # print one player's chain (his first coming match)
        sel = df.index[df["name"].astype(str).str.contains(dump, case=False) & df["future"]]
        if len(sel):
            i0 = df.loc[sel, "tf"].idxmin(); ip = df.index.get_loc(i0)
            pid_, tf0 = df.at[i0, "pid"], df.at[i0, "tf"]
            print(f"D player {df.at[i0, 'name']} {df.at[i0, 'team']} {df.at[i0, 'position']} GW{df.at[i0, 'GW']} roles {df.at[i0, 'role6'] if 'role6' in df else ''}; own matches m={m[ip]:.0f}")
            own = df[(df["pid"] == pid_) & (df["tf"] < tf0) & ~df["future"]].sort_values("tf").tail(HISTORY_MATCHES)
            st_ = stats.reindex(own.index)
            for k_, (ix, r_) in enumerate(list(own.iterrows())[::-1]):
                print(f"D own {k_ + 1} | {r_['season']} GW{r_['GW']} {r_['team']} | w {d ** k_:.3f} | 90s {np.nan_to_num(st_.at[ix, 'n90']):.2f} | npxG {np.nan_to_num(st_.at[ix, 'xg']):.2f} | xA {np.nan_to_num(st_.at[ix, 'xa']):.2f}")
            for j, r in enumerate(ROLES6):
                if w[ip, j] <= 0:
                    continue
                k = f"{df.at[i0, 'team']}|{r}"
                a = ct.loc[k][["n90", "xg", "xa"]] if k in ct.index.get_level_values(0) else None
                rows_ = [] if a is None else [(t_, v) for t_, v in zip(tfs, a.to_numpy(float)) if t_ < tf0 and v[0] > 0][-CHAIN_CLUB:][::-1]
                gwmap = df.drop_duplicates("tf").set_index("tf")[["season", "GW"]]
                print(f"D club {k} share {w[ip, j]:.0%}: {len(rows_)} club matches")
                for q, (t_, v) in enumerate(rows_):
                    print(f"D club {q + 1} | {gwmap.at[t_, 'season']} GW{gwmap.at[t_, 'GW']} | w {d ** (m[ip] + q):.3f} | role 90s {v[0]:.2f} | npxG/90 {v[1] / v[0]:.3f} | xA/90 {v[2] / v[0]:.3f}")
                print(f"D league {r}: {CHAIN_LEAGUE} matches at npxG/90 {Lxg[ip, j]:.3f} xA/90 {Lxa[ip, j]:.3f}, weights {d ** (m[ip] + len(rows_)):.3f} .. {d ** (m[ip] + len(rows_) + CHAIN_LEAGUE - 1):.3f}")
            print(f"D totals: own 90s {df.at[i0, 'L_n90']:.2f} npxG {df.at[i0, 'L_xg']:.3f} xA {df.at[i0, 'L_xa']:.3f}; club+league 90s {out[ip, 0]:.2f} npxG {out[ip, 1]:.3f} xA {out[ip, 2]:.3f}")
            print(f"D chain npxG/90 {(df.at[i0, 'L_xg'] + out[ip, 1]) / (df.at[i0, 'L_n90'] + out[ip, 0]):.3f} xA/90 {(df.at[i0, 'L_xa'] + out[ip, 2]) / (df.at[i0, 'L_n90'] + out[ip, 0]):.3f}; own only npxG/90 {df.at[i0, 'L_xg'] / max(df.at[i0, 'L_n90'], 1e-9):.3f} xA/90 {df.at[i0, 'L_xa'] / max(df.at[i0, 'L_n90'], 1e-9):.3f}")
    for i_, c in enumerate(("n", "xg", "xa")):
        df[f"chain_{c}"] = np.where(good, out[:, i_], np.nan)
    good_dc = ok_dc & (df["position"] != "GK").to_numpy() & (out_dc[:, 1] > 0)
    df["chain_dcs"], df["chain_dcn"] = np.where(good_dc, out_dc[:, 0], np.nan), np.where(good_dc, out_dc[:, 1], np.nan)
    print(f"Chain baseline: {int(good.sum())} rows; club + league part, in 90s: median {np.nanmedian(df['chain_n']):.2f}")


def role6_mix(df: pd.DataFrame, roll: pd.DataFrame) -> None:
    """Goals, assists, xG, xA and DefCon averages to pad each player with: the six roles' league averages (per 90,
    before the gameweek) mixed by where he started his latest ROLE6_LAST matches (3 as attacking midfielder and 2 as
    holding midfielder: 60% and 40%). No start yet: the role of his FPL position. Sets p_g, p_a, p_xg, p_xa where the
    averages are known (FotMob line-ups: from 2025-26), and p6_dc / role6 for DefCon."""
    r6 = role6_of(fm_start_positions(df))
    df["start6"] = r6
    hist = ~df["future"] & r6.notna()
    # league averages by role, before each gameweek (all minutes of the matches he started in that role)
    stats = pd.DataFrame({"n90": roll["n90"], "g": roll["g"], "a": roll["a"], "xg": roll["xg"], "xa": roll["xa"],
                          "dcs": roll["dcs"], "dcn": roll["dcn"]}, index=df.index)[hist.to_numpy()]
    t = stats.groupby([r6[hist], df.loc[hist, "tf"]]).sum()
    tfs = sorted(df["tf"].unique())
    t = t.reindex(pd.MultiIndex.from_product([ROLES6, tfs]), fill_value=0.0)
    t = t.groupby(level=0).cumsum().groupby(level=0).shift(1).fillna(0.0)
    avg = {}
    for c in ("g", "a", "xg", "xa"):
        avg[c] = (t[c] / t["n90"].where(t["n90"] >= ROLE6_MIN90)).unstack(0)
    avg["dc"] = (t["dcs"] / t["dcn"].where(t["dcn"] >= ROLE6_MIN90)).unstack(0)
    # each player's mix: his latest starts before the gameweek
    st = pd.DataFrame({"pid": df.loc[hist, "pid"], "tf": df.loc[hist, "tf"], "k": pd.to_datetime(df.loc[hist, "kickoff_time"], errors="coerce", utc=True), "r": r6[hist]}).sort_values(["pid", "tf", "k"])
    by_pid = {pid: (g["tf"].to_numpy(float), g["r"].to_numpy(object)) for pid, g in st.groupby("pid")}
    keys = df[["pid", "tf"]].drop_duplicates()
    fb = {"GK": "GK", "DEF": "CB", "MID": "DM", "FWD": "FWD"}
    pos_of = df.groupby("pid")["position"].last()
    W = np.zeros((len(keys), len(ROLES6)))
    for i, (pid, tf_) in enumerate(zip(keys["pid"], keys["tf"].astype(float))):
        tf_arr, rs = by_pid.get(pid, (np.array([]), np.array([])))
        j = np.searchsorted(tf_arr, tf_, side="left")
        last = rs[max(0, j - ROLE6_LAST):j]
        if len(last):
            for r in last:
                W[i, ROLES6.index(r)] += 1 / len(last)
        else:
            W[i, ROLES6.index(fb.get(pos_of.get(pid), "DM"))] = 1.0
    wk = pd.DataFrame(W, columns=ROLES6)
    wk["pid"], wk["tf"] = keys["pid"].to_numpy(), keys["tf"].to_numpy()
    m = df[["pid", "tf"]].reset_index().merge(wk, on=["pid", "tf"], how="left").set_index("index").reindex(df.index)
    w = m[ROLES6].to_numpy(float)
    df["role6"] = [" ".join(f"{r} {x:.0%}" for r, x in zip(ROLES6, row) if x > 0) for row in w]
    tf_idx = df["tf"].to_numpy()
    if CLUB_ROLE_N > 0:  # his club's own averages by role, over its latest CLUB_ROLE_N gameweeks
        team = df["team"].astype(str)
        ct = stats[["n90", "xg", "xa"]].groupby([team[hist] + "|" + r6[hist], df.loc[hist, "tf"]]).sum()
        ck = sorted(set(team[hist] + "|" + r6[hist]))
        ct = ct.reindex(pd.MultiIndex.from_product([ck, tfs]), fill_value=0.0)
        nN = int(CLUB_ROLE_N)
        if CLUB_ROLE_HL > 0:
            # the club's latest N gameweeks before this one, weighted by age (half-life CLUB_ROLE_HL), and CLUB_ROLE_TAIL
            # made-up gameweeks at the league's role average after them, at the weights of gameweeks N+1 .. N+tail
            wts = 0.5 ** (np.arange(nN) / CLUB_ROLE_HL)
            tail_w = float((0.5 ** (np.arange(nN, nN + int(CLUB_ROLE_TAIL)) / CLUB_ROLE_HL)).sum())

            def dsum(x: pd.Series) -> pd.Series:
                a = x.to_numpy(float)
                full = np.convolve(a, wts)[:len(a)]  # full[t] = sum_k wts[k] * a[t-k]
                return pd.Series(np.concatenate([[0.0], full[:-1]]), index=x.index)  # before the gameweek
            ct = ct.groupby(level=0).transform(dsum)
            # a club's usual 90s in a role per gameweek (league, before the gameweek): played 90s / club-gameweeks
            lg_n = stats["n90"].groupby([r6[hist], df.loc[hist, "tf"]]).sum().reindex(pd.MultiIndex.from_product([ROLES6, tfs]), fill_value=0.0)
            n_gw = lg_n.groupby(level=1).sum().gt(0).astype(float).cumsum().shift(1).fillna(0.0)  # gameweeks with data before
            per_gw = (lg_n.groupby(level=0).cumsum().groupby(level=0).shift(1).fillna(0.0).unstack(0).div(20 * n_gw.replace(0, np.nan), axis=0))
            per_gw = per_gw.reindex(index=tfs, columns=ROLES6).reindex(tf_idx).to_numpy(float)
        else:
            ct = ct.groupby(level=0).transform(lambda x: x.rolling(nN, min_periods=1).sum().shift(1)).fillna(0.0)
        df["club_direct"] = False
        for c in ("xg", "xa"):
            A = avg[c].reindex(index=tfs, columns=ROLES6)
            lgv = A.reindex(tf_idx).to_numpy(float)
            out = np.zeros(len(df)); ok = np.ones(len(df), bool)
            for j, r in enumerate(ROLES6):
                idx = pd.MultiIndex.from_arrays([team + "|" + r, df["tf"]])
                S = ct[c].reindex(idx).to_numpy(float); N = ct["n90"].reindex(idx).to_numpy(float)
                L = lgv[:, j]
                if CLUB_ROLE_HL > 0:
                    kn = tail_w * np.nan_to_num(per_gw[:, j])  # the made-up gameweeks' 90s
                    v = (np.nan_to_num(S) + kn * L) / (np.nan_to_num(N) + kn)
                else:
                    v = (np.nan_to_num(S) + CLUB_ROLE_K * L) / (np.nan_to_num(N) + CLUB_ROLE_K)
                use = w[:, j] > 0
                ok &= ~use | np.isfinite(v)
                out += np.where(use, w[:, j] * np.nan_to_num(v), 0.0)
            good = ok & (df["position"] != "GK").to_numpy()
            df[f"club_{c}"] = np.where(good, np.maximum(out, EPS), np.nan)
            df["club_direct"] = df["club_direct"] | good
    if CHAIN:
        chain_baseline(df, stats, r6, hist, avg, w, tfs, tf_idx)
    n_set = 0
    for c in [c for c in ("g", "a", "xg", "xa", "dc") if c in ROLE6_FOR]:
        A = avg[c].reindex(index=tfs, columns=ROLES6)
        vals = A.reindex(tf_idx).to_numpy(float)  # rows: this row's gameweek
        known = np.where(w > 0, np.isfinite(vals), True).all(axis=1)
        mix = np.nansum(np.where(w > 0, w * np.nan_to_num(vals), 0.0), axis=1)
        if c == "dc":
            df["p6_dc"] = np.where(known, mix, np.nan)
        else:
            col = f"p_{c}"
            df[col] = np.where(known & (df["position"] != "GK"), np.maximum(mix, EPS), df[col])
            n_set = int((known & (df["position"] != "GK")).sum())
    if CLUB_ROLE_N > 0:
        for c in ("xg", "xa"):
            df[f"p_{c}"] = np.where(df[f"club_{c}"].notna(), df[f"club_{c}"], df[f"p_{c}"])
    last_tf = tfs[-1]
    print(f"Six roles: {n_set} rows use the mixed averages; now per 90 " + "; ".join(
        f"{r} xG {avg['xg'].at[last_tf, r]:.3f} xA {avg['xa'].at[last_tf, r]:.3f} DefCon {avg['dc'].at[last_tf, r]:.2f}" for r in ROLES6 if r in avg["xg"].columns))


POS_FROM_PL = os.environ.get("FPL_POS_SOURCE", "pl") == "pl"  # starting places from the Premier League site only (Dec 2026)


def _pl_lineup_matches(path: Path) -> list:
    """The Premier League site's kept matches (archive/pl/<season>.json.gz) as {home, away, lineup} with FotMob-style
    place numbers (tools/pl_archive.pl_pos)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
    import pl_archive as _P
    out = []
    for m in json.loads(gzip.decompress(path.read_bytes())).values():
        if not m.get("lineups") or not m.get("events"):
            continue
        out.append({"home": m.get("home"), "away": m.get("away"), "lineup": _P.to_fotmob(m)[0].get("lineup")})
    return out


def fm_start_positions(df: pd.DataFrame) -> pd.Series:
    """Place in the formation where each player started, as a FotMob-style number (row x 10 + column), by row; NaN if
    he did not start or the match is not archived. From the Premier League site's line-ups (archive/pl, every season
    from 2023-24; POS_FROM_PL), or FotMob's (archive/fotmob)."""
    out = pd.Series(np.nan, index=df.index)
    web = _web_names(df)
    for season in sorted(df["season"].dropna().unique()):
        path = Path("archive/pl" if POS_FROM_PL else "archive/fotmob") / f"{season}.json.gz"
        s = df[(df["season"] == season) & ~df["future"]]
        if s.empty or not path.exists():
            continue
        sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
        if 0 not in sides or 1 not in sides:
            continue
        fx = {(_club(h), _club(a)): f for f, h, a in zip(sides.index, sides[1], sides[0])}
        matches = _pl_lineup_matches(path) if POS_FROM_PL else json.loads(gzip.decompress(path.read_bytes())).values()
        for m in matches:
            lu = m.get("lineup")
            f = fx.get((_club(m.get("home")), _club(m.get("away"))))
            if not lu or f is None:
                continue
            for side, home in (("home", 1), ("away", 0)):
                rows = s[(s["fixture"] == f) & (s["was_home"] == home)]
                for st in lu[side]["starters"]:
                    if len(st) >= 3 and st[2] is not None:
                        i = _one_web(st[1], rows, web)
                        if i is not None:
                            out.at[i] = float(st[2])
    return out


def squad_absent(df: pd.DataFrame) -> None:
    n = 0
    web = _web_names(df)
    if "squad_out" not in df:
        df["squad_out"] = False
    for season in tuple(SQUAD_ABSENT_SEASONS) + ((CURRENT_SEASON,) if SQUAD_ABSENT_NOW else ()):
        path = Path("archive/fotmob") / f"{season}.json.gz"
        s = df[(df["season"] == season) & ~df["future"]]
        if s.empty or not path.exists():
            continue
        sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
        if 0 not in sides or 1 not in sides:
            continue
        fx = {(_club(h), _club(a)): f for f, h, a in zip(sides.index, sides[1], sides[0])}
        in_squad = pd.Series(False, index=s.index)
        fm = pd.Series(None, index=s.index, dtype=object)  # his FotMob id, for the Minutes test page
        covered = pd.Series(False, index=s.index)  # rows of matches with a line-up
        for m in json.loads(gzip.decompress(path.read_bytes())).values():
            lu = m.get("lineup")
            f = fx.get((_club(m.get("home")), _club(m.get("away"))))
            if not lu or f is None:
                continue
            for side, home in (("home", 1), ("away", 0)):
                rows = s[(s["fixture"] == f) & (s["was_home"] == home)]
                covered.loc[rows.index] = True
                for p in lu[side]["starters"] + lu[side]["subs"]:
                    i = _one_web(p[1], rows, web)
                    if i is not None:
                        in_squad.at[i] = True
                        fm.at[i] = str(p[0])
        in_squad |= s["minutes"].fillna(0) > 0
        if "fm_id" not in df:
            df["fm_id"] = None
        df.loc[fm.dropna().index, "fm_id"] = fm.dropna()
        o = s.sort_values("kickoff_time")
        for pid, g in o.groupby("pid"):
            sq = in_squad.loc[g.index].to_numpy()
            if not sq.any():
                continue
            first, last = np.argmax(sq), len(sq) - 1 - np.argmax(sq[::-1])
            # out of the matchday squad after his first one in the season (SQUAD_TO_END: up to the end too)
            gone = [i for k, i in enumerate(g.index) if first < k and (SQUAD_TO_END or k < last) and not sq[k] and covered.at[i]
                    and (season != CURRENT_SEASON or int(df.at[i, "GW"]) <= SQUAD_NOW_MAX_GW)]
            if gone:
                df.loc[gone, "hist_out"] = True
                df.loc[gone, "squad_out"] = True
                n += len(gone)
    if SQUAD_ABSENT_SEASONS:
        print(f"Out of the matchday squad (Premier League line-ups, {', '.join(tuple(SQUAD_ABSENT_SEASONS) + ((CURRENT_SEASON,) if SQUAD_ABSENT_NOW else ()))}): {n} player-matches")


PL_HURT = os.environ.get("FPL_PL_HURT", "1") != "0"  # past seasons: players taken off injured, from the PL commentary


def pl_hurt(df: pd.DataFrame, web: pd.Series) -> pd.Series:
    """Rows of past seasons where the player was taken off "because of an injury" (the Premier League site's live
    commentary, archive/pl/<season>.json.gz from tools/pl_lineups_past.py): that match is left out of his minutes,
    as the site does with this season's."""
    out = pd.Series(False, index=df.index)
    if not PL_HURT:
        return out
    n = 0
    for season in sorted(df["season"].dropna().unique()):
        path = Path("archive/pl") / f"{season}.json.gz"
        s = df[(df["season"] == season) & ~df["future"]]
        if season == CURRENT_SEASON or s.empty or not path.exists():
            continue
        sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
        if 0 not in sides or 1 not in sides:
            continue
        fx = {(_club(h), _club(a)): f for f, h, a in zip(sides.index, sides[1], sides[0])}
        for m in json.loads(gzip.decompress(path.read_bytes())).values():
            inj = (m.get("comm") or {}).get("injured") or []
            f = fx.get((_club(m.get("home")), _club(m.get("away"))))
            if not inj or f is None:
                continue
            names = {str(p.get("id")): p.get("knownName") or " ".join(x for x in (p.get("firstName"), p.get("lastName")) if x)
                     for k in ("home_team", "away_team") for p in (m["lineups"].get(k) or {}).get("players") or []}
            for mn, add, home, plid, nm in inj:
                rows = s[(s["fixture"] == f) & (s["was_home"] == int(bool(home)))]
                i = _one_web(names.get(str(plid)) or nm, rows, web)
                if i is not None and (df.at[i, "minutes"] or 0) > 0:
                    out.at[i] = True
                    n += 1
    if n:
        print(f"Past seasons: {n} players taken off injured (PL commentary), those matches left out of the minutes formula")
    return out


def historic_absences(df: pd.DataFrame, folder: Path = INJURY_ARCHIVE) -> pd.DataFrame:
    """Injuries and absences of past seasons, from archive/injuries (tools/history_injuries.py for FotMob's lists of
    unavailable players per league match, tools/history_soccerway.py for Soccerway's injury spells), so past
    seasons are read the way the site reads the current one:
      hist_out   listed unavailable for the match (FotMob), or inside a Soccerway injury spell
      hist_skip  matches the minutes formula leaves out: the zero-minute ones he was out for, and the match he got
                 hurt in (a Soccerway spell starting that day or within 2 days, or the match before a FotMob injury
                 listing, when he did not play all of it)
      hist_back  his first match after an injury absence
      hist_ret   his share of usual minutes back from injury (the site's return rule, RETURN_RULES)
    Seasons with no archive are left as they are."""
    web = _web_names(df)
    df["hist_out"] = False
    df["hist_skip"] = False
    df["hist_back"] = False
    if "kickoff_time" not in df:
        return df
    inj = pd.Series(False, index=df.index)
    for path in (sorted(folder.glob("fotmob_*.json.gz")) if PAST_INJ_RECORDS else []):
        season = path.name[len("fotmob_"):-len(".json.gz")]
        s = df[df["season"] == season]
        if s.empty:
            continue
        sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
        if 0 not in sides or 1 not in sides:
            continue
        fx = {(_club(h), _club(a)): f for f, h, a in zip(sides.index, sides[1], sides[0])}
        for m in json.loads(gzip.decompress(path.read_bytes()))["matches"]:
            f = fx.get((_club(m["home"]), _club(m["away"])))
            if f is None:
                continue
            for side, home in (("homeUnavailable", 1), ("awayUnavailable", 0)):
                rows = s[(s["fixture"] == f) & (s["was_home"] == home)]
                for u in m.get(side) or []:
                    i = _one_web(u.get("name"), rows, web)
                    if i is not None:
                        df.at[i, "hist_out"] = True
                        inj.at[i] = inj.at[i] or ((u.get("unavailability") or {}).get("type") == "injury")
    # FPL's own flags just before each gameweek's deadline (FPL-Elo-Insights snapshots, tools/elo_news.py): a player
    # FPL listed as injured, doubtful, suspended or unavailable who then played 0 minutes was out for that match.
    for path in sorted(folder.glob("fpl_news_*.json.gz")) if FPL_NEWS_PAST else []:
        season = path.name[len("fpl_news_"):-len(".json.gz")]
        snaps = json.loads(gzip.decompress(path.read_bytes()))
        s = df[(df["season"] == season) & ~df["future"]]
        for i, pid, gw, m in zip(s.index, s["pid"], s["GW"], s["minutes"].fillna(0)):
            f = (snaps.get(str(int(gw))) or {}).get("flags", {}).get(pid)
            if not f or f[0] not in ("i", "d", "s", "n") or m > 0:
                continue
            df.at[i, "hist_out"] = True
            injury = f[0] == "i" or (f[0] in ("d", "n") and re.search(r"\b(injur|knock|ill|strain|fitness|concussion)", (f[2] or "").lower()) is not None)
            inj.at[i] = inj.at[i] or injury
    squad_absent(df)
    sw_path = folder / "soccerway_players.json.gz"
    hurt = pd.Series(False, index=df.index)
    if PAST_INJ_RECORDS and sw_path.exists():
        names = df.drop_duplicates("pid")[["pid", "name"]]
        tok = {pid: frozenset(_plain(n).split()) for pid, n in zip(names["pid"], names["name"])}
        spells = {}
        for p in json.loads(gzip.decompress(sw_path.read_bytes()))["players"]:
            t = frozenset(_plain(p["slug"].replace("-", " ")).split())
            hit = [pid for pid, tk in tok.items() if tk == t] or [pid for pid, tk in tok.items() if t <= tk or tk <= t]
            if len(hit) == 1 and p.get("injuries"):
                spells.setdefault(hit[0], []).extend(
                    (pd.Timestamp(pd.to_datetime(r["from"], format="%d.%m.%Y")),
                     pd.Timestamp(pd.to_datetime(r["until"], format="%d.%m.%Y")) if r.get("until") else pd.Timestamp.max)
                    for r in p["injuries"])
        day = pd.to_datetime(df["kickoff_time"], utc=True).dt.tz_localize(None).dt.normalize()
        lo, hi = (pd.Timestamp("2024-07-01"), pd.Timestamp("2026-07-01"))
        for i, pid, k, m in zip(df.index, df["pid"], day, df["minutes"].fillna(0)):
            if not (lo <= k < hi):
                continue
            for a, b in spells.get(pid, ()):
                if a < k < b or (a == k and m == 0):
                    df.at[i, "hist_out"] = True
                    inj.at[i] = True
                elif m > 0 and k <= a <= k + pd.Timedelta(days=2):
                    hurt.at[i] = True
    hurt |= pl_hurt(df, web)
    order = df.sort_values(["pid", "kickoff_time"]).index
    mins = df.loc[order, "minutes"].fillna(0)
    pid = df.loc[order, "pid"]
    nxt_inj = inj.loc[order].groupby(pid.to_numpy()).shift(-1).fillna(False).astype(bool)
    hurt.loc[order] |= (nxt_inj & (mins < 90) & (mins > 0) & ~df.loc[order, "hist_out"]).to_numpy()
    out = df.loc[order, "hist_out"].astype(bool)
    prev_inj = (out & inj.loc[order]).groupby(pid.to_numpy()).shift(1).fillna(False).astype(bool)
    df.loc[order, "hist_back"] = (prev_inj & ~out).to_numpy()
    # 30 Dec 2026 (user's rule): a match out of the matchday squad is no longer left out of the formula (it counts as
    # 0 minutes); FPL_SQUAD_SKIP=1 brings the old rule back. Other absences (injury records, if read) still are.
    sq_only = df["squad_out"].fillna(False).astype(bool) if ("squad_out" in df and not SQUAD_SKIP) else pd.Series(False, index=df.index)
    df["hist_skip"] = (df["hist_out"] & ~sq_only & (df["minutes"].fillna(0) == 0)) | (hurt & ~df["hist_out"])
    # Back from an injury absence, the site's return rule: his share of usual minutes by days out and days since his
    # first match back (hist_ret, what was known before each match), and his recovery matches under his usual minutes
    # from before the injury left out of the formula, until he plays his usual minutes again (as the site does).
    df["hist_ret"] = 1.0
    o = df.loc[order]
    kick = pd.to_datetime(o["kickoff_time"], utc=True).to_numpy()
    outv, injv, backv = o["hist_out"].astype(bool).to_numpy(), inj.loc[order].to_numpy(), o["hist_back"].to_numpy()
    mv, pv, skipv = o["minutes"].fillna(0).to_numpy(float), o["pid"].to_numpy(), o["hist_skip"].to_numpy().copy()
    ret = np.ones(len(o))
    recovered = 0
    for i in np.where(backv)[0]:
        f = i - 1
        while f >= 0 and pv[f] == pv[i] and outv[f]:
            f -= 1
        first_out = f + 1
        days_out = (kick[i] - kick[first_out]) / np.timedelta64(1, "D")
        prev = [mv[k] for k in range(first_out - 1, -1, -1) if pv[k] == pv[i] and not outv[k] and not skipv[k]][:len(MINUTE_WEIGHTS)]
        w = MINUTE_WEIGHTS[:len(prev)]
        usual = float(np.dot(prev, w) / w.sum()) if prev else 0.0
        window = return_window(days_out)
        k = i
        while k < len(o) and pv[k] == pv[i] and not outv[k]:
            since = (kick[k] - kick[i]) / np.timedelta64(1, "D")
            if k > i and since > window:
                break
            ret[k] = return_share(days_out, since, k == i)
            if mv[k] >= usual:
                break  # back to his usual minutes: the recovery is over
            skipv[k] = True
            recovered += 1
            k += 1
    df.loc[order, "hist_ret"] = ret
    df.loc[order, "hist_skip"] = skipv
    print(f"Past-season absences: {int(df['hist_out'].sum())} matches out, {int(hurt.sum())} matches he got hurt in, "
          f"{int(df['hist_back'].sum())} first matches back, {recovered} recovery matches under his usual left out")
    return df


PEN_ORDER_WINDOW = 38  # team matches looked back over for who has been taking the penalties


def pen_order_from_history(df: pd.DataFrame) -> pd.Series:
    """For past matches (the backtest): each team's penalty order before the match from who actually took its
    penalties in its previous PEN_ORDER_WINDOW matches (most taken first), where penalties are counted; FPL's order
    stored for old seasons is often wrong or out of date. Falls back to that stored order where nobody took one."""
    taken = (df["core_pen_scored"].fillna(0) + df["core_pen_missed"].fillna(0)).astype(float)
    known = df["core_pen_scored"].notna() | df["core_pen_missed"].notna()
    tm = df[["season", "fixture", "team", "kickoff_time"]].drop_duplicates(["season", "fixture", "team"]).sort_values("kickoff_time")
    tm["i"] = tm.groupby("team").cumcount()
    idx = df[["season", "fixture", "team"]].merge(tm[["season", "fixture", "team", "i"]], on=["season", "fixture", "team"], how="left")["i"].to_numpy()
    d = pd.DataFrame({"team": df["team"].to_numpy(), "pid": df["pid"].to_numpy(), "i": idx, "taken": taken.to_numpy(), "known": known.to_numpy()})
    count = np.zeros(len(d))
    have = np.zeros(len(d), bool)  # any counted match for the team in the window
    for team, g in d.groupby("team"):
        wide = g.pivot_table(index="i", columns="pid", values="taken", aggfunc="sum", fill_value=0.0)
        full = pd.RangeIndex(int(g["i"].min()), int(g["i"].max()) + 1)
        wide = wide.reindex(full, fill_value=0.0)
        before = wide.rolling(PEN_ORDER_WINDOW, min_periods=1).sum().shift(1).fillna(0.0)
        k = g.groupby("i")["known"].any().reindex(full, fill_value=False).astype(float)
        kb = k.rolling(PEN_ORDER_WINDOW, min_periods=1).sum().shift(1).fillna(0.0)
        st = before.stack()
        vals = st.reindex(pd.MultiIndex.from_arrays([g["i"].to_numpy(), g["pid"].to_numpy()])).fillna(0.0).to_numpy()
        pos = g.index.to_numpy()  # positions in d (a plain 0..n-1 index)
        count[pos] = vals
        have[pos] = kb.reindex(g["i"].to_numpy()).to_numpy() > 0
    d["count"] = count
    rank = d[d["count"] > 0].groupby(["team", "i"])["count"].rank(method="first", ascending=False)
    order = pd.Series(np.nan, index=df.index)
    order.loc[df.index[rank.index]] = rank.to_numpy()
    team_has = pd.Series(d["count"] > 0).groupby([d["team"], d["i"]]).transform("any").to_numpy()
    old = pd.to_numeric(df["pen_order"], errors="coerce")
    return order.where(team_has | have, old)


def walk_forward(feat: pd.DataFrame, season: str, step: int, min_train_seasons: int = 1) -> pd.DataFrame:
    test = feat[feat["season"] == season]
    # who takes the penalties, the way the site does it, with the order taken from who has been taking them
    test = test.assign(pen_order=pen_order_from_history(feat).loc[test.index].to_numpy())
    if "avail" not in test:
        test = test.assign(avail=1.0)
    test = test.assign(pen_cond=penalty_shares(test))
    if feat.loc[feat["season"] != season, "season"].nunique() < min_train_seasons:
        raise ValueError("Need at least one earlier season to backtest.")
    gws = sorted(test["GW"].unique())
    parts = []
    for i in range(0, len(gws), step):
        block = gws[i:i + step]
        cut = test.loc[test["GW"] == block[0], "t"].iloc[0]
        print(f"  training before {season} GW{block[0]}, predicting GW{block[0]}-{block[-1]}")
        model = XPointsModel().fit(feat[feat["t"] < cut])
        rows = test[test["GW"].isin(block)]
        # What was known before each match, as the site knows it now: out (0), back from injury (the return rule).
        avail = None
        if "hist_out" in rows:
            ret = rows["hist_ret"] if "hist_ret" in rows else pd.Series(1.0, index=rows.index)
            avail = pd.Series(np.where(rows["hist_out"].astype(bool), 0.0, ret.fillna(1.0)), index=rows.index)
        parts.append(pd.concat([rows, model.predict(rows, avail)], axis=1))
    return pd.concat(parts)


def _score(y: pd.Series, p: pd.Series) -> dict:
    ok = y.notna() & p.notna()
    y, p = y[ok], p[ok]
    return {"n": len(y), "RMSE": float(np.sqrt(((y - p) ** 2).mean())), "MAE": float((y - p).abs().mean()),
            "Pearson": float(y.corr(p)), "Spearman": float(y.corr(p, method="spearman"))}


def _auc(score: np.ndarray, hit: np.ndarray) -> float:
    """Chance a random match where it happened was rated above a random one where it did not (0.5 = no better than chance)."""
    pos, n = hit.sum(), len(hit)
    if pos == 0 or pos == n:
        return float("nan")
    ranks = pd.Series(score).rank().to_numpy()
    return float((ranks[hit == 1].sum() - pos * (pos + 1) / 2) / (pos * (n - pos)))


def _auc_ceiling(prob: np.ndarray) -> float:
    """The AUC the chances would get on average if each were exactly right: every match then happens with its own
    chance, and the score is how often one where it happened is rated above one where it did not. A rare or near
    coin-flip event cannot be sorted well even by perfect chances, so this is the most to expect from each row."""
    p = np.sort(np.asarray(prob, float))
    q = 1 - p
    # weight of "it happened" pairs above "it did not": for each match, its p times the (1 - p) of every match below
    # it, ties counting half, leaving out the match paired with itself
    s = pd.Series(q).groupby(p).sum()
    below = s.cumsum() - s
    tie = pd.Series(p).groupby(p).sum() * s - pd.Series(p * q).groupby(p).sum()
    num = float((pd.Series(p).groupby(p).sum() * below).sum() + 0.5 * tie.sum())
    den = float(p.sum() * q.sum() - (p * q).sum())
    return num / den if den > 0 else float("nan")


def minutes_test_export(pred: pd.DataFrame, path: str = os.environ.get("FPL_MINTEST_OUT", "_site/minutes_test.json")) -> None:
    """The Minutes test page: every test-season match of every player, his xMin before it against his real minutes.
    Written only when the site folder is there (the update run)."""
    out = Path(path)
    if not out.parent.is_dir():
        return
    d = pred[pred["minutes"].notna()].copy()
    if d.empty or "xmin" not in d:
        print("Minutes test page: no xMin in the predictions")
        return
    d["xm"] = d["xmin"].astype(float).fillna(0).round(0)
    keep = d.groupby("pid")["xm"].transform("max").ge(5) | d.groupby("pid")["minutes"].transform("max").gt(0)
    d = d[keep].sort_values(["pid", "GW", "kickoff_time"] if "kickoff_time" in d else ["pid", "GW"])
    absent = d["hist_out"].fillna(False).astype(bool) if "hist_out" in d else pd.Series(False, index=d.index)
    season = str(d["season"].iloc[0]) if "season" in d else ""
    # his cup, European and international matches (tools/fotmob_extras.py), by his FotMob id
    xp = Path("archive/fotmob") / f"extras_{season}.json.gz"
    extras = json.loads(gzip.decompress(xp.read_bytes())) if xp.exists() else {}
    by_fm, club_ms = {}, []
    for mid, m in extras.items():
        for f, (mi, side, st) in m["pl"].items():
            by_fm.setdefault(f, {})[mid] = (mi, side, st)
        if m["c"] != "INT":
            club_ms.append((m["t"], mid, m))
    kick = pd.to_datetime(d["kickoff_time"], utc=True, errors="coerce") if "kickoff_time" in d else pd.Series(pd.NaT, index=d.index)
    players = []
    for pid, g in d.groupby("pid", sort=False):
        r = g.iloc[-1]
        ks = kick.loc[g.index]
        fid = g["fm_id"].dropna().mode().iloc[0] if "fm_id" in g and g["fm_id"].notna().any() else None
        ex = []
        mine = by_fm.get(str(fid), {}) if fid else {}
        for mid, (mi, side, st) in mine.items():
            m = extras[mid]
            me, them = (m["h"], m["a"]) if side == "h" else (m["a"], m["h"])
            opp = (them[1] or them[0] or "")
            ex.append([m["t"], m["c"], opp.upper()[:12] if side == "h" and m["c"] != "INT" else opp[:12] if m["c"] == "INT" else opp.lower()[:12], int(mi), int(st), m["comp"], me[0] or ""])
        # club cup matches of his club he was not in the squad for: 0, as on the Minutes page
        for t, mid, m in club_ms:
            if mid in mine:
                continue
            tt = pd.Timestamp(t)
            before = g[ks.le(tt).to_numpy()]
            club = _club_full(str((before if len(before) else g).iloc[-1 if len(before) else 0]["team"]))
            for side, me, them in (("h", m["h"], m["a"]), ("a", m["a"], m["h"])):
                if _club_full(me[0] or "") == club:
                    opp = them[1] or them[0] or ""
                    ex.append([t, m["c"], opp.upper()[:12] if side == "h" else opp.lower()[:12], 0, 0, m["comp"], me[0] or ""])
        players.append({"n": str(r.get("name", pid)), "t": str(r.get("team", "")), "p": str(r.get("position", "")),
                        "pts": int(g["total_points"].fillna(0).sum()) if "total_points" in g else 0,
                        "m": [[int(gw), int(xm), int(mi), int(st) if st == st else 0, int(ab), str(op), k.isoformat() if k == k and k is not pd.NaT else ""]
                              for gw, xm, mi, st, ab, op, k in zip(g["GW"], g["xm"], g["minutes"].fillna(0), g["starts"] if "starts" in g else np.zeros(len(g)),
                                                                   absent.loc[g.index], g["opp"] if "opp" in g else [""] * len(g), ks)],
                        "x": sorted(ex)})
    out.write_text(json.dumps({"season": season, "players": players}, ensure_ascii=False, separators=(",", ":")))
    print(f"Minutes test page: {len(players)} players, {len(d)} matches; {len(extras)} cup and international matches, "
          f"{sum(1 for p in players if p['x'])} players with some")


CORE_GROUP = {"GK": 15, "DEF": 35, "MID": 35, "FWD": 15}  # the numbers of top players looked for in each 4-gameweek stretch
# The owned group the accuracy pages judge: every player in 1% or more of all FPL teams in that gameweek (FPL's own
# count of his owners, over the teams that gameweek), the players managers really look at. It replaced the "core group"
# (the season's top scorers, picked after the season, so their good luck was in it) in Dec 2026.
OWNED_MIN = float(os.environ.get("FPL_OWNED_MIN", "0.01"))


def owned_rows(pred: pd.DataFrame) -> np.ndarray:
    """True for his matches in a gameweek he was in OWNED_MIN or more of all FPL teams."""
    if "sel_pct" not in pred:
        return np.zeros(len(pred), bool)
    return pd.to_numeric(pred["sel_pct"], errors="coerce").fillna(0).to_numpy(float) >= OWNED_MIN


def owned_intro(d: pd.DataFrame) -> str:
    """One line on the owned group: players, matches, a gameweek on average, and FPL's teams that season."""
    per = d.groupby("GW")["pid"].nunique()
    m = d.groupby("GW")["managers"].first() if "managers" in d else pd.Series(dtype=float)
    teams = f", FPL teams {m.iloc[0] / 1e6:.2f}m in GW{int(m.index[0])} to {m.iloc[-1] / 1e6:.2f}m in GW{int(m.index[-1])}" if len(m.dropna()) else ""
    return (f"The owned group: every player in {OWNED_MIN:.0%} or more of all FPL teams in that gameweek, GW{ACC_GWS[0]} to GW{ACC_GWS[1]}: "
            f"{d['pid'].nunique()} players, {len(d)} matches, {per.mean():.0f} players a gameweek on average{teams}")


def owned_rmse_report(pred: pd.DataFrame) -> None:
    """RMSE each gameweek for the owned group, then its average over the gameweeks: xPoints (with xMin) against his
    real points, and xPoints at his real minutes against his real points without penalties (players who played), in
    all and by part. The real-minutes figures take the minutes guess out, to judge the goal, assist, ... models alone."""
    need = {"pid", "GW", "xpts", "total_points", "minutes", "position"}
    if not need <= set(pred.columns):
        return
    d = pred[pred["minutes"].notna() & pred["total_points"].notna() & pred["GW"].between(*ACC_GWS)]
    d = d[owned_rows(d)].copy()
    if d.empty:
        return
    am, rp = parts_at_real_minutes(d), real_parts(d)
    parts = ["Goals", "Assists", "Bonus", "Clean sheet", "Goals conceded", "Saves", "DefCon and other", "Appearance"]
    xpts = d["xpts"].astype(float)
    if str(d["season"].iloc[0]) < "2025-26":  # no DefCon points before 2025-26: the model's DefCon left out there
        am["DefCon and other"] = 0.0
        xpts = xpts - (d["pts_defcon"].fillna(0) if "pts_defcon" in d else 0.0)
    cols = {"xpts": xpts, "real": d["total_points"], "am": am.sum(axis=1), "rnp": real_no_pens(d), "minutes": d["minutes"]}
    cols |= {f"a_{c}": am[c] for c in parts} | {f"r_{c}": rp[c] for c in parts}
    g = pd.DataFrame(cols).assign(GW=d["GW"].to_numpy(), pid=d["pid"].to_numpy()).groupby(["GW", "pid"], as_index=False).sum()  # a double gameweek is one row
    pl = g[g["minutes"] > 0]
    rmse = lambda e: float(np.sqrt(np.mean(np.square(e)))) if len(e) else float("nan")
    by_gw = lambda x, a, b: x.groupby("GW").apply(lambda y: rmse(y[a] - y[b]), include_groups=False)
    print("\n=== Owned group, RMSE each gameweek ===")
    print(owned_intro(d))
    print("RMSE: the miss in points, big misses counting more (lower is better), worked out in each gameweek and then averaged over the gameweeks.")
    print("measure | players | predicted per match | real per match | RMSE, average of the gameweeks | RMSE, all matches together")
    rows = [("xPoints (xMin) against real points", g, "xpts", "real"), ("At real minutes against real points without pens, players who played", pl, "am", "rnp")]
    rows += [(f"{c} at real minutes", pl, f"a_{c}", f"r_{c}") for c in parts]
    for lab, x, a, b in rows:
        print(f"{lab} | {len(x)} | {x[a].mean():.3f} | {x[b].mean():.3f} | {by_gw(x, a, b).mean():.4f} | {rmse(x[a] - x[b]):.4f}")
    print("GW | players | played | RMSE with xMin | RMSE at real minutes")
    for k, x in g.groupby("GW"):
        y = x[x["minutes"] > 0]
        print(f"{int(k)} | {len(x)} | {len(y)} | {rmse(x['xpts'] - x['real']):.4f} | {rmse(y['am'] - y['rnp']):.4f}")
    per = g.groupby("GW").size()
    print(f"Average | {per.mean():.0f} | {pl.groupby('GW').size().mean():.0f} | {by_gw(g, 'xpts', 'real').mean():.4f} | {by_gw(pl, 'am', 'rnp').mean():.4f}")


def minutes_chance_report(pred: pd.DataFrame) -> None:
    """The Minutes page's Accuracy tab: Start, Appearance 1+, Appearance 60+, Under 60 and Not playing against what
    happened, then his minutes when he played 60-89 (Min6089) and under 60 (MinU60) against his real minutes then."""
    d = pred[pred["minutes"].notna() & (pred["p_play"].fillna(0) >= 0.05)].copy()
    try:
        pst_all = pitch_profile(d)["p_start"]
    except Exception:
        pst_all = None
    keep = d["GW"].between(*ACC_GWS) if "GW" in d else pd.Series(True, index=d.index)
    d = d[keep]
    if d.empty:
        return
    m = d["minutes"].to_numpy(float)
    try:
        pst = pst_all[keep].to_numpy(float) if pst_all is not None else None
    except Exception:
        pst = None
    p1, p60 = d["p_play"].to_numpy(float).clip(0, 1), d["p_60"].to_numpy(float).clip(0, 1)
    figs = []
    if pst is not None and "starts" in d:
        figs.append(("Start", pst, (d["starts"].fillna(0) >= 1).to_numpy(float)))
    figs += [("Appearance 1+", p1, (m > 0).astype(float)), ("Appearance 60+", p60, (m >= 60).astype(float)),
             ("Under 60", np.clip(p1 - p60, 0, 1), ((m > 0) & (m < 60)).astype(float)), ("Not playing", 1 - p1, (m == 0).astype(float))]
    print("\n=== Minutes chances ===")
    print(f"Every test-season match from GW{ACC_GWS[0]} to GW{ACC_GWS[1]} of a player with Appearance 1+ of 5% or more: {len(d)} matches")
    print("figure | matches | predicted | real | skill | AUC")
    bands = []
    for title, prob, hit in figs:
        prob = np.clip(prob, 1e-6, 1 - 1e-6)
        base = np.full(len(hit), hit.mean())
        skill = 1 - np.mean((prob - hit) ** 2) / np.mean((base - hit) ** 2)
        print(f"{title} | {len(hit)} | {prob.mean():.1%} | {hit.mean():.1%} | {skill:+.3f} | {_auc(prob, hit):.3f}")
        b = pd.cut(prob, [0, .1, .2, .3, .4, .5, .6, .7, .8, .9, 1.0], include_lowest=True)
        for iv, x in pd.DataFrame({"p": prob, "h": hit, "b": b}).groupby("b", observed=True):
            if len(x) >= 20:
                bands.append(f"{title} | {max(iv.left, 0):.0%}-{iv.right:.0%} | {x['p'].mean():.1%} | {x['h'].mean():.1%} | {len(x)}")
    print("\n=== Minutes chances, by predicted chance ===")
    print("figure | band | predicted | real | matches")
    print("\n".join(bands))
    # the same for the owned group: his matches in a gameweek he was in 1% or more of all FPL teams
    if "sel_pct" in d and owned_rows(d).any():
        c = owned_rows(d)
        print("\n=== Minutes chances, owned group ===")
        print(owned_intro(d[c]))
        print("figure | matches | predicted | real | skill | AUC")
        for title, prob, hit in figs:
            prob, hit = np.clip(prob, 1e-6, 1 - 1e-6)[c], hit[c]
            if len(hit) == 0 or hit.mean() in (0, 1):
                continue
            base = np.full(len(hit), hit.mean())
            skill = 1 - np.mean((prob - hit) ** 2) / np.mean((base - hit) ** 2)
            print(f"{title} | {len(hit)} | {prob.mean():.1%} | {hit.mean():.1%} | {skill:+.3f} | {_auc(prob, hit):.3f}")
    else:
        c = None
    # the minutes themselves: xMin over every match, his predicted minutes when he plays under 60 (MinU60) and 60-89 (Min6089)
    def minutes_rows(rows):
        x = d[rows] if rows is not None else d
        mm = x["minutes"].to_numpy(float)
        out = []
        for title, col, sel in (("xMin", "xmin", np.ones(len(x), bool)), ("Minutes when under 60", "m1", (mm > 0) & (mm < 60)),
                                ("Minutes when 60-89", "m6089", (mm >= 60) & (mm < 89.5))):
            if col not in x or not sel.any():
                continue
            pr, re_ = pd.to_numeric(x[col], errors="coerce").to_numpy(float)[sel], mm[sel]
            ok = ~np.isnan(pr)
            e = pr[ok] - re_[ok]
            out.append(f"{title} | {int(ok.sum())} | {pr[ok].mean():.1f} | {re_[ok].mean():.1f} | {np.abs(e).mean():.1f} | {e.mean():+.1f} | {(np.abs(e) <= 10).mean():.1%}")
        return out
    for name, rows in (("Minutes, all players", None), ("Minutes, owned group", c)):
        if rows is None and name.endswith("owned group"):
            continue
        print(f"\n=== {name} ===")
        print("figure | matches | predicted | real | average miss | bias | within 10 min")
        print("\n".join(minutes_rows(rows)))


def xpoints_core_report(pred: pd.DataFrame) -> None:
    """The xPoints page's Accuracy tab: the owned group (his matches in a gameweek he was in 1% or more of all FPL
    teams), GW6 to GW33 of the test season: xPoints before each match against his real FPL points, overall, by
    position, by part, his total over those gameweeks, the captain pick each gameweek, and the RMSE each gameweek."""
    if not {"pid", "total_points", "xpts", "GW"} <= set(pred.columns):
        return
    d = pred[pred["minutes"].notna() & pred["total_points"].notna()].copy()
    d = d[d["GW"].between(*ACC_GWS)]
    d = d[owned_rows(d)]
    if d.empty:
        return
    x, r = d["xpts"].to_numpy(float), d["total_points"].to_numpy(float)
    print("\n=== xPoints accuracy, owned group ===")
    print(owned_intro(d))
    print("group | matches | xPoints per match | real per match | average miss | RMSE | bias | correlation")
    for lab, k in [("All", np.ones(len(d), bool))] + [(ps, (d["position"] == ps).to_numpy()) for ps in ("GK", "DEF", "MID", "FWD")]:
        e = x[k] - r[k]
        print(f"{lab} | {int(k.sum())} | {x[k].mean():.2f} | {r[k].mean():.2f} | {np.abs(e).mean():.2f} | {np.sqrt((e ** 2).mean()):.4f} | {e.mean():+.2f} | {np.corrcoef(x[k], r[k])[0, 1]:.3f}")
    # by part: his expected points per part against his real points from the same part
    g = lambda c: pd.to_numeric(d[c], errors="coerce").fillna(0).to_numpy(float) if c in d else np.zeros(len(d))
    m = g("minutes")
    on60, pos = m >= 60, d["position"]
    ga = d["goals_conceded"].fillna(d["ga"]).fillna(0).to_numpy(float) if "goals_conceded" in d else g("ga")
    gkdef = pos.isin(["GK", "DEF"]).to_numpy()
    real = {"Appearance": (m > 0) + on60.astype(float), "Goals": g("goals_scored") * pos.map(GOAL_PTS).to_numpy(float), "Assists": g("assists") * 3,
            "Clean sheet": (on60 & (ga == 0)) * pos.map(CS_PTS).to_numpy(float), "Goals conceded": -(on60 & gkdef).astype(float) * np.floor(ga / 2),
            "Saves": np.floor(g("saves") / 3), "DefCon": DEFCON_PTS * (g("defensive_contribution") >= pos.map(DEFCON_THRESHOLD).fillna(99).to_numpy(float)) * (m > 0),
            "Bonus": g("bonus"), "Penalty saves": g("penalties_saved") * PEN_SAVE_PTS, "Penalty misses": g("penalties_missed") * PEN_MISS_PTS,
            "Own goals": g("own_goals") * OWN_GOAL_PTS, "Cards": -g("yellow_cards") - 3 * g("red_cards")}
    cols = {"Appearance": "pts_app", "Goals": "pts_goal", "Assists": "pts_ast", "Clean sheet": "pts_cs", "Goals conceded": "pts_conc", "Saves": "pts_save",
            "DefCon": "pts_defcon", "Bonus": "pts_bonus", "Penalty saves": "pts_pensave", "Penalty misses": "pts_penmiss", "Own goals": "pts_own", "Cards": "pts_card"}
    print("\n=== xPoints accuracy, owned group, by part ===")
    print("part | xPoints per match | real per match | difference")
    for part, col in cols.items():
        if col in d:
            xp, rp = g(col).mean(), np.asarray(real[part], float).mean()
            print(f"{part} | {xp:.3f} | {rp:.3f} | {xp - rp:+.3f}")
    # his total over the gameweeks
    t = d.groupby("pid").agg(name=("name", "last") if "name" in d else ("pid", "last"), pos=("position", "last"), team=("team", "last") if "team" in d else ("pid", "last"),
                             n=("xpts", "size"), x=("xpts", "sum"), r=("total_points", "sum"))
    e = t["x"] - t["r"]
    print("\n=== xPoints accuracy, owned group, season totals ===")
    print(f"Totals over GW{ACC_GWS[0]} to GW{ACC_GWS[1]}: correlation {np.corrcoef(t['x'], t['r'])[0, 1]:.3f}, average miss {e.abs().mean():.1f} points, bias {e.mean():+.1f}, within 10% of his real total {((e.abs() <= 0.1 * t['r'].abs())).mean():.0%}")
    print("player | position | team | matches | xPoints | real | difference")
    for _, w in t.assign(e=e).sort_values("r", ascending=False).iterrows():
        print(f"{w['name']} | {w['pos']} | {w['team']} | {int(w['n'])} | {w['x']:.1f} | {w['r']:.0f} | {w['e']:+.1f}")
    # calibration: matches grouped by xPoints in steps of 0.5, average xPoints against average real points
    print("\n=== xPoints accuracy, owned group, by xPoints ===")
    print("xPoints | matches | xPoints (avg) | real (avg) | difference")
    edges = np.round(np.arange(2.5, 5.01, 0.5), 1)  # under 2.5, steps of 0.5, then 5.0+
    for lo, hi in zip(np.r_[-np.inf, edges], np.r_[edges, np.inf]):
        k = (x >= lo) & (x < hi)
        if k.sum():
            lab = f"under {hi:.1f}" if lo == -np.inf else f"{lo:.1f}+" if hi == np.inf else f"{lo:.1f}-{hi:.1f}"
            print(f"{lab} | {int(k.sum())} | {x[k].mean():.2f} | {r[k].mean():.2f} | {x[k].mean() - r[k].mean():+.2f}")
    # the captain pick: each gameweek, the owned player with the most xPoints against the best and the average
    gw = d.groupby(["GW", "pid"], as_index=False).agg(x=("xpts", "sum"), r=("total_points", "sum"))
    pick = gw.loc[gw.groupby("GW")["x"].idxmax()]
    best = gw.groupby("GW")["r"].max()
    top3 = gw.sort_values("x", ascending=False).groupby("GW").head(3).groupby("GW")["r"].mean()
    print("\n=== xPoints accuracy, owned group, captain pick ===")
    print(f"Each gameweek, the owned player with the most xPoints, against the owned group's best score and its average ({len(pick)} gameweeks)")
    print("figure | points per gameweek")
    print(f"The model's pick (most xPoints) | {pick['r'].mean():.2f}")
    print(f"Its top 3, average | {top3.mean():.2f}")
    print(f"Owned group average | {gw['r'].mean():.2f}")
    print(f"Best possible (known after) | {best.mean():.2f}")
    print(f"The pick was the gameweek's top scorer | {(pick.set_index('GW')['r'] >= best).mean():.0%}")
    print(f"The pick scored 6+ (a return) | {(pick['r'] >= 6).mean():.0%}")
    owned_rmse_report(pred)


def step_report(played: pd.DataFrame) -> None:
    """The three main figures built up step by step, each step checked on every match he played (per-90 figures
    scaled to his real minutes), for the Accuracy tab: what each step of the formula adds."""
    d = played[played["minutes"] > 0]
    if d.empty:
        return
    f = (d["minutes"].clip(upper=90) / 90.0).to_numpy(float)
    num = lambda c: pd.to_numeric(d[c], errors="coerce").to_numpy(float) if c in d else np.full(len(d), np.nan)
    def raw(a, n, fallback):  # his own decayed total over his decayed 90s; the prior where he has none
        a_, n_ = num(a), num(n)
        return np.where(n_ > 0, a_ / np.maximum(n_, 1e-9), num(fallback))
    pos = d["position"].to_numpy()
    out = []
    def check(metric, step, per90, real, rows=None):
        per90, real, ff, grp = per90, real, f, pos
        if rows is not None:
            per90, real, ff, grp = per90[rows], real[rows], f[rows], pos[rows]
        pred = np.nan_to_num(per90) * ff
        base = pd.Series(real).groupby(grp).transform("mean").to_numpy()
        skill = 1 - np.mean((pred - real) ** 2) / np.mean((base - real) ** 2)
        corr = float(np.corrcoef(pred, real)[0, 1]) if np.std(pred) > 0 else float("nan")
        out.append(f"{metric} | {step} | {len(real)} | {pred.mean():.3f} | {real.mean():.3f} | {skill:+.3f} | {corr:.3f}")
    # Non-penalty goals
    g = d["np_goals"].fillna(0).to_numpy(float)
    pos_g = pd.Series(g / np.maximum(f, 1e-9) * f).groupby(pos).transform("mean").to_numpy() / np.maximum(pd.Series(f).groupby(pos).transform("mean").to_numpy(), 1e-9)
    check("NP goals", "1. Position average", pos_g, g)
    check("NP goals", f"2. His own npxG per 90 (latest {HISTORY_MATCHES} matches, a match {HL_LONG:g} back counts half)", raw("L_xg", "L_n90", "p_xg"), g)
    check("NP goals", f"3. Baseline: padded with {K_XG:g} 90s at his roles' average x his club's", num("r_xg"), g)
    if "blend_g50" in d:
        check("NP goals", "4. With his finishing (goals against xG)", np.exp(num("blend_g50")), g)
    np_final = (num("g90") - (np.nan_to_num(num("pen90")) - np.nan_to_num(num("pm90")))).clip(0)
    check("NP goals", "5. Model: + his team's attack, the opponent's defence, home or away, position (final)", np_final, g)
    # FPL assists = Real assists + Fantasy assists
    a = d["assists"].fillna(0).to_numpy(float)
    pos_a = pd.Series(a).groupby(pos).transform("mean").to_numpy() / np.maximum(pd.Series(f).groupby(pos).transform("mean").to_numpy(), 1e-9)
    check("FPL assists", "1. Position average", pos_a, a)
    check("FPL assists", f"2. His own xA per 90 (latest {HISTORY_MATCHES} matches, a match {HL_LONG:g} back counts half)", raw("L_xa", "L_n90", "p_xa"), a)
    check("FPL assists", f"3. Baseline: padded with {K_XGA:g} 90s at his roles' average x his club's", num("r_xa"), a)
    if "real90" in d and np.isfinite(num("real90")).any():
        check("FPL assists", "4. Real assists model: + his Real assists against xA, team's attack, opponent, home or away, position", num("real90"), a)
        check("FPL assists", "5. + Fantasy assists by kind: deflected pass, earned penalty, rebound (final)", num("a90"), a)
    else:
        check("FPL assists", "4. Model (final)", num("a90"), a)
    # DefCon actions (outfield players with the count)
    ok = (d["position"] != "GK").to_numpy() & d["defensive_contribution"].notna().to_numpy()
    if ok.any() and "dc_mu90" in d:
        dc = d["defensive_contribution"].fillna(0).to_numpy(float)
        pos_dc = pd.Series(np.where(ok, dc, np.nan)).groupby(pos).transform("mean").to_numpy() / np.maximum(pd.Series(np.where(ok, f, np.nan)).groupby(pos).transform("mean").to_numpy(), 1e-9)
        check("DefCon actions", "1. Position average", pos_dc, dc, ok)
        check("DefCon actions", "2. His own DefCon actions per 90 (recent matches count more)", raw("L_dcs", "L_dcn", "p_dc"), dc, ok)
        check("DefCon actions", "3. Baseline: padded with 1 match at his role's average", num("r_dc"), dc, ok)
        check("DefCon actions", "4. x opponent's DefCon-allowed ratio ^0.5 (final)", num("dc_mu90"), dc, ok)
    print("\n=== Step by step ===")
    print("figure | step | matches | predicted | real | skill | corr")
    for line in out:
        print(line)


def full90_report(played: pd.DataFrame, real_minutes: bool = False) -> None:
    """The Chance 90min figures on the matches where he played the full 90 (what the page shows), for the page's
    Accuracy tab: one row per figure, then the predicted chance in bands against the real share.
    real_minutes: every match he played, with each per-90 figure scaled to the minutes he really played."""
    full = played[played["minutes"] > 0] if real_minutes else played[played["minutes"] >= 90]
    if full.empty:
        return
    name = "Chance 90min at real minutes" if real_minutes else "Chance 90min on full-90 matches"
    fd = full[full["defensive_contribution"].notna() & (full["position"] != "GK")]
    gk = full[full["position"] == "GK"]
    f = (full["minutes"].clip(upper=90) / 90.0).to_numpy(float) if real_minutes else np.ones(len(full))
    fdf = (fd["minutes"].clip(upper=90) / 90.0).to_numpy(float) if real_minutes else np.ones(len(fd))
    fgk = (gk["minutes"].clip(upper=90) / 90.0).to_numpy(float) if real_minutes else np.ones(len(gk))
    if real_minutes and "dc_mu90" in fd:
        pdc = _nb_sf(fd["position"].map(DEFCON_THRESHOLD).fillna(12).to_numpy(float), fd["dc_mu90"].to_numpy(float) * fdf, DC_SIZE or None)
    else:
        pdc = fd["p_defcon"].to_numpy(float)
    # (goals and assists are tested as expected numbers below, as the page shows them)
    figs = [("DefCon", pdc, (fd["defensive_contribution"] >= fd["position"].map(DEFCON_THRESHOLD)).to_numpy(float), fd["position"]),
            ("Yellow card", 1 - np.exp(-full["y90"].to_numpy(float) * (card_minutes(full["minutes"]) / 90 if real_minutes and YC_EXTRA else f)), (full["yellow_cards"].fillna(0) >= 1).to_numpy(float), full["position"]),
            ("Own goal", 1 - np.exp(-full["og90"].to_numpy(float) * f), (full["own_goals"].fillna(0) >= 1).to_numpy(float), full["position"]),
            ("Pen save (GK)", 1 - np.exp(-gk["ps90"].to_numpy(float) * fgk), (gk["penalties_saved"].fillna(0) >= 1).to_numpy(float), gk["position"])]
    print(f"\n=== {name} ===")
    print("figure | matches | predicted | real | skill | AUC")
    bands_out = []
    for title, prob, hit, grp in figs:
        if not len(prob):
            continue
        prob = np.clip(prob, 1e-6, 1 - 1e-6)
        base = pd.Series(hit).groupby(np.asarray(grp)).transform("mean").clip(1e-6, 1 - 1e-6).to_numpy()
        skill = 1 - np.mean((prob - hit) ** 2) / np.mean((base - hit) ** 2) if 0 < hit.sum() < len(hit) else np.nan
        print(f"{title} | {len(hit)} | {prob.mean():.1%} | {hit.mean():.1%} | {skill:+.3f} | {_auc(prob, hit):.3f}")
        if title in ("DefCon", "Yellow card"):
            b = pd.cut(prob, [0, .05, .1, .15, .2, .3, .4, .5, .6, .8, 1.0], include_lowest=True)
            for iv, x in pd.DataFrame({"p": prob, "h": hit, "b": b}).groupby("b", observed=True):
                if len(x) >= 10:
                    bands_out.append(f"{title} | {max(iv.left, 0):.0%}-{iv.right:.0%} | {x['p'].mean():.1%} | {x['h'].mean():.1%} | {len(x)}")
    # Expected numbers, as the page shows them: non-penalty goals (NPxGoals) and FPL assists (xAssists) against
    # the real numbers; skill against the position average (squared error), correlation
    for title, pred_n, real_n in (("Predicted NP goals", full["np_g90"].to_numpy(float) * f, full["np_goals"].fillna(0).to_numpy(float)),
                                  ("Predicted FPL assists", full["a90"].to_numpy(float) * f, full["assists"].fillna(0).to_numpy(float))):
        base = pd.Series(real_n).groupby(full["position"].to_numpy()).transform("mean").to_numpy()
        skill = 1 - np.mean((pred_n - real_n) ** 2) / np.mean((base - real_n) ** 2)
        corr = float(np.corrcoef(pred_n, real_n)[0, 1]) if np.std(pred_n) > 0 else float("nan")
        print(f"{title} | {len(real_n)} | {pred_n.mean():.3f} | {real_n.mean():.3f} | {skill:+.3f} | corr {corr:.3f}")
        short = title
        edges = [round(0.05 * k, 2) for k in range(9)] + [5] if title == "Predicted NP goals" else [0, .05, .10, .15, .20, .25, .30, 5]
        b_ = pd.cut(pred_n, edges, include_lowest=True)
        for iv, x in pd.DataFrame({"p": pred_n, "h": real_n, "b": b_}).groupby("b", observed=True):
            if len(x) >= 10:
                lab = f"{iv.left:.2f}+" if iv.right >= 5 else f"{max(iv.left, 0):.2f}-{iv.right:.2f}"
                bands_out.append(f"{short} | {lab} | {x['p'].mean():.3f} | {x['h'].mean():.3f} | {len(x)}")
    # DefCon actions (outfield players): the expected number against the real number
    if "dc_mu90" in fd and len(fd):
        pred_n = fd["dc_mu90"].to_numpy(float) * fdf
        real_n = fd["defensive_contribution"].to_numpy(float)
        base = pd.Series(real_n).groupby(fd["position"].to_numpy()).transform("mean").to_numpy()
        skill = 1 - np.mean((pred_n - real_n) ** 2) / np.mean((base - real_n) ** 2)
        corr = float(np.corrcoef(pred_n, real_n)[0, 1]) if np.std(pred_n) > 0 else float("nan")
        print(f"Predicted DefCon actions | {len(real_n)} | {pred_n.mean():.2f} | {real_n.mean():.2f} | {skill:+.3f} | corr {corr:.3f}")
        b_ = pd.cut(pred_n, [0, 2, 4, 6, 8, 10, 12, 14, 99], include_lowest=True)
        for iv, x in pd.DataFrame({"p": pred_n, "h": real_n, "b": b_}).groupby("b", observed=True):
            if len(x) >= 10:
                lab = f"{iv.left:.0f}+" if iv.right >= 99 else f"{max(iv.left, 0):.0f}-{iv.right:.0f}"
                bands_out.append(f"Predicted DefCon actions | {lab} | {x['p'].mean():.2f} | {x['h'].mean():.2f} | {len(x)}")
    # Saves (goalkeepers, full 90): expected saves against real saves, and the save points (1 per 3 saves)
    if len(gk) and "saves90" in gk:
        ps_, rs_ = gk["saves90"].to_numpy(float) * fgk, gk["saves"].fillna(0).to_numpy(float)
        mae, mae0 = np.mean(np.abs(ps_ - rs_)), np.mean(np.abs(rs_.mean() - rs_))
        corr = float(np.corrcoef(ps_, rs_)[0, 1]) if np.std(ps_) > 0 else float("nan")
        exp_pts = np.array([sum(poisson.sf(3 * k - 1, mu) for k in range(1, 8)) for mu in ps_])
        print(f"Predicted saves | {len(gk)} | {ps_.mean():.2f} | {rs_.mean():.2f} | {1 - mae / mae0:+.3f} | corr {corr:.3f}")
        print(f"Save points (1 per 3 saves) | {len(gk)} | {exp_pts.mean():.2f} | {np.floor(rs_ / 3).mean():.2f} | – | –")
        b_ = pd.cut(ps_, [0, 2, 2.5, 3, 3.5, 4, 5, 10], include_lowest=True)
        for iv, x in pd.DataFrame({"p": ps_, "h": rs_, "b": b_}).groupby("b", observed=True):
            if len(x) >= 10:
                bands_out.append(f"Saves | {iv.left:.1f}-{iv.right:.1f} | {x['p'].mean():.2f} | {x['h'].mean():.2f} | {len(x)}")
    if real_minutes:
        yp = 1 - np.exp(-full["y90"].to_numpy(float) * (card_minutes(full["minutes"]) / 90 if real_minutes and YC_EXTRA else f))
        yh = (full["yellow_cards"].fillna(0) >= 1).to_numpy(float)
        mm = full["minutes"].to_numpy(float)
        print(f"\n=== {name}, yellow card by minutes played ===")
        print("minutes | predicted | real | matches")
        for lo, hi in ((1, 29), (30, 59), (60, 89), (90, 200)):
            k = (mm >= lo) & (mm <= hi)
            print(f"{lo}-{min(hi, 90)} | {yp[k].mean():.1%} | {yh[k].mean():.1%} | {int(k.sum())}")
    print(f"\n=== {name}, by predicted chance ===")
    print("figure | band | predicted | real | matches")
    print("\n".join(bands_out))


def chance_report(pred: pd.DataFrame) -> None:
    """How good each Chance 90min figure was on the test season, against what happened.

    The page shows chances for a full 90, so each is scaled to the minutes he really played. Baseline = the test
    season's own average for his position, the best you could do knowing only position (it even peeks at the
    season), so skill above 0 means the player-level figure adds something."""
    d = pred[pred["minutes"].notna()].copy()
    d["n90"] = d["minutes"] / 90
    # Goals are judged without penalties: past seasons have no penalty order, so penalty shares there are rough.
    d["np_g90"] = (d["g90"] - (d["pen90"].fillna(0) - d["pm90"].fillna(0))).clip(lower=0)
    played = d[d["minutes"] > 0]
    rows = []

    def binary(title, prob, hit, group):
        prob, hit = np.clip(np.asarray(prob, float), 1e-6, 1 - 1e-6), np.asarray(hit, float)
        base = pd.Series(hit).groupby(np.asarray(group)).transform("mean").clip(1e-6, 1 - 1e-6).to_numpy()
        brier, brier0 = np.mean((prob - hit) ** 2), np.mean((base - hit) ** 2)
        ll = -np.mean(hit * np.log(prob) + (1 - hit) * np.log(1 - prob))
        ll0 = -np.mean(hit * np.log(base) + (1 - hit) * np.log(1 - base))
        none = hit.sum() == 0 or hit.sum() == len(hit)
        rows.append({"figure": title, "n": len(hit), "predicted": prob.mean(), "actual": hit.mean(),
                     "Brier skill": np.nan if none else 1 - brier / brier0, "log-loss skill": np.nan if none else 1 - ll / ll0, "AUC": _auc(prob, hit),
                     "AUC ceiling": _auc_ceiling(prob)})
        return prob, hit

    def per90(title, rate, actual, frame, cap_one=True):
        prob = 1 - np.exp(-frame[rate].to_numpy(float) * frame["n90"].to_numpy(float))
        hit = (frame[actual].fillna(0).to_numpy(float) >= 1).astype(float)
        return binary(title, prob, hit, frame["position"])

    calib = {}
    p, h = binary("Appearance 1+", d["p_play"], d["minutes"] > 0, d["position"]); calib["Appearance 1+"] = (p, h)
    p, h = binary("Appearance 60+", d["p_60"], d["minutes"] >= 60, d["position"]); calib["Appearance 60+"] = (p, h)
    p, h = per90("Score 1+ (no pens)", "np_g90", "np_goals", played); calib["Score 1+ (no pens)"] = (p, h)
    p, h = per90("Assist 1+", "a90", "assists", played); calib["Assist 1+"] = (p, h)
    if "L_n90" in played:
        few = played[played["L_n90"].fillna(0) < 10]
        per90("Score 1+, under 10 weighted 90s", "np_g90", "np_goals", few)
        per90("Assist 1+, under 10 weighted 90s", "a90", "assists", few)
        mids = played[played["position"] == "MID"]
        per90("Score 1+, MID", "np_g90", "np_goals", mids)
        per90("Assist 1+, MID", "a90", "assists", mids)
        defs = played[played["position"] == "DEF"]
        per90("Score 1+, DEF", "np_g90", "np_goals", defs)
        per90("Assist 1+, DEF", "a90", "assists", defs)
    teams = d.dropna(subset=["ga"]).groupby(["season", "fixture", "team"], as_index=False).first()
    p, h = binary("Clean sheet (team)", teams["p_cs"], teams["ga"] == 0, np.zeros(len(teams))); calib["Clean sheet (team)"] = (p, h)
    dc = played[(played["minutes"] >= 60) & played["defensive_contribution"].notna() & (played["position"] != "GK")]
    if len(dc):
        p, h = binary("DefCon (60+ min)", dc["p_defcon_60"] if "p_defcon_60" in dc else dc["p_defcon"], dc["defensive_contribution"] >= dc["position"].map(DEFCON_THRESHOLD), dc["position"]); calib["DefCon (60+ min)"] = (p, h)
        binary("DefCon, own record only", dc["defcon_rate"], dc["defensive_contribution"] >= dc["position"].map(DEFCON_THRESHOLD), dc["position"])
    gks = played[played["position"] == "GK"]
    per90("Pen save (GK)", "ps90", "penalties_saved", gks)
    per90("Pen miss", "pm90", "penalties_missed", played)
    per90("Own goal", "og90", "own_goals", played)
    per90("Red card", "r90", "red_cards", played)
    p, h = per90("Yellow card", "y90", "yellow_cards", played); calib["Yellow card"] = (p, h)
    t = pd.DataFrame(rows)
    print("\n=== Chance 90min: each chance against what happened (test season) ===")
    print("Skill: 1 - error / error of the position average (0 = no better, 1 = perfect). AUC: 0.5 = coin flip, 1 = perfect order; ceiling: the AUC if every chance were exactly right.")
    print(t.to_string(index=False, formatters={"predicted": "{:.2%}".format, "actual": "{:.2%}".format, "Brier skill": "{:+.3f}".format,
                                                 "log-loss skill": "{:+.3f}".format, "AUC": "{:.3f}".format, "AUC ceiling": "{:.3f}".format}))
    step_report(played)
    full90_report(played)
    full90_report(played, real_minutes=True)
    minutes_chance_report(pred)
    xpoints_core_report(pred)
    minutes_test_export(pred)

    counts = []
    def count(title, rate, actual, frame, scale=True):
        pr = frame[rate].to_numpy(float) * (frame["n90"].to_numpy(float) if scale else 1.0)
        ac = frame[actual].fillna(0).to_numpy(float)
        base = pd.Series(ac / np.maximum(frame["n90"].to_numpy(float), 1e-9) if scale else ac).groupby(frame["position"].to_numpy()).transform("mean").to_numpy() * (frame["n90"].to_numpy(float) if scale else 1.0)
        mae, mae0 = np.mean(np.abs(pr - ac)), np.mean(np.abs(base - ac))
        corr = float(np.corrcoef(pr, ac)[0, 1]) if np.std(pr) > 0 and np.std(ac) > 0 else float("nan")
        counts.append({"figure": title, "n": len(ac), "predicted": pr.mean(), "actual": ac.mean(), "MAE": mae, "MAE skill": 1 - mae / mae0, "correlation": corr})
    count("xGoals (no pens)", "np_g90", "np_goals", played)
    count("xAssists", "a90", "assists", played)
    count("Saves (GK)", "saves90", "saves", gks)
    count("Bonus", "bonus90", "bonus", played)
    # Bonus: the per-player model, simulations of each match at several noise levels, and blends; scored per match
    # and per player over the season (slope above 1 = the best bonus takers are predicted too low).
    glm = "bonus90_glm" if "bonus90_glm" in d else "bonus90"
    variants = {"Per-player model": d[glm]}
    if "bonus90_blend" in d:
        variants["Model + simulation (previous)"] = d["bonus90_blend"]
    if "bonus90_ctx" in d:
        variants["Match context model (new)"] = d["bonus90_ctx"].fillna(d[glm])
        variants["50/50 context + previous"] = 0.5 * variants["Match context model (new)"] + 0.5 * d.get("bonus90_blend", d[glm])
    full = d[d["minutes"] >= 60]
    rows_b, star = [], None
    for name, v in variants.items():
        pr, ac = v.loc[full.index].to_numpy(float), full["bonus"].fillna(0).to_numpy(float)
        per = pd.DataFrame({"pid": full["pid"], "name": full["web_name"] if "web_name" in full else full["name"], "p": pr, "a": ac}).groupby(["pid", "name"]).agg(p=("p", "mean"), a=("a", "mean"), n=("a", "size"))
        per = per[per["n"] >= 15]
        slope = float(np.polyfit(per["p"], per["a"], 1)[0])
        top = per.sort_values("a", ascending=False).head(20)
        picked = per.sort_values("p", ascending=False).head(20)
        rows_b.append({"bonus version": name, "match corr": float(np.corrcoef(pr, ac)[0, 1]), "match MAE": float(np.mean(np.abs(pr - ac))),
                       "player corr": float(per["p"].corr(per["a"])), "slope": slope,
                       "top-20 predicted: pred": picked["p"].mean(), "top-20 predicted: actual": picked["a"].mean(),
                       "top-20 actual: pred": top["p"].mean(), "top-20 actual: actual": top["a"].mean()})
        if star is None:
            star = top.head(10).rename(columns={"p": name})
        else:
            star[name] = per.loc[star.index, "p"]
    print("\n=== Bonus versions, matches with 60+ minutes; players with 15+ such matches ===")
    print(pd.DataFrame(rows_b).round(3).to_string(index=False))
    print("\nTop 10 bonus takers per 60+ minute match (actual a) and each version's prediction:")
    print(star.round(2).to_string())
    count("BPS", "bps90", "bps", played)
    dca = played[(played["position"] != "GK") & played["defensive_contribution"].notna()]
    if len(dca):
        count("DefCon actions", "dc90", "defensive_contribution", dca)
    count("Conceded (team)", "conc90", "ga", teams.assign(position="team", n90=1.0), scale=False)
    print("\n=== Chance 90min: expected counts against what happened (test season) ===")
    print(pd.DataFrame(counts).to_string(index=False, formatters={"predicted": "{:.3f}".format, "actual": "{:.3f}".format, "MAE": "{:.3f}".format,
                                                                   "MAE skill": "{:+.3f}".format, "correlation": "{:.3f}".format}))

    # Same test as FPL Review's "Massive Data" article (2019/20 GW9-26, 2,021 samples): outfield players who played
    # 90 minutes with 450+ minutes of earlier data; expected goals against goals and against xG, R2 and RMSE.
    # Their simple baseline on the same season: xG per 90 over his last 5 matches with minutes (xG5).
    hist = played.sort_values(["pid", "kickoff_time", "fixture"])
    gx = hist.groupby("pid")
    xg5 = (gx["expected_goals"].transform(lambda s: s.fillna(0).shift(1).rolling(5, min_periods=5).sum())
           / gx["minutes"].transform(lambda s: s.shift(1).rolling(5, min_periods=5).sum()) * 90)
    # and the position average for the season (a stand-in for their "basic" position-and-fixture model)
    played = played.assign(xg5=xg5.reindex(played.index))
    fr = played[(played["position"] != "GK") & (played["minutes"] >= 90) & (played["L_n90"] >= 5) & played["GW"].between(9, 26)]
    fr = fr[fr["xg5"].notna()]
    if len(fr) > 50:
        def scores(pr):
            out = {}
            for target, label in (("expected_goals", "xG"), ("goals_scored", "Goals")):
                ac = fr[target].fillna(0).to_numpy(float)
                out[label] = (1 - np.sum((pr - ac) ** 2) / np.sum((ac - ac.mean()) ** 2), np.sqrt(np.mean((pr - ac) ** 2)))
            hit = (fr["goals_scored"].fillna(0) >= 1).to_numpy(float)
            return out, _auc(1 - np.exp(-pr), hit)
        print(f"\n=== FPL Review comparison (outfield, 90 min, 450+ min before, GW9-26, 5 earlier matches), n={len(fr)} ===")
        pos_avg = fr.groupby("position")["goals_scored"].transform("mean").to_numpy(float)
        for label, pr in (("Model", fr["g90"].to_numpy(float)), ("xG5", fr["xg5"].to_numpy(float)), ("Position average", pos_avg)):
            out, auc = scores(pr)
            print(f"{label:17s} xG R2 {out['xG'][0]:.3f} RMSE {out['xG'][1]:.3f}; Goals R2 {out['Goals'][0]:.3f} RMSE {out['Goals'][1]:.3f}; anytime AUC {auc:.3f}")
        print("FPL Review 2019/20 (n=2021): Massive Data xG R2 0.353 RMSE 0.213, Goals R2 0.129 RMSE 0.345; "
              "bookmakers xG R2 0.321, Goals R2 0.112 RMSE 0.348; xG over last 5 xG R2 0.288, Goals R2 0.098")

    # Where goals and assists are missed: penalties vs open play, and by minutes played.
    pg = played.assign(pen_pred=played["pen90"] * (1 - played["pen_miss_rate"].fillna(1 - PEN_CONVERSION)) * played["n90"],
                       g_pred=played["g90"] * played["n90"], a_pred=played["a90"] * played["n90"])
    kn = pg[pg["has_core"].fillna(False).astype(bool)] if "has_core" in pg else pg.iloc[0:0]
    if len(kn):
        print("\n=== Goals split, matches with counted penalties ===")
        print(f"Penalty goals: predicted {kn['pen_pred'].sum():.0f}, actual {kn['core_pen_scored'].fillna(0).sum():.0f}; "
              f"open-play goals: predicted {(kn['g_pred'] - kn['pen_pred']).sum():.0f}, actual {(kn['goals_scored'].fillna(0) - kn['core_pen_scored'].fillna(0)).sum():.0f}; "
              f"all goals: predicted {kn['g_pred'].sum():.0f}, actual {kn['goals_scored'].fillna(0).sum():.0f}; assists: predicted {kn['a_pred'].sum():.0f}, actual {kn['assists'].fillna(0).sum():.0f}")
    band = pd.cut(pg["minutes"], [0, 30, 60, 89, 90], labels=["1-30", "31-60", "61-89", "90"])
    pg = pg.assign(g_np=(pg["np_g90"] * pg["n90"]) if "np_g90" in pg else pg["g_pred"])
    tab = pg.groupby(band, observed=True).agg(n=("minutes", "size"), g_pred=("g_np", "sum"), g_act=("np_goals", "sum"), a_pred=("a_pred", "sum"), a_act=("assists", "sum"))
    tab["goals actual/pred"], tab["assists actual/pred"] = tab["g_act"] / tab["g_pred"], tab["a_act"] / tab["a_pred"]
    print("\n=== Goals (no pens) and assists by minutes played (actual / predicted, 1.00 = right) ===")
    print(tab.round(2).to_string())

    print("\n=== Chance 90min: calibration, predicted vs actual by predicted band ===")
    for title, (p, h) in calib.items():
        bands = pd.qcut(pd.Series(p), 5, duplicates="drop")
        tab = pd.DataFrame({"p": p, "h": h}).groupby(bands, observed=True).agg(predicted=("p", "mean"), actual=("h", "mean"), n=("h", "size"))
        print(f"{title}: " + "; ".join(f"{r.predicted:.1%}->{r.actual:.1%}" for r in tab.itertuples()))


TOP_SCORERS = {"GK": 10, "DEF": 20, "MID": 20, "FWD": 10}
POINT_PARTS = ["Appearance", "Goals", "Assists", "Bonus", "Clean sheet", "Goals conceded", "Saves", "Penalty saves", "Own goals", "Cards", "DefCon and other"]


def parts_at_real_minutes(pred: pd.DataFrame) -> pd.DataFrame:
    """The model's points per part with the minutes he really played instead of xMin: the Chance 90min figures
    (full-90 values) times real minutes / 90, clean sheet and goals conceded only with 60+, appearance points as
    earned. This takes the minutes guess out, to judge the per-90 figures alone. Penalty goals and misses are left
    out: past seasons have no penalty order to share them by."""
    m = pred["minutes"].fillna(0).to_numpy(float)
    n90, on60 = m / 90, (m >= 60).astype(float)
    g = lambda c: pred[c].fillna(0).to_numpy(float) if c in pred else np.zeros(len(pred))
    pen_goal90 = (g("pen90") - g("pm90")) * pred["position"].map(GOAL_PTS).to_numpy(float)  # penalty goals, left out
    # clean sheet, goals conceded and DefCon count only his minutes on the pitch (the same rule as the forecast)
    on = (g("concs90") if "concs90" in pred else g("conc90")) * m / 90
    gkdef = pred["position"].isin(["GK", "DEF"]).to_numpy()
    cs = on60 * cs_prob(on) * pred["position"].map(CS_PTS).to_numpy(float)
    conc = -1.0 * gkdef * on60 * conc_floor_half(on)
    thr = pred["position"].map(DEFCON_THRESHOLD).fillna(12).to_numpy(float)
    dc = DEFCON_PTS * (m > 0) * _nb_sf(thr, np.clip(g("dc90"), 1e-6, None) * np.clip(m, 0, 90) / 90, DC_SIZE or None) * (pred["position"] != "GK").to_numpy()
    return pd.DataFrame({
        "Appearance": (m > 0).astype(float) + on60, "Goals": (g("full_goal") - pen_goal90) * n90, "Assists": g("full_assist") * n90, "Bonus": g("full_bonus") * n90,
        "Clean sheet": cs, "Goals conceded": conc, "Saves": g("full_saves") * n90,
        "Penalty saves": g("full_pensave") * n90, "Own goals": g("full_own") * n90, "Cards": g("full_cards") * n90,
        "DefCon and other": dc}, index=pred.index)


def minutes_on_report(pred: pd.DataFrame) -> None:
    """Clean sheet, goals conceded and DefCon by his real minutes: real points against the model at those minutes,
    counting only the minutes on the pitch (now) and as a straight share of the full 90 (before)."""
    d = pred[pred["minutes"].fillna(0) > 0]
    if d.empty or "full_cs" not in d:
        return
    at = parts_at_real_minutes(d)
    real = real_parts(d)
    if "defensive_contribution" in d:  # DefCon itself, where FPL counts it
        real["DefCon and other"] = DEFCON_PTS * (d["defensive_contribution"] >= d["position"].map(DEFCON_THRESHOLD)).astype(float)
    m = d["minutes"].to_numpy(float)
    n90, on60 = m / 90, (m >= 60).astype(float)
    g = lambda c: d[c].fillna(0).to_numpy(float)
    straight = {"Clean sheet": g("full_cs") * on60, "Goals conceded": g("full_conceded") * on60, "DefCon and other": g("full_defcon") * n90}
    thr = d["position"].map(DEFCON_THRESHOLD).fillna(12).to_numpy(float)
    p90 = g("full_defcon") / DEFCON_PTS
    alt = {"power 5.5": DEFCON_PTS * p90 * (np.clip(m, 0, 90) / 90) ** DC_MIN_POWER}
    for r in (0, 8):
        alt[f"size {r or 'Poisson'}"] = DEFCON_PTS * defcon_at(p90, thr, m, r if r else 0)
    # straight from his expected actions per 90 (the DefCon actions column) x minutes / 90, then the Poisson table
    alt["actions direct"] = DEFCON_PTS * (m > 0) * poisson.sf(thr - 1, np.clip(g("dc90"), 1e-6, None) * np.clip(m, 0, 90) / 90) * (d["position"] != "GK").to_numpy()
    band = pd.cut(d["minutes"], [0, 59, 74, 84, 89, 90], labels=["1-59", "60-74", "75-84", "85-89", "90"])
    print("\nClean sheet, goals conceded and DefCon by real minutes: real points | minutes on the pitch (now) | straight share (before)")
    print("part | minutes | matches | real | now | before")
    for part in ("Clean sheet", "Goals conceded", "DefCon and other"):
        sub = d["position"].isin(["GK", "DEF"]) if part == "Goals conceded" else (d["position"] != "GK") & d.get("defensive_contribution", pd.Series(np.nan, index=d.index)).notna() if part == "DefCon and other" else d["position"] != "FWD"
        for b in ["1-59", "60-74", "75-84", "85-89", "90"]:
            k = ((band == b) & sub).to_numpy()
            if k.sum():
                print(f"{part} | {b} | {k.sum()} | {real[part].to_numpy()[k].mean():.3f} | {at[part].to_numpy()[k].mean():.3f} | {straight[part][k].mean():.3f}")
        k = sub.to_numpy()
        print(f"{part} | all | {k.sum()} | {real[part].to_numpy()[k].mean():.3f} | {at[part].to_numpy()[k].mean():.3f} | {straight[part][k].mean():.3f}")
    print("\nDefCon by real minutes, other ways to scale: real | " + " | ".join(alt))
    sub = ((d["position"] != "GK") & d.get("defensive_contribution", pd.Series(np.nan, index=d.index)).notna()).to_numpy()
    dch = d.get("dc90", pd.Series(0.0, index=d.index)).to_numpy(float)
    for lab, extra in (("all", np.ones(len(d), bool)), ("DefCon actions 10+ per 90", dch >= 10), ("under 10", dch < 10)):
        for b in ["1-59", "60-74", "75-84", "85-89", "90"]:
            k = ((band == b).to_numpy() & sub & extra)
            if k.sum():
                print(f"{lab} | {b} | {k.sum()} | {real['DefCon and other'].to_numpy()[k].mean():.3f} | " + " | ".join(f"{v[k].mean():.3f}" for v in alt.values()))


def real_no_pens(pred: pd.DataFrame) -> np.ndarray:
    """His real points without penalty goals and penalty misses."""
    g = lambda c: pred[c].fillna(0).to_numpy(float) if c in pred else np.zeros(len(pred))
    pen_goals = np.clip(g("goals_scored") - g("np_goals"), 0, None)
    return g("total_points") - pen_goals * pred["position"].map(GOAL_PTS).to_numpy(float) - g("penalties_missed") * PEN_MISS_PTS


def real_parts(pred: pd.DataFrame) -> pd.DataFrame:
    """His real points per part (clean sheet and goals conceded from the goals conceded while he was on, 60+ minutes;
    whatever is left of his total, mostly DefCon, under DefCon and other), without penalty goals and misses."""
    m = pred["minutes"].fillna(0).to_numpy(float)
    on60 = m >= 60
    pos = pred["position"]
    g = lambda c: pred[c].fillna(0).to_numpy(float) if c in pred else np.zeros(len(pred))
    # FPL's own goals conceded while he was on the pitch, when the data has it (else his team's goals against)
    ga = pred["goals_conceded"].fillna(pred["ga"]).fillna(0).to_numpy(float) if "goals_conceded" in pred else g("ga")
    gkdef = pos.isin(["GK", "DEF"]).to_numpy()
    out = pd.DataFrame({
        "Appearance": (m > 0).astype(float) + on60, "Goals": g("np_goals") * pos.map(GOAL_PTS).to_numpy(float), "Assists": g("assists") * 3,
        "Bonus": g("bonus"), "Clean sheet": (on60 & (ga == 0)) * pos.map(CS_PTS).to_numpy(float), "Goals conceded": -(on60 & gkdef).astype(float) * np.floor(ga / 2),
        "Saves": np.floor(g("saves") / 3), "Penalty saves": g("penalties_saved") * PEN_SAVE_PTS,
        "Own goals": g("own_goals") * OWN_GOAL_PTS, "Cards": -g("yellow_cards") - 3 * g("red_cards")}, index=pred.index)
    out["DefCon and other"] = real_no_pens(pred) - out.sum(axis=1)
    return out


CORE_GROUP = {"GK": 15, "DEF": 35, "MID": 35, "FWD": 15}  # the "core": the top scorers of the test season by position


XG_BANDS = ((0, 1.1), (1.1, 1.4), (1.4, 1.7), (1.7, 9))


def band(lo: float, hi: float) -> str:
    return f"under {hi:.1f}" if lo == 0 else f"{lo:.1f}+" if hi > 5 else f"{lo:.1f}-{hi:.1f}"


def team_report(pred: pd.DataFrame) -> None:
    """Team odds tested: each club's expected goals (the other side's expected goals conceded) and clean sheet chance
    in every match of the test season, against what happened."""
    t = pred.dropna(subset=["ga", "gf"]).groupby(["season", "fixture", "team"], as_index=False).agg(
        conc=("conc90", "first"), cs=("p_cs", "first"), gf=("gf", "first"), ga=("ga", "first"), home=("was_home", "first"))
    t["opp_team"] = t.groupby(["season", "fixture"])["team"].transform(lambda x: x.iloc[::-1].to_numpy() if len(x) == 2 else x.to_numpy())
    t = t.merge(t[["season", "fixture", "team", "conc"]].rename(columns={"team": "opp_team", "conc": "xg"}), on=["season", "fixture", "opp_team"], how="left").dropna(subset=["xg"])
    if t.empty:
        return
    t["clean"] = (t["ga"] == 0).astype(float)
    print("\n=== Team goals and clean sheets: each club's expected goals and clean sheet chance per match against what happened ===")
    base_g = t.groupby("home")["gf"].transform("mean")  # the league's home / away average
    print("\nGoals per match")
    print("figure | value")
    print(f"matches | {len(t)}")
    print(f"expected goals, average | {t['xg'].mean():.2f}")
    print(f"real goals, average | {t['gf'].mean():.2f}")
    print(f"average miss | {(t['xg'] - t['gf']).abs().mean():.2f}")
    print(f"average miss, everyone at the league home/away average | {(base_g - t['gf']).abs().mean():.2f}")
    print(f"correlation with real goals | {np.corrcoef(t['xg'], t['gf'])[0, 1]:.2f}")
    print("\nGoals by expected band")
    print("expected | matches | expected average | real average")
    order = t.sort_values("xg").reset_index(drop=True)  # 7 groups with the same number of matches
    for k, x in order.groupby(np.arange(len(order)) * 7 // len(order)):
        print(f"{x['xg'].min():.2f}-{x['xg'].max():.2f} | {len(x)} | {x['xg'].mean():.2f} | {x['gf'].mean():.2f}")
    print("\nExpected goals in steps of 0.1")
    print("expected from | matches | real goals average")
    step = (t["xg"] * 10).astype(int)
    for k, x in t.groupby(step):
        print(f"{k / 10:.1f} | {len(x)} | {x['gf'].mean():.2f}")
    brier = ((t["cs"] - t["clean"]) ** 2).mean()
    base_cs = t.groupby("home")["clean"].transform("mean")
    brier0 = ((base_cs - t["clean"]) ** 2).mean()
    print("\nClean sheets")
    print("figure | value")
    print(f"predicted share | {t['cs'].mean():.1%}")
    print(f"real share | {t['clean'].mean():.1%}")
    print(f"Brier skill against the league home/away average | {1 - brier / brier0:.3f}")
    print(f"AUC | {_auc(t['cs'].to_numpy(float), t['clean'].to_numpy(float)):.3f}")
    # a clean sheet is the other side scoring 0, so it goes with the opponent's expected goals: 7 groups of equal size
    print("\nClean sheets by the opponent's expected goals")
    print("opponent's expected goals | matches | opponent's expected average | predicted clean sheet | real clean sheet | real goals conceded")
    order = t.sort_values("conc").reset_index(drop=True)
    for k, x in order.groupby(np.arange(len(order)) * 7 // len(order)):
        print(f"{x['conc'].min():.2f}-{x['conc'].max():.2f} | {len(x)} | {x['conc'].mean():.2f} | {x['cs'].mean():.1%} | {x['clean'].mean():.1%} | {x['ga'].mean():.2f}")
    print("\nClean sheet chance in steps of 2%")
    print("predicted from | matches | real clean sheet share")
    for k, x in t.groupby((t["cs"] * 50).astype(int)):
        print(f"{k * 2}% | {len(x)} | {x['clean'].mean():.1%}")
    print("\nSeason totals by club")
    print("club | matches | expected goals | real goals | expected clean sheets | real clean sheets")
    s = t.groupby("team").agg(n=("xg", "size"), xg=("xg", "sum"), gf=("gf", "sum"), cs=("cs", "sum"), clean=("clean", "sum")).sort_values("gf", ascending=False)
    for team, r in s.iterrows():
        print(f"{team} | {int(r['n'])} | {r['xg']:.1f} | {int(r['gf'])} | {r['cs']:.1f} | {int(r['clean'])}")
    print(f"correlation of season totals | goals {np.corrcoef(s['xg'], s['gf'])[0, 1]:.2f}, clean sheets {np.corrcoef(s['cs'], s['clean'])[0, 1]:.2f}")


def core_report(pred: pd.DataFrame, gw: pd.DataFrame) -> None:
    """The owned group (his matches in a gameweek he was in 1% or more of all FPL teams, GW6 to GW33): how right xMin
    is for them, how right the Chance 90min figures are once their real minutes are put in, whether each gameweek's
    order is right, and the RMSE each gameweek."""
    d = pred[pred["minutes"].notna() & pred["GW"].between(*ACC_GWS)]
    d = d[owned_rows(d)].copy()
    if d.empty:
        print("\nOwned group not tested (no ownership figures)")
        return
    print(f"\n=== Owned group: players in {OWNED_MIN:.0%} or more of all FPL teams that gameweek ===")
    print(owned_intro(d))
    # 1. xMin, per match
    print("\nxMin, per match (all their league matches; 'known out' = listed injured or banned before the match)")
    print("group | matches | xMin | real | bias | average miss | within 10 min | chance of 60+ | real 60+")
    out = d.get("hist_out", pd.Series(False, index=d.index)).astype(bool)
    for pos in ["GK", "DEF", "MID", "FWD", "All"]:
        x = d if pos == "All" else d[d["position"] == pos]
        for lab, y in (("", x), (" (not known out)", x[~out.loc[x.index]])):
            e = y["xmin"] - y["minutes"]
            print(f"{pos}{lab} | {len(y)} | {y['xmin'].mean():.1f} | {y['minutes'].mean():.1f} | {e.mean():+.1f} | {e.abs().mean():.1f} | {(e.abs() <= 10).mean():.0%} | {y['p_60'].mean():.0%} | {(y['minutes'] >= 60).mean():.0%}")
    # 2. Chance 90min at real minutes, season totals per part
    print("\nChance 90min at their real minutes, totals by part (penalty goals and misses left out): real | at real minutes | real / predicted")
    print("group | part | real | at real minutes | ratio")
    for pos in ["GK", "DEF", "MID", "FWD", "All"]:
        x = d if pos == "All" else d[d["position"] == pos]
        for c in POINT_PARTS:
            r, a = x[f"rp_{c}"].sum(), x[f"am_{c}"].sum()
            if abs(r) + abs(a) >= 1:
                print(f"{pos} | {c} | {r:.0f} | {a:.1f} | {r / a if a else float('nan'):.2f}")
        print(f"{pos} | Total | {real_no_pens(x).sum():.0f} | {x['xpts_real_min'].sum():.1f} | {real_no_pens(x).sum() / x['xpts_real_min'].sum():.2f}")
    # chances per match, when he played: predicted against what happened
    pl = d[d["minutes"] > 0]
    n90 = pl["minutes"] / 90
    np90 = (pl["g90"] - (pl["pen90"] - pl["pm90"])).clip(lower=0)
    print("\nChance 90min per match at real minutes (matches he played): predicted share against real share, and sorting (AUC, 0.5 = coin flip)")
    print("figure | matches | predicted | real | AUC")
    checks = [("Score 1+ (no pens)", 1 - np.exp(-np90 * n90), pl["np_goals"] >= 1),
              ("Assist 1+", 1 - np.exp(-pl["a90"] * n90), pl["assists"] >= 1)]
    on = pl[pl["minutes"] >= 60]
    checks.append(("Clean sheet (60+)", on["p_cs"], on["ga"].fillna(9) == 0))
    if "p_defcon" in on:
        dcm = on[on["position"] != "GK"]
        checks.append(("DefCon (60+)", dcm["p_defcon_60"] if "p_defcon_60" in dcm else dcm["p_defcon"], real_parts(dcm)["DefCon and other"] >= 2))
    for name, prob, hit in checks:
        prob, hit = np.asarray(prob, float), np.asarray(hit, float)
        print(f"{name} | {len(hit)} | {prob.mean():.1%} | {hit.mean():.1%} | {_auc(prob, hit):.3f}")
    # the order inside each gameweek: rank correlation of predicted and real points among the owned players
    g = d.assign(rnp=real_no_pens(d), am=parts_at_real_minutes(d).sum(axis=1)).groupby(["GW", "pid", "position"], as_index=False)[["xpts", "total_points", "am", "rnp", "minutes"]].sum()
    print("\nOrder inside each gameweek: rank correlation (1 = the same order) of xPoints and real points, then at real minutes (players who played), averaged over the gameweeks")
    print("group | predicted (xMin) | at real minutes")
    sp = lambda x, a, b: x.groupby("GW").apply(lambda y: y[a].corr(y[b], method="spearman") if len(y) > 3 else np.nan, include_groups=False).mean()
    for pos in ["GK", "DEF", "MID", "FWD", "All"]:
        x = g if pos == "All" else g[g["position"] == pos]
        y = x[x["minutes"] > 0]
        print(f"{pos} | {sp(x, 'xpts', 'total_points'):.2f} | {sp(y, 'am', 'rnp'):.2f}")


def report(pred: pd.DataFrame, out_csv: Path) -> pd.DataFrame:
    pred = pred.copy()
    pred["pred_pts4"] = pred["pts4"].fillna(pred["ppg_all"]).fillna(0.0)
    pred["pred_ppg"] = pred["ppg_all"].fillna(0.0)
    pred["pred_w5"] = pred["w5_min"].fillna(0.0)
    am, rp = parts_at_real_minutes(pred), real_parts(pred)
    pred["xpts_real_min"] = am.sum(axis=1)
    pred["real_no_pens"] = real_no_pens(pred)
    for c in POINT_PARTS:
        pred[f"am_{c}"], pred[f"rp_{c}"] = am[c], rp[c]
    models = {"Model": "xpts", "Trailing 4 GW": "pred_pts4", "Long-run PPG": "pred_ppg"}
    agg = {c: "sum" for c in ["total_points", "minutes", "xpts", "pred_pts4", "pred_ppg", "xmin", "pred_w5", "xpts_real_min", "real_no_pens"]
           + [f"am_{c}" for c in POINT_PARTS] + [f"rp_{c}" for c in POINT_PARTS]}
    agg |= {"name": "last", "team": "last", "position": "last", "min_long": "last"}
    gw = pred.groupby(["season", "GW", "pid"], as_index=False).agg(agg)
    gw.to_csv(out_csv, index=False)
    if {"p_cs", "conc90", "ga", "fixture"} <= set(pred.columns):  # team odds per match, for checking the team ratings
        (pred.dropna(subset=["ga"]).groupby(["season", "fixture", "team"], as_index=False)
         .agg(GW=("GW", "first"), p_cs=("p_cs", "first"), conc90=("conc90", "first"), ga=("ga", "first"), gf=("gf", "first"),
              opp=("opp", "first"), tf=("tf", "first") if "tf" in pred else ("GW", "first"))
         .assign(prom=lambda d: [(a, int(b // 100)) in PROMOTED_NOW for a, b in zip(d["team"], d["tf"])],
                 opp_prom=lambda d: [(a, int(b // 100)) in PROMOTED_NOW for a, b in zip(d["opp"], d["tf"])])
         .to_csv(out_csv.with_name(out_csv.stem.replace("backtest_", "teams_") + ".csv"), index=False))

    regular = gw[gw["min_long"] >= 45]
    tables = {"All player-GWs": gw, "Regulars (prior avg >=45 min)": regular}
    print("\n=== Prediction accuracy ===")
    for title, d in tables.items():
        print(f"\n{title}")
        print(pd.DataFrame({m: _score(d["total_points"], d[c]) for m, c in models.items()}).T.round(3).to_string())

    print("\n=== Regulars, by position (Model) ===")
    print(pd.DataFrame({p: _score(g["total_points"], g["xpts"]) for p, g in regular.groupby("position")}).T.round(3).to_string())

    # Picking players ahead: a season total of "points in his last 4 GWs" would be his real points a few weeks late,
    # so the fair test is each 4-gameweek stretch: each way's top players by what it predicted for those 4 GWs
    # (made before them: its figure for the first of the 4) against the real top over the same 4 GWs, averaged over the stretches.
    print("\n=== Finding the best players, each 4 GWs: top by predicted points for the next 4 GWs (core sizes: GK 15, DEF 35, MID 35, FWD 15) against the real top, average over the season ===")
    TOP4 = CORE_GROUP  # the same numbers as the core group
    gws = sorted(gw["GW"].unique())
    acc = {}
    for b in range(0, len(gws), 4):
        # every way judged only on what it said before the stretch began: its figure for the first gameweek
        # (a later one would already know the real points of the gameweeks before it inside the stretch)
        real = gw[gw["GW"].isin(gws[b:b + 4])].groupby(["pid", "position"], as_index=False)["total_points"].sum().rename(columns={"total_points": "real"})
        first = gw[gw["GW"] == gws[b]][["pid"] + list(models.values())]
        blk = real.merge(first, on="pid", how="left").fillna(0.0)
        for pos, n in TOP4.items():
            d = blk[blk["position"] == pos]
            real_top = set(d.nlargest(n, "real")["pid"])
            for m, c in models.items():
                picks = set(d.nlargest(n, c)["pid"])
                a = acc.setdefault((pos, m), [0, 0, 0.0, 0.0])
                a[0] += len(picks & real_top); a[1] += n; a[2] += d[d["pid"].isin(picks)]["real"].sum(); a[3] += d[d["pid"].isin(real_top)]["real"].sum()
    print("position | way | share of the real top found | real points of its picks / real points of the real top")
    for pos in list(TOP4) + ["All"]:
        for m in models:
            keys = [(p, m) for p in TOP4] if pos == "All" else [(pos, m)]
            t = [sum(acc[k][i] for k in keys) for i in range(4)]
            print(f"{pos} | {m} | {t[0] / t[1]:.0%} | {t[2] / t[3]:.0%}")

    core_report(pred, gw)
    try:
        team_report(pred)
    except Exception as e:  # the rest of the test still runs
        print(f"Team goals and clean sheets not tested ({e})")

    print("\n=== Decisions: mean actual points per GW ===")
    rows = {}
    for m, c in models.items():
        cap = gw.loc[gw.groupby("GW")[c].idxmax().dropna().astype(int), "total_points"].mean()
        top10 = gw.sort_values(c, ascending=False).groupby("GW").head(10)["total_points"].mean()
        rows[m] = {"Captain (top 1)": cap, "Top 10 average": top10}
    print(pd.DataFrame(rows).T.round(2).to_string())

    print("\n=== Top 100 by predicted points each GW (bias above 0 = predicted too high) ===")
    print(pd.DataFrame({m: top100_scores(gw, c) for m, c in models.items()}).T.round(3).to_string())

    print("\n=== Calibration, regulars ===")
    bins = pd.qcut(regular["xpts"], 10, duplicates="drop")
    cal = regular.groupby(bins, observed=True).agg(predicted=("xpts", "mean"), actual=("total_points", "mean"), n=("xpts", "size"))
    print(cal.round(2).to_string(index=False))
    print("\n=== Chance to score / assist: predicted vs actual (players who played; goals without penalties) ===")
    played = pred[pred["minutes"] > 0]
    played = played.assign(np_g90=(played["g90"] - (played["pen90"].fillna(0) - played["pm90"].fillna(0))).clip(lower=0))
    for title, rate, actual in [("Goals (no pens)", "np_g90", "np_goals"), ("Assists", "a90", "assists")]:
        prob = 1 - np.exp(-played[rate] * played["minutes"] / 90)
        hit = (played[actual] >= 1).astype(float)
        groups = pd.cut(prob, [0, .03, .06, .1, .15, .2, .3, .4, .5, 1], include_lowest=True)
        table = pd.DataFrame({"predicted": prob, "actual": hit}).groupby(groups, observed=True).agg(predicted=("predicted", "mean"), actual=("actual", "mean"), n=("actual", "size"))
        print(f"\n{title}")
        print(table.round(3).to_string())
    print("\n=== Minutes by weighted last-5 average: predicted vs actual, per match ===")
    groups = pd.cut(pred["w5_min"], [-1, 30, 60, 75, 85, 88, 91])
    by_recent = pred.assign(actual_60=(pred["minutes"] >= 60).astype(float)).groupby(groups, observed=True).agg(
        xmin=("xmin", "mean"), actual_min=("minutes", "mean"), p60=("p_60", "mean"), actual_60=("actual_60", "mean"), n=("xmin", "size"))
    print(by_recent.round(2).to_string())
    print("\n=== Minutes, regulars ===")
    minutes = {}
    for label, col in [("xMin", "xmin")]:
        err = regular[col] - regular["minutes"]
        minutes[label] = {"MAE": err.abs().mean(), "RMSE": float(np.sqrt((err ** 2).mean()))}
    print(pd.DataFrame(minutes).T.round(2).to_string())
    print("\n=== Cards and DEFCON: predicted vs actual ===")
    for title, rate, actual in [("Yellow", "y90", "yellow_cards"), ("Red", "r90", "red_cards"), ("Penalty miss", "pm90", "penalties_missed"), ("Own goal", "og90", "own_goals")]:
        prob = 1 - np.exp(-played[rate] * played["minutes"] / 90)
        print(f"{title}: predicted {prob.mean():.3%}, actual {(played[actual] >= 1).mean():.3%}, n={len(played)}")
    need = {"has_core", "core_pen_scored", "core_pen_missed", "pen90", "pm90"}
    known = played[played["has_core"].fillna(False).astype(bool)] if need <= set(played.columns) else played.iloc[0:0]
    if len(known):
        att = known["core_pen_scored"].fillna(0) + known["core_pen_missed"].fillna(0)
        print(f"Penalties taken per player match: predicted {(known['pen90'] * known['minutes'] / 90).mean():.4f}, actual {att.mean():.4f}, "
              f"missed predicted {(known['pm90'] * known['minutes'] / 90).mean():.4f}, actual {known['core_pen_missed'].fillna(0).mean():.4f}, n={len(known)}")
    gks = played[played["position"] == "GK"]
    share = gks["minutes"] / 90
    print(f"Saves per GK match: predicted {(gks['saves90'] * share).mean():.3f}, actual {gks['saves'].mean():.3f}, n={len(gks)}")
    prob = 1 - np.exp(-gks["ps90"] * share)
    print(f"Penalty save: predicted {prob.mean():.3%}, actual {(gks['penalties_saved'] >= 1).mean():.3%}")
    teams = pred.dropna(subset=["ga"]).groupby(["season", "fixture", "team"], as_index=False).first()
    print(f"Goals conceded per team match: predicted {teams['conc90'].mean():.3f}, actual {teams['ga'].mean():.3f}, n={len(teams)}")
    known = pred[(pred["minutes"] >= 60) & pred["defensive_contribution"].notna() & (pred["position"] != "GK")]
    if len(known):
        hit = (known["defensive_contribution"] >= known["position"].map(DEFCON_THRESHOLD)).astype(float)
        pdc = known["p_defcon_60"] if "p_defcon_60" in known else known["p_defcon"]
        groups = pd.cut(pdc, [-.01, .1, .2, .3, .4, .5, .6, .8, 1])
        table = pd.DataFrame({"predicted": pdc, "actual": hit}).groupby(groups, observed=True).agg(predicted=("predicted", "mean"), actual=("actual", "mean"), n=("actual", "size"))
        print("\nDEFCON, players with 60+ minutes")
        print(table.round(3).to_string())
    minutes_on_report(pred)
    print(f"\nMinutes MAE, regulars: {(regular['xmin'] - regular['minutes']).abs().mean():.1f}")
    print(f"Saved player-GW predictions: {out_csv}")
    return gw


# ---------------------------------------------------------------- live prediction
def _api(path: str, cache: Path, offline: bool):
    f = cache / (path.strip("/").replace("/", "_") + ".json")
    if offline or (f.exists() and time.time() - f.stat().st_mtime < 3600):
        return json.loads(f.read_text())
    data = json.loads(_get(f"{API}/{path}"))
    cache.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data))
    time.sleep(0.12)
    return data


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
RETURN_DATE = re.compile(r"(?:expected back|suspended until|until|back)\s+(\d{1,2})\s+([A-Za-z]{3})", re.I)


def return_date(news: str, news_added: str | None) -> pd.Timestamp | None:
    """The date FPL news gives for a player's return ("Expected back 22 Nov", "Suspended until 29 Nov"), or None.

    FPL leaves out the year: it is the year that puts the date nearest the day the news was written (a date a few weeks
    before it is stale news, one in January written in December is next year)."""
    m = RETURN_DATE.search(news or "")
    if not m or m.group(2).lower() not in MONTHS:
        return None
    t = pd.Timestamp(news_added) if news_added else pd.Timestamp.now()
    added = (t.tz_localize(None) if t.tzinfo is None else t.tz_convert(None)).normalize()
    best = None
    for year in (added.year - 1, added.year, added.year + 1):
        try:
            d = pd.Timestamp(year=year, month=MONTHS[m.group(2).lower()], day=int(m.group(1)))
        except ValueError:
            return None
        if best is None or abs((d - added).days) < abs((best - added).days):
            best = d
    return best


# Typical days out for an injury FPL gives no return date for, by the words in the news: the median days out of
# 1,898 injuries of Premier League squad players in 2024-25 and 2025-26 on Soccerway (archive/injuries, checked by
# tools/soccerway_days.py); the first match back counts half. The first match listed wins.
INJURY_DAYS = [(("acl", "cruciate", "achilles"), 270, "a long-term injury"), (("surgery", "operation"), 70, "surgery"),
               (("fracture", "broken"), 56, "a fracture"), (("hamstring",), 42, "a hamstring injury"), (("knee",), 24, "a knee injury"),
               (("thigh", "muscle", "muscular"), 21, "a muscle injury"), (("calf",), 21, "a calf injury"), (("ankle",), 21, "an ankle injury"),
               (("foot", "toe"), 33, "a foot injury"), (("groin", "adductor"), 16, "a groin injury"), (("hip",), 11, "a hip injury"),
               (("shoulder",), 10, "a shoulder injury"), (("back",), 14, "a back injury"), (("concussion", "head"), 10, "a head injury"),
               (("illness", " ill"), 7, "illness"), (("knock",), 7, "a knock")]
INJURY_DAYS_DEFAULT = (7, "an injury")
INJURY_WEEKS = INJURY_DAYS  # (the words are also used to tell an injury from other absences)


def injury_days(news: str) -> tuple[int, str]:
    """Typical days out for an injury, from the words in FPL's news."""
    text = f" {(news or '').lower()}"
    for words, days, label in INJURY_DAYS:
        if any(w in text for w in words):
            return days, label
    return INJURY_DAYS_DEFAULT


NPXG_PEN = PEN_XG  # Opta's xG of a penalty (0.79), for non-penalty xG
# Back from an injury, by how long he was out (days from the first match missed, or from the news, to his return):
# his share of usual minutes in the first match back, and in the matches up to 14 and 28 days after that one.
# From 484 returns of regular starters in 2024-25 and 2025-26 (real minutes against his usual before the injury,
# against the 88-90% a fit regular plays): counted in days, not matches, so an international break in between
# counts as recovery time and a busy Christmas puts more matches inside it.
RETURN_RULES = [(14, 0.77, 1.0, 1.0),    # out under 2 weeks: 77% in the first match back, then full
                (28, 0.59, 1.0, 1.0),    # 2-4 weeks: 59%, then full
                (None, 0.43, 1.0, 1.0)]  # 4 weeks or more: 43%, then full
# 30 Dec 2026, re-measured on 2025-26 and 2026-27 (regular starters, usual 60+, first match back in the matchday
# squad against his usual before the injury, red-cell rules of 30 Dec): 0.77 (158), 0.59 (97), 0.43 (125).
# Only the first match back: the later 90% / 70% stages are dropped (user's rule).
RECOVERY_DAYS = 14  # the recovery is over 14 days after his first match back: later matches count in xMin as usual
LONG_TERM_DAYS = 28  # from this long out, the slow ramp


# The return rule (RETURN_RULES): on; FPL_RETURN_RAMP=0 gives a player back from injury his usual minutes at once.
RETURN_RAMP = os.environ.get("FPL_RETURN_RAMP", "1") != "0"


def return_rule(days_out: float | None) -> tuple[float, float, float]:
    """(first match, to day 14, to day 28) shares of usual minutes after an injury absence of days_out days."""
    if not RETURN_RAMP:
        return 1.0, 1.0, 1.0
    d = 0 if days_out is None else days_out
    for upto, first, d14, d28 in RETURN_RULES:
        if upto is None or d < upto:
            return first, d14, d28
    return 1.0, 1.0, 1.0


def return_window(days_out: float | None) -> int:
    """Days after the first match back that still count as recovery (0: the first match only), at most RECOVERY_DAYS."""
    first, d14, d28 = return_rule(days_out)
    return min(RECOVERY_DAYS, 28 if d28 < 1 else 14 if d14 < 1 else 0)


def return_share(days_out: float | None, since: float, first_match: bool) -> float:
    """His share of usual minutes in a match `since` days after his first match back (first_match: it is that one)."""
    first, d14, d28 = return_rule(days_out)
    if first_match:
        return first
    return d14 if since <= 14 else d28 if since <= 28 else 1.0


def ramp_after(out: list[float], days_out: float | None, kicks: list[pd.Timestamp]) -> list[float]:
    """The shares once he is back: from the first fixture with a share above 0, the return rule by days."""
    i = next((j for j, v in enumerate(out) if v > 0), None)
    if i is None:
        return out
    t0 = kicks[i]
    return [v if j < i else min(v, 1.0) * return_share(days_out, (kicks[j] - t0).days, j == i) for j, v in enumerate(out)]


def rule_text(days_out: float | None) -> str:
    first, d14, d28 = return_rule(days_out)
    parts = [f"{round(first * 100)}% of his minutes in the first match back"]
    if d14 < 1:
        parts.append(f"{round(d14 * 100)}% for 14 days")
    if d28 < 1:
        parts.append(f"{round(d28 * 100)}% to day 28")
    return ", ".join(parts) + ", then full"


# Doubtful flags: the share of his usual minutes he really plays, learnt on the owned 1%+ group (2026-27, GW2-16 replays:
# 75% -> 0.59 of usual, 50% -> 0.26; 25% from both seasons -> 0.08) instead of FPL's chance taken at face value.
# 30 Dec 2026. FPL_FLAG_FACTORS=0 goes back to the chance itself.
FLAG_FACTORS = {75: 0.59, 50: 0.26, 25: 0.08}
FLAG_FACTORS_ON = os.environ.get("FPL_FLAG_FACTORS", "1") != "0"


def flag_factor(chance: float) -> float:
    """Share of his usual minutes for a doubtful flag with this chance."""
    c = int(round(chance))
    if FLAG_FACTORS_ON and c in FLAG_FACTORS:
        return FLAG_FACTORS[c]
    return c / 100


def minute_plan(status: str | None, news: str, news_added: str | None, chance: float | None,
                fixtures: list[tuple[int, pd.Timestamp]], first: int, red_last: bool, news_gw: int | None = None) -> tuple[list[float], bool, str, int | None]:
    """How much of his usual minutes a player is expected to play in each upcoming fixture (gameweek, kickoff in UK time).

    Returns the share per fixture, whether his minutes should come from the matches before his current absence,
    a short note, and the gameweek he is back.
    - A return date in the news (injury or ban): 0 before it, then his usual minutes from the 6-5-4-3-2-1 formula on
      the matches before the absence.
    - Injured with no return date: out for the typical days for that injury (see INJURY_DAYS), counted from the date
      of the news, at least the next gameweek.
    - Not available for another reason (left the club, on loan) with no return date: 0 in every gameweek.
    - Suspended with no date, or a red card in his last match before FPL has flagged it: out for one match.
    - Doubtful (25/50/75%): xMin times the factor learnt for that flag (FLAG_FACTORS) in the next gameweek, full after that.
    - Back from an injury (with or without a date): the return rule by days out (RETURN_RULES): 80%, 55% or 40% in
      the first match back, then 90% / 70% and 85% for up to 28 days, by how long he was out.
    """
    status = status or "a"
    n = len(fixtures)
    back = lambda i: (fixtures[i][0] if i < n else None)
    if status == "u":
        return [0.0] * n, False, "Unavailable", None
    when = return_date(news, news_added) if status != "a" else None
    if when is not None:
        out = [0.0 if k.normalize() < when else 1.0 for _, k in fixtures]
        span = None
        if news_added:
            t0 = pd.Timestamp(news_added)
            span = (when - (t0.tz_convert(None) if t0.tzinfo else t0).normalize()).days
        injured = status != "s"  # a ban needs no ramp
        if injured:
            out = ramp_after(out, span, [k for _, k in fixtures])
        i = next((j for j, v in enumerate(out) if v > 0), n)
        note = f"Back GW{back(i)} ({when:%d %b})" if i < n else f"Out until {when:%d %b}, after these gameweeks"
        if injured and i < n:
            note += f": {span if span is not None else '?'} days out, {rule_text(span)}"
        return out, True, note, back(i)
    is_injury = status == "i" or (status == "n" and any(w in f" {(news or '').lower()}" for ws, _, _ in INJURY_WEEKS for w in ws))
    if is_injury:
        days, label = injury_days(news)
        start = pd.Timestamp(news_added) if news_added else pd.Timestamp.now(tz="UTC")
        start = start.tz_localize("UTC") if start.tzinfo is None else start
        due = start + pd.Timedelta(days=days)
        # out until the date (FPL has him at 0% for the next gameweek in any case), half his minutes the first match back
        out = []
        for gw, k in fixtures:
            kick = k.tz_localize("Europe/London") if k.tzinfo is None else k
            out.append(0.0 if gw == first or kick < due else 1.0)
        out = ramp_after(out, days, [k for _, k in fixtures])
        i = next((j for j, v in enumerate(out) if v > 0), n)
        local = due.tz_convert("Europe/London")
        back_txt = f"back around {local:%d %b}, GW{back(i)}" if i < n else f"back around {local:%d %b}, after these gameweeks"
        if i < n:
            back_txt += f", then {rule_text(days)}"
        # no return gameweek is passed on: the injury log and the site only show return dates FPL gave
        return out, True, f"No return date: about {days} days out for {label} from the news on {start.tz_convert('Europe/London'):%d %b}, {back_txt} (estimate)", None
    if status in ("i", "n"):
        return [0.0] * n, False, "Unavailable, no return date: 0", None
    if status == "s" or red_last:
        out = [0.0 if j == 0 else 1.0 for j in range(n)]
        why = "Suspended, no date given" if status == "s" else "Red card in his last match"
        return out, True, f"{why}: out 1 match, back GW{back(1)}" if n > 1 else f"{why}: out 1 match", back(1)
    if status == "d":
        c = 1.0 if chance is None else flag_factor(chance)
        out = [c if gw == first else 1.0 for gw, _ in fixtures]  # FPL's chance is for the next gameweek
        return out, False, f"Doubtful {round(c * 100)}% for GW{first}", None
    return [1.0] * n, False, "", None


def outside_matches(cache: Path, offline: bool) -> dict:
    """Matches outside the league this season, per club and FotMob player name: [(kick-off, minutes, what)], from
    cup and European matches (CUP_MINUTES with FotMob's fixtures) and national-team matches (INTL_MINUTES)."""
    out: dict = {}
    try:
        fx = club_fixtures(cache, offline)
        mf = cache / "fotmob" / "members.json"
        members = json.loads(mf.read_text()) if mf.exists() else {}
        store = json.loads(CUP_MINUTES.read_text(encoding="utf-8")) if CUP_MINUTES.exists() else {}
        for t in fx["teams"]:
            squad = {_name_key(m[0]) for m in members.get(t["short"], [])}
            for m in t["matches"]:
                rec = store.get(str(m.get("mid"))) if m["comp"] in CUP_CODES and m.get("score") is not None else None
                if not rec or not rec.get("teams"):
                    continue
                side = max(rec["teams"].values(), key=lambda names: sum(_name_key(n) in squad for n in names))
                for n, mins in side.items():
                    out.setdefault(t["short"], {}).setdefault(n, []).append((m.get("t") or "", int(mins), f"{m['comp']} v {m['opp']}"))
    except Exception as e:
        print(f"Cup minutes for flags not read ({e})")
    try:
        intl = json.loads(INTL_MINUTES.read_text(encoding="utf-8")) if INTL_MINUTES.exists() else {}
        for rec in intl.values():
            for t, opp, mins, comp, nat in (rec.get("matches") or {}).values():
                out.setdefault(rec.get("club"), {}).setdefault(rec["name"], []).append((t, int(mins), f"{nat} v {opp}"))
    except Exception as e:
        print(f"International minutes for flags not read ({e})")
    return out


FIT_AFTER_FLAG_MIN = 90  # a full match outside the league after FPL's injury flag: taken as fit


LOG_STARTED_GW = 9  # the injury log saw FPL's news from GW10 on; earlier absences were filled in afterwards


NEWS_SNAPSHOTS = Path("archive/2026-27/fpl_news_deadlines.json.gz")  # FPL's flags just before each deadline (FPL-Elo-Insights' snapshots, tools/elo_news.py)
NEWS_SNAPSHOT_TO_GW = int(os.environ.get("FPL_NEWS_SNAPSHOT_TO_GW", "10"))  # used up to here: the injury log saw FPL's news live from 11 Nov (GW11) on


def snapshot_status(gw: int) -> dict | None:
    """Every flagged player's FPL status, news and chance as they stood just before GW gw's deadline (the latest
    FPL-Elo-Insights snapshot before it), or None where there is none."""
    if gw > NEWS_SNAPSHOT_TO_GW or not NEWS_SNAPSHOTS.exists():
        return None
    snap = json.loads(gzip.open(NEWS_SNAPSHOTS, "rt", encoding="utf-8").read()).get(str(gw))
    if not snap:
        return None
    return {pid: {"status": p["status"], "news": p["news"], "news_added": p["news_added"], "chance_of_playing_next_round": p["chance"]}
            for pid, p in snap["players"].items() if p["status"] != "a"}


def replay_status(gw: int, deadline: str | None) -> dict:
    """Each player's FPL flag just before GW gw's deadline, from the injury log (every FPL news change it saw, with
    its time). An absence the log rebuilt from missed matches, with no news seen by then, counts as injured with no
    date. Players with no open entry are fit."""
    if not INJURY_LOG.exists():
        return {}
    code = {"Injury": "i", "Illness": "i", "Doubtful": "d", "Suspended": "s", "Unavailable": "u"}
    snap = snapshot_status(gw)
    out = dict(snap or {})
    for e in ([] if snap is not None else json.loads(INJURY_LOG.read_text(encoding="utf-8"))):
        if e.get("season") != CURRENT_SEASON or e.get("manual"):
            continue
        seen = [u for u in e.get("updates") or [] if deadline and u.get("at") and u["at"] <= deadline[:16] + "Z"]
        returned = e.get("returnedGw")
        open_then = (e.get("startGw") or 99) <= gw and (returned is None or returned > gw)
        if seen:
            u = seen[-1]
            if e.get("closedAt") and e["closedAt"] <= (deadline or "")[:16] + "Z":
                continue
            out[e["pid"]] = {"status": code.get(u.get("type"), "i"), "news": u.get("news") or "", "news_added": u["at"].replace("Z", ":00Z"),
                             "chance_of_playing_next_round": u.get("chance")}
        elif open_then and ((e.get("startGw") or 99) < gw or (gw <= LOG_STARTED_GW and e.get("startFrom") in ("history", "matches"))):
            # before the log started (GW1-9), absences rebuilt afterwards (Sofascore and FotMob match lists, or zero-minute
            # runs) have no FPL news kept: counted as known before the deadline from their first match
            st = code.get(e.get("type"), "i")
            out[e["pid"]] = {"status": st, "news": "", "news_added": None, "chance_of_playing_next_round": 50 if st == "d" else 0}
    # absences the admin set by hand (e.g. dropped for discipline), for the gameweeks they cover
    if ADMIN_INJURIES.exists():
        for e in json.loads(ADMIN_INJURIES.read_text(encoding="utf-8")).get("manual", []):
            try:
                start, end = int(e["startGw"]), (int(e["endGw"]) if e.get("endGw") is not None else 99)
            except (KeyError, TypeError, ValueError):
                continue
            if start <= gw <= end and e.get("pid") not in out:
                out[e["pid"]] = {"status": code.get(e.get("type"), "u"), "news": str(e.get("type") or ""), "news_added": None, "chance_of_playing_next_round": 0}
    return out


def live_frames(cache: Path, offline: bool, horizon: int) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    boot = _api("bootstrap-static/", cache, offline)
    fixtures = _api("fixtures/", cache, offline)
    teams = {t["id"]: t["name"] for t in boot["teams"]}
    short = {t["id"]: t.get("short_name", t["name"]) for t in boot["teams"]}
    pos = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
    fix = {f["id"]: f for f in fixtures}
    deadlines = {e["id"]: e.get("deadline_time") for e in boot["events"]}  # stands in for a kickoff not yet scheduled
    upcoming = [e["id"] for e in boot["events"] if e.get("is_next")] or [e["id"] for e in boot["events"] if not e.get("finished")]
    if REPLAY_GW:
        upcoming = [REPLAY_GW]
    if not upcoming:
        raise SystemExit("No upcoming gameweek.")
    first = upcoming[0]
    replay_flags = replay_status(first, deadlines.get(first)) if REPLAY_GW else {}
    gws = set(range(first, first + horizon))
    hist, fut = [], []

    def news_gw(added: str | None) -> int:
        """The gameweek being played when the news was written: the last one whose deadline had passed."""
        past = [g for g, d in deadlines.items() if d and added and d <= added]
        return max(past) if past else first

    outside = outside_matches(cache, offline)
    # the gameweeks each player was out this season (the injury log): a run of 0 minutes is an absence only inside these
    # (Mings unused on the bench GW9-14 was fit, so his return from GW15 is not a return from injury)
    away_gws = {}
    try:
        for e in json.loads(Path("injury_log.json").read_text(encoding="utf-8")):
            if e.get("season") == CURRENT_SEASON and e.get("startGw"):
                away_gws.setdefault(e["pid"], set()).update(range(int(e["startGw"]), int(e.get("returnedGw") or 99)))
    except (OSError, ValueError):
        away_gws = None
    cleared = []
    for p in boot["elements"]:
        if pos.get(p["element_type"]) is None:
            continue
        name = f'{p.get("first_name", "")} {p.get("second_name", "")}'.strip() or p["web_name"]
        if REPLAY_GW:  # FPL's flag as it stood before that deadline, from the injury log's record of FPL's news
            p = dict(p, **replay_flags.get(f'c{p["code"]}', {"status": "a", "news": "", "news_added": None, "chance_of_playing_next_round": None}))
        # Flagged injured or doubtful, but has played a full match for his country or in a cup since: fit.
        if p.get("status") in ("i", "d") and p.get("news_added") and not REPLAY_GW:
            seen = _fm_find({"name": p["web_name"], "fullName": name}, outside.get(short[p["team"]], {})) or []
            full = sorted(x for x in seen if x[0] > p["news_added"] and x[1] >= FIT_AFTER_FLAG_MIN)
            if full:
                t90, _, what = full[-1]
                p = dict(p, status="a", chance_of_playing_next_round=None,
                         news=f"Played {FIT_AFTER_FLAG_MIN} minutes ({what}, {t90[:10]}) after FPL's flag: taken as fit. FPL: {p.get('news', '')}")
                cleared.append(p["web_name"])
        base = {"name": name, "position": pos[p["element_type"]], "element": p["id"], "code": p["code"], "season": CURRENT_SEASON,
                **{new: p.get(old) for old, new in SET_PIECE_COLS.items()}}
        played = []
        for row in _api(f"element-summary/{p['id']}/", cache, offline)["history"]:
            f = fix.get(row["fixture"])
            # Use every match that has been played: FPL marks a whole gameweek finished only some time later.
            if f is None or not (f.get("finished") or f.get("finished_provisional")):
                continue
            if REPLAY_GW and (f.get("event") or 99) >= REPLAY_GW:
                continue  # not played yet at that deadline
            played.append(row)
            hist.append(row | base | {"GW": row["round"], "team": teams[f["team_h"] if row["was_home"] else f["team_a"]], "opponent_team": row["opponent_team"], "future": False})
        last = max(played, key=lambda r: r.get("kickoff_time") or "", default=None)
        red_last = bool(last and float(last.get("red_cards") or 0) > 0)
        # Doubtful: the match he got hurt in (the last one before FPL flagged him) is left out of xMin, and so are
        # matches since then that he missed; matches he played while flagged count.
        flag_cut = None
        if p.get("status") == "d" and p.get("news_added"):
            before = [r["kickoff_time"] for r in played if r.get("kickoff_time") and r["kickoff_time"] <= p["news_added"]]
            flag_cut = max(before) if before else None
        mine = []
        for f in sorted((f for f in fixtures if f.get("event") in gws and (REPLAY_GW or not f.get("finished")) and p["team"] in (f["team_h"], f["team_a"])),
                        key=lambda f: (f["event"], f.get("kickoff_time") or "")):
            kick = pd.Timestamp(f.get("kickoff_time") or deadlines[f["event"]]).tz_convert("Europe/London").tz_localize(None)
            mine.append((f, kick))
        share, from_return, note, back_gw = minute_plan(p.get("status"), p.get("news", ""), p.get("news_added"), p.get("chance_of_playing_next_round"),
                                                       [(f["event"], k) for f, k in mine], first, red_last, news_gw(p.get("news_added")))
        # Already back (no flag now) from an injury absence: the rest of the return rule, by days since his first match
        # back. The absence is the run of league matches he missed (0 minutes) right before his matches since.
        if (p.get("status") or "a") == "a" and played and mine:
            seq = sorted(played, key=lambda r: r.get("kickoff_time") or "")
            since = 0
            while since < len(seq) and float(seq[-1 - since].get("minutes") or 0) > 0:
                since += 1
            j = len(seq) - since
            zeros = 0
            out_gws = None if away_gws is None else away_gws.get(f'c{p["code"]}', set())
            while j - 1 - zeros >= 0 and float(seq[j - 1 - zeros].get("minutes") or 0) == 0 and (out_gws is None or seq[j - 1 - zeros].get("round") in out_gws):
                zeros += 1
            if since and zeros and j < len(seq):
                t0 = pd.Timestamp(seq[j]["kickoff_time"]).tz_convert("Europe/London").tz_localize(None)
                gap = (t0 - pd.Timestamp(seq[j - zeros]["kickoff_time"]).tz_convert("Europe/London").tz_localize(None)).days
                before = [float(r.get("minutes") or 0) for r in seq[max(0, j - zeros - len(MINUTE_WEIGHTS)):j - zeros]]
                window = return_window(gap)
                w = MINUTE_WEIGHTS[:len(before)]
                usual_before = float(np.dot(before[::-1], w) / w.sum()) if before else 0.0
                done = any(float(r.get("minutes") or 0) >= usual_before for r in seq[j:])  # back to his usual minutes already
                if window and before and not done and np.mean(before) >= 45 and (mine[0][1] - t0).days <= window:  # a regular, still recovering
                    share = [v * return_share(gap, (k - t0).days, False) for v, (_, k) in zip(share, mine)]
                    from_return = True
                    note = f"Back from {gap} days out ({t0:%d %b}): {rule_text(gap)}" + (f"; {note}" if note else "")
        for (f, _), avail in zip(mine, share):
            home = f["team_h"] == p["team"]
            team_id = p["team"]
            fut.append(base | {"GW": f["event"], "fixture": f["id"], "team": teams[team_id], "opponent_team": f["team_a"] if home else f["team_h"],
                                "was_home": home, "kickoff_time": f.get("kickoff_time"), "value": p["now_cost"], "minutes": np.nan, "future": True,
                                "avail": avail, "from_return": from_return, "min_note": note, "return_gw": back_gw, "flag_cut": flag_cut,
                                "news_added": p.get("news_added"), "chance": p.get("chance_of_playing_next_round"), "news_gw": news_gw(p.get("news_added")),
                                "team_short": short[team_id], "opp_short": short[f["team_a"] if home else f["team_h"]], "web_name": p["web_name"], "status": p.get("status"), "news": p.get("news", ""),
                                "pen_text": p.get("penalties_text") or "", "fk_text": p.get("direct_freekicks_text") or "", "corner_text": p.get("corners_and_indirect_freekicks_text") or ""})
    if cleared:
        print(f"Flagged but played {FIT_AFTER_FLAG_MIN} minutes outside the league since, taken as fit: {', '.join(cleared)}")
    return pd.DataFrame(hist), pd.DataFrame(fut), first


ROLL_MIN = os.environ.get("FPL_ROLL_MIN", "1") != "0"  # later gameweeks built up one at a time (30 Dec 2026); 0 = the same usual minutes for every gameweek


def rolling_minutes(target: pd.DataFrame, first: int) -> pd.DataFrame:
    """Later gameweeks built up one at a time (user's rule, 30 Dec 2026): each gameweek's predicted minutes (his usual
    minutes x his availability then) join his matches as if played, and the next gameweek's usual minutes are worked
    out again with MINUTE_WEIGHTS (a 0 = out of the squad, not counted). For the Planner; the next gameweek is as
    before. With weights falling by a ratio r per match back, adding a match x to a weighted average U of total weight
    T gives (w0 x + r T U) / (w0 + r T) (the 12-match cut-off left aside)."""
    if not ROLL_MIN or "w5_min" not in target:
        return target
    t = target.copy()
    for c in ("w5_min", "ret_min"):
        if c in t:
            t[c] = t[c].astype(float)
    w0 = float(MINUTE_WEIGHTS[0])
    r = float(MINUTE_WEIGHTS[1] / MINUTE_WEIGHTS[0]) if len(MINUTE_WEIGHTS) > 1 else 0.0
    T = float(MINUTE_WEIGHTS.sum())
    base = pd.Series(usual_minutes(t)["min"], index=t.index)
    av = t["avail"].fillna(1.0)
    sel = t[t["GW"] >= first].sort_values(["pid", "kickoff_time", "GW"])
    changed = 0
    for pid, g in sel.groupby("pid", sort=False):
        u = base.loc[g.index[0]]
        if pd.isna(u):
            continue
        for k, i in enumerate(g.index):
            if k:
                t.at[i, "w5_min"] = u
                if "ret_min" in t:
                    t.at[i, "ret_min"] = u
                changed += 1
            x = float(np.clip(u * av.loc[i], 0, 90))
            if x >= 0.5:
                u = (w0 * x + r * T * u) / (w0 + r * T)
    print(f"Rolling minutes: {changed} later-gameweek rows built up from the ones before")
    return t


# xMin = the formula's xMin and xMin 2 (the position model, tools/xmin2 -> xmin_final.json) mixed (user's choice, 31 Dec
# 2026; GW7-17 owned 1%+: xPoints RMSE 2.9443 formula alone, 2.9618 xMin 2 alone, 2.9416 half and half). The file is
# made after each site build, so a build uses the one made by the run before; only a file made for this first
# gameweek is used. Admin minutes are kept as set. FPL_XMIN2_W=0: the formula alone.
# 31 Dec 2026 later (user): off for now, too many errors in xMin 2; the site uses xMin 0 (the formula) only. xMin 2 still runs
# for the Minute model test page.
XMIN2_W = float(os.environ.get("FPL_XMIN2_W", "0"))
XMIN2_GWS = int(os.environ.get("FPL_XMIN2_GWS", "99"))  # coming gameweeks it is mixed into (31 Dec 2026: all in the file; was the next one only)


def blend_xmin2(target: pd.DataFrame, first: int) -> pd.DataFrame:
    usual0 = pd.Series(usual_minutes(target)["min"], index=target.index).astype(float)
    target = target.assign(xmin0=(usual0 * target["avail"].fillna(1.0).astype(float)).clip(0, 90))  # the formula alone, built up
    if XMIN2_W <= 0 or not XMIN_FINAL_FILE.exists():
        return target
    try:
        d = json.loads(XMIN_FINAL_FILE.read_text())
        per = {int(g): {str(k): float(v) for k, v in pl.items()} for g, pl in d["gws"].items()}
    except Exception as e:
        print(f"xMin 2 not read ({e})")
        return target
    if int(d.get("upto") or min(per)) != int(first):
        print(f"xMin 2 is for GW{d.get('upto') or min(per)}, not GW{first}: the formula alone this time")
        return target
    # every coming gameweek in the file, each with that gameweek's xMin 2 (a gameweek missing there keeps the formula)
    per = {g_: v for g_, v in per.items() if g_ < first + XMIN2_GWS}
    t = target.copy()
    usual = pd.Series(usual_minutes(t)["min"], index=t.index).astype(float)
    av = t["avail"].fillna(1.0).astype(float)
    x0 = (usual * av).clip(0, 90)
    gw = t["GW"].astype(int)
    x2 = pd.Series([per.get(g_, {}).get(str(q)) if g_ in per else None for g_, q in zip(gw, t["pid"])], index=t.index, dtype=float)
    ok = x2.notna() & (usual > 0) & (gw >= first)
    if "admin_min" in t:
        ok &= t["admin_min"].isna()
    mix = (1 - XMIN2_W) * x0 + XMIN2_W * x2
    t["xmin2"] = x2
    t.loc[ok, "avail"] = (mix[ok] / usual[ok]).clip(0, 90 / usual[ok].clip(lower=1))
    print(f"xMin 2 mixed in ({XMIN2_W:g}): {int(ok.sum())} rows GW{min(per)}-{max(per)}, average xMin {x0[ok].mean():.1f} -> {mix[ok].mean():.1f}")
    return t


def goalkeeper_cover(target: pd.DataFrame) -> pd.DataFrame:
    """Only one goalkeeper plays. When a team's first-choice goalkeeper is out or flagged and expected back (60+
    usual minutes when fit), the stand-in's share of a match is cut by the starter's: 0 once the starter is fully
    back, a quarter where the starter is 75% to play, half where he is expected to play half."""
    t = target.copy()
    if "position" not in t or "from_return" not in t:
        return t
    usual = pd.Series(usual_minutes(t)["min"], index=t.index)
    gk = t["position"] == "GK"
    cut = 0
    for team, g in t[gk].groupby("team"):
        # the first choice: out or flagged now (absent, doubtful, back from an absence), 60+ usual minutes when fit
        away = g["from_return"].fillna(False).astype(bool) | g["status"].fillna("a").isin(["d", "i", "s", "n"])
        starters = g.loc[away & (usual[g.index] >= 60), "pid"].unique()
        for sp in starters:
            share = g[g["pid"] == sp].set_index("fixture")["avail"].fillna(0.0)
            share = share[~share.index.duplicated()]
            if not (share > 0).any():
                continue
            back_gw = int(g.loc[(g["pid"] == sp) & (g["avail"].fillna(0) > 0), "GW"].min())
            sp_name = str(g.loc[g["pid"] == sp, "web_name"].iloc[0]) if "web_name" in g else str(sp)
            for op in g.loc[g["pid"] != sp, "pid"].unique():
                rows = t.index[(t["pid"] == op) & gk]
                s_ = t.loc[rows, "fixture"].map(share)
                factor = (1 - s_.fillna(0.0)).clip(0.0, 1.0)
                t.loc[rows, "avail"] = t.loc[rows, "avail"].fillna(1.0) * factor
                if (factor < 1).any():
                    cut += 1
                    old = t.loc[rows, "min_note"].fillna("") if "min_note" in t else pd.Series("", index=rows)
                    note = f"{sp_name} expected back GW{back_gw}: his minutes go to him from then"
                    t.loc[rows, "min_note"] = np.where(old != "", old + "; " + note, note)
    if cut:
        print(f"Stand-in goalkeepers cut for a returning first choice: {cut}")
    return t


def doubtful_minutes(target: pd.DataFrame, df: pd.DataFrame) -> pd.DataFrame:
    """For a player flagged doubtful, xMin leaves out the match he got hurt in (see flag_cut; not if he still played
    the full 90) and the matches since in which he did not play. A match he played while flagged (a 25% flag but he still started) counts as usual."""
    if "flag_cut" not in target or RED_SIMPLE:
        return target
    target = target.copy()
    obs = df[~df["future"] & df["minutes"].notna()]
    for pid, cut in target.loc[target["flag_cut"].notna(), ["pid", "flag_cut"]].drop_duplicates("pid").itertuples(index=False):
        g = obs[obs["pid"] == pid]
        # the match he got hurt in is left out only if the Premier League match centre shows him taken off injured (or, for a gameweek FotMob
        # does not cover, if he did not play the full 90)
        cov = g["fm_cov"].fillna(False).astype(bool) if "fm_cov" in g else pd.Series(False, index=g.index)
        hurt = g["inj_hurt"].fillna(False).astype(bool) if "inj_hurt" in g else pd.Series(False, index=g.index)
        knock = (g["kickoff_time"] == pd.Timestamp(cut)) & (hurt | (~cov & (g["minutes"].fillna(0) < 90)))
        after = g["kickoff_time"] > pd.Timestamp(cut)
        g = g[~knock & ~(after & (g["minutes"].fillna(0) == 0))].sort_values(["kickoff_time", "fixture"])
        if g.empty:
            continue
        n = len(g) + 1  # one extra row with no match gives the figures after all of them
        mins = np.append(g["minutes"].to_numpy(float), 0.0)
        reds = np.append(g["red_cards"].fillna(0).to_numpy(float), 0.0)
        bans = np.append(skipped(g).astype(float).to_numpy(), 0.0)
        out = ai_minutes(np.array([pid] * n), mins, np.append(np.ones(n - 1), 0.0), reds, bans)
        rows = target["pid"] == pid
        target.loc[rows, "w5_min"], target.loc[rows, "w5_p1"], target.loc[rows, "w5_p60"] = out[0][-1], out[1][-1], out[2][-1]
        target.loc[rows, "w5_m60"], target.loc[rows, "w5_m1"] = out[7][-1], out[9][-1]
        target.loc[rows, "w5_pf"], target.loc[rows, "w5_m6089"] = out[10][-1], out[11][-1]
        target.loc[rows, "recent_mins"] = out[6][-1] + " (without the knock match)"
    return target


PEN_GRID = np.arange(90) + 0.5  # minutes of a match, for who is on the pitch when a penalty is given
PEN_PATTERN_MATCHES, PEN_PATTERN_MIN = 5, 3  # the club's last 5 matches with all its listed takers fit (at least 3)


def pitch_profile(frame: pd.DataFrame) -> pd.DataFrame:
    """Per row: the chance he starts (Start), his minutes when he starts and when he does not, and the chance he is
    there at all (his expected minutes over his usual ones), so that they add up to his expected minutes."""
    u = usual_minutes(frame)
    usual = np.nan_to_num(u["min"])
    av = frame["avail"].fillna(1).to_numpy(float)
    av = av * np.where(np.clip(usual * av, 0, 90) >= NAILED_MIN, 1 - NAILED_CUT, 1.0)  # as in predict: the unforeseen-absence cut
    xmin = np.clip(usual * av, 0, 90)
    st = np.where(np.isnan(u["st"]), np.nan_to_num(u["p60"]), u["st"])
    ms = np.where(np.isnan(u["ms"]), np.clip(usual / np.maximum(st, 1e-6), 0, 90), u["ms"])
    mb = np.where(np.isnan(u["mb"]), 0.0, u["mb"])
    base = st * ms + (1 - st) * mb
    k = np.where(base > 0, usual / np.maximum(base, 1e-9), 0.0)  # the 5-match averages to his usual minutes
    there = np.where(usual > 0, np.clip(xmin / np.maximum(usual, 1e-9), 0, 1), 0.0)
    last = np.where(np.isnan(u["last"]), np.round(st), u["last"])  # did he start his last match (counted as in Usual)
    return pd.DataFrame({"start": st, "last": last, "ms": np.clip(ms * k, 0, 90), "mb": np.clip(mb * k, 0, 90), "there": there,
                         "p_start": st * there}, index=frame.index)


def start_patterns(hist: pd.DataFrame | None, team, pids: list) -> list[tuple[float, tuple]]:
    """Which of these players started together in the club's last matches with all of them fit, newest weighted
    5-4-3-2-1: [(weight, started flags)]. Empty when fewer than PEN_PATTERN_MIN such matches."""
    if hist is None or len(pids) < 2:
        return []
    h = hist[(hist["team"] == team) & hist["pid"].isin(pids)]
    out = []
    for _, g in sorted(h.groupby(["season", "fixture"]), key=lambda kv: -pd.Timestamp(kv[1]["kickoff_time"].iloc[0]).value):
        if g["pid"].nunique() < len(pids) or g["skip"].any():
            continue
        st = g.groupby("pid")["started"].max()
        out.append(tuple(float(st.get(x, 0)) for x in pids))
        if len(out) == PEN_PATTERN_MATCHES:
            break
    if len(out) < PEN_PATTERN_MIN:
        return []
    w = MINUTE_WEIGHTS[:len(out)]
    return [(float(wi / w.sum()), f) for wi, f in zip(w, out)]


def start_cases(starts: list[float], patterns: list) -> list[tuple[float, tuple]]:
    """Every case of who starts among these players with its chance. Each player starts as often as his own Start
    says; the club's recent start patterns only decide who starts together (fitted to those chances, iterative
    proportional fitting, with a little of the independent cases mixed in so no case is ruled out)."""
    k = len(starts)
    cells = [tuple(float(b >> i & 1) for i in range(k)) for b in range(2 ** k)]
    indep = np.array([float(np.prod([s if f else 1 - s for s, f in zip(starts, c)])) for c in cells])
    if not patterns:
        return [(w, c) for w, c in zip(indep, cells) if w > 0]
    seen = np.zeros(len(cells))
    for w, fl in patterns:
        seen[cells.index(tuple(float(f) for f in fl))] += w
    p = 0.9 * seen / max(seen.sum(), 1e-12) + 0.1 * indep + 1e-9
    p /= p.sum()
    for _ in range(60):
        for i, s in enumerate(starts):
            on = np.array([c[i] == 1 for c in cells])
            m = p[on].sum()
            if 0 < m < 1:
                p[on] *= s / m
                p[~on] *= (1 - s) / (1 - m)
            p /= p.sum()
    return [(float(w), c) for w, c in zip(p, cells) if w > 1e-9]


def pen_time_shares(listed: list[dict], fks: list[dict], patterns: list) -> tuple[dict, dict]:
    """Share of the team's penalties each player takes while on the pitch, minute by minute: in every case of who
    starts (the club's recent start patterns, else each player's Start on its own) and who is there at all, the
    first listed taker on the pitch takes them; when none is on, the free kick and corner takers on the pitch share
    them. A starter is on from the start for his starting minutes, a substitute at the end for his. Returns
    (share while on the pitch, share if he played the whole match) by id."""
    k = len(listed)
    on_s = [(PEN_GRID < x["ms"]).astype(float) for x in listed]
    on_b = [(PEN_GRID >= 90 - x["mb"]).astype(float) for x in listed]
    cases = start_cases([x["start"] for x in listed], patterns)
    took, on_t, free = np.zeros(k), np.zeros(k), np.zeros(k)
    uncovered = np.zeros(90)
    for w, fl in cases:
        for there in range(2 ** k):
            wt = w * float(np.prod([x["there"] if there >> i & 1 else 1 - x["there"] for i, x in enumerate(listed)]))
            if wt <= 0:
                continue
            covered = np.zeros(90)
            for i in range(k):
                on = (on_s[i] if fl[i] else on_b[i]) if there >> i & 1 else np.zeros(90)
                free[i] += wt * float((1 - covered).mean())
                take = on * (1 - covered)
                took[i] += wt * float(take.mean())
                on_t[i] += wt * float(on.mean())
                covered = np.maximum(covered, on)
            uncovered += wt * (1 - covered)
    share, whole = {}, {}
    for i, x in enumerate(listed):
        whole[x["id"]] = PEN_TAKE_ON_PITCH * free[i]
        share[x["id"]] = PEN_TAKE_ON_PITCH * (took[i] / on_t[i] if on_t[i] > 1e-9 else free[i])
    if fks:
        # penalties while no listed taker is on go to the free kick and corner takers, split by their expected
        # minutes (the same extra share for each while he is on the pitch; starting or not does not matter here)
        left = float(uncovered.mean())
        mins = sum(x["m"] for x in fks)
        for x in fks:
            if x["m"] > 0 and mins > 0:
                share[x["id"]] = min(1.0, share.get(x["id"], 0) + left / mins)
    return share, whole


def penalty_shares(target: pd.DataFrame, hist: pd.DataFrame | None = None, fixed_order: bool = False) -> np.ndarray:
    """Share of his team's penalties a player takes while on the pitch, per future match, minute by minute (see
    pen_time_shares): each listed taker with a Start above 50% is on from the kick-off for his usual minutes, one
    below comes on for them at the end; the first listed taker on the pitch takes the penalty, and penalties while
    none of them is on go to the free kick and corner takers, split by their expected minutes. So two takers who both
    started leave the next one only the end of the match, after they have gone off.

    hist: not used any more (start patterns), kept for the callers."""
    out = np.zeros(len(target))
    prof = pitch_profile(target)
    order = pd.to_numeric(target["pen_order"], errors="coerce")
    if fixed_order:  # the site: one order per player, from his first coming match (the order it shows)
        by_gw = target.sort_values(["GW", "fixture"])
        order = pd.to_numeric(by_gw.groupby("pid")["pen_order"].transform(lambda x: x.iloc[0]), errors="coerce").reindex(target.index)
    listed_col = lambda c: pd.to_numeric(target[c], errors="coerce").notna().to_numpy() if c in target else np.zeros(len(target), bool)
    fk_any = listed_col("fk_order") | listed_col("corner_order")
    frame = pd.DataFrame({"fixture": target["fixture"].to_numpy(), "team": target["team"].to_numpy(), "pid": target["pid"].to_numpy(),
                          "order": order.to_numpy(), "fk": fk_any, "pos": np.arange(len(target))})
    for c in ("start", "ms", "mb", "there"):
        frame[c] = prof[c].to_numpy()
    # Kept simple for penalties: a Start above 50% means he starts and is on from the kick-off for his usual minutes,
    # otherwise he comes on for them at the end (either way his expected minutes add up)
    frame["start"] = (prof["start"].to_numpy() > 0.5).astype(float)
    usual_m = np.clip(np.nan_to_num(usual_minutes(target)["min"]), 0, 90)
    frame["ms"] = usual_m
    frame["mb"] = usual_m
    frame["m"] = np.clip(np.nan_to_num(usual_minutes(target)["min"]) * target["avail"].fillna(1).to_numpy(float), 0, 90) / 90
    memo: dict = {}
    gone = (target["status"] == "u").to_numpy() if "status" in target else np.zeros(len(target), bool)
    frame = frame[~gone]  # players no longer at the club (not on the site either)
    for (fx, team), g in frame.groupby(["fixture", "team"]):
        lst = g[g["order"].notna()].sort_values("order")
        listed = [dict(id=r.pid, start=r.start, ms=r.ms, mb=r.mb, there=r.there) for r in lst.itertuples()]
        fkr = g[g["fk"] & g["order"].isna() & (g["there"] > 0)]
        fks = [dict(id=r.pid, m=r.m) for r in fkr.itertuples()]
        share, _ = pen_time_shares(listed, fks, [])
        for r in g.itertuples():
            if r.pid in share:
                out[r.pos] = share[r.pid]
    PEN_PATTERNS.clear()
    PEN_PATTERNS.update({k: v for k, v in memo.items() if v})
    return out


PEN_PATTERNS: dict = {}  # (team, listed taker ids) -> start patterns, for the site


def pattern_history(df: pd.DataFrame) -> pd.DataFrame:
    """Played league matches with whether he started and whether the match is left out of his minutes formula."""
    h = df[~df["future"] & df["minutes"].notna()]
    started = h["starts"].fillna((h["minutes"] >= 60).astype(float)) if "starts" in h else (h["minutes"] >= 60).astype(float)
    return pd.DataFrame({"pid": h["pid"], "team": h["team"], "season": h["season"], "fixture": h["fixture"], "kickoff_time": h["kickoff_time"],
                         "started": (started > 0).astype(float), "skip": skipped(h).to_numpy() | (h["red_cards"].fillna(0) > 0).to_numpy()})


# ---------------------------------------------------------------- European weeks
# Clubs in the Champions League, Europa League or Conference League rest players in the league match just after a
# European match. Fixture lists come from fixturedownload.com (one JSON feed per competition and season).
EURO_COMPS = {"champions-league": "UCL", "europa-league": "UEL", "conference-league": "UECL"}
EURO_FEED = "https://fixturedownload.com/feed/json/{comp}-{year}"
EURO_DAYS = 4.5           # a league match up to this many days after a European match counts as "just after"
EURO_K_PLAYER = 6.0       # post-European matches a player needs before his own rate counts as much as his team's
EURO_K_TEAM = 10.0        # the same for a team against the league-wide rate
EURO_SEASON_W = {0: 1.0, 1: 0.5, 2: 0.25}  # weight by seasons back from the current one
# Names in the fixture feeds of English clubs (lower case, no punctuation) -> FPL team names.
EURO_ALIASES = {
    "arsenal": "Arsenal", "aston villa": "Aston Villa", "chelsea": "Chelsea", "liverpool": "Liverpool",
    "man city": "Man City", "manchester city": "Man City", "man utd": "Man Utd", "man united": "Man Utd", "manchester united": "Man Utd",
    "newcastle": "Newcastle", "newcastle united": "Newcastle", "newcastle utd": "Newcastle", "tottenham": "Spurs", "tottenham hotspur": "Spurs", "spurs": "Spurs",
    "brighton": "Brighton", "brighton  hove albion": "Brighton", "brighton and hove albion": "Brighton", "west ham": "West Ham", "west ham united": "West Ham",
    "nottm forest": "Nott'm Forest", "nott m forest": "Nott'm Forest", "nottingham forest": "Nott'm Forest", "nott forest": "Nott'm Forest", "crystal palace": "Crystal Palace",
    "fulham": "Fulham", "brentford": "Brentford", "bournemouth": "Bournemouth", "afc bournemouth": "Bournemouth", "everton": "Everton",
    "wolves": "Wolves", "wolverhampton": "Wolves", "wolverhampton wanderers": "Wolves", "leeds": "Leeds", "leeds united": "Leeds",
    "sunderland": "Sunderland", "leicester": "Leicester", "leicester city": "Leicester", "southampton": "Southampton", "burnley": "Burnley",
    "ipswich": "Ipswich", "ipswich town": "Ipswich", "hull": "Hull", "hull city": "Hull", "coventry": "Coventry", "coventry city": "Coventry",
}


def _euro_key(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", (name or "").lower().replace("&", " "))).strip()


def euro_fixtures(cache: Path, seasons: list[str], offline: bool) -> pd.DataFrame:
    """European matches of English clubs: team (FPL name), kickoff (UTC), competition. Cached for a day."""
    rows = []
    for season in seasons:
        year = int(season[:4])
        for comp, short in EURO_COMPS.items():
            f = cache / f"euro_{comp}_{year}.json"
            fresh = f.exists() and (season != CURRENT_SEASON or time.time() - f.stat().st_mtime < 86400)
            data = None
            if offline or fresh:
                data = json.loads(f.read_text()) if f.exists() else None
            else:
                try:
                    data = json.loads(_get(EURO_FEED.format(comp=comp, year=year)))
                    cache.mkdir(parents=True, exist_ok=True)
                    f.write_text(json.dumps(data))
                except (urllib.error.URLError, ValueError, OSError) as e:
                    print(f"European fixtures {comp} {year} not read ({e})")
                    data = json.loads(f.read_text()) if f.exists() else None
            for m in data or []:
                for side in ("HomeTeam", "AwayTeam"):
                    team = EURO_ALIASES.get(_euro_key(m.get(side)))
                    if team and m.get("DateUtc"):
                        rows.append({"team": team, "euro_time": pd.Timestamp(m["DateUtc"].replace("Z", "+00:00")), "comp": short, "season": season})
    out = pd.DataFrame(rows, columns=["team", "euro_time", "comp", "season"]).drop_duplicates(["team", "euro_time"])
    if len(out):
        out["euro_time"] = pd.to_datetime(out["euro_time"], utc=True)
    return out


def euro_flags(df: pd.DataFrame, euro: pd.DataFrame) -> pd.DataFrame:
    """For each league match: days since the team's last European match ("euro_gap", NaN if none within EURO_DAYS),
    and which competition."""
    out = pd.DataFrame(index=df.index, data={"euro_gap": np.nan, "euro_comp": ""})
    if euro.empty:
        return out
    kick = pd.to_datetime(df["kickoff_time"], utc=True, errors="coerce", format="ISO8601")
    for team, g in euro.groupby("team"):
        times = np.sort(g["euro_time"].values.astype("datetime64[ns]"))
        comps = g.sort_values("euro_time")["comp"].to_numpy()
        rows = df.index[(df["team"] == team).to_numpy() & kick.notna().to_numpy()]
        if not len(rows):
            continue
        k = kick.loc[rows].dt.tz_convert(None).values.astype("datetime64[ns]")
        j = np.searchsorted(times, k, side="left") - 1
        ok = j >= 0
        gap = np.full(len(rows), np.nan)
        gap[ok] = (k[ok] - times[j[ok]]) / np.timedelta64(1, "h") / 24
        hit = ok & (gap > 0) & (gap <= EURO_DAYS)
        out.loc[rows[hit], "euro_gap"] = gap[hit]
        out.loc[rows[hit], "euro_comp"] = comps[j[hit]]
    return out


def euro_rotation_rates(hist: pd.DataFrame, current: str = CURRENT_SEASON) -> tuple[dict, dict, float, pd.DataFrame]:
    """Minutes in the league match just after a European match, against the player's usual minutes that season.

    Only players who usually play (30+ minutes a match in the season, counting matches he was available for) and
    seasons when the team was in Europe. Returns player rates (pid -> (rate, matches)), team rates, the league-wide
    rate, and the per player-season table."""
    h = hist[hist["minutes"].notna()].copy()
    if "inj_skip" in h:
        h = h[~h["inj_skip"].fillna(False).astype(bool)]
    h["post"] = h["euro_gap"].notna()
    seasons_in_europe = h.groupby(["season", "team"])["post"].transform("any")
    h = h[seasons_in_europe]
    g = h.groupby(["pid", "season", "team"])
    tab = g.agg(m_all=("minutes", "mean"), n=("minutes", "size")).reset_index()
    post = h[h["post"]].groupby(["pid", "season", "team"]).agg(m_post=("minutes", "mean"), n_post=("minutes", "size")).reset_index()
    tab = tab.merge(post, on=["pid", "season", "team"], how="inner")
    tab = tab[(tab["m_all"] >= 30) & (tab["n"] >= 8)]
    if tab.empty:
        return {}, {}, 1.0, tab
    order = sorted(set(tab["season"]) | {current})
    back = {s: len(order) - 1 - order.index(s) for s in order}
    tab["w"] = tab["season"].map(lambda s: EURO_SEASON_W.get(back[s], 0.0)) * tab["n_post"]
    tab["ratio"] = tab["m_post"] / tab["m_all"]
    tab = tab[tab["w"] > 0]
    league = float((tab["ratio"] * tab["w"]).sum() / tab["w"].sum())
    teams = {}
    for team, t in tab.groupby("team"):
        w = t["w"].sum()
        teams[team] = float(((t["ratio"] * t["w"]).sum() + EURO_K_TEAM * league) / (w + EURO_K_TEAM))
    players = {}
    for pid, t in tab.groupby("pid"):
        team = t.sort_values("season")["team"].iloc[-1]
        w = t["w"].sum()
        base = teams.get(team, league)
        players[pid] = (float(((t["ratio"] * t["w"]).sum() + EURO_K_PLAYER * base) / (w + EURO_K_PLAYER)), float(t["n_post"].sum()))
    return players, teams, league, tab


def european_rotation(target: pd.DataFrame, df: pd.DataFrame, cache: Path, offline: bool) -> pd.DataFrame:
    """Flags upcoming league matches that come just after a European match (shown on the Minutes page)."""
    target = target.copy()
    seasons = sorted(set(df["season"].dropna().astype(str)) | {CURRENT_SEASON})
    try:
        euro = euro_fixtures(cache, seasons, offline)
    except Exception as e:  # never stop the site for this
        print(f"European fixtures not used ({e})")
        return target
    if euro.empty:
        print("European fixtures: none found")
        return target
    hist = df[~df["future"]].copy()
    hist = hist.join(euro_flags(hist, euro))
    players, teams, league, tab = euro_rotation_rates(hist)
    flags = euro_flags(target, euro)
    target["euro_gap"], target["euro_comp"] = flags["euro_gap"], flags["euro_comp"]
    post = target["euro_gap"].notna()
    # Shown only: measured over 2023-27, minutes in these matches were about the same as usual (x0.996), and scaling
    # them made the forecasts slightly worse (see euro-check), so xMin is not changed.
    days = target["euro_gap"].round(0).astype("Int64").astype(str)
    target["euro_note"] = np.where(post, target["euro_comp"].astype(str) + " " + days + "d", "")
    print(f"European weeks: {target.loc[post].drop_duplicates(['team', 'fixture']).shape[0]} upcoming league matches just after a European match flagged "
          f"(league-wide minutes in such matches x{league:.3f} of usual; not applied)")
    return target


def euro_check(data_dir: Path, seasons: list[str], offline: bool) -> None:
    """How much minutes drop in the league match after a European match, by season and team, and whether the rates
    from earlier seasons predict the next season's better than no change."""
    cache = data_dir / "api_cache"
    hist, fut, first = live_frames(cache, offline, 1)
    old = pd.concat([load_season(data_dir, s) for s in seasons], ignore_index=True)
    df = clean(pd.concat([old, hist, fut], ignore_index=True), seasons + [CURRENT_SEASON])
    log = json.loads(INJURY_LOG.read_text(encoding="utf-8")) if INJURY_LOG.exists() else []
    df = mark_injuries(df, log, load_admin_injuries())
    all_seasons = seasons + [CURRENT_SEASON]
    euro = euro_fixtures(cache, all_seasons, offline)
    print(f"European matches of English clubs found: {len(euro)}")
    print(euro.groupby(["season", "comp"])["team"].apply(lambda x: ", ".join(sorted(set(x)))).to_string())
    names = set()
    for fpath in cache.glob("euro_*.json"):
        for m in json.loads(fpath.read_text()):
            for side in ("HomeTeam", "AwayTeam"):
                names.add(m.get(side) or "")
    hints = ("man", "united", "utd", "city", "ham", "forest", "palace", "villa", "spurs", "tott", "brigh", "chel", "liver", "newc", "arse", "fulh", "brent", "bourn", "evert", "wolv", "leeds", "sunder", "hull", "covent", "ipsw", "leic")
    print("Feed names that look English but are not matched:", sorted(n for n in names if any(h in n.lower() for h in hints) and _euro_key(n) not in EURO_ALIASES))
    h = df[~df["future"]].copy().join(euro_flags(df[~df["future"]], euro))
    players, teams, league, tab = euro_rotation_rates(h)
    print(f"\nLeague-wide: minutes after a European match = x{league:.3f} of usual (regular players, weighted to recent seasons)")
    by = tab.groupby("season").apply(lambda t: pd.Series({"players": len(t), "post matches": t["n_post"].sum(), "ratio": (t["ratio"] * t["n_post"]).sum() / t["n_post"].sum()}))
    print(by.to_string())
    print("\nBy team and season (minutes ratio, post matches):")
    tt = tab.groupby(["team", "season"]).apply(lambda t: f'{(t["ratio"] * t["n_post"]).sum() / t["n_post"].sum():.2f} ({int(t["n_post"].max())})').unstack()
    print(tt.to_string())
    print("\nTeam rates used:", ", ".join(f"{k} {v:.2f}" for k, v in sorted(teams.items())))
    top = sorted(((v[0], v[1], p) for p, v in players.items() if v[1] >= 4))[:20]
    names_by_pid = df.drop_duplicates("pid", keep="last").set_index("pid")["name"].to_dict() if "name" in df else {}
    print("Most rested (rate, post matches):", "; ".join(f"{names_by_pid.get(p, p)} {r:.2f} ({int(n)})" for r, n, p in top))
    # Next season from earlier ones: per player-season, predicted post-European minutes = his season mean x rate.
    print("\nPredicting each season from the ones before (post-European matches of regular players):")
    hh = h[h["minutes"].notna() & ~h.get("inj_skip", pd.Series(False, index=h.index)).fillna(False).astype(bool)]
    for i, s in enumerate(all_seasons[1:], 1):
        prior = h[h["season"].isin(all_seasons[:i])]
        pl, tm, lg, _ = euro_rotation_rates(prior, current=s)
        cur = hh[hh["season"] == s]
        m_all = cur.groupby("pid")["minutes"].transform("mean")
        n_all = cur.groupby("pid")["minutes"].transform("size")
        sel = cur["euro_gap"].notna() & (m_all >= 30) & (n_all >= 8)
        c = cur[sel]
        if c.empty:
            continue
        rate = c["pid"].map(lambda p: pl.get(p, (np.nan, 0))[0]).fillna(c["team"].map(tm)).fillna(lg)
        base = m_all[sel]
        e0 = (c["minutes"] - base).abs().mean()
        e1 = (c["minutes"] - base * rate).abs().mean()
        e2 = (c["minutes"] - base * lg).abs().mean()
        print(f"  {s}: {len(c)} player matches, actual/usual {c['minutes'].sum() / base.sum():.3f}; error in minutes: no change {e0:.2f}, "
              f"league rate {e2:.2f}, player/team rate {e1:.2f}")


ADMIN_PENS = Path("admin_pens.json")  # set on the Admin page: {"teams": {"NEW": {"order": [pid, ...], ...}}, "dismissed": [key, ...] (ignored), "approved": [key, ...]}
PEN_CHECK_GWS = 38  # gameweeks looked back over (the whole season): approved or ignored matches drop off, so each week only the new gameweek adds any


def load_admin_pens(path: Path = ADMIN_PENS) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception as e:
        print(f"{path} not read ({e}); admin penalty orders ignored")
        data = {}
    return {"teams": dict(data.get("teams", {})), "dismissed": list(data.get("dismissed", [])), "approved": list(data.get("approved", []))}


def admin_pen_order(target: pd.DataFrame, pens: dict) -> pd.DataFrame:
    """A club's penalty order set by the admin replaces FPL's for every upcoming match: the listed players in that
    order, nobody else listed. FPL's order is kept in pen_order_fpl."""
    target["pen_order_fpl"] = target["pen_order"]
    target["pen_admin"] = False
    for team, v in pens["teams"].items():
        rank = {pid: i + 1 for i, pid in enumerate(v.get("order", []))}
        rows = target["team_short"].astype(str) == team
        if not rows.any() or not rank:
            continue
        target.loc[rows, "pen_order"] = target.loc[rows, "pid"].map(rank).astype(float)
        target.loc[rows, "pen_admin"] = True
        print(f"Admin penalty order {team}: " + ", ".join(v.get("names", [])))
    return target


def pen_check(df: pd.DataFrame, res: pd.DataFrame, pens: dict) -> list[dict]:
    """Penalties this season (FotMob events, archive/fotmob) taken while a player listed above the taker in the
    current order (FPL's, or the admin's) was on the pitch: the admin may want to change the order. Who was on the
    pitch at the penalty's minute: the starters, with substitutions and sendings-off before that minute."""
    path = Path("archive/fotmob") / f"{CURRENT_SEASON}.json.gz"
    s = df[(df["season"] == CURRENT_SEASON) & ~df["future"]]
    if s.empty or not path.exists():
        return []
    sides = s.groupby(["fixture", "was_home"])["team"].first().unstack()
    if 0 not in sides or 1 not in sides:
        return []
    fx = {(_club(h), _club(a)): f for f, h, a in zip(sides.index, sides[1], sides[0])}
    gw_of = s.groupby("fixture")["GW"].first()
    now = res.sort_values(["GW", "fixture"]).drop_duplicates("pid")
    to_short = dict(zip(now["team"].astype(str), now["team_short"].astype(str)))
    names = dict(zip(now["pid"], now["web_name"]))
    order = {}  # club -> {pid: order}, the order the site uses now
    for team, g in now.groupby("team_short"):
        o = pd.to_numeric(g["pen_order"], errors="coerce")
        order[str(team)] = {pid: int(v) for v, pid in zip(o, g["pid"]) if pd.notna(v)}
    out = []
    for m in json.loads(gzip.decompress(path.read_bytes())).values():
        ev, lu = m.get("ev") or {}, m.get("lineup")
        f = fx.get((_club(m.get("home")), _club(m.get("away"))))
        if not ev.get("pens") or not lu or f is None:
            continue
        seen = set()
        for t, add, home, fid, fname, how in ev["pens"]:
            if (t, add, home, str(fid)) in seen:  # kept twice before duplicates were dropped
                continue
            seen.add((t, add, home, str(fid)))
            side = "home" if home else "away"
            rows = s[(s["fixture"] == f) & (s["was_home"] == home)]
            if rows.empty:
                continue
            team, opp = str(rows["team"].iloc[0]), str(rows["opp"].iloc[0])
            short = to_short.get(team)
            if short is None:
                continue
            web = _web_names(rows)
            squad = {int(x[0]): x[1] for x in lu[side]["starters"] + lu[side]["subs"] if x[0] is not None}
            if t is None:  # a missed penalty FPL counts but no minute is known: who was on when the taker was
                t_on = next((st for st, sa, sh, i_on, i_off in ev.get("subs", []) if sh == home and str(i_on) == str(fid)), 0)
                at = t_on * 100 + 1
            else:
                at = t * 100 + add
            on = {int(x[0]) for x in lu[side]["starters"] if x[0] is not None}
            same_min = []  # a substitution in the penalty's minute: before or after it is not known
            for st, sa, sh, i_on, i_off in sorted(ev.get("subs", []), key=lambda x: x[0] * 100 + x[1]):
                if sh != home:
                    continue
                k = st * 100 + sa
                if k < at:
                    on.discard(i_off); on.add(i_on)
                elif st == t and t is not None:
                    same_min.append((i_on, i_off))
            for rt, ra, rh, rid in ev.get("reds", []):
                if rh == home and rt * 100 + ra < at and rid is not None:
                    on.discard(int(rid))
            def pid_of(i, rows=rows, web=web):
                j = _one_web(squad.get(i, ""), rows, web)
                return None if j is None else rows.at[j, "pid"]
            taker = pid_of(int(fid)) if fid is not None else None
            if taker is None or taker not in names:
                continue
            key = f"{int(f)}-{taker}"
            status = "ignored" if key in pens["dismissed"] else "approved" if key in pens.get("approved", []) else ""
            cur = order.get(short, {})
            on_pitch = []
            for i in on:
                pid = pid_of(i)
                on_pitch.append({"id": pid, "name": names.get(pid, squad.get(i, "?")), "order": cur.get(pid)})
            on_pitch.sort(key=lambda x: (x["order"] is None, x["order"] or 0, x["name"]))
            mine = cur.get(taker)
            above = [x for x in on_pitch if x["order"] is not None and x["id"] != taker and (mine is None or x["order"] < mine)]
            if not above and not status:  # approved or ignored matches stay listed (Handled), even once the order fits
                continue
            listed = sorted(cur.items(), key=lambda kv: kv[1])
            out.append({"key": key, "gw": int(gw_of.get(f, 0)), "team": short, "teamName": team,
                        "opp": (to_short.get(opp, opp[:3]).upper() if home else to_short.get(opp, opp[:3]).lower()),
                        "minute": "?" if t is None else f"{t}+{add}'" if add else f"{t}'", "result": how,
                        "taker": {"id": taker, "name": names[taker], "order": mine},
                        "above": above, "onPitch": on_pitch,
                        "sameMinute": [f"{squad.get(a, '?')} on for {squad.get(b, '?')}" for a, b in same_min],
                        "current": [{"id": pid, "name": names.get(pid, pid), "order": o} for pid, o in listed],
                        "suggested": [{"id": pid, "name": names.get(pid, pid)} for pid in [taker] + [pid for pid, _ in listed if pid != taker]],
                        "admin": short in pens["teams"], "status": status})
    out.sort(key=lambda x: (-x["gw"], x["team"]))
    print(f"Penalty check: {sum(not x['status'] for x in out)} to review, {sum(bool(x['status']) for x in out)} handled; " + "; ".join(f'GW{x["gw"]} {x["team"]} {x["minute"]} {x["taker"]["name"]} over ' + ", ".join(a["name"] for a in x["above"]) for x in out))
    return out


ADMIN_FILE = Path("admin_minutes.json")  # set on the Admin page: {"c<code>": {"min": 90, "name": "..."}}


def admin_minutes(target: pd.DataFrame, path: Path = ADMIN_FILE) -> pd.DataFrame:
    """Usual minutes set by the admin replace the formula's for every upcoming gameweek; injuries, bans and
    doubtful flags still apply on top. 1+ and 60+ minutes follow the figure: certain if he gets 1+ or 60+."""
    target = target.copy()
    target["min_model"] = usual_minutes(target)["min"]
    target["admin_min"] = np.nan
    if not path.exists():
        return target
    try:
        admin = {pid: float(v["min"]) for pid, v in json.loads(path.read_text(encoding="utf-8")).items() if v.get("min") is not None}
    except (ValueError, TypeError, AttributeError) as e:
        print(f"{path} not read ({e}); admin minutes ignored")
        return target
    rows = target["pid"].isin(list(admin))
    m = target.loc[rows, "pid"].map(admin).clip(0, 90)
    for col in ("w5_min", "ret_min"):
        target.loc[rows, col] = m
    for col in ("w5_p1", "ret_p1"):
        target.loc[rows, col] = (m > 0).astype(float)
    for col in ("w5_p60", "ret_p60"):
        target.loc[rows, col] = (m >= 60).astype(float)
    for col in ("w5_m60", "ret_m60"):  # admin minutes: his minutes when 60+ are those
        target.loc[rows, col] = m.where(m >= 60)
    target.loc[rows, "w5_m1"] = m.where((m > 0) & (m < 60))
    target.loc[rows, "w5_pf"] = (m >= 89.5).astype(float).where(m >= 60)  # admin minutes: full or not
    target.loc[rows, "w5_m6089"] = m.where((m >= 60) & (m < 89.5))
    for col in ("w5_st", "ret_st", "w5_last", "ret_last"):  # admin minutes: a starter from 45, his minutes when starting are those
        target.loc[rows, col] = (m >= 45).astype(float)
    for col in ("w5_ms", "ret_ms"):
        target.loc[rows, col] = m.where(m >= 45)
    for col in ("w5_mb", "ret_mb"):
        target.loc[rows, col] = m.where(m < 45)
    target.loc[rows, "admin_min"] = m
    print(f"Admin minutes: {len(admin)} set, {target.loc[rows, 'pid'].nunique()} players found")
    return target


def predict_frame(data_dir: Path, seasons: list[str], horizon: int, offline: bool, with_history: bool = False):
    cache = data_dir / "api_cache"
    hist, fut, first = live_frames(cache, offline, horizon)
    old = pd.concat([load_season(data_dir, s) for s in seasons], ignore_index=True)
    df = yellow_bans(clean(add_core(pd.concat([old, hist, fut], ignore_index=True), data_dir, seasons + [CURRENT_SEASON]), seasons + [CURRENT_SEASON]))
    if REPLAY_GW:  # as known before that deadline: absences that had begun, returns that had happened
        log = [dict(e, returnedGw=e["returnedGw"] if (e.get("returnedGw") or 99) < first else None)
               for e in (json.loads(INJURY_LOG.read_text(encoding="utf-8")) if INJURY_LOG.exists() else [])
               if e.get("season") != CURRENT_SEASON or (e.get("startGw") or 99) < first]
    else:
        log = json.loads(INJURY_LOG.read_text(encoding="utf-8")) if offline and INJURY_LOG.exists() else ([] if offline else update_injury_log(df, first))
    hurt, covered, fm_oop = injury_subs(cache, offline, _api("bootstrap-static/", cache, offline))
    try:  # starting places from the kept line-ups (the Premier League site's, archive/fotmob)
        arch = oop_from_archive(df)
        if arch:
            fm_oop = arch
    except Exception as e:
        print(f"Starting places from the archive not read ({e})")
    FM_PLACES.clear()
    FM_PLACES.update({k: v["last"] for k, v in fm_oop.items() if v["share"] > 0})
    FM_SHARE.clear()
    FM_SHARE.update({k: v["share"] for k, v in fm_oop.items() if v["share"] > 0})
    admin = load_admin_injuries()
    if REPLAY_GW:  # what the admin recorded about matches before that deadline
        admin = {"manual": [dict(a, endGw=min(int(a.get("endGw") or a.get("startGw") or 0), first - 1)) for a in admin["manual"] if int(a.get("startGw") or 99) < first],
                 "startOverrides": admin["startOverrides"]}
    # past seasons' injuries and absences (archive/injuries, FotMob squads), as the backtest reads them: before 16 Dec
    # 2026 the site left them in, so a long injury last season still counted as 0-minute matches
    df = rotate_skip(beach_skip(mark_injuries(historic_absences(df), log, admin, hurt, covered)))
    feat = build_features(df, fm_oop)
    model = XPointsModel().fit(feat)
    target = feat[feat["future"]].copy()
    target = doubtful_minutes(target, df)
    if not REPLAY_GW:
        target = admin_minutes(target)
        target = manual_absences(target, load_admin_injuries())
    target = goalkeeper_cover(target)
    try:
        target = european_rotation(target, df, cache, offline)
    except Exception as e:  # a display flag only: never stop the site for it
        print(f"European weeks not flagged ({e})")
    target = admin_pen_order(target, load_admin_pens() if not REPLAY_GW else {"teams": {}, "dismissed": [], "approved": []})
    target["pen_cond"] = penalty_shares(target, pattern_history(df[df["season"].isin([CURRENT_SEASON, seasons[-1] if seasons else CURRENT_SEASON])]), fixed_order=True)
    # the formula's xMin built up week by week on its own (xMin 0), then every coming gameweek mixed with that
    # gameweek's xMin 2 (user's rule, 31 Dec 2026: each gameweek mixed, the mix not rolled on)
    target = rolling_minutes(target, first)
    target = blend_xmin2(target, first)
    pred = model.predict(target, target["avail"].where(target["GW"] >= first))
    if YELLOW_RISK and not REPLAY_GW:
        # one yellow from a ban: his chance of missing each later match through it, from his yellow-card chances
        # not taken off xMin: the planner weighs each later match by it (byGw "ban")
        target["yc_ban_risk"] = yellow_ban_risk(target, pred, df)
    res = pd.concat([target, pred], axis=1)
    return (res, df) if with_history else res


YELLOW_RISK = os.environ.get("FPL_YELLOW_RISK", "1") != "0"
YC_WARN: dict = {}  # pid -> "4YC" / "9YC": one yellow short of a ban (tag on the xPoints page)


def yellow_ban_risk(target: pd.DataFrame, pred: pd.DataFrame, df: pd.DataFrame) -> pd.Series:
    """Chance he misses each upcoming match through a yellow-card ban. One yellow short of a ban (4 before GW19,
    9 before GW32, 14): a booking in a match up to that gameweek bans him for the team's next 1, 2 or 3 matches.
    The first booking falls in match i with chance (no booking before i) x p_i; he misses match j with the summed
    chance that it fell in the ban's reach before j."""
    risk = pd.Series(0.0, index=target.index)
    cur = df[(df["season"] == CURRENT_SEASON) & ~df["future"]]
    yellows = cur.groupby("pid")["yellow_cards"].sum()
    p_y = 1 - np.exp(-pred["lam_y"].to_numpy(float))
    t = target.assign(_p=p_y, _k=pd.to_datetime(target["kickoff_time"], errors="coerce", utc=True))
    # the club's match number of each upcoming match: matches it has played this season, then its fixtures in order
    played = cur.drop_duplicates(["team", "fixture"]).groupby("team").size()
    fx = t.drop_duplicates(["team", "fixture"]).sort_values(["team", "_k", "fixture"])
    fx["no"] = fx["team"].map(played).fillna(0).astype(int) + fx.groupby("team").cumcount() + 1
    t["_no"] = t.merge(fx[["team", "fixture", "no"]], on=["team", "fixture"], how="left")["no"].to_numpy()
    n = 0
    for pid, g in t.groupby("pid"):
        y = int(yellows.get(pid, 0))
        ban = next(((count, by_gw, matches) for count, by_gw, matches in YELLOW_BANS if y == count - 1), None)
        if ban is None:
            continue
        _, by_gw, matches = ban
        g = g.sort_values(["_k", "fixture"])
        if g["_no"].min() > by_gw:
            continue
        YC_WARN[pid] = f"{y}YC"
        first_at, q = [], 1.0
        for no, p in zip(g["_no"], g["_p"]):  # by_gw: the club's last match of the cut-off (19th, 32nd)
            f = q * p if no <= by_gw else 0.0
            first_at.append(f)
            q -= f
        for j, idx in enumerate(g.index):
            risk.at[idx] = float(sum(first_at[max(0, j - matches):j]))
        n += 1
        if n <= 4:
            print(f"Yellow chain {g['web_name'].iloc[0]} ({y} yellows): " + "; ".join(
                f"GW{int(gw)} booked {p:.0%}, first booking here {f:.1%}, misses {risk[i]:.1%}" for gw, p, f, i in zip(g["GW"], g["_p"], first_at, g.index)))
    if n:
        print(f"Yellow-card ban risk: {n} players one yellow short; " + ", ".join(
            f"{target.at[i, 'web_name']} GW{int(target.at[i, 'GW'])} {risk[i]:.0%}" for i in risk.sort_values(ascending=False).index[:8] if risk[i] > 0))
    return risk


PART_NAMES = {"pts_app": "app", "pts_goal": "goal", "pts_ast": "assist", "pts_bonus": "bonus", "pts_cs": "cs",
              "pts_conc": "conceded", "pts_save": "saves", "pts_pensave": "pensave", "pts_penmiss": "penmiss", "pts_own": "own", "pts_defcon": "defcon", "pts_card": "cards"}


def decayed_record(r) -> dict | None:
    """A player's decayed sums the model works from (each match weighs half as much 12 matches later; at most the
    latest 38): 90s played, non-penalty goals and xG, xGOT on the xG it is known for, fantasy and real assists, xA,
    DefCon actions over their 90s, touches in the opposition box over their 90s."""
    def g(c, nd=2):
        x = pd.to_numeric(r.get(c, np.nan), errors="coerce") if hasattr(r, "get") else np.nan
        return None if pd.isna(x) else round(float(x), nd)
    if g("L_n90") is None:
        return None
    return {"n90": g("L_n90", 1), "g": g("L_g"), "xg": g("L_xg"), "xgot": g("L_xgot"), "xgk": g("L_xgk"),  # same chain as npxG and npG (31 Dec 2026, user; was the finishing chain)
            "fg": g("F_g"), "fxg": g("F_xg"),
            "a": g("L_a"), "ra": g("L_ra"), "xa": g("L_xa"), "dcs": g("L_dcs", 1), "dcn": g("L_dcn", 1), "box": g("L_box", 1), "boxn90": g("L_boxn90", 1)}


def player_steps(res: pd.DataFrame) -> dict:
    """For each player and upcoming match: the steps from his own record to the figures shown (per 90)."""
    def v(x, nd=3):
        try:
            x = float(x)
        except (TypeError, ValueError):
            return None
        return round(x, nd) if np.isfinite(x) else None
    def factors(r, tag, feats):  # [his value, factor] per input, in the order of the "gf" / "af" lists
        return [[v(r.get(c), 4), v(r.get(f"{tag}c_{c}"), 3)] for c in feats]
    gfe, afe = GLMS["goals"][1], GLMS["assists"][1]
    out = {}
    gws = sorted(res["GW"].unique())[:STEP_GWS]
    for r in res[res["GW"].isin(gws)].sort_values(["GW", "fixture"]).to_dict("records"):
        p = out.setdefault(r["pid"], {"name": r["web_name"], "team": r["team_short"], "position": r["position"], "m": []})
        n90 = float(r.get("L_n90") or 0)
        dcn = float(r.get("L_dcn") or 0)
        opp_lab = str(r["opp_short"]).upper() if r["was_home"] else str(r["opp_short"]).lower()
        dco = float(np.clip(np.nan_to_num(float(r.get("opp_dc_allowed", 1.0) or 1.0), nan=1.0), 0.5, 2.0))
        p["m"].append({
            "gw": int(r["GW"]), "opp": opp_lab,
            "role6": str(r.get("role6") or ""),
            "g": {"fin": [v(r.get("F_g"), 2), v(r.get("F_xg"), 2), v(r.get("F_xgot"), 2), v(r.get("F_xgk"), 2)],
                  "n90": v(n90, 1), "ownXg": v(r["L_xg"] / n90) if n90 > 0 else None, "ownG": v(r.get("L_g", np.nan) / n90) if n90 > 0 else None,
                  "prior": v(r.get("p_xg")), "club": v(r.get("team_pad_xg"), 3), "clubRole": bool(r.get("club_direct", False)), "chainN": v(r.get("chain_n"), 3), "chainX": v(r.get("chain_xg"), 3), "mv": v(r.get("mv_share"), 2), "shrunk": v(r.get("r_xg")), "start": v(r.get("g_int"), 4), "f": factors(r, "g", gfe),
                  "glm": v(r.get("g90_glm")), "ts": v(r.get("tscale")), "final": v(float(r.get("g90_glm", np.nan)) * float(r.get("tscale", 1.0)))},
            "r": None if r.get("real90") is None or not np.isfinite(float(r.get("real90", np.nan))) else {
                "ownRa": v(float(r.get("L_ra", np.nan)) / n90) if n90 > 0 else None, "start": v(r.get("r_int"), 4),
                "fin": [v(r.get("F_ra"), 2), v(r.get("F_xa"), 2)] if AST_LIKE_GOALS else None, "finW": AST_FIN_W, "f": factors(r, "r", REAL_FEATS + PDUM),
                "glm": v(r.get("real_glm")), "final": v(r.get("real90")),
                "fa": {k: v(r.get(k), 4) for k in ("fa_pass", "fa_pen", "fa_shot", "fa_rpass", "fa_rpen", "fa_rshot", "fa_xa", "fa_xalg", "fa_box", "fa_boxlg", "fa_unc", "fa_unclg", "fa_ctx")},
                "faFinal": v(r.get("fa90"))},
            "a": {"n90": v(n90, 1), "ownXa": v(r["L_xa"] / n90) if n90 > 0 else None, "ownA": v(r.get("L_a", np.nan) / n90) if n90 > 0 and "L_a" in r else None,
                  "prior": v(r.get("p_xa")), "club": v(r.get("team_pad_xa"), 3), "clubRole": bool(r.get("club_direct", False)), "chainN": v(r.get("chain_n"), 3), "chainX": v(r.get("chain_xa"), 3), "mv": v(r.get("mv_share"), 2), "shrunk": v(r.get("r_xa")), "start": v(r.get("a_int"), 4), "f": factors(r, "a", afe),
                  "glm": v(r.get("a90_glm")), "ts": v(r.get("tscale")), "final": v(r.get("a90"))},
            "dc": None if r["position"] == "GK" else {"role": str(r.get("dc_role", r.get("role", ""))), "n": v(dcn, 1), "own": v(float(r.get("L_dcs") or 0) / dcn, 2) if dcn > 0 else None,
                  "avg": v(r.get("p_dc"), 2), "k": K_DC, "shrunk": v(r.get("r_dc"), 2), "cn": v(r.get("chain_dcn"), 2) if DC_CHAIN else None, "cs": v(r.get("chain_dcs"), 2) if DC_CHAIN else None, "opp": v(dco), "pow": DC_SIMPLE, "final": v(r.get("dc_mu90"), 2)},
        })
    return {"gf": gfe, "af": afe, "rf": REAL_FEATS + PDUM, "rm": GLM_PARAMS.get("r", {}), "faShares": [FA_PASS, FA_PEN, FA_SHOT], "faMix": FA_MIX,
            "faPos": {p: {"all": a, "real": r, **dict(zip(("pass", "pen", "shot"), FA_RATES.get(p, (0.0, 0.0, 0.0))))} for p, (a, r) in FA_POS_ALL.items()},
            "gm": GLM_PARAMS.get("g", {}), "am": GLM_PARAMS.get("a", {}), "gpm": GLM_POS_MEAN.get("g", {}), "rpm": GLM_POS_MEAN.get("r", {}), "kg": K_XG, "ka": K_XGA, "fill": K_NEW_FILL, "kClub": TEAM_PAD_K, "chainClub": CHAIN_CLUB, "chainLeague": CHAIN_LEAGUE, "chainMin": CHAIN_MATCH_MIN, "clubRoleN": CLUB_ROLE_N, "clubRoleK": CLUB_ROLE_K, "hist": HISTORY_MATCHES, "hl": HL_LONG, "kdc": K_DC,
            "dcPow": DC_SIMPLE, "kFin": K_FINISH_XG, "finG": [GOAL_FIN_G, GOAL_FIN_O], "players": out}


STEP_GWS = 6  # upcoming gameweeks in steps.json


def set_piece_table(res: pd.DataFrame, gw: int) -> dict:
    """Set piece takers per team for one gameweek, with each penalty taker's share of team penalties."""
    rows = res[res["GW"] == gw].sort_values("fixture").drop_duplicates(["pid"])
    num = lambda v: None if pd.isna(v) else int(v)
    teams = []
    for team, g in rows.groupby("team_short"):
        g = g.copy()
        for c in ("pen_order", "fk_order", "corner_order"):
            g[c] = pd.to_numeric(g[c], errors="coerce")
        pens = g[g["pen_order"].notna() | (g["pen_cond_used"] * g["xmin"] / 90 >= 0.0005)].sort_values(["pen_order", "xmin"], ascending=[True, False], na_position="last")
        def takers(col: str) -> list:
            t = g[g[col].notna()].sort_values(col)
            return [{"name": r["web_name"], "order": num(r[col]), "adjMin": round(float(r["xmin"]), 1)} for _, r in t.iterrows()]
        notes = sorted({str(t) for c in ("pen_text", "fk_text", "corner_text") for t in g.get(c, pd.Series(dtype=str)).dropna() if str(t).strip()})
        teams.append({
            "team": team, "name": str(g["team"].iloc[0]), "opp": [str(g["opp_short"].iloc[0]).upper() if g["was_home"].iloc[0] else str(g["opp_short"].iloc[0]).lower()],
            "penRate": round(float(g["team_pens"].iloc[0]), 3),
            "pens": [{"id": r["pid"], "name": r["web_name"], "order": num(r["pen_order"]), "adjMin": round(float(r["xmin"]), 1),
                      "share": round(float(r["pen_cond_used"] * r["xmin"] / 90), 3),
                      "xPenGoals": round(float(r["pen_cond_used"] * r["xmin"] / 90 * r["team_pens"] * (1 - r["pen_miss_rate"])), 3)} for _, r in pens.iterrows()],
            "fk": takers("fk_order"), "corners": takers("corner_order"), "notes": notes,
        })
    return {"gw": int(gw), "teams": teams}


TS_GOAL_W = 0.3            # user, 2 Jan 2027: 30% real goals, 35% xG, 35% npxG (log scale)
TS_K_X, TS_K_G = 4.0, 8.0  # padding: league-average matches for the xG part and for real goals
TS_NORM_UNTIL = 19         # this season's first 19 matches of each club: against the opponent and the venue
TS_DEF_ROLES = {"GK", "RB", "LB", "CB", "RWB", "LWB", "DM", "CM"}


TS_RATINGS = os.environ.get("FPL_TS_RATINGS", "0") != "0"  # experiment (user, 2 Jan 2027): Team strength ratings in goals and assists


def ts_match_ratings(df: pd.DataFrame) -> dict:
    """Experiment (user, 2 Jan 2027): the Team strength tab's ratings as known before each match, for every (season,
    fixture, team): (attack, defence) against the league, 30% real goals, 35% xG, 35% npxG (log scale), the club's latest
    TEAM_HISTORY matches (half-life HL_TEAM) of its current run in the league, padded with TS_K_X / TS_K_G matches at the
    league's average so far; in a season's first TS_NORM_UNTIL matches of each club (while that season is the one being
    predicted) each match divided by the opponent's plain rating then and the venue."""
    h = df[~df["future"].astype(bool)]
    key = ["season", "fixture", "team"]
    pk = (h["core_pen_scored"].fillna(0) + h["core_pen_missed"].fillna(0)) if "core_pen_scored" in h else pd.Series(0.0, index=h.index)
    has = h["has_core"].astype(bool) if "has_core" in h else pd.Series(False, index=h.index)
    tm = pd.DataFrame({"season": h["season"].astype(str), "fixture": h["fixture"], "team": h["team"].astype(str), "opp": h["opp"].astype(str),
                       "t": h["t"], "home": h["was_home"].astype(int), "xg": pd.to_numeric(h["expected_goals"], errors="coerce").fillna(0),
                       "pk": pk.where(has, np.nan), "gf": pd.to_numeric(h["gf"], errors="coerce")})
    tm = tm.groupby(key, as_index=False).agg(opp=("opp", "first"), t=("t", "first"), home=("home", "first"), xg=("xg", "sum"),
                                             pk=("pk", lambda x: x.sum(min_count=1)), gf=("gf", "first"))
    rate_pk = float(tm["pk"].mean()) if tm["pk"].notna().sum() > 100 else 0.12
    tm["x"] = (tm["xg"] - 0.5 * PEN_XG * tm["pk"].fillna(rate_pk)).clip(lower=0)
    tm = tm.dropna(subset=["gf"]).rename(columns={"gf": "g"})
    ag = tm[["season", "fixture", "team", "x", "g"]].rename(columns={"team": "opp", "x": "xa", "g": "ga"})
    tm = tm.merge(ag, on=["season", "fixture", "opp"], how="left").dropna(subset=["xa", "ga"]).sort_values(["t", "fixture"]).reset_index(drop=True)
    seasons = sorted(df["season"].astype(str).unique())
    sidx = {s: i for i, s in enumerate(seasons)}
    teams_in = {s: set(df.loc[df["season"].astype(str) == s, "team"].astype(str)) for s in seasons}
    def run_start(team, s):   # first season of its current run in the league, as of season s
        i = sidx[s]
        while i > 0 and team in teams_in[seasons[i - 1]]:
            i -= 1
        return i
    # the league's averages before each gameweek (all matches since the data start)
    tv = tm["t"].to_numpy()
    cx, cg = np.cumsum(tm["x"].to_numpy(float)), np.cumsum(tm["g"].to_numpy(float))
    def league(t):
        k = np.searchsorted(tv, t, side="left")
        return (cx[k - 1] / k, cg[k - 1] / k) if k > 0 else (1.35, 1.40)
    d = 0.5 ** (1 / HL_TEAM)
    hm = tm["home"] == 1
    v_for = {1: float(tm.loc[hm, "x"].mean() / tm["x"].mean()), 0: float(tm.loc[~hm, "x"].mean() / tm["x"].mean())}
    v_ag = {1: float(tm.loc[hm, "xa"].mean() / tm["xa"].mean()), 0: float(tm.loc[~hm, "xa"].mean() / tm["xa"].mean())}
    by_team = {t_: g_.reset_index(drop=True) for t_, g_ in tm.groupby("team")}
    # every fixture to rate: the played ones and the coming ones
    allk = df.drop_duplicates(key)[["season", "fixture", "team", "opp", "t"]].assign(season=lambda x: x["season"].astype(str), team=lambda x: x["team"].astype(str), opp=lambda x: x["opp"].astype(str))
    allk["future"] = df.drop_duplicates(key)["future"].astype(bool).to_numpy()

    def rate(team, s, t, opp_plain=None):
        g = by_team.get(team)
        lx, lg = league(t)
        if g is None:
            return 1.0, 1.0
        rs = run_start(team, s)
        m = g[(g["t"] < t) & g["season"].map(sidx).ge(rs)].tail(TEAM_HISTORY)
        if not len(m):
            return 1.0, 1.0
        w = d ** np.arange(len(m))[::-1]
        vals = {c: m[c].to_numpy(float).copy() for c in ("x", "g", "xa", "ga")}
        if opp_plain is not None:   # the season being predicted: its first matches against the opponent and the venue
            kk = m.groupby("season").cumcount().to_numpy()
            early = (m["season"].to_numpy() == s) & (kk < TS_NORM_UNTIL)
            if early.any():
                od = np.array([opp_plain.get((s_, f_, o_), (1.0, 1.0))[1] for s_, f_, o_ in zip(m["season"], m["fixture"], m["opp"])])
                oa = np.array([opp_plain.get((s_, f_, o_), (1.0, 1.0))[0] for s_, f_, o_ in zip(m["season"], m["fixture"], m["opp"])])
                vf = np.array([v_for[int(h_)] for h_ in m["home"]])
                va = np.array([v_ag[int(h_)] for h_ in m["home"]])
                for c, fct in (("x", od * vf), ("g", od * vf), ("xa", oa * va), ("ga", oa * va)):
                    raw = vals[c][early]
                    nv = raw / fct[early]
                    vals[c][early] = nv * (raw.sum() / nv.sum() if nv.sum() > 0 else 1.0)
        W = float(w.sum())
        out = []
        for cx_, cg_ in (("x", "g"), ("xa", "ga")):
            rx = (float(w @ vals[cx_]) + TS_K_X * lx) / (W + TS_K_X) / lx
            rg = (float(w @ vals[cg_]) + TS_K_G * lg) / (W + TS_K_G) / lg
            out.append(float(np.exp(TS_GOAL_W * np.log(rg) + (1 - TS_GOAL_W) * np.log(rx))))
        return tuple(out)

    tfix = {}
    for s_, f_, t_, tt in zip(allk["season"], allk["fixture"], allk["team"], allk["t"]):
        tfix[(s_, f_, t_)] = tt
    # plain ratings (no normalising) of each side before each of its matches, for the normalising
    plain = {}
    for (s_, f_, t_), tt in tfix.items():
        plain[(s_, f_, t_)] = rate(t_, s_, tt)
    # the opponent's plain rating at each played match, keyed by the match and the side rated
    opp_plain = {}
    for s_, f_, t_, o_ in zip(tm["season"], tm["fixture"], tm["team"], tm["opp"]):
        opp_plain[(s_, f_, o_)] = plain.get((s_, f_, o_), (1.0, 1.0))
    out = {}
    for (s_, f_, t_), tt in tfix.items():
        out[(s_, f_, t_)] = rate(t_, s_, tt, opp_plain)
    v = np.array(list(out.values()))
    print(f"Team strength ratings by match: {len(out)} side-matches, attack 10-90% {np.percentile(v[:, 0], 10):.2f}-{np.percentile(v[:, 0], 90):.2f}, defence {np.percentile(v[:, 1], 10):.2f}-{np.percentile(v[:, 1], 90):.2f}")
    return out


def team_strength(df: pd.DataFrame, res: pd.DataFrame, web: dict | None = None) -> dict:
    """Team strength tab (user, 2 Jan 2027). Each club's attack and defence from 30% real goals, 35% xG, 35% npxG, its
    latest TEAM_HISTORY matches (half-life HL_TEAM), padded with TS_K_X / TS_K_G league-average matches; a club promoted
    since 2023-24 counts only its matches since it came up; this season's first TS_NORM_UNTIL matches of each club are
    divided by the opponent's rating and the venue. Each player the same way per 90: attack from his own goals, xG and
    npxG, defence from the goals and xGC of his side while he is on the pitch; his latest HISTORY_MATCHES matches at the
    club, then the club's latest CHAIN_CLUB matches and CHAIN_LEAGUE league-average matches (CHAIN_MATCH_MIN minutes
    each, twice that for real goals). The page weighs them with xMin 0B (the line-up expected) against the minutes in
    the club's matches (the usual line-up); defence only in goal, at the back or in holding/central midfield, as placed
    in the Premier League's line-ups."""
    h = df[~df["future"].astype(bool)].copy()
    h["minutes"] = pd.to_numeric(h["minutes"], errors="coerce").fillna(0.0)
    h["team"] = h["team"].astype(str)
    h["opp"] = h["opp"].astype(str)
    seasons = sorted(h["season"].astype(str).unique())
    cur_season = str(CURRENT_SEASON) if str(CURRENT_SEASON) in seasons else seasons[-1]
    teams_in = {s: set(h.loc[h["season"].astype(str) == s, "team"]) for s in seasons}
    def stint(team):  # the seasons of its current run in the league
        out = []
        for s in seasons[::-1]:
            if team in teams_in[s]:
                out.append(s)
            else:
                break
        return set(out)
    pen_core = "core_pen_scored" in h
    has = h["has_core"].astype(bool) if "has_core" in h else (h["core_pen_scored"].notna() if pen_core else pd.Series(False, index=h.index))
    pk_own = (h["core_pen_scored"].fillna(0) + h["core_pen_missed"].fillna(0)) if pen_core else pd.Series(0.0, index=h.index)
    h["pk"] = pk_own.where(has, np.nan)
    key = ["season", "fixture", "team"]
    tm = h.groupby(key, as_index=False).agg(t=("t", "first"), opp=("opp", "first"), home=("was_home", "first"),
                                            xg=("expected_goals", "sum"), pk=("pk", lambda x: x.sum(min_count=1)), gf=("gf", "first"))
    rate_pk = float(tm["pk"].mean()) if tm["pk"].notna().sum() > 100 else 0.12
    tm["pk"] = tm["pk"].fillna(rate_pk)
    tm["x"] = (tm["xg"] - 0.5 * PEN_XG * tm["pk"]).clip(lower=0)   # half xG, half npxG
    tm["xf"] = tm["xg"]                                             # xG in full, and non-penalty xG (shown apart)
    tm["xn"] = (tm["xg"] - PEN_XG * tm["pk"]).clip(lower=0)
    tm["g"] = pd.to_numeric(tm["gf"], errors="coerce")
    tm = tm.dropna(subset=["g"])
    ag = tm[["season", "fixture", "team", "x", "g", "pk", "xf", "xn"]].rename(columns={"team": "opp", "x": "xa", "g": "ga", "pk": "pka", "xf": "xfa", "xn": "xna"})
    tm = tm.merge(ag, on=["season", "fixture", "opp"], how="left").sort_values("t").reset_index(drop=True)
    tm["season"] = tm["season"].astype(str)
    lx, lg = float(tm["x"].mean()), float(tm["g"].mean())
    d_t = 0.5 ** (1 / HL_TEAM)

    def rating(rows, col_x, col_g):
        r = rows.sort_values("t").tail(TEAM_HISTORY)
        w = d_t ** np.arange(len(r))[::-1]
        W, X, G = float(w.sum()), float(w @ r[col_x].to_numpy(float)), float(w @ r[col_g].to_numpy(float))
        rx = (X + TS_K_X * lx) / (W + TS_K_X) / lx
        rg = (G + TS_K_G * lg) / (W + TS_K_G) / lg
        return {"x": rx, "g": rg, "mix": float(np.exp(TS_GOAL_W * np.log(rg) + (1 - TS_GOAL_W) * np.log(rx))), "w": W, "n": int(len(r))}

    cur_teams = sorted(teams_in.get(cur_season, set()))
    st_of = {t: stint(t) for t in set(tm["team"])}
    tm["in_stint"] = [s in st_of.get(t, set()) for s, t in zip(tm["season"], tm["team"])]
    # plain ratings first, for the normalising
    plain = {}
    for t, g in tm[tm["in_stint"]].groupby("team"):
        plain[t] = (rating(g, "x", "g")["mix"], rating(g, "xa", "ga")["mix"])
    # this season's first TS_NORM_UNTIL matches of each club: x / (opponent's rating x venue), scaled back to the same total
    tm["k"] = tm.groupby(["season", "team"]).cumcount()
    early = (tm["season"] == cur_season) & (tm["k"] < TS_NORM_UNTIL)
    hm = tm["home"].astype(int) == 1
    v_for = np.where(hm, tm.loc[hm, "x"].mean(), tm.loc[~hm, "x"].mean()) / lx
    v_ag = np.where(hm, tm.loc[hm, "xa"].mean(), tm.loc[~hm, "xa"].mean()) / lx
    opp_def = tm["opp"].map(lambda o: plain.get(o, (1.0, 1.0))[1]).astype(float)
    opp_att = tm["opp"].map(lambda o: plain.get(o, (1.0, 1.0))[0]).astype(float)
    f_for = pd.Series(np.where(early, opp_def * v_for, 1.0), index=tm.index)
    f_ag = pd.Series(np.where(early, opp_att * v_ag, 1.0), index=tm.index)
    for c, f in (("x", f_for), ("g", f_for), ("xa", f_ag), ("ga", f_ag), ("xfa", f_ag), ("xna", f_ag)):
        raw = tm.loc[early, c]
        nv = raw / f[early]
        sc = float(raw.sum() / nv.sum()) if nv.sum() > 0 else 1.0
        tm.loc[early, c] = nv * sc
        tm[f"f_{c}"] = np.where(early, f / sc, 1.0)
    fac = tm.set_index(key)[["f_x", "f_g", "f_xa", "f_ga"]].to_dict("index")

    # players: per match, at the club
    h["season"] = h["season"].astype(str)
    kk = list(zip(h["season"], h["fixture"], h["team"]))
    fx_ = np.array([fac.get(k, {}).get("f_x", 1.0) for k in kk])
    fg_ = np.array([fac.get(k, {}).get("f_g", 1.0) for k in kk])
    fxa = np.array([fac.get(k, {}).get("f_xa", 1.0) for k in kk])
    fga = np.array([fac.get(k, {}).get("f_ga", 1.0) for k in kk])
    pka = {(s, f, t): v for s, f, t, v in zip(tm["season"], tm["fixture"], tm["team"], tm["pka"])}
    on = h["minutes"].clip(upper=90) / 90
    own_pk = h["pk"].fillna(0.0)
    h["ax"] = (pd.to_numeric(h["expected_goals"], errors="coerce").fillna(0) - 0.5 * PEN_XG * own_pk).clip(lower=0) / fx_
    h["ag"] = pd.to_numeric(h["goals_scored"], errors="coerce").fillna(0) / fg_
    xgc = pd.to_numeric(h["expected_goals_conceded"], errors="coerce")
    gcc = pd.to_numeric(h["goals_conceded"], errors="coerce") if "goals_conceded" in h else pd.Series(np.nan, index=h.index)
    pk_against = np.array([pka.get(k, rate_pk) for k in kk], float)
    h["dx"] = (xgc - 0.5 * PEN_XG * np.nan_to_num(pk_against, nan=rate_pk) * on).clip(lower=0) / fxa
    h["dg"] = gcc / fga
    try:
        place = fm_start_positions(h)
    except Exception as e:
        print(f"Team strength: no line-up places ({e})")
        place = pd.Series(np.nan, index=h.index)
    h["start"] = place.notna()
    h["dpos"] = place.map(lambda v: (role_base(ROLE_OF(v)) in TS_DEF_ROLES) if pd.notna(v) else np.nan)
    d_p = 0.5 ** (1 / HL_LONG)
    m90 = CHAIN_MATCH_MIN / 90
    _known = lambda v: isinstance(v, (bool, np.bool_))
    _isdef = lambda v: _known(v) and bool(v)

    def chain(own, club_vals, lg_val, mult):
        """own: [(minutes/90, value)] newest first; club_vals: per match, newest first."""
        N = V = 0.0
        for k, (n, v) in enumerate(own):
            w = d_p ** k
            N += w * n
            V += w * v
        mm = len(own)
        cq = len(club_vals)
        if cq:
            w = d_p ** (mm + np.arange(cq))
            N += float(w.sum()) * m90 * mult
            V += float(w @ np.asarray(club_vals, float)) * m90 * mult
        w = float((d_p ** (mm + cq + np.arange(CHAIN_LEAGUE))).sum())
        N += w * m90 * mult
        V += w * lg_val * m90 * mult
        return V / N if N > 0 else np.nan

    # the current squads, from the coming matches
    fut = res.drop_duplicates(["pid"]) if "pid" in res else res.iloc[0:0]
    squad = {}
    for _, r in fut.iterrows():
        squad.setdefault(str(r["team"]), {})[r["pid"]] = r
    short = dict(zip(res["team"].astype(str), res["team_short"].astype(str))) if "team_short" in res else {}
    first_gw = int(res["GW"].min()) if len(res) else None
    nxt = res[res["GW"] == first_gw].drop_duplicates(["team", "fixture"]) if first_gw is not None else res.iloc[0:0]
    out = {"made": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%MZ"), "gw": first_gw, "season": cur_season,
           "league": {"x": round(lx, 4), "g": round(lg, 4)}, "settings": {"goalW": TS_GOAL_W, "kX": TS_K_X, "kG": TS_K_G,
           "history": TEAM_HISTORY, "halfLife": HL_TEAM, "normUntil": TS_NORM_UNTIL, "playerHistory": HISTORY_MATCHES,
           "playerHalfLife": HL_LONG, "club": CHAIN_CLUB, "leagueM": CHAIN_LEAGUE, "padMin": CHAIN_MATCH_MIN}, "teams": {}}
    d_w = 0.5 ** (1 / HL_TEAM)
    for t in cur_teams:
        st = st_of.get(t, {cur_season})
        g = tm[(tm["team"] == t) & tm["in_stint"]]
        att, dfn = rating(g, "x", "g"), rating(g, "xa", "ga")
        # user, 3 Jan 2027: defence from its real matches (latest TEAM_HISTORY, or all since it came up), then 38 made-up
        # matches at 1.3 x the league's average (goals, xG, npxG conceded), 10 minutes each, half-life HL_TEAM over the
        # whole chain, no other padding; b = 0.7 and 1.3 both shown
        r_ = g.sort_values("t").tail(TEAM_HISTORY)
        wr = d_t ** np.arange(len(r_))[::-1]
        wv = (d_t ** (len(r_) + np.arange(38))) * (10 / 90)   # 38 made-up matches (user, 3 Jan 2027; was 19)
        vch = {}
        # then padded (user, 3 Jan 2027): goals conceded with TS_K_G (8) league-average matches, the xG parts with TS_K_X (4)
        WW = float(wr.sum()) + float(wv.sum())
        chain_ = lambda col, avg, k=TS_K_X: (float(wr @ r_[col].to_numpy(float)) + float(wv.sum()) * 1.3 * avg + k * avg) / (WW + k) / avg
        lxf, lxn = float(tm["xf"].mean()), float(tm["xn"].mean())
        rx_, rg_, rf_, rn_ = chain_("xa", lx), chain_("ga", lg, TS_K_G), chain_("xfa", lxf), chain_("xna", lxn)
        vch["1.3"] = {"x": round(rx_, 4), "g": round(rg_, 4), "xg": round(rf_, 4), "npxg": round(rn_, 4),
                      "mix": round(float(np.exp(TS_GOAL_W * np.log(rg_) + (1 - TS_GOAL_W) * np.log(rx_))), 4),
                      "mixLog": round(float(np.exp(TS_GOAL_W * np.log(rg_) + (1 - TS_GOAL_W) / 2 * (np.log(rf_) + np.log(rn_)))), 4),
                      "per90": {"g": round(rg_ * lg, 3), "xg": round(rf_ * lxf, 3), "npxg": round(rn_ * lxn, 3)},
                      "league": {"g": round(lg, 3), "xg": round(lxf, 3), "npxg": round(lxn, 3)}}
        vch["share"] = round(float(wv.sum()) / (float(wr.sum()) + float(wv.sum())), 4)
        vch["shareX"] = {"real": round(float(wr.sum()) / (WW + TS_K_X), 4), "madeUp": round(float(wv.sum()) / (WW + TS_K_X), 4), "league": round(TS_K_X / (WW + TS_K_X), 4)}
        vch["shareG"] = {"real": round(float(wr.sum()) / (WW + TS_K_G), 4), "madeUp": round(float(wv.sum()) / (WW + TS_K_G), 4), "league": round(TS_K_G / (WW + TS_K_G), 4)}
        vch["n"] = int(len(r_))
        win = g.sort_values("t").tail(TEAM_HISTORY)
        age = {(s, f): i for i, (s, f) in enumerate(zip(win["season"][::-1], win["fixture"][::-1]))}
        club_x = win["x"].to_numpy(float)[::-1][:CHAIN_CLUB] / 11
        club_g = win["g"].to_numpy(float)[::-1][:CHAIN_CLUB] / 11
        club_xa = win["xa"].to_numpy(float)[::-1][:CHAIN_CLUB]
        club_ga = win["ga"].to_numpy(float)[::-1][:CHAIN_CLUB]
        last12 = {k for k, i in age.items() if i < 12}
        hp = h[(h["team"] == t) & h["season"].isin(st)].sort_values("t")
        players = []
        for pid, rows in hp.groupby("pid"):
            played = rows[rows["minutes"] > 0].tail(HISTORY_MATCHES).iloc[::-1]
            n = (played["minutes"] / 90).to_numpy(float)
            ra_x = chain(list(zip(n, played["ax"])), club_x, lx / 11, 1)
            ra_g = chain(list(zip(n, played["ag"])), club_g, lg / 11, 2)
            dpl = played[played["dx"].notna()]
            rd_x = chain(list(zip((dpl["minutes"] / 90).to_numpy(float), dpl["dx"])), club_xa, lx, 1)
            dpg = played[played["dg"].notna()]
            rd_g = chain(list(zip((dpg["minutes"] / 90).to_numpy(float), dpg["dg"])), club_ga, lg, 2)
            ra = float(np.exp(TS_GOAL_W * np.log(max(ra_g, 1e-6)) + (1 - TS_GOAL_W) * np.log(max(ra_x, 1e-6))))
            rd = float(np.exp(TS_GOAL_W * np.log(max(rd_g, 1e-6)) + (1 - TS_GOAL_W) * np.log(max(rd_x, 1e-6))))
            aw = dw = 0.0
            for s_, f_, m_, stt, dp in zip(rows["season"], rows["fixture"], rows["minutes"], rows["start"], rows["dpos"]):
                a_ = age.get((s_, f_))
                if a_ is None:
                    continue
                aw += d_w ** a_ * m_
                if stt and _isdef(dp):
                    dw += d_w ** a_ * m_
            rec = rows[rows["start"]]
            r12 = [_isdef(dp) for s_, f_, dp in zip(rec["season"], rec["fixture"], rec["dpos"]) if (s_, f_) in last12 and _known(dp)]
            if not r12:
                r12 = [_isdef(dp) for dp in rec["dpos"].tail(12) if _known(dp)]
            last = rows.iloc[-1]
            pos = str(last.get("position", ""))
            dshare = (sum(r12) / len(r12)) if r12 else (1.0 if pos in ("GK", "DEF") else 0.0)
            code = last.get("code")
            nm = (web or {}).get(int(code)) if pd.notna(code) else None
            players.append({"id": str(pid), "code": (int(code) if pd.notna(code) else None), "name": nm or str(last.get("name", pid)), "pos": pos,
                            "ra": round(ra, 4), "raX": round(ra_x, 4), "raG": round(ra_g, 4), "aw": round(aw, 1),
                            "rd": round(rd, 4), "rdX": round(rd_x, 4), "rdG": round(rd_g, 4), "dw": round(dw, 1), "dshare": round(dshare, 3),
                            "now": pid in squad.get(t, {})})
        # squad players with no match at the club yet: the club's and the league's figures
        for pid, r in squad.get(t, {}).items():
            if any(p["id"] == str(pid) for p in players):
                continue
            ra_x, ra_g = chain([], club_x, lx / 11, 1), chain([], club_g, lg / 11, 2)
            rd_x, rd_g = chain([], club_xa, lx, 1), chain([], club_ga, lg, 2)
            pos = str(r.get("position", ""))
            code = r.get("code")
            nm = (web or {}).get(int(code)) if pd.notna(code) else None
            players.append({"id": str(pid), "code": (int(code) if pd.notna(code) else None), "name": nm or str(r.get("name", pid)), "pos": pos,
                            "ra": round(float(np.exp(TS_GOAL_W * np.log(ra_g) + (1 - TS_GOAL_W) * np.log(ra_x))), 4), "raX": round(ra_x, 4), "raG": round(ra_g, 4), "aw": 0.0,
                            "rd": round(float(np.exp(TS_GOAL_W * np.log(rd_g) + (1 - TS_GOAL_W) * np.log(rd_x))), 4), "rdX": round(rd_x, 4), "rdG": round(rd_g, 4), "dw": 0.0,
                            "dshare": 1.0 if pos in ("GK", "DEF") else 0.0, "now": True})
        nx = nxt[nxt["team"].astype(str) == t]
        out["teams"][short.get(t, t)] = {
            "name": t, "promoted": len(st) < len(seasons) and seasons[0] not in st, "seasons": sorted(st),
            "normalised": int(min(TS_NORM_UNTIL, int(((tm["team"] == t) & (tm["season"] == cur_season)).sum()))),
            "att": {k: round(v, 4) if isinstance(v, float) else v for k, v in att.items()},
            "def": {k: round(v, 4) if isinstance(v, float) else v for k, v in dfn.items()}, "defVirtual": vch,
            "next": [{"opp": str(r["opp_short"]) if "opp_short" in r else str(r["opp"]), "home": bool(r["was_home"])} for _, r in nx.iterrows()],
            "players": players}
    return out


def export_site(data_dir: Path, seasons: list[str], horizon: int, out_dir: Path, offline: bool) -> None:
    res, df = predict_frame(data_dir, seasons, horizon, offline, with_history=True)
    # FPL marks players who have left the club (or are out on loan) as unavailable: drop them from the site.
    gone = res["status"] == "u"
    left = res.loc[gone].drop_duplicates("pid")
    print(f"Removed {len(left)} unavailable players, e.g. " + ", ".join(f'{n} ({str(w)[:40]})' for n, w in zip(left["web_name"].head(8), left["news"].head(8))))
    res = res[~gone]
    # Minutes actually played in every gameweek of this season so far, one entry per match.
    played = df[(df["season"] == CURRENT_SEASON) & ~df["future"]].sort_values(["kickoff_time", "fixture"])
    past_gws = sorted(int(g) for g in played["GW"].dropna().unique() if int(g) < int(res["GW"].min()))[-PAST_GWS:]
    past = {pid: {str(int(gw)): [int(round(m)) for m in gg["minutes"].fillna(0)] for gw, gg in g.groupby("GW") if int(gw) in past_gws}
            for pid, g in played[played["GW"].isin(past_gws)].groupby("pid")}
    # Opponent of each of those matches, written like upcoming ones: capitals at home, lower case away.
    short_of = dict(zip(res["team"].astype(str), res["team_short"].astype(str)))
    short_of.update(dict(zip(res["opp"].astype(str), res["opp_short"].astype(str))) if "opp" in res else {})
    lab = lambda o, h: (short_of.get(str(o), str(o)[:3]).upper() if h else short_of.get(str(o), str(o)[:3]).lower())
    past_opp = {pid: {str(int(gw)): [lab(o, h) for o, h in zip(gg["opp"], gg["was_home"])] for gw, gg in g.groupby("GW")}
                for pid, g in played[played["GW"].isin(past_gws)].groupby("pid")}
    # Why a played-gameweek 0 was left out of the formula: "i" injury or other absence, "b" ban (yellow cards or red).
    why = pd.Series("", index=played.index)
    why[played["minutes"].fillna(0).eq(0) & played.get("inj_skip", pd.Series(False, index=played.index)).fillna(False).astype(bool)] = "m" if RED_SIMPLE else "i"
    if SQUAD_SKIP:
        why[played["minutes"].fillna(0).eq(0) & played.get("squad_out", pd.Series(False, index=played.index)).fillna(False).astype(bool) & why.eq("")] = "a"
    if not RED_SIMPLE:
        why[played.get("yellow_ban", pd.Series(False, index=played.index)).fillna(False).astype(bool)] = "b"
    why[played.get("rotate_skip", pd.Series(False, index=played.index)).fillna(False).astype(bool) & why.eq("")] = "o"
    # "h": the match he got hurt in, before a logged injury; "m": a match in an absence the admin added by hand
    why[played.get("inj_hurt", pd.Series(False, index=played.index)).fillna(False).astype(bool)] = "h"
    why[played.get("inj_rest", pd.Series(False, index=played.index)).fillna(False).astype(bool)] = "r"
    why[played.get("gk_cover", pd.Series(False, index=played.index)).fillna(False).astype(bool)] = "g"
    why[played["minutes"].fillna(0).gt(0) & played.get("inj_skip", pd.Series(False, index=played.index)).fillna(False).astype(bool) & why.eq("")] = "m"
    # "d": flagged doubtful now, the match he got hurt in and the ones since that he missed (see doubtful_minutes)
    cut = res.drop_duplicates("pid").set_index("pid")["flag_cut"] if "flag_cut" in res else pd.Series(dtype=object)
    cut = cut[cut.notna()]
    if len(cut) and not RED_SIMPLE:
        kick = pd.to_datetime(played["kickoff_time"], utc=True, errors="coerce", format="ISO8601")
        cutt = pd.to_datetime(played["pid"].map(cut), utc=True, errors="coerce", format="ISO8601")
        cov = played.get("fm_cov", pd.Series(False, index=played.index)).fillna(False).astype(bool)
        dmask = cutt.notna() & (((kick == cutt) & ~cov & played["minutes"].fillna(0).lt(90)) | ((kick > cutt) & played["minutes"].fillna(0).eq(0))) & why.eq("")
        why[dmask] = "d"
    note = played.get("inj_note", pd.Series("", index=played.index)).fillna("").astype(str).copy()
    for _, g in played.groupby("pid"):
        left, red_gw, k = 0, None, 0
        counted = []
        for i, mins, red, gw in zip(g.index, g["minutes"].fillna(0), g["red_cards"].fillna(0), g["GW"]):
            if red > 0:
                left, red_gw, k = MAX_BAN_MATCHES, int(gw), 0
                last5 = np.array(counted[-len(MINUTE_WEIGHTS):][::-1], float)
                usual_now = float(np.dot(last5, MINUTE_WEIGHTS[:len(last5)]) / MINUTE_WEIGHTS[:len(last5)].sum()) if len(last5) else 0.0
                if why[i] == "" and len(last5) and mins >= usual_now:
                    counted.append(float(mins))  # sent off after his usual minutes: counted, not flagged
                elif why[i] == "":
                    why[i] = "c"  # sent off: the match itself is left out of the formula too (see ai_minutes)
                    note[i] = f"Sent off in this match: a red card after playing {int(mins)} minutes"
            elif left > 0 and mins == 0 and not RED_SIMPLE:
                k += 1
                why[i], left = "b", left - 1
                if not note[i]:
                    note[i] = f"Banned after his red card in GW{red_gw}: match {k} of the ban"
            else:
                left = 0
                if why[i] == "":
                    counted.append(float(mins))
    yb = played.get("yellow_ban", pd.Series(False, index=played.index)).fillna(False).astype(bool)
    note[yb & why.eq("b") & note.eq("")] = "Banned for reaching the yellow card limit (5 by GW19, 10 by GW32)"
    if len(cut):
        news_now = res.drop_duplicates("pid").set_index("pid")["news"] if "news" in res else pd.Series(dtype=object)
        dn = why.eq("d") & note.eq("")
        note[dn] = played.loc[dn].apply(lambda r: (f"Flagged doubtful now ({news_now.get(r['pid'], '')}): "
                                                  + (f"the match he got hurt in, played {int(r['minutes'] or 0)} minutes" if (r["minutes"] or 0) > 0
                                                     else "a match missed since he got hurt")), axis=1)
    note[why.eq("i") & note.eq("")] = "Injured or unavailable (FPL flag), 0 minutes"
    note[why.eq("o") & note.eq("")] = f"Rotate: on the bench after {ROTATE_STREAK}+ starts in a row, usual {ROTATE_MIN_USUAL:g}+, in the busy GW{ROTATE_GWS[0]}-{ROTATE_GWS[-1]} (a rest, not a drop)"
    # Any other match the Usual minutes do not use, among its latest 5, in red too: a player out now has his 0s since
    # the absence began left out (the formula runs on the matches before it).
    back = res.drop_duplicates("pid").set_index("pid")["from_return"].fillna(False).astype(bool) if "from_return" in res else pd.Series(dtype=bool)
    admin_set = set(res.loc[res["admin_min"].notna(), "pid"]) if "admin_min" in res else set()
    for pid, g in played[played["minutes"].notna()].groupby("pid"):
        if pid in admin_set:
            continue
        idx = [i for i in g.index if why[i] == ""]
        if back.get(pid, False) and not RED_SIMPLE:
            while idx and float(played.at[idx[-1], "minutes"] or 0) == 0:
                i = idx.pop()
                why[i] = "x"
                note[i] = "0 minutes while he is out now: the Usual minutes use the matches before this absence"
    note[why.eq("")] = ""
    played = played.assign(why=why, why_note=note)
    past_why = {pid: {str(int(gw)): list(gg["why"]) for gw, gg in g.groupby("GW") if gg["why"].ne("").any()}
                for pid, g in played[played["GW"].isin(past_gws)].groupby("pid")}
    past_note = {pid: {str(int(gw)): list(gg["why_note"]) for gw, gg in g.groupby("GW") if gg["why"].ne("").any()}
                 for pid, g in played[played["GW"].isin(past_gws)].groupby("pid")}
    # Last season's run-in (GW BEACH_FROM_GW-38), shown while this season has fewer than 6 played gameweeks (those
    # matches still feed xMin): keys "L34".."L38"; a match left out of the formula in red ("e" = Beach).
    prev_s = sorted(s_ for s_ in df["season"].dropna().unique() if s_ < CURRENT_SEASON)
    prev_gws = []
    if prev_s and BEACH_FROM_GW and len(past_gws) < len(MINUTE_WEIGHTS):
        pv = df[(df["season"] == prev_s[-1]) & ~df["future"] & (df["GW"] >= BEACH_FROM_GW) & df["pid"].isin(set(res["pid"]))].sort_values(["kickoff_time", "fixture"])
        prev_gws = sorted(int(g) for g in pv["GW"].dropna().unique())
        b_ = lambda c: pv.get(c, pd.Series(False, index=pv.index)).fillna(False).astype(bool)
        z_ = pv["minutes"].fillna(0).eq(0)
        pw = pd.Series("", index=pv.index)
        pw[skipped(pv)] = "m"
        pw[b_("hist_skip") & z_] = "i"
        if SQUAD_SKIP: pw[b_("squad_out") & z_] = "a"
        pw[b_("yellow_ban")] = "b"
        pw[b_("beach_skip")] = "e"
        pw[b_("rotate_skip")] = "o"
        pn = pd.Series("", index=pv.index)
        pn[pw.eq("e")] = "Beach: last season's run-in (GW34-38), these minutes would pull his xMin down"
        pn[pw.eq("o")] = f"Rotate: on the bench after {ROTATE_STREAK}+ starts in a row, usual {ROTATE_MIN_USUAL:g}+, in the busy GW{ROTATE_GWS[0]}-{ROTATE_GWS[-1]} (a rest, not a drop)"
        pn[pw.eq("m")] = "Injured or otherwise unavailable"
        if "team_short" in pv:
            short_of.update({k: v for k, v in zip(pv["team"].astype(str), pv["team_short"]) if k not in short_of and isinstance(v, str) and v})
        if "opp_short" in pv and "opp" in pv:
            short_of.update({k: v for k, v in zip(pv["opp"].astype(str), pv["opp_short"]) if k not in short_of and isinstance(v, str) and v})
        for pid, g in pv.groupby("pid"):
            for gw, gg in g.groupby("GW"):
                k = f"L{int(gw)}"
                past.setdefault(pid, {})[k] = [int(round(m)) for m in gg["minutes"].fillna(0)]
                past_opp.setdefault(pid, {})[k] = [lab(o, h) for o, h in zip(gg["opp"], gg["was_home"])] if "opp" in gg else []
                if pw[gg.index].ne("").any():
                    past_why.setdefault(pid, {})[k] = list(pw[gg.index])
                    past_note.setdefault(pid, {})[k] = list(pn[gg.index])
    usual = usual_minutes(res)
    res = res.assign(min_usual=usual["min"])
    prof = pitch_profile(res)
    res = res.assign(pit_start=prof["start"].fillna(0), pit_last=prof["last"].fillna(0), pit_ms=prof["ms"].fillna(0), pit_mb=prof["mb"].fillna(0))
    # This season so far, for the Statistics page and the player popup
    try:  # real (Opta) assists of each match, from the kept goal lists (NaN where the match is not in them)
        ra_all = real_assists(df)
    except Exception as e:
        print(f"Real assists for the Statistics page not read ({e})")
        ra_all = pd.Series(np.nan, index=df.index)
    num = lambda c: pd.to_numeric(played[c], errors="coerce").fillna(0) if c in played else pd.Series(0.0, index=played.index)
    cur = pd.DataFrame({"pid": played["pid"], "GW": played["GW"], "mins": num("minutes"), "starts": num("starts"), "xg": num("expected_goals"), "xa": num("expected_assists"),
                        "dc": num("defensive_contribution"), "goals": num("goals_scored"), "assists": num("assists"), "pts": num("total_points"),
                        "bonus": num("bonus"), "bps": num("bps"), "saves": num("saves"), "pensave": num("penalties_saved"),
                        "xgot": num("core_xgot"), "pens": num("core_pen_scored") + num("core_pen_missed"), "peng": num("core_pen_scored"), "penm": num("penalties_missed"),
                        "ra": pd.to_numeric(ra_all.reindex(played.index), errors="coerce"), "has_core": played.get("has_core", pd.Series(False, index=played.index)).fillna(False).astype(bool),
                        "yc": num("yellow_cards"), "rc": num("red_cards"),
                        "cs": num("clean_sheets") if "clean_sheets" in played else (num("minutes").ge(60) & num("ga").eq(0)).astype(float)})
    cur["apps"] = (cur["mins"] > 0).astype(float)
    # matches he reached his DefCon threshold in (the 2 points)
    thr_c = played["position"].map(DEFCON_THRESHOLD).fillna(99).to_numpy(float) if "position" in played else np.full(len(cur), 99.0)
    cur["dch"] = ((cur["mins"] > 0) & (cur["dc"] >= thr_c)).astype(float)
    last_gw = int(cur["GW"].max()) if len(cur) else 0
    season_stats = {}
    def _season_assists(g):  # Real assists (Opta, the ones FPL scored too) and Fantasy assists, over the matches with known goals
        k = g["ra"].notna()
        if not k.any():
            return {"ra": None, "fa": None}
        real = np.minimum(g.loc[k, "ra"].to_numpy(float), g.loc[k, "assists"].to_numpy(float))
        return {"ra": int(real.sum()), "fa": int(g.loc[k, "assists"].sum() - real.sum())}
    for pid, g in cur.groupby("pid"):
        t = g.sum(numeric_only=True)
        n90 = t["mins"] / 90
        per = lambda v: round(float(v / n90), 2) if n90 > 0 else None
        npxg = max(0.0, float(t["xg"] - NPXG_PEN * t["pens"]))  # penalties taken at Opta's 0.79 xG each
        core = bool(g["has_core"].any())
        season_stats[pid] = {"apps": int(t["apps"]), "starts": int(t["starts"]), "mins": int(t["mins"]), "goals": int(t["goals"]), "assists": int(t["assists"]),
                             "gi": int(t["goals"] + t["assists"]), "pts": int(t["pts"]), "ppm": round(float(t["pts"] / t["apps"]), 2) if t["apps"] else None,
                             "gwPts": int(g.loc[g["GW"] == last_gw, "pts"].sum()), "bonus": int(t["bonus"]), "bps": int(t["bps"]), "cs": int(t["cs"]),
                             "saves": int(t["saves"]), "pensave": int(t["pensave"]),
                             "xg": round(float(t["xg"]), 2), "xa": round(float(t["xa"]), 2), "xgi": round(float(t["xg"] + t["xa"]), 2),
                             "npxg": round(npxg, 2) if core else None, "npxgxa": round(npxg + float(t["xa"]), 2) if core else None,
                             "xgot": round(float(t["xgot"]), 2) if core else None,
                             "dc": int(t["dc"]), "xg90": per(t["xg"]), "xa90": per(t["xa"]), "xgi90": per(t["xg"] + t["xa"]),
                             "npxgxa90": per(npxg + t["xa"]) if core else None, "dc90": per(t["dc"]), "matches": int(len(g)), "lastGw": last_gw,
                             "yc": int(t["yc"]), "rc": int(t["rc"]), "dch": int(t["dch"]),
                             "peng": int(t["peng"]) if core else None, **_season_assists(g)}
    # each match of this season, for the Statistics page (gameweek range, the player's matches): SEASON_KEYS order
    opp_lab = pd.Series([lab(o, h) for o, h in zip(played["opp"], played["was_home"])], index=played.index) if "opp" in played else pd.Series("", index=played.index)
    cur["opp"] = opp_lab
    def match_rows(frame: pd.DataFrame, cc: pd.DataFrame) -> dict:
        out = {}
        for pid, g in cc.groupby("pid"):
            out[pid] = [[int(r.GW), r.opp, int(r.mins), int(r.starts), int(r.pts), int(r.goals), int(r.assists), round(float(r.xg), 2), round(float(r.xa), 2),
                         round(float(r.xgot), 2) if r.has_core else None, int(r.pens) if r.has_core else None, int(r.dc), int(r.bonus), int(r.bps), int(r.cs),
                         int(r.saves), int(r.pensave), int(r.yc), int(r.rc),
                         int(r.shots) if r.has_core else None, int(r.kp) if r.has_core else None,
                         int(r.sot) if r.has_core else None, int(r.peng) if r.has_core else None,
                         None if pd.isna(r.ra) else int(round(r.ra)), int(r.penm)] for r in g.itertuples()]
        return out
    # penalties out of shots and shots on target (a penalty taken is a shot; a scored or saved one is on target)
    cur["shots"] = (num("core_shots") - num("core_pen_scored") - num("core_pen_missed")).clip(lower=0)
    cur["kp"], cur["sot"] = num("core_kp"), (num("core_sot") - num("core_pen_scored") - num("core_pen_missed")).clip(lower=0)
    season_rows = match_rows(played, cur)
    # the past seasons too (same columns), for the Statistics page: the last STAT_PAST_SEASONS before this one
    past_seasons = sorted((s_ for s_ in df["season"].unique() if s_ < CURRENT_SEASON), reverse=True)[:STAT_PAST_SEASONS] if "season" in df else []
    past_rows = {}
    for ps in past_seasons:
        pv = df[(df["season"] == ps) & ~df["future"] & df["minutes"].notna()].sort_values(["kickoff_time", "fixture"])
        nm = lambda c, pv=pv: pd.to_numeric(pv[c], errors="coerce").fillna(0) if c in pv else pd.Series(0.0, index=pv.index)
        pc = pd.DataFrame({"pid": pv["pid"], "GW": pv["GW"], "mins": nm("minutes"), "starts": nm("starts"), "xg": nm("expected_goals"), "xa": nm("expected_assists"),
                           "dc": nm("defensive_contribution"), "goals": nm("goals_scored"), "assists": nm("assists"), "pts": nm("total_points"),
                           "bonus": nm("bonus"), "bps": nm("bps"), "saves": nm("saves"), "pensave": nm("penalties_saved"),
                           "xgot": nm("core_xgot"), "pens": nm("core_pen_scored") + nm("core_pen_missed"), "peng": nm("core_pen_scored"), "penm": nm("penalties_missed"),
                           "ra": pd.to_numeric(ra_all.reindex(pv.index), errors="coerce"),
                           "has_core": pv.get("has_core", pd.Series(False, index=pv.index)).fillna(False).astype(bool),
                           "yc": nm("yellow_cards"), "rc": nm("red_cards"),
                           "cs": nm("clean_sheets") if "clean_sheets" in pv else (nm("minutes").ge(60) & nm("ga").eq(0)).astype(float),
                           "shots": (nm("core_shots") - nm("core_pen_scored") - nm("core_pen_missed")).clip(lower=0), "kp": nm("core_kp"),
                           "sot": (nm("core_sot") - nm("core_pen_scored") - nm("core_pen_missed")).clip(lower=0)})
        pc["opp"] = [lab(o, h) for o, h in zip(pv["opp"], pv["was_home"])] if "opp" in pv else ""
        past_rows[ps] = match_rows(pv, pc)
    players: dict[str, dict] = {}
    for r in res.sort_values(["GW", "fixture"]).to_dict("records"):
        p = players.setdefault(r["pid"], {
            "id": r["pid"], "name": r["web_name"], "fullName": r["name"], "team": r["team_short"], "position": r["position"],
            "price": float(r["value"]) / 10, "status": r["status"] if isinstance(r["status"], str) else "a",
            "news": r["news"] if isinstance(r["news"], str) else "",
            "w5Min": None if pd.isna(r["w5_min"]) else round(float(r["w5_min"]), 1),
            "role": r["role"], "places": FM_PLACES.get(r["pid"]), "oopShare": FM_SHARE.get(r["pid"]), "box90": None if pd.isna(r["role_box90"]) else round(float(r["role_box90"]), 2),
            "xgi90": None if pd.isna(r["role_xgi90"]) else round(float(r["role_xgi90"]), 3),
            "minUsual": round(float(r["min_usual"]), 1),
            "ycWarn": YC_WARN.get(r["pid"]),
            # his record as the model weighs it (latest 38 matches, half-life 12): sums, for the xPoints pop-up
            "dec": decayed_record(r),
            # his minutes in his recent 60+ matches and in his recent 1-59 matches (null if none in his last 6)
            "min60": None if pd.isna(r.get("m60_raw", np.nan)) else round(float(r["m60_raw"]), 1),
            "min1": None if pd.isna(r.get("m1_raw", np.nan)) else round(float(r["m1_raw"]), 1),
            "min6089": None if pd.isna(r.get("m6089_raw", np.nan)) else round(float(r["m6089_raw"]), 1),
            "p60Usual": None if pd.isna(r.get("p60_usual", np.nan)) else round(float(r["p60_usual"]), 3),
            "p1Usual": None if pd.isna(r.get("p1_usual", np.nan)) else round(float(r["p1_usual"]), 3),
            "minModel": round(float(r["min_model"]), 1) if "min_model" in r and pd.notna(r["min_model"]) else None,
            "adminMin": None if pd.isna(r.get("admin_min", np.nan)) else round(float(r["admin_min"])), "minNote": r["min_note"] if isinstance(r["min_note"], str) else "",
            "returnGw": None if pd.isna(r["return_gw"]) else int(r["return_gw"]), "pastMin": past.get(r["pid"], {}), "pastOpp": past_opp.get(r["pid"], {}), "pastWhy": past_why.get(r["pid"], {}), "pastNote": past_note.get(r["pid"], {}), "byGw": {},
            # penalty order and miss rate, so the site can move penalties to the next taker when minutes are edited
            "penOrder": None if pd.isna(pd.to_numeric(r.get("pen_order"), errors="coerce")) else int(pd.to_numeric(r["pen_order"], errors="coerce")),
            "fkOrder": None if pd.isna(pd.to_numeric(r.get("fk_order"), errors="coerce")) else int(pd.to_numeric(r["fk_order"], errors="coerce")),
            "cornerOrder": None if pd.isna(pd.to_numeric(r.get("corner_order"), errors="coerce")) else int(pd.to_numeric(r["corner_order"], errors="coerce")),
            "penMiss": round(float(r["pen_miss_rate"]), 4) if pd.notna(r.get("pen_miss_rate")) else None,
            # Start (6-5-4-3-2-1 over his last 6 matches) and his minutes when starting and not, for penalty shares
            "pitch": {"start": round(float(r["pit_start"]), 3), "last": int(r["pit_last"]), "ms": round(float(r["pit_ms"]), 1), "mb": round(float(r["pit_mb"]), 1)},
            "season": season_stats.get(r["pid"]), "seasonGw": season_rows.get(r["pid"], []), "pastGw": {ps: rows_.get(r["pid"], []) for ps, rows_ in past_rows.items() if rows_.get(r["pid"])}})
        g = p["byGw"].setdefault(str(int(r["GW"])), {"xpts": 0.0, "xmin": 0.0, "mins": [], "xg": 0.0, "xa": 0.0, "opp": [], "parts": {}, "full": {}, "lg": 0.0, "la": 0.0, "ly": 0.0, "lr": 0.0, "lps": 0.0, "lpm": 0.0, "log": 0.0, "xSaves": 0.0, "xConceded": 0.0, "bonus": 0.0, "xDefcon": 0.0, "xBps": 0.0, "noCs": 1.0, "noDef": 1.0, "noApp": 1.0, "no60": 1.0, "noFull": 1.0})
        for k in ("xpts", "xmin", "xg", "xa"):
            g[k] = round(g[k] + float(r[k]), 3)
        g["mins"].append(round(float(r["xmin"]), 1))
        g.setdefault("us", []).append(round(float(r["min_usual"]), 1))
        g["x0"] = round(g.get("x0", 0.0) + float(r["xmin0"] if pd.notna(r.get("xmin0")) else r["xmin"]), 1)  # the formula's xMin alone (xMin 2 uses it)  # his usual minutes for this match (built up), for the site's own rolling
        # per match: fixture, his share of team penalties while on the pitch, team penalties per match
        g.setdefault("fx", []).append(int(r["fixture"]))
        g.setdefault("pc", []).append(round(float(r["pen_cond_used"]), 4))
        g.setdefault("tp", []).append(round(float(r["team_pens"]), 4))
        # per match: the team's expected goals conceded and his DefCon log-odds over 90 (the site redoes clean sheet,
        # goals conceded and DefCon for minutes the viewer sets)
        g.setdefault("cc", []).append(round(float(r["concs90"] if "concs90" in r else r["conc90"]), 3))
        g.setdefault("m60", []).append(round(float(r["m60"]), 1))
        g.setdefault("dp", []).append(round(float(r["p_defcon"]), 4))
        g.setdefault("dm", []).append(round(float(r["dc_mu90"]), 3))  # the same as expected actions over 90
        if isinstance(r.get("euro_note"), str) and r["euro_note"]:
            g.setdefault("euro", []).append(r["euro_note"])  # e.g. "UCL 3d": a European match 3 days before
        for name in ("goal", "assist", "bonus", "cs", "conceded", "saves", "pensave", "penmiss", "own", "defcon", "cards"):
            g["full"][name] = round(g["full"].get(name, 0.0) + float(r[f"full_{name}"]), 3)
        g["full"]["xg"] = round(g["full"].get("xg", 0.0) + float(r["g90"]), 3)
        g["full"]["xa"] = round(g["full"].get("xa", 0.0) + float(r["a90"]), 3)
        g["lg"] += float(r["g90"])
        g["la"] += float(r["a90"])
        g["lfa"] = g.get("lfa", 0.0) + float(r.get("fa90", 0.0) or 0.0)  # the Fantasy assists inside it (the rest are Real assists)
        g["ly"] += float(r["y90"])
        g["lr"] += float(r["r90"])
        g["lps"] += float(r["ps90"])
        g["lpm"] += float(r["pm90"])
        g["log"] += float(r["og90"])
        g["xSaves"] += float(r["saves90"])
        g["xConceded"] += float(r["conc90"])
        g["bonus"] += float(r["bonus90"])
        g["xDefcon"] += float(r["dc90"])
        g["xBps"] += float(r["bps90"])
        g["noCs"] *= 1 - float(r["p_cs"])
        g["noDef"] *= 1 - float(r["p_defcon"])
        g["noApp"] *= 1 - float(r["p_play"])
        ban = float(r.get("yc_ban_risk", 0) or 0)
        if ban > 0:  # chance he misses this match through a yellow-card ban (one yellow short); the planner uses it
            g["ban"] = round(max(g.get("ban", 0.0), ban), 4)
        g["no60"] *= 1 - float(r["p_60"])
        g["noFull"] *= 1 - float(r["p_full"])
        g["opp"].append(str(r["opp_short"]).upper() if r["was_home"] else str(r["opp_short"]).lower())
        # each match on its own (the Chance page shows one row per match in a double gameweek)
        e1 = lambda x: round(float(1 - np.exp(-x)), 5)
        g.setdefault("byMatch", []).append({
            "opp": g["opp"][-1], "pApp1": round(float(r["p_play"]), 4), "pApp60": round(float(r["p_60"]), 4), "pFull": round(float(r["p_full"]), 4),
            "xGoals": round(float(r["g90"]), 3), "xAssists": round(float(r["a90"]), 3), "pAssist": e1(r["a90"]),
            "xFantasyA": round(float(r.get("fa90", 0.0) or 0.0), 3), "xRealA": round(float(r["a90"]) - float(r.get("fa90", 0.0) or 0.0), 3),
            "pCs": round(float(r["p_cs"]), 4), "xConceded": round(float(r["conc90"]), 3), "pDefcon": round(float(r["p_defcon"]), 4),
            "xDefcon": round(float(r["dc90"]), 2), "xSaves": round(float(r["saves90"]), 3), "pPenSave": e1(r["ps90"]),
            "pOwnGoal": e1(r["og90"]), "pRed": e1(r["r90"]), "pYellow": e1(r["y90"]), "xBps": round(float(r["bps90"]), 1),
            "bonus": round(float(r["bonus90"]), 3), "pPenMiss": e1(r["pm90"])})
        for col, name in PART_NAMES.items():
            g["parts"][name] = round(g["parts"].get(name, 0.0) + float(r[col]), 3)
    # Chance of at least one goal/assist/clean sheet in the gameweek if he plays every minute.
    for p in players.values():
        for g in p["byGw"].values():
            g["xGoals"], g["xAssists"] = round(g["lg"], 3), round(g["la"], 3)
            fa = g.pop("lfa", 0.0)
            g["xFantasyA"], g["xRealA"] = round(fa, 3), round(g["la"] - fa, 3)
            g["pScore"] = round(1 - np.exp(-g.pop("lg")), 4)
            g["pAssist"] = round(1 - np.exp(-g.pop("la")), 4)
            g["pCs"] = round(1 - g.pop("noCs"), 4)
            g["pDefcon"] = round(1 - g.pop("noDef"), 4)
            g["pApp1"] = round(1 - g.pop("noApp"), 4)
            g["pApp60"] = round(1 - g.pop("no60"), 4)
            g["pFull"] = round(1 - g.pop("noFull"), 4)  # PlayFull: chance he plays the full 90
            g["pYellow"] = round(1 - np.exp(-g.pop("ly")), 4)
            g["pRed"] = round(1 - np.exp(-g.pop("lr")), 5)
            g["pPenSave"] = round(1 - np.exp(-g.pop("lps")), 5)
            g["pPenMiss"] = round(1 - np.exp(-g.pop("lpm")), 5)
            g["pOwnGoal"] = round(1 - np.exp(-g.pop("log")), 5)
            g["xSaves"], g["xConceded"] = round(g["xSaves"], 3), round(g["xConceded"], 3)
            g["bonus"] = round(g["bonus"], 3)
            g["xDefcon"], g["xBps"] = round(g["xDefcon"], 2), round(g["xBps"], 1)
            if len(g.get("byMatch", [])) < 2:
                g.pop("byMatch", None)
    payload = {"gws": sorted(int(g) for g in res["GW"].unique()), "pastGws": past_gws, "prevGws": prev_gws, "prevSeason": (prev_s[-1] if prev_s else None),
               "season": CURRENT_SEASON, "pastSeasons": past_seasons,
               "dcSize": DC_SIZE, "players": list(players.values()),
               "updatedAt": int(time.time() * 1000), "warnings": []}
    payload["setPieces"] = set_piece_table(res, payload["gws"][0])
    try:  # penalties taken out of order, for the Admin page
        pens = load_admin_pens()
        payload["penCheck"] = pen_check(df, res, pens)
        now = res.sort_values(["GW", "fixture"]).drop_duplicates("pid")
        payload["penOrders"] = {str(t): {"fpl": [r["web_name"] for _, r in g.assign(o=pd.to_numeric(g["pen_order_fpl"], errors="coerce")).dropna(subset=["o"]).sort_values("o").iterrows()],
                                         "now": [r["web_name"] for _, r in g.assign(o=pd.to_numeric(g["pen_order"], errors="coerce")).dropna(subset=["o"]).sort_values("o").iterrows()]}
                                for t, g in now.groupby("team_short")} if "pen_order_fpl" in now else {}
    except Exception as e:  # never stop the site for this
        print(f"Penalty check not written ({e})")
    payload["setPiecesByGw"] = {str(g): set_piece_table(res, g) for g in payload["gws"]}  # every gameweek, for the GW picker
    # who started together among each club's listed penalty takers (the site moves penalties with them when minutes change)
    to_short = dict(zip(res["team"].astype(str), res["team_short"].astype(str)))
    payload["penPatterns"] = {}
    for (team, ids), pats in PEN_PATTERNS.items():
        payload["penPatterns"].setdefault(to_short.get(str(team), str(team)), []).append({"ids": list(ids), "pats": [[round(w, 4), [int(f) for f in fl]] for w, fl in pats]})
    first_rows = res[res["GW"] == payload["gws"][0]]
    payload["roleMedians"] = {pos: {"box90": round(float(first_rows[f"med_role_box90_{pos}"].iloc[0]), 2), "xgi90": round(float(first_rows[f"med_role_xgi90_{pos}"].iloc[0]), 3)}
                              for pos in ("MID", "FWD") if len(first_rows) and pd.notna(first_rows[f"med_role_box90_{pos}"].iloc[0])}
    oop = first_rows[first_rows["role"] != first_rows["position"]].drop_duplicates("pid")
    print(f"Out of position: {len(oop)} players, medians {payload['roleMedians']}")
    for _, r in oop.sort_values("role_xgi90", ascending=False).head(15).iterrows():
        print(f'  OOP {r["web_name"]} ({r["team_short"]}) {r["position"]} plays as {r["role"]}: box touches/90 {r["role_box90"]:.1f}, npxGI/90 {r["role_xgi90"]:.2f}, goals/90 {r["g90"]:.3f}')
    for t in payload["setPieces"]["teams"]:
        print(f'Set pieces {t["team"]} ({t["penRate"]:.3f} pens/match): ' + "; ".join(f'{p["order"]}.{p["name"]} {p["adjMin"]:.0f}m {p["share"]:.0%}' for p in t["pens"])
              + " | FK " + ", ".join(x["name"] for x in t["fk"][:2]) + " | corners " + ", ".join(x["name"] for x in t["corners"][:2]))
    source = Path(__file__).resolve().parent / "site"
    shutil.copytree(source, out_dir, dirs_exist_ok=True)
    if XMIN0B_FILE.exists():   # for the Test: xPoints (xMin 0B) page (31 Dec 2026; was xMin 2's xmin_final.json)
        shutil.copy(XMIN0B_FILE, out_dir / "xmin_0b.json")
    # Stamp script and style links with this build, so browsers fetch the new files instead of a cached copy.
    for page in out_dir.glob("*.html"):
        page.write_text(re.sub(r'((?:src|href)="[\w.-]+\.(?:js|css))"', rf'\1?v={payload["updatedAt"]}"', page.read_text(encoding="utf-8")), encoding="utf-8")
    if INJURY_LOG.exists() or ADMIN_INJURIES.exists():
        log = json.loads(INJURY_LOG.read_text(encoding="utf-8")) if INJURY_LOG.exists() else []
        (out_dir / "injury_log.json").write_text(json.dumps(merged_injuries(log, load_admin_injuries()), ensure_ascii=False), encoding="utf-8")
    try:
        (out_dir / "fdr.json").write_text(json.dumps(fdr_table(res), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    except Exception as e:  # never stop the site for this page
        print(f"FDR not written ({e})")
    fx = None
    try:
        fx = club_fixtures(data_dir / "api_cache", offline)
        (out_dir / "fixtures.json").write_text(json.dumps(fx, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    except Exception as e:  # never stop the site for this page
        print(f"Club fixtures not written ({e})")
    if fx:
        try:  # cup and European minutes and matches, for reference on the Minutes page
            past_cup, next_cup = cup_tables(fx, cup_minutes(fx, offline), _api("bootstrap-static/", data_dir / "api_cache", offline), players)
            for pid, d in past_cup.items():
                if pid in players:
                    players[pid]["cupPast"] = {g: v for g, v in d.items() if int(g) in past_gws or int(g) == 0}
            payload["cupNext"] = {t: {g: v for g, v in d.items() if int(g) in payload["gws"]} for t, d in next_cup.items()}
        except Exception as e:
            print(f"Cup minutes not added ({e})")
        try:  # national-team matches, for reference on the Minutes page
            for pid, l in intl_tables(intl_minutes(data_dir / "api_cache", offline), players).items():
                if pid in players:
                    players[pid]["intlPast"] = l
        except Exception as e:
            print(f"International minutes not added ({e})")
    (out_dir / "data.json").write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    try:  # every player's NP goals, fantasy assists and DefCon actions built step by step (Chance 90min > Accuracy)
        (out_dir / "steps.json").write_text(json.dumps(player_steps(res), ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    except Exception as e:  # never stop the site for this
        print(f"Steps not written ({e})")
    try:
        if REPLAY_GW:
            raise RuntimeError("replay: team news is only live")
        (out_dir / "team_news.json").write_text(json.dumps(team_news(data_dir / "api_cache", offline, players, payload["gws"][0]), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    except Exception as e:  # never stop the site for this page
        print(f"Team news not written ({e})")
    first = str(payload["gws"][0])
    top = sorted((p for p in players.values() if first in p["byGw"]), key=lambda p: -p["byGw"][first]["pScore"])[:5]
    for p in top:
        g = p["byGw"][first]
        print(f'GW{first} {p["name"]} {g["opp"]}: score {g["pScore"]:.1%}, xG {g["xGoals"]:.2f}, assist {g["pAssist"]:.1%}, xA {g["xAssists"]:.2f}, clean sheet {g["pCs"]:.1%}, DEFCON {g["pDefcon"]:.1%}, red {g["pRed"]:.2%}, yellow {g["pYellow"]:.1%}, bonus {g["bonus"]:.2f}')
        m = res[(res["pid"] == p["id"]) & (res["GW"] == int(first))].iloc[0]
        print(f'  minutes: xMin {m["xmin"]:.1f}, P(play) {m["p_play"]:.3f}, P(60+) {m["p_60"]:.3f}, last-5 {m["w5_min"]:.1f}, long-run {m["min_long"]:.1f}, '
              f'availability {m["avail"]:.2f}, status {m["status"]}, news "{m["news"]}"')
    teams = res[res["GW"] == int(first)].groupby(["team", "opp"], as_index=False)[["p_cs", "conc90"]].first().sort_values("p_cs", ascending=False)
    for _, t in teams.iterrows():
        print(f'Clean sheet GW{first}: {t["team"]} vs {t["opp"]}: {t["p_cs"]:.1%}, expected conceded {t["conc90"]:.2f}')
    hist_rows = res  # future rows carry the features built from all earlier matches
    try:  # Team odds > Steps: how each team's goals and clean sheet odds are worked out
        w = CS_MODES.get(_csm, (0.7, False))[0] if CS_MODES.get(_csm) else 0.7
        fxr = res[res["GW"].isin([int(g) for g in payload["gws"]])].drop_duplicates(["GW", "fixture", "team"])
        rows = [{"gw": int(r["GW"]), "team": str(r["team"]), "opp": str(r["opp"]), "home": bool(r["was_home"]),
                 "defX": round(float(r["team_def"]), 4), "defG": round(float(r["team_def_g"]), 4),
                 "oppAttX": round(float(r["opp_att"]), 4), "oppAttG": round(float(r["opp_att_g"]), 4),
                 "conc": round(float(r["conc90"]), 3), "cs": round(float(r["p_cs"]), 4)} for _, r in fxr.iterrows()]
        steps = {"mixGoals": w, "conc": CONC_COEF, "teams": TEAM_STEPS, "matches": rows,
                 "settings": {"halfLife": HL_TEAM, "history": TEAM_HISTORY, "promotedXgOnly": PROMOTED_XG_ONLY, "npXg": TEAM_NP_XG, "npGoals": TEAM_NP_G, "kTeam": K_TEAM, "kTeamGoals": K_TEAM_GOALS,
                              "promotedK": PROMOTED_K, "promotedKMin": PROMOTED_K_MIN, "promotedKStep": PROMOTED_K_STEP,
                              "adjustUntil": TEAM_ADJ_UNTIL, "leagueMode": LEAGUE_MODE}}
        (out_dir / "team_steps.json").write_text(json.dumps(steps, separators=(",", ":")), encoding="utf-8")
    except Exception as e:
        print(f"team_steps.json not written ({e})")
    try:  # xPoints > Team strength: attack and defence, and each player's part (the page adds xMin 0B)
        ts_ = team_strength(df, res, {int(p_["code"]): p_["name"] for p_ in players.values() if p_.get("code") is not None})
        (out_dir / "team_strength.json").write_text(json.dumps(ts_, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        a_ = ts_["teams"].get("ARS")
        if a_:
            print(f'Team strength ARS: attack {a_["att"]["mix"]:.3f} (xG {a_["att"]["x"]:.3f}, goals {a_["att"]["g"]:.3f}), defence {a_["def"]["mix"]:.3f} (xG {a_["def"]["x"]:.3f}, goals {a_["def"]["g"]:.3f})')
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"team_strength.json not written ({e})")
    hull = res[res["team"].astype(str).str.contains("Hull")].drop_duplicates(["GW", "fixture"]).sort_values("GW")
    for _, r in hull.iterrows():
        print(f'Hull GW{int(r["GW"])} v {r["opp_short"]} {"H" if r["was_home"] else "A"}: CS {r["p_cs"]:.1%}, conceded {r["conc90"]:.2f} | Hull def xGC ratio {r["team_def"]:.2f}, goals-conceded ratio {r["team_def_g"]:.2f} | '
              f'opp att xG ratio {r["opp_att"]:.2f}, goals ratio {r["opp_att_g"]:.2f}')
    for _, r in res[res["web_name"].astype(str).str.contains("Kinsk")].sort_values("GW").iterrows():
        print(f'Kinsky GW{int(r["GW"])} v {r["opp_short"]} {"H" if r["was_home"] else "A"}: xpts {r["xpts"]:.2f}, Adjusted Min {r["xmin"]:.0f}, xMin {r["w5_min"]:.1f}, '
              f'last matches [{r["recent_mins"]}], status {r["status"]}, CS {r["p_cs"]:.1%}, conceded {r["conc90"]:.2f}, saves90 {r["saves90"]:.2f}, '
              f'pts app {r["pts_app"]:.2f} cs {r["pts_cs"]:.2f} conc {r["pts_conc"]:.2f} saves {r["pts_save"]:.2f} bonus {r["pts_bonus"]:.2f}')
    gks = res[(res["position"] == "GK") & (res["GW"] == res["GW"].min()) & (res["xmin"] > 60)].sort_values("xpts", ascending=False)
    print("GK ranking next GW: " + "; ".join(f'{r["web_name"]} {r["xpts"]:.2f}' for _, r in gks.head(12).iterrows()))
    hs = df[df["team"].astype(str).str.contains("Hull") & ~df["future"]].drop_duplicates(["season", "fixture"])
    print(f'Hull history rows by season: {hs.groupby("season").size().to_dict()}, goals conceded {hs.groupby("season")["ga"].sum().to_dict()}')
    xgc = df[df["opp"].astype(str).str.contains("Hull") & ~df["future"]].groupby(["season", "fixture"])["expected_goals"].sum()
    print(f'Hull xG conceded by season: {xgc.groupby(level=0).sum().round(1).to_dict()}')
    for name in ("De Cuyper", "Rogers", "Haaland", "Groß", "Palacios", "B.Fernandes", "Rice", "Saka", "Van Hecke", "Osula"):
        rows = hist_rows[hist_rows["web_name"].astype(str).str.contains(name) & (hist_rows["GW"] == int(first))]
        for _, m in rows.head(2).iterrows():
            print(f'Finishing {m["web_name"]} v {m["opp_short"]}: weighted 90s {m["L_n90"]:.1f}, weighted goals {m["L_g"]:.1f}, weighted xG {m["L_xg"]:.2f}, '
                  f'shrunk goals/90 {m["r_g"]:.3f}, shrunk xG/90 {m["r_xg"]:.3f}, raw goals/90 {m["L_g"] / max(m["L_n90"], 1e-9):.3f}, raw xG/90 {m["L_xg"] / max(m["L_n90"], 1e-9):.3f}, '
                  f'finish {m["finish"]:.3f}, finish_goals {m["finish_goals"]:.3f}, finish_xgot {m["finish_xgot"]:.3f}, long-run npG {m["F_g"]:.1f}, npxG {m["F_xg"]:.1f}, npxGOT {m["F_xgot"]:.1f} on npxG {m["F_xgk"]:.1f}, pen share {m["pen_cond_used"]:.2f}, form {m["form_xg"]:.3f}, team att {m["team_att"]:.2f}, opp def {m["opp_def"]:.2f}, home {m["was_home"]}, '
                  f'model goals/90 {m["g90"]:.3f}, score 1+ at 90 {1 - np.exp(-m["g90"]):.1%}')
            print(f'Creating {m["web_name"]}: weighted 90s {m["L_n90"]:.1f}, weighted xA {m["L_xa"]:.2f}, raw xA/90 {m["L_xa"] / max(m["L_n90"], 1e-9):.3f}, '
                  f'position/role prior xA/90 {m["p_xa"]:.3f}, prior xG/90 {m["p_xg"]:.3f}, shot factor {m.get("sk_factor_shots", float("nan")):.2f}, kp factor {m.get("sk_factor_kp", float("nan")):.2f}, shrunk xG/90 {m["r_xg"]:.3f}, shrunk xA/90 {m["r_xa"]:.3f}, form xA {m["form_xa"]:.3f}, model assists/90 {m["a90"]:.3f}, role {m.get("role", "")}, group {m.get("grp", "")}, box/90 {m.get("role_box90", float("nan")):.2f}')
    for (season_name, pid), g in df[~df["future"] & df["web_name"].astype(str).str.contains("Palacios|Van Hecke|Osula")].groupby(["season", "pid"]):
        print(f'{g["web_name"].iloc[0]} {season_name} ({pid}): minutes {g["minutes"].sum():.0f}, goals {g["goals_scored"].sum():.0f}, xG {g["expected_goals"].sum():.2f}, assists {g["assists"].sum():.0f}, xA {g["expected_assists"].sum():.2f}')
    season = df[(df["season"] == CURRENT_SEASON) & ~df["future"] & df["name"].astype(str).str.contains("Rogers")]
    for pid, g in season.groupby("pid"):
        print(f'Rogers {CURRENT_SEASON}: minutes {g["minutes"].sum():.0f}, goals {g["goals_scored"].sum():.0f}, xG {g["expected_goals"].sum():.2f}, assists {g["assists"].sum():.0f}, xA {g["expected_assists"].sum():.2f}')
    old = df[(df["season"] != CURRENT_SEASON) & ~df["future"] & df["name"].astype(str).str.contains("Rogers")]
    for (season_name, pid), g in old.groupby(["season", "pid"]):
        print(f'Rogers {season_name}: minutes {g["minutes"].sum():.0f}, goals {g["goals_scored"].sum():.0f}, xG {g["expected_goals"].sum():.2f}')
    for name in ("Osula", "Haaland", "Bruno", "Saka", "Neto"):
        rows = res[res["name"].str.contains(name) & (res["GW"] == int(first))]
        for _, m in rows.head(3).iterrows():
            print(f'AI Minute {m["web_name"]}: {m["w5_min"]:.1f}, on return {m["ret_min"]:.1f}, xMin {m["xmin"]:.1f}, last matches oldest to newest [{m["recent_mins"]}], status {m["status"]}, news "{m["news"]}", plan "{m["min_note"]}"')
    flagged = res[res["min_note"].fillna("") != ""].drop_duplicates("pid")
    print(f"Minute plans: {len(flagged)} flagged players")
    for _, m in flagged.head(40).iterrows():
        gws_min = res[res["pid"] == m["pid"]].groupby("GW")["xmin"].apply(lambda s: "+".join(f"{v:.0f}" for v in s))
        print(f'  {m["web_name"]} ({m["team_short"]}) status {m["status"]}, news "{m["news"]}" -> {m["min_note"]}; usual {m["min_usual"]:.0f}; ' + ", ".join(f"GW{g} {v}" for g, v in gws_min.items()))
    print(f"Site written to {out_dir}: {len(players)} players, GW{payload['gws'][0]}-{payload['gws'][-1]}")


def predict(data_dir: Path, seasons: list[str], horizon: int, out: Path, offline: bool) -> pd.DataFrame:
    res = predict_frame(data_dir, seasons, horizon, offline)
    keep = ["pid", "web_name", "team", "position", "value", "GW", "opp", "was_home", "status", "news", "xmin", "p_60", "xg", "xa", "xbonus", "p_cs", "xpts"]
    res = res[keep].sort_values(["GW", "xpts"], ascending=[True, False])
    res.to_csv(out, index=False)
    wide = res.pivot_table(index=["pid", "web_name", "team", "position", "value"], columns="GW", values="xpts", aggfunc="sum").fillna(0.0)
    wide[f"next_{horizon}"] = wide.sum(axis=1)
    wide = wide.reset_index().drop(columns="pid").sort_values(f"next_{horizon}", ascending=False)
    wide["value"] = wide["value"] / 10
    wide_path = out.with_name(out.stem + "_summary.csv")
    wide.round(2).to_csv(wide_path, index=False)
    print(wide.head(25).round(2).to_string(index=False))
    print(f"\nSaved: {out}\nSaved: {wide_path}")
    return wide


MARKET_CS_GW11 = {"Man City": 43, "Arsenal": 38, "Brighton": 38, "Spurs": 38, "Bournemouth": 36, "Aston Villa": 34, "Liverpool": 34, "Chelsea": 33,
                  "Brentford": 32, "Coventry City": 29, "Sunderland": 20, "Crystal Palace": 18, "Nott'm Forest": 18, "Everton": 17, "Leeds": 17,
                  "Man Utd": 17, "Newcastle": 14, "Hull City": 13, "Ipswich Town": 13, "Fulham": 10}


def rare_tune(data_dir: Path, seasons: list[str]) -> None:
    """Compares memory (half-life, match cap) and shrinkage k for rare events, on the last season's matches.

    Rate per 90 = (decayed events + k x position average) / (decayed 90s + k); the chance of 1+ in a match is
    1 - exp(-rate x minutes/90), scored by log loss against what happened."""
    df = load_history(data_dir, seasons)
    df = df[~df["future"] & df["minutes"].notna()].sort_values(["pid", "kickoff_time", "fixture"]).reset_index(drop=True)
    keys = df["pid"].to_numpy()
    n90 = (df["minutes"] / 90).to_numpy(float)
    test = ((df["season"] == seasons[-1]) & (df["minutes"] > 0)).to_numpy()

    def decayed(x: np.ndarray, hl: float, cap: int) -> np.ndarray:
        d = 0.5 ** (1 / hl)
        tail = d ** cap
        out = np.zeros(len(x))
        s, prev, hist = 0.0, object(), []
        for i, (k, v) in enumerate(zip(keys, x)):
            if k != prev:
                s, prev, hist = 0.0, k, []
            out[i] = s
            hist.append(v)
            s = s * d + v
            if len(hist) > cap:
                s -= hist[-cap - 1] * tail
        return out

    memories = [(12, 38, "half-life 12, last 38 (now)"), (24, 76, "half-life 24, last 76"), (38, 114, "half-life 38, last 114"),
                (76, 114, "half-life 76, last 114"), (1e9, 114, "equal weights, last 114")]
    ks = [5, 10, 20, 40, 60, 100, 200, 400, 1000, 2000]
    events = [("Yellow", "yellow_cards", "yc", None, 5), ("Red", "red_cards", "rc", None, 40),
              ("Own goal", "own_goals", "og", None, 60), ("Penalty save", "penalties_saved", "ps", "GK", 60)]
    print("\n=== Bonus per match with 60+ minutes, top takers by season ===")
    full = df[df["minutes"] >= 60]
    by = full.groupby(["name", "season"]).agg(bonus=("bonus", "mean"), n=("bonus", "size")).reset_index()
    stars = by[by["n"] >= 15].sort_values("bonus", ascending=False).groupby("season").head(8)
    print(stars.round(2).to_string(index=False))
    for who in ("Haaland", "Salah", "Palmer", "Bruno"):
        h = by[by["name"].str.contains(who, na=False) & (by["n"] >= 10)]
        print(who + ": " + "; ".join(f'{r.season} {r.bonus:.2f} ({r.n} matches)' for r in h.itertuples()))
    print("\n=== Goals and assists per match played, by season ===")
    pl = df[df["minutes"] > 0]
    tm = df.drop_duplicates(["season", "fixture", "team"]).groupby("season").size()
    by = pl.groupby("season").agg(goals=("goals_scored", "sum"), assists=("assists", "sum"), xg=("expected_goals", "sum"), xa=("expected_assists", "sum"), n90=("minutes", lambda m: m.sum() / 90))
    by["goals per team match"], by["assists per team match"] = by["goals"] / tm, by["assists"] / tm
    by["assists per goal"], by["goals/xG"], by["assists/xA"] = by["assists"] / by["goals"], by["goals"] / by["xg"], by["assists"] / by["xa"]
    print(by[["goals per team match", "assists per team match", "assists per goal", "goals/xG", "assists/xA"]].round(3).to_string())
    # Penalty misses per attempt (counted from 2024-25): own record pulled to the league miss rate by k attempts.
    att = (df["core_pen_scored"].fillna(0) + df["core_pen_missed"].fillna(0)).to_numpy(float)
    mis = df["core_pen_missed"].fillna(0).to_numpy(float)
    tr = (df["season"] != seasons[-1]).to_numpy()
    league = mis[tr].sum() / max(att[tr].sum(), 1)
    A, M = decayed(att, 1e9, 114), decayed(mis, 1e9, 114)
    rows = test & (att > 0)
    n_att, n_mis = att[rows], mis[rows]
    def pen_loss(rate):
        r = np.clip(rate[rows], 1e-4, 1 - 1e-4)
        return float(-(n_mis * np.log(r) + (n_att - n_mis) * np.log(1 - r)).sum() / n_att.sum())
    base = pen_loss(np.full(len(df), league))
    print(f"\n=== Penalty miss per attempt: {int(n_mis.sum())} of {int(n_att.sum())} missed in {seasons[-1]}, league {league:.1%}, league rate only: log loss {base:.5f} ===")
    print("  ".join(f"k{k} {(base - pen_loss((M + k * league) / (A + k))) / base * 100:+.2f}%" for k in [2, 5, 10, 20, 40, 80, 160]))
    for title, col, tag, only, k_now in events:
        x = df[col].fillna(0).clip(upper=3).to_numpy(float)
        rows = test & ((df["position"] == only).to_numpy() if only else True)
        train = (df["season"] != seasons[-1]).to_numpy() & ((df["position"] == only).to_numpy() if only else True)
        prior_by_pos = df[train].groupby("position").apply(lambda g: g[col].fillna(0).sum() / max((g["minutes"] / 90).sum(), 1e-9))
        prior = df["position"].map(prior_by_pos).fillna(prior_by_pos.mean()).to_numpy(float)
        hit = (x[rows] >= 1).astype(float)
        expo = n90[rows]
        def loss(rate):
            p = np.clip(1 - np.exp(-rate[rows] * expo), 1e-6, 1 - 1e-6)
            return float(-(hit * np.log(p) + (1 - hit) * np.log(1 - p)).mean())
        base = loss(prior)
        print(f"\n=== {title}: {int(hit.sum())} of {len(hit)} matches, position average only: log loss {base:.5f} ===")
        best = None
        for hl, cap, label in memories:
            ev, ninety = decayed(x, hl, cap), decayed(n90, hl, cap)
            line = []
            for k in ks:
                rate = (ev + k * prior) / (ninety + k)
                l = loss(rate)
                line.append(f"k{k} {(base - l) / base * 100:+.2f}%")
                if best is None or l < best[0]:
                    best = (l, label, k, hl, cap)
            print(f"{label:28s} " + "  ".join(line))
        l, label, k, hl, cap = best
        # how much one event moves a regular's rate: 30 full matches, none of these events, then one
        ev0 = np.zeros(30); mins = np.ones(31)
        d = 0.5 ** (1 / hl)
        w = d ** np.arange(30)[::-1]
        before = (0 + k * prior_by_pos.mean()) / (w.sum() + k)
        after = (1 + k * prior_by_pos.mean()) / (w.sum() * d + 1 + k)
        print(f"Best: {label}, k={k}: {(base - l) / base * 100:+.2f}% on position average only; one {title.lower()} moves a regular's rate x{after / before:.1f} (now: k={k_now})")


def tune(data_dir: Path, seasons: list[str], step: int, offline: bool) -> None:
    """Compares ways of rating teams, on last season's results and on this gameweek's clean sheet market."""
    global HL_TEAM, TEAM_CARRY, TEAM_WINDOW
    def log_loss(prob: pd.Series, hit: pd.Series) -> float:
        p = prob.clip(1e-5, 1 - 1e-5)
        return float(-(hit * np.log(p) + (1 - hit) * np.log(1 - p)).mean())
    configs = [("half-life 24 (now)", 24, 1.0, 0), ("half-life 12", 12, 1.0, 0), ("half-life 5", 5, 1.0, 0), ("half-life 8", 8, 1.0, 0), ("half-life 19", 19, 1.0, 0),
               ("half-life 8, new season x0.5", 8, 0.5, 0), ("half-life 12, new season x0.5", 12, 0.5, 0), ("half-life 19, new season x0.5", 19, 0.5, 0),
               ("half-life 12, new season x0.25", 12, 0.25, 0), ("last 10 matches", 12, 1.0, 10), ("last 19 matches", 12, 1.0, 19)]
    rows = []
    for label, hl, carry, window in configs:
        HL_TEAM, TEAM_CARRY, TEAM_WINDOW = hl, carry, window
        print(f"--- {label}")
        feat = build_features(load_history(data_dir, seasons))
        pred = walk_forward(feat, seasons[-1], step)
        regular = pred[pred["min_long"] >= 45].groupby(["GW", "pid"], as_index=False)[["total_points", "xpts"]].sum()
        played = pred[pred["minutes"] > 0]
        share = played["minutes"] / 90
        fixtures = pred.dropna(subset=["ga"]).groupby(["season", "fixture", "team"], as_index=False).first()
        row = {"config": label,
               "RMSE_regulars": float(np.sqrt(((regular["total_points"] - regular["xpts"]) ** 2).mean())),
               "logloss_cs": log_loss(fixtures["p_cs"], (fixtures["ga"] == 0).astype(float)),
               "logloss_goal": log_loss(1 - np.exp(-played["g90"] * share), (played["goals_scored"] >= 1).astype(float)),
               "logloss_assist": log_loss(1 - np.exp(-played["a90"] * share), (played["assists"] >= 1).astype(float))}
        res = predict_frame(data_dir, seasons, 1, offline)
        teams = res.groupby("team", as_index=False)["p_cs"].first()
        teams = teams[teams["team"].isin(MARKET_CS_GW11)]
        if len(teams):
            market = teams["team"].map(MARKET_CS_GW11).astype(float)
            model = teams["p_cs"] * 100
            row["market_MAE"] = float((model - market).abs().mean())
            row["market_corr"] = float(model.corr(market))
            lookup = dict(zip(teams["team"], model))
            row["Liverpool_cs"] = lookup.get("Liverpool", np.nan)
            row["ManUtd_cs"] = lookup.get("Man Utd", np.nan)
            row["ManCity_cs"] = lookup.get("Man City", np.nan)
        rows.append(row)
    HL_TEAM, TEAM_CARRY, TEAM_WINDOW = float(os.environ.get("FPL_HL_TEAM", "24")), 1.0, 0
    print("\n=== Team rating comparison, lower logloss and market_MAE are better ===")
    print(pd.DataFrame(rows).round(4).to_string(index=False))


def cs_tune(data_dir: Path, seasons: list[str], step: int, offline: bool, modes: list[str] | None = None) -> None:
    """Compares clean sheet inputs on last season's results and on this gameweek's clean sheet market."""
    global TEAM_FEATS
    def log_loss(prob: pd.Series, hit: pd.Series) -> float:
        p = prob.clip(1e-5, 1 - 1e-5)
        return float(-(hit * np.log(p) + (1 - hit) * np.log(1 - p)).mean())
    feat = build_features(load_history(data_dir, seasons))
    rows = []
    for mode in (modes or list(CS_MODES)):
        TEAM_FEATS = TEAM_FEATS_LEARNED if CS_MODES[mode] is None else [f"cs_def_{mode}", f"cs_att_{mode}", "was_home"]
        print(f"--- {mode}")
        pred = walk_forward(feat, seasons[-1], step)
        fx = pred.dropna(subset=["ga"]).groupby(["season", "fixture", "team"], as_index=False).first()
        hit = (fx["ga"] == 0).astype(float)
        top = fx["p_cs"] >= fx["p_cs"].quantile(0.8)
        row = {"mode": mode, "logloss_cs": log_loss(fx["p_cs"], hit), "pred_cs": fx["p_cs"].mean(), "actual_cs": hit.mean(),
               "top20%_pred": fx.loc[top, "p_cs"].mean(), "top20%_actual": hit[top].mean()}
        model = XPointsModel().fit(feat[feat["season"] != seasons[-1]])
        ex = model.explain()
        row["coefs"] = ", ".join(f'{f}={c}' for f, c in zip(ex.loc[ex["target"] == "conceded", "feature"], ex.loc[ex["target"] == "conceded", "coef"]))
        res = predict_frame(data_dir, seasons, 1, offline)
        teams = res.groupby("team", as_index=False)["p_cs"].first()
        teams = teams[teams["team"].isin(MARKET_CS_GW11)]
        market = teams["team"].map(MARKET_CS_GW11).astype(float)
        model_cs = teams["p_cs"] * 100
        row["market_MAE"] = float((model_cs - market).abs().mean())
        row["market_corr"] = float(model_cs.corr(market))
        row["market_bias_top5"] = float((model_cs - market)[market.rank(ascending=False) <= 5].mean())
        lookup = dict(zip(teams["team"], model_cs.round(1)))
        row["MCI/LIV/AVL/HUL/NEW"] = "/".join(str(lookup.get(t)) for t in ("Man City", "Liverpool", "Aston Villa", "Hull City", "Newcastle"))
        rows.append(row)
    TEAM_FEATS = TEAM_FEATS_DEFAULT
    out = pd.DataFrame(rows)
    print("\n=== Clean sheet inputs, lower logloss and market_MAE are better ===")
    print(out.drop(columns="coefs").round(4).to_string(index=False))
    for _, r in out.iterrows():
        print(f'{r["mode"]}: {r["coefs"]}')


def top100_scores(gw: pd.DataFrame, col: str = "xpts") -> dict:
    """Accuracy on the 100 players with the highest predicted points each gameweek, the ones a manager looks at."""
    top = gw.sort_values(col, ascending=False).groupby("GW").head(100)
    err = top["total_points"] - top[col]
    rank = top.groupby("GW").apply(lambda g: g["total_points"].corr(g[col], method="spearman"), include_groups=False)
    return {"top100_RMSE": float(np.sqrt((err ** 2).mean())), "top100_bias": float(-err.mean()),
            "top100_pred": float(top[col].mean()), "top100_actual": float(top["total_points"].mean()),
            "top100_rank_corr": float(rank.mean())}


def goal_tune(data_dir: Path, seasons: list[str], step: int, offline: bool, modes: list[str] | None = None) -> None:
    """Compares the learned goal model with fixed goals/xG/xGOT weights on last season's results."""
    def log_loss(prob: pd.Series, hit: pd.Series) -> float:
        p = prob.clip(1e-5, 1 - 1e-5)
        return float(-(hit * np.log(p) + (1 - hit) * np.log(1 - p)).mean())
    feat = build_features(load_history(data_dir, seasons))
    learned = GLMS["goals"]
    learned_feats = ("np_goals", ["l_xg", "form_xg", "finish", "finish_goals", "finish_xgot", "l_team_att", "gap_team_att", "l_opp_def", "gap_opp_def", "was_home"] + PDUM)
    rest = ["form_xg", "l_team_att", "gap_team_att", "l_opp_def", "gap_opp_def", "was_home"] + PDUM
    rows, names = [], ["Haaland", "Rogers", "Semenyo", "Salah", "Bruno G.", "Saka", "Isak", "Palmer"]
    for mode in (modes or list(GOAL_MODES)):
        GLMS["goals"] = learned_feats if mode == "learned" else ("np_goals", [f"blend_{mode}"] + rest)
        print(f"--- {mode}")
        pred = walk_forward(feat, seasons[-1], step)
        played = pred[pred["minutes"] > 0]
        share = played["minutes"] / 90
        lam = (played["g90"] + played["pen90"] * PEN_CONVERSION) * share
        hit = (played["goals_scored"] >= 1).astype(float)
        prob = 1 - np.exp(-lam)
        top = prob >= prob.quantile(0.95)
        gw = pred.groupby(["GW", "pid"], as_index=False).agg(total_points=("total_points", "sum"), xpts=("xpts", "sum"), min_long=("min_long", "last"))
        regular = gw[gw["min_long"] >= 45]
        y = played["goals_scored"]
        dev = 2 * (np.where(y > 0, y * np.log(np.maximum(y, 1e-9) / lam.clip(lower=1e-9)), 0) - (y - lam)).mean()
        row = {"mode": mode, "logloss_score1+": log_loss(prob, hit), "goal_deviance": float(dev),
               "pred_goals": float(lam.sum()), "actual_goals": float(y.sum()),
               "top5%_pred": float(prob[top].mean()), "top5%_actual": float(hit[top].mean()),
               "RMSE_regulars": float(np.sqrt(((regular["total_points"] - regular["xpts"]) ** 2).mean())),
               "captain": float(gw.loc[gw.groupby("GW")["xpts"].idxmax(), "total_points"].mean()),
               "top10": float(gw.sort_values("xpts", ascending=False).groupby("GW").head(10)["total_points"].mean())}
        row |= top100_scores(gw)
        ex = XPointsModel().fit(feat[feat["season"] != seasons[-1]]).explain()
        g = ex[ex["target"] == "goals"]
        row["coefs"] = ", ".join(f"{f}={c}" for f, c in zip(g["feature"], g["coef"]))
        try:
            res = predict_frame(data_dir, seasons, 1, offline)
            res = res.groupby("web_name", as_index=False).agg(g90=("g90", "first"), pen90=("pen90", "first"))
            look = dict(zip(res["web_name"], 1 - np.exp(-(res["g90"] + res["pen90"] * PEN_CONVERSION))))
            row["score90"] = ", ".join(f"{n} {look[n]:.0%}" for n in names if n in look)
        except Exception as e:  # noqa: BLE001
            row["score90"] = f"(live figures not read: {e})"
        # the top 60 scorers of the test season: non-penalty goals at their real minutes, predicted against real
        tot = pred.groupby(["pid", "position"], as_index=False)["total_points"].sum()
        top = pd.concat([tot[tot["position"] == p].nlargest(n, "total_points") for p, n in CORE_GROUP.items()])["pid"]
        t = played[played["pid"].isin(top)]
        row["top60_np_goals_pred"] = float((t["g90"] - t["pen90"] * 0 + 0).mul(t["minutes"] / 90).sum() - (t["pen90"] - t["pm90"]).mul(t["minutes"] / 90).sum())
        row["top60_np_goals_real"] = float(t["np_goals"].sum()) if "np_goals" in t else float("nan")
        r = played[played["minutes"] >= 60]
        row["np_goal_MAE_60+"] = float(((r["g90"] - (r["pen90"] - r["pm90"])) * r["minutes"] / 90 - r["np_goals"]).abs().mean())
        rows.append(row)
    GLMS["goals"] = learned
    out = pd.DataFrame(rows)
    print("\n=== Chance to score: lower logloss, deviance and RMSE are better; higher captain/top10 are better ===")
    print(out.drop(columns=["coefs", "score90"]).round(4).to_string(index=False))
    for _, r in out.iterrows():
        print(f'{r["mode"]} next GW score 1+ at 90 min: {r["score90"]}')
    for _, r in out.iterrows():
        print(f'{r["mode"]} coefs: {r["coefs"]}')


def home_away(data_dir: Path, seasons: list[str]) -> None:
    """Home advantage across all listed seasons: raw rates and the effect after controlling for team strength."""
    feat = build_features(load_history(data_dir, seasons))
    feat = feat[feat["minutes"].notna()]
    fx = feat.dropna(subset=["ga"]).groupby(["season", "fixture", "team"], as_index=False).agg(
        home=("was_home", "first"), gf=("gf", "first"), ga=("ga", "first"), xg=("expected_goals", "sum"))
    fx["cs"] = (fx["ga"] == 0).astype(float)
    fx["win"] = (fx["gf"] > fx["ga"]).astype(float)
    print("=== Team per match, by season (home=1) ===")
    print(fx.groupby(["season", "home"])[["gf", "xg", "cs", "win"]].mean().round(3).to_string())
    print("\n=== Team per match, all seasons ===")
    print(fx.groupby("home")[["gf", "xg", "ga", "cs", "win"]].mean().round(3).to_string())
    played = feat[feat["minutes"] > 0]
    per90 = played.groupby("was_home")[["goals_scored", "assists", "bonus", "saves", "yellow_cards", "expected_goals", "expected_assists"]].sum().div(played.groupby("was_home")["minutes"].sum() / 90, axis=0)
    print("\n=== Player rates per 90, all seasons (was_home=1) ===")
    print(per90.round(4).to_string())
    starters = feat[feat["minutes"] >= 60]
    print("\n=== Points per match for players with 60+ minutes, by position ===")
    print(starters.groupby(["position", "was_home"])["total_points"].mean().unstack().round(2).to_string())
    model = XPointsModel().fit(feat)
    ex = model.explain()
    ex = ex[ex["feature"] == "was_home"].copy()
    ex["home_vs_away_%"] = ((np.exp(ex["coef"]) - 1) * 100).round(1)
    print("\n=== Model effect of playing at home, controlling for team and opponent strength ===")
    print(ex.drop(columns="feature").to_string(index=False))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["download", "backtest", "predict", "site", "tune", "home-away", "cs-tune", "goal-tune", "rare-tune", "euro-check"])
    ap.add_argument("--data-dir", type=Path, default=Path("fpl_data"))
    ap.add_argument("--seasons", nargs="+", default=HIST_SEASONS)
    ap.add_argument("--test-season", default=None, help="default: the last of --seasons")
    ap.add_argument("--step", type=int, default=4, help="refit every N gameweeks")
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--modes", nargs="+", default=None, help="clean sheet inputs to compare in cs-tune")
    ap.add_argument("--out", type=Path, default=Path("_site"), help="output folder for the site command")
    ap.add_argument("--as-of", type=int, default=None, help="site: rebuild as it would have been before this gameweek's deadline (replay)")
    ap.add_argument("--offline", action="store_true", help="use cached API responses only")
    a = ap.parse_args()
    if a.command == "download":
        download(a.data_dir, a.seasons)
        download_core(a.data_dir, a.seasons)  # past seasons only, once (this season's match stats: the Premier League site)
    elif a.command == "backtest":
        feat = build_features(load_history(a.data_dir, a.seasons))
        season = a.test_season or a.seasons[-1]
        pred = walk_forward(feat, season, a.step)
        try:
            save_xmin(pred, season)
        except Exception as e:
            print(f"xMin not kept ({e})")
        report(pred, a.data_dir / f"backtest_{season}.csv")
        chance_report(pred)
        print("\n=== Coefficients, trained on seasons before the test season ===")
        print(XPointsModel().fit(feat[feat["season"] != season]).explain().to_string(index=False))
    elif a.command == "goal-tune":
        goal_tune(a.data_dir, a.seasons, a.step, a.offline, a.modes)
    elif a.command == "cs-tune":
        cs_tune(a.data_dir, a.seasons, a.step, a.offline, a.modes)
    elif a.command == "home-away":
        home_away(a.data_dir, a.seasons)
    elif a.command == "euro-check":
        euro_check(a.data_dir, a.seasons, a.offline)
    elif a.command == "rare-tune":
        rare_tune(a.data_dir, HIST_SEASONS)
    elif a.command == "tune":
        tune(a.data_dir, a.seasons, a.step, a.offline)
    elif a.command == "site":
        global REPLAY_GW
        REPLAY_GW = a.as_of
        export_site(a.data_dir, a.seasons, 12, a.out, a.offline)
    else:
        predict(a.data_dir, a.seasons, a.horizon, a.data_dir / f"xpts_next_{a.horizon}.csv", a.offline)


if __name__ == "__main__":
    main()
