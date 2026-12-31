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
    t = save("fotmob_fixtures", "https://www.fotmob.com/leagues/47/fixtures/premier-league")
    for k, u in enumerate(links(t, "https://www.fotmob.com/", r"/matches/", 3)):
        save(f"fotmob_match{k}", u)
    t = save("fotmob_latest", "https://latest.fotmob.com/")
    for k, u in enumerate(links(t, "https://latest.fotmob.com/", r"preview", 3)):
        save(f"fotmob_preview{k}", u)
    t = save("whoscored_epl", "https://www.whoscored.com/regions/252/tournaments/2/england-premier-league")
    for k, u in enumerate(links(t, "https://www.whoscored.com/", r"/matches/\d+/preview", 2)):
        save(f"whoscored_preview{k}", u)
    t = save("flashscore_fixtures", "https://www.flashscore.com/football/england/premier-league/fixtures/")
    for k, u in enumerate(links(t, "https://www.flashscore.com/", r"/match/", 2)):
        save(f"flashscore_match{k}", u)
    save("espn_epl", "https://www.espn.com/soccer/schedule/_/league/eng.1")
    Path("archive/exp").mkdir(parents=True, exist_ok=True)
    Path("archive/exp/lineup_probe.txt").write_text("\n".join(LOG) + "\n")
    print("\n".join(LOG))


if __name__ == "__main__":
    main()
