import asyncio
from html.parser import HTMLParser
from urllib.parse import quote

import aiohttp

from parsers.base import SourceBlocked

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Referer": "https://www.avito.ru/",
    "Cache-Control": "no-cache",
}

HEADERS = ["title", "price", "url"]


class _ListingParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self._in_item = False
        self._depth = 0
        self._current = None
        self._capture = None
        self._buf = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div" and attrs.get("data-marker") == "item":
            self._in_item = True
            self._depth = 1
            self._current = {"title": "", "price": "", "url": ""}
            return
        if not self._in_item:
            return
        if tag == "div":
            self._depth += 1
        elif tag == "meta" and attrs.get("itemprop") == "price":
            self._current["price"] = attrs.get("content", "")
        elif tag == "a" and not self._current["url"]:
            href = attrs.get("href", "")
            if href.startswith("/"):
                self._current["url"] = "https://www.avito.ru" + href
        elif tag == "h3":
            self._capture = "title"
            self._buf = []

    def handle_endtag(self, tag):
        if not self._in_item:
            return
        if tag == "div":
            self._depth -= 1
            if self._depth <= 0:
                self._in_item = False
                if self._current and (self._current["title"] or self._current["url"]):
                    self.items.append(self._current)
                self._current = None
        elif tag == "h3" and self._capture == "title":
            self._current["title"] = " ".join("".join(self._buf).split())
            self._capture = None

    def handle_data(self, data):
        if self._capture and self._current is not None:
            self._buf.append(data)


async def parse_avito(query: str, city: str = "all", limit: int = 200) -> tuple[list, list]:
    url = f"https://www.avito.ru/{city}?q={quote(query)}&s=104"
    async with aiohttp.ClientSession(headers=BROWSER_HEADERS) as session:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            if resp.status in (403, 429):
                raise SourceBlocked(f"avito returned {resp.status}")
            resp.raise_for_status()
            html = await resp.text()
    parser = _ListingParser()
    parser.feed(html)
    rows = [[i["title"], i["price"], i["url"]] for i in parser.items[:limit]]
    if not rows:
        raise RuntimeError("avito: no items parsed (layout changed or captcha)")
    return HEADERS, rows
