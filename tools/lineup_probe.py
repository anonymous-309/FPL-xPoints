"""Which predicted line-up sites can be read from here (GitHub runner): one plain request per page, robots.txt
respected, no bot checks worked around. -> archive/exp/lineup_probe.txt

For each source: robots.txt allows it or not, HTTP status, page size, how many well-known Premier League player names
appear in the HTML text (a page that builds its line-ups in the browser or shows them as images scores low), and any
links to per-gameweek articles it lists.
"""
import re
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlparse

import urllib.request
import urllib.error


class R:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


def get(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return R(r.status, r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return R(e.code, e.read().decode("utf-8", "replace"))

UA = "FPL-xPoints research bot (github.com/anonymous-309/FPL-xPoints; one request per page per run)"
SOURCES = {
    "Fantasy Football Scout": "https://www.fantasyfootballscout.co.uk/team-news",
    "Fantasy Football Hub": "https://www.fantasyfootballhub.co.uk/premier-league-predicted-lineups",
    "premierleague.com news": "https://www.premierleague.com/en/news",
    "RotoWire lineups": "https://www.rotowire.com/soccer/lineups.php",
    "FourFourTwo": "https://www.fourfourtwo.com/features/premier-league-line-ups-every-expected-xi-this-weekend",
    "Sportsgambler": "https://www.sportsgambler.com/lineups/football/england-premier-league",
    "AllAboutFPL": "https://allaboutfpl.com/",
    "fpl.page": "https://fpl.page/article/fpl-gw19-predicted-lineups-team-news-2627",
    "fpl.team": "https://fpl.team/lineups/",
    "Planet Football": "https://www.planetfootball.com/premier-league",
    "FPL Copilot": "https://fplcopilot.com/blog/premier-league-predicted-lineups",
    "Sports Mole": "https://www.sportsmole.co.uk/football/premier-league/",
}
NAMES = ["Saka", "Rice", "Haaland", "Salah", "Wirtz", "Palmer", "Rogers", "Isak", "Gabriel", "Saliba", "Szoboszlai", "Bruno",
         "Semenyo", "Mbeumo", "Gyokeres", "Watkins", "Eze", "Mac Allister", "Gravenberch", "Caicedo", "Pickford", "Raya",
         "Wood", "Gibbs-White", "Kudus", "Sarr", "Mateta", "Wissa", "Tonali", "Guimaraes", "Dunk", "Van Dijk"]


def main():
    out = []
    for name, url in SOURCES.items():
        host = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
        rp = urllib.robotparser.RobotFileParser()
        try:
            rr = get(host + "/robots.txt", 20)
            rp.parse(rr.text.splitlines() if rr.status_code == 200 else [])
            allowed = rp.can_fetch(UA, url) if rr.status_code == 200 else True
        except Exception as e:
            allowed = f"robots.txt not read ({e.__class__.__name__})"
        if allowed is not True:
            out.append(f"{name:24} robots.txt: not allowed ({allowed}) {url}")
            continue
        try:
            r = get(url, 30)
            text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", r.text, flags=re.S)
            text = re.sub(r"<[^>]+>", " ", text)
            hits = [n for n in NAMES if n.lower() in text.lower()]
            links = sorted(set(re.findall(r'href="([^"]*(?:predicted|line-?ups?|team-news)[^"]*)"', r.text, flags=re.I)))[:6]
            challenge = any(k in r.text.lower() for k in ("cf-challenge", "captcha", "just a moment", "access denied"))
            out.append(f"{name:24} status {r.status_code}  {len(r.text) // 1024} KB  names {len(hits)}/{len(NAMES)}"
                       f"{'  BOT CHECK' if challenge else ''}  {url}\n    names: {', '.join(hits[:12])}\n    links: {' | '.join(links)}")
        except Exception as e:
            out.append(f"{name:24} failed: {e.__class__.__name__}: {str(e)[:120]}  {url}")
        print(out[-1], flush=True)
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    Path("archive/exp/lineup_probe.txt").write_text("\n".join(out) + "\n")


if __name__ == "__main__":
    main()
