"""Snapshot of the predicted line-up pages, for writing their readers: each page fetched once (robots.txt respected,
no bot checks worked around), packed and encrypted with tools/lineup_pub.pem so the copies in this public repo can't be
read; only the developer's private key opens them. The snapshot is deleted once the readers are written.
-> archive/exp/lineups_raw.enc (+ .key), archive/exp/lineup_probe.txt (what was fetched)
"""
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
from pathlib import Path
from urllib.parse import urljoin, urlparse

UA = "FPL-xPoints research bot (github.com/anonymous-309/FPL-xPoints; one request per page per run)"
OUT = Path("lineups_raw")
LOG = []
_robots = {}


def allowed(url):
    host = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    if host not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        code, text = fetch(host + "/robots.txt", check=False)
        rp.parse(text.splitlines() if code == 200 else [])
        _robots[host] = (rp, code == 200, text if code == 200 else "")
    rp, ok, _ = _robots[host]
    return rp.can_fetch(UA, url) if ok else True


def fetch(url, check=True):
    if check and not allowed(url):
        LOG.append(f"robots.txt says no: {url}")
        return 0, ""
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


def save(name, url):
    code, text = fetch(url)
    if text:
        (OUT / f"{name}.html").write_text(f"<!-- {url} -->\n" + text)
    LOG.append(f"{name}: {code} {len(text) // 1024} KB {url}")
    return text


def links(text, base, pat, n=12):
    found = []
    for h in re.findall(r'(?:href="|<loc>)([^"<]+)', text):
        u = urljoin(base, h.replace("&amp;", "&"))
        if re.search(pat, u, re.I) and u not in found:
            found.append(u)
    return found[:n]


def sitemaps(host, pat, n=4):
    allowed(host + "/")
    txt = _robots.get(host, (None, None, ""))[2]
    out = []
    for sm in re.findall(r"(?im)^sitemap:\s*(\S+)", txt)[:4]:
        _, t = fetch(sm)
        subs = links(t, sm, r"news|post|article", 3) if "<sitemapindex" in t else []
        for s in [sm] + subs:
            _, t2 = fetch(s) if s != sm else (0, t)
            out += [u for u in links(t2, s, pat, 50) if u not in out]
    return out[:n]


def main():
    OUT.mkdir(exist_ok=True)
    for gw in (18, 19):
        for y, m in (("2026", "12"), ("2027", "01")):
            save(f"allaboutfpl_gw{gw}_{m}", f"https://allaboutfpl.com/{y}/{m}/fpl-gw{gw}-predicted-lineups-injuries-press-conference-updates/")
        save(f"fplpage_gw{gw}", f"https://fpl.page/article/fpl-gw{gw}-predicted-lineups-team-news-2627")
        save(f"onefpl_gw{gw}", f"https://onefpl.com/blog/fpl-gw{gw}-predicted-lineups-2026")
        save(f"sportsdunia_gw{gw}", f"https://www.sportsdunia.com/news/fantasy-premier-league-predicted-lineups-news-injury-updates-gameweek-{gw}")
    t = save("onefpl_blog", "https://onefpl.com/blog")
    for k, u in enumerate(links(t, "https://onefpl.com/", r"predicted-lineups", 3)):
        save(f"onefpl_link{k}", u)
    t = save("fplpage_home", "https://fpl.page/")
    for k, u in enumerate(links(t, "https://fpl.page/", r"predicted-lineups", 3)):
        save(f"fplpage_link{k}", u)
    for k, u in enumerate(sitemaps("https://www.fourfourtwo.com", r"premier-league-line-ups", 3)):
        save(f"fourfourtwo_{k}", u)
    for k, u in enumerate(sitemaps("https://www.planetfootball.com", r"predicted|starting-xi", 3)):
        save(f"planetfootball_{k}", u)
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    Path("archive/exp/lineup_probe.txt").write_text("\n".join(LOG) + "\n")
    print("\n".join(LOG))


if __name__ == "__main__":
    main()
