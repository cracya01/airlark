"""Fetch releases and schedules from ANi, dmhy and Mikan.

Formats were checked against the live sites on 2026-11-30:
- ANi:   https://api.ani.rip/ani-download.xml   (RSS, direct download link, pubDate in GMT)
- dmhy:  https://share.dmhy.org/topics/rss/sort_id/2/rss.xml   (anime category RSS, magnet in <enclosure>)
- Mikan: homepage `div.sk-bangumi[data-dayofweek]` schedule, `/Home/Search?searchstr=`,
         `/RSS/Bangumi?bangumiId=` (all groups for one show; torrent URL file name is the infohash,
         <torrent><pubDate> has no zone and is China time)
Mikan HTML parsing follows BGmi's approach (bgmi/website/mikan.py).
"""

from __future__ import annotations

import base64
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx
from bs4 import BeautifulSoup

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
CST = timezone(timedelta(hours=8))
MIKAN_NS = "{https://mikanani.me/0.1/}"

# Mikan homepage data-dayofweek -> label (0 = Sunday)
WEEKDAY_LABEL = {
    1: "星期一", 2: "星期二", 3: "星期三", 4: "星期四", 5: "星期五",
    6: "星期六", 0: "星期日", 7: "剧场版", 8: "OVA",
}
WEEKDAY_ORDER = [1, 2, 3, 4, 5, 6, 0, 7, 8]


@dataclass
class Release:
    source: str            # "ANi" | "dmhy" | "Mikan"
    title: str
    link: str              # magnet, .torrent or direct download URL
    page: str | None       # human-readable page, if any
    published: datetime    # timezone-aware
    key: str               # dedupe key (infohash when known, else link)


@dataclass
class Bangumi:
    bangumi_id: str
    name: str
    weekday: int | None = None
    updated: str = ""


def client(proxy: str | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": UA},
        timeout=httpx.Timeout(30.0),
        follow_redirects=True,
        proxy=proxy,
    )


def _btih_hex(magnet: str) -> str | None:
    m = re.search(r"btih:([A-Za-z0-9]+)", magnet)
    if not m:
        return None
    h = m.group(1)
    if len(h) == 40:
        return h.lower()
    if len(h) == 32:  # base32
        try:
            return base64.b32decode(h.upper()).hex()
        except Exception:
            return None
    return None


def _rss_items(text: str) -> list[ET.Element]:
    root = ET.fromstring(text.encode("utf-8"))
    return root.findall("./channel/item")


# --------------------------------------------------------------------------- ANi
async def fetch_ani(http: httpx.AsyncClient, url: str) -> list[Release]:
    r = await http.get(url)
    r.raise_for_status()
    out = []
    for it in _rss_items(r.text):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        if not title or not link or not pub:
            continue
        out.append(Release("ANi", title, link, None, parsedate_to_datetime(pub), key=link))
    return out


# -------------------------------------------------------------------------- dmhy
async def fetch_dmhy(http: httpx.AsyncClient, url: str) -> list[Release]:
    r = await http.get(url)
    r.raise_for_status()
    out = []
    for it in _rss_items(r.text):
        title = (it.findtext("title") or "").strip()
        enc = it.find("enclosure")
        magnet = html.unescape(enc.get("url", "")) if enc is not None else ""
        pub = it.findtext("pubDate")
        if not title or not magnet or not pub:
            continue
        ih = _btih_hex(magnet)
        out.append(
            Release("dmhy", title, magnet, (it.findtext("link") or "").strip() or None,
                    parsedate_to_datetime(pub), key=ih or magnet)
        )
    return out


# ------------------------------------------------------------------------- Mikan
def _mikan_pub(it: ET.Element) -> datetime | None:
    t = it.find(f"{MIKAN_NS}torrent")
    s = t.findtext(f"{MIKAN_NS}pubDate") if t is not None else None
    if not s:
        return None
    s = s.split(".")[0]
    return datetime.fromisoformat(s).replace(tzinfo=CST)


async def fetch_mikan_bangumi_rss(http: httpx.AsyncClient, base: str, bangumi_id: str) -> list[Release]:
    r = await http.get(f"{base}/RSS/Bangumi", params={"bangumiId": bangumi_id})
    r.raise_for_status()
    out = []
    for it in _rss_items(r.text):
        title = (it.findtext("title") or "").strip()
        enc = it.find("enclosure")
        torrent = enc.get("url", "") if enc is not None else ""
        pub = _mikan_pub(it)
        if not title or not torrent or pub is None:
            continue
        m = re.search(r"/([0-9a-f]{40})\.torrent$", torrent)
        ih = m.group(1) if m else None
        link = f"magnet:?xt=urn:btih:{ih}" if ih else torrent
        out.append(Release("Mikan", title, link, torrent, pub, key=ih or torrent))
    return out


async def fetch_mikan_schedule(http: httpx.AsyncClient, base: str) -> list[Bangumi]:
    r = await http.get(base + "/")
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out: list[Bangumi] = []
    for day in soup.select("div.sk-bangumi[data-dayofweek]"):
        wd = int(day["data-dayofweek"])
        for li in day.select("li"):
            a = li.select_one('a.an-text[href^="/Home/Bangumi/"]')
            if not a:
                continue
            date = li.select_one(".date-text")
            out.append(
                Bangumi(
                    bangumi_id=a["href"].rsplit("/", 1)[-1],
                    name=a.get("title") or a.get_text(strip=True),
                    weekday=wd,
                    updated=date.get_text(strip=True) if date else "",
                )
            )
    return out


async def search_mikan(http: httpx.AsyncClient, base: str, keyword: str) -> list[Bangumi]:
    r = await http.get(base + "/Home/Search", params={"searchstr": keyword})
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out, seen = [], set()
    for a in soup.select('ul.an-ul a[href^="/Home/Bangumi/"]'):
        bid = a["href"].rsplit("/", 1)[-1]
        name_el = a.select_one(".an-text")
        if not name_el or bid in seen:
            continue
        seen.add(bid)
        out.append(Bangumi(bid, name_el.get("title") or name_el.get_text(strip=True)))
    return out


async def mikan_bangumi_info(http: httpx.AsyncClient, base: str, bangumi_id: str) -> tuple[str | None, int | None]:
    """(name, total episodes) from a Mikan bangumi page; the page lists e.g. "总集数：12"."""
    r = await http.get(f"{base}/Home/Bangumi/{bangumi_id}")
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    el = soup.select_one("p.bangumi-title")
    total = None
    for p in soup.select("p.bangumi-info"):
        m = re.search(r"总集数[:：]\s*(\d+)", p.get_text(" ", strip=True))
        if m:
            total = int(m.group(1))
    return (el.get_text(strip=True) if el else None), total
