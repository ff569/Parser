import asyncio
import base64
import logging
import os
import re
import time
import urllib.parse
import uuid
from html import unescape

import aiohttp

from parsers.base import SourceBlocked

log = logging.getLogger(__name__)

HEADERS = ["name", "screen_name", "members", "contacts", "description", "last_post_date"]

VK_API_URL = "https://api.vk.com/method/{method}"
ANONYM_TOKEN_URL = "https://api.vk.com/oauth/get_anonym_token"
VK_CLIENT_ID = os.environ.get("VK_CLIENT_ID", "2274003")
VK_CLIENT_SECRET = os.environ.get("VK_CLIENT_SECRET", "hHbZxrka2uZ6jB1inYsH")
VK_API_VERSION = "5.199"
ANONYM_UA = "VKAndroidApp/8.42-15362 (Android 13; SDK 33; Pixel 7; ru; 420x900)"

CSE_API_KEY = os.environ.get("CSE_API_KEY", "")
CSE_CX = os.environ.get("CSE_CX", "")
CSE_URL = "https://www.googleapis.com/customsearch/v1"
CSE_RESULTS_PER_PAGE = 10

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9",
}

_PHONE_RE = re.compile(r"[\+7\u0438]?[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

_SERVICE_PATHS = {
    "away", "login", "join", "restore", "settings", "support", "bugs", "dev",
    "feed", "im", "search", "clublics", "app", "api", "oauth", "id", "album",
    "video", "audio", "photo", "help", "vkme", "coin", "donut", "gifts",
    "share", "snow", "ads", "blog", "jobs", "mobile",
}

_TOKEN = {"value": None, "expired_at": 0}


def _extract_contacts(description: str) -> str:
    if not description:
        return ""
    phones = _PHONE_RE.findall(description)
    emails = _EMAIL_RE.findall(description)
    found = phones[:3] + emails[:2]
    return "; ".join(found)


async def _anonym_token(session: aiohttp.ClientSession) -> str:
    now = int(time.time())
    if _TOKEN["value"] and _TOKEN["expired_at"] > now + 60:
        return _TOKEN["value"]
    params = {
        "client_id": VK_CLIENT_ID,
        "client_secret": VK_CLIENT_SECRET,
        "device_id": str(uuid.uuid4()),
    }
    async with session.get(
        ANONYM_TOKEN_URL,
        params=params,
        headers={"User-Agent": ANONYM_UA},
        timeout=aiohttp.ClientTimeout(total=20),
    ) as resp:
        if resp.status in (403, 429):
            raise SourceBlocked(f"vk oauth returned {resp.status}")
        data = await resp.json(content_type=None)
    token = data.get("token")
    if not token:
        raise RuntimeError(f"vk anonym token unavailable: {data}")
    _TOKEN["value"] = token
    _TOKEN["expired_at"] = int(data.get("expired_at", now + 86000))
    return token


async def _api_call(session: aiohttp.ClientSession, method: str, retries: int = 3, **params):
    token = await _anonym_token(session)
    params.update({"access_token": token, "v": VK_API_VERSION})
    delay = 0.5
    for attempt in range(retries):
        async with session.get(
            VK_API_URL.format(method=method),
            params=params,
            headers={"User-Agent": ANONYM_UA},
            timeout=aiohttp.ClientTimeout(total=20),
        ) as resp:
            if resp.status in (403, 429):
                raise SourceBlocked(f"vk api returned {resp.status}")
            data = await resp.json(content_type=None)
        error = data.get("error")
        if not error:
            return data["response"]
        code = error.get("error_code")
        if code in (6, 9, 10) and attempt < retries - 1:
            await asyncio.sleep(delay)
            delay *= 2
            continue
        raise RuntimeError(f"vk {method} error {code}: {error.get('error_msg')}")


def _decode_bing_redirect(href: str) -> str:
    m = re.search(r"[&?]u=a1([A-Za-z0-9_-]+)", href)
    if not m:
        return href
    padded = m.group(1) + "=" * (-len(m.group(1)) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8", "ignore")
    except Exception:
        return href


def _extract_candidates(html: str) -> list:
    if not html:
        return []
    found = []
    for href in re.findall(r'href="([^"]+)"', html):
        href = unescape(href)
        if "/ck/a" in href:
            href = _decode_bing_redirect(href)
        m = re.search(r"/(?:club|public|event)(\d+)", href)
        if m:
            found.append(m.group(1))
            continue
        m = re.match(r"https?://(?:m\.)?vk\.(?:com|ru)/([A-Za-z][A-Za-z0-9_.]{2,60})", href)
        if m and m.group(1).lower() not in _SERVICE_PATHS and not m.group(1).endswith(".php"):
            found.append(m.group(1))
    return found


async def _fetch_html(session: aiohttp.ClientSession, url: str, params=None, data=None) -> str:
    host = urllib.parse.urlsplit(url).netloc
    try:
        async with session.request(
            "POST" if data else "GET",
            url,
            params=params,
            data=data,
            headers=BROWSER_HEADERS,
            timeout=aiohttp.ClientTimeout(total=25),
        ) as resp:
            if resp.status != 200:
                log.warning("vk discovery: %s -> HTTP %s", host, resp.status)
                return ""
            return await resp.text()
    except Exception as exc:
        log.warning("vk discovery: %s failed: %s", host, exc)
        return ""


async def _engine_cse(session, q, want):
    if not (CSE_API_KEY and CSE_CX):
        return []
    pages = min((want + CSE_RESULTS_PER_PAGE - 1) // CSE_RESULTS_PER_PAGE, 10)
    out = []
    for page in range(pages):
        params = {
            "key": CSE_API_KEY,
            "cx": CSE_CX,
            "q": q,
            "num": str(CSE_RESULTS_PER_PAGE),
            "start": str(page * CSE_RESULTS_PER_PAGE + 1),
        }
        try:
            async with session.get(CSE_URL, params=params, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status != 200:
                    log.warning("vk discovery: cse -> HTTP %s", resp.status)
                    return out
                data = await resp.json(content_type=None)
        except Exception as exc:
            log.warning("vk discovery: cse failed: %s", exc)
            return out
        items = data.get("items") or []
        for item in items:
            link = item.get("link") or ""
            m = re.match(r"https?://(?:m\.)?vk\.(?:com|ru)/(?:club|public|event)(\d+)$", link)
            if m:
                out.append(m.group(1))
                continue
            m = re.match(r"https?://(?:m\.)?vk\.(?:com|ru)/([A-Za-z][A-Za-z0-9_.]{2,60})$", link)
            if m and m.group(1).lower() not in _SERVICE_PATHS and not m.group(1).endswith(".php"):
                out.append(m.group(1))
        if len(out) >= want or not items:
            break
    return out


async def _engine_bing(session, q, want):
    out = []
    for first in (1, 31, 61, 91):
        html = await _fetch_html(
            session, "https://www.bing.com/search", params={"q": q, "count": "30", "first": str(first)}
        )
        found = _extract_candidates(html)
        out += found
        if not found or len(out) >= want:
            break
    return out


async def _engine_google(session, q, want):
    html = await _fetch_html(
        session, "https://www.google.com/search", params={"q": q, "num": "50", "hl": "ru", "filter": "0"}
    )
    return _extract_candidates(html)


async def _engine_ddg_lite(session, q, want):
    html = await _fetch_html(session, "https://lite.duckduckgo.com/lite/", params={"q": q, "kl": "ru-ru"})
    return _extract_candidates(html)


async def _engine_ddg_html(session, q, want):
    html = await _fetch_html(session, "https://html.duckduckgo.com/html/", data={"q": q, "kl": "ru-ru"})
    return _extract_candidates(html)


async def _engine_mojeek(session, q, want):
    html = await _fetch_html(session, "https://www.mojeek.com/search", params={"q": q})
    return _extract_candidates(html)


async def _engine_ecosia(session, q, want):
    html = await _fetch_html(session, "https://www.ecosia.org/search", params={"q": q})
    return _extract_candidates(html)


async def _engine_startpage(session, q, want):
    html = await _fetch_html(
        session, "https://www.startpage.com/sp/search", params={"query": q, "cat": "web", "language": "russian"}
    )
    return _extract_candidates(html)


async def _engine_brave(session, q, want):
    html = await _fetch_html(session, "https://search.brave.com/search", params={"q": q})
    return _extract_candidates(html)


async def _engine_searx(session, q, want):
    for base in ("https://searx.be", "https://priv.au"):
        html = await _fetch_html(session, base + "/search", params={"q": q, "language": "ru"})
        found = _extract_candidates(html)
        if found:
            return found
    return []


async def _discover(session: aiohttp.ClientSession, query: str, want: int) -> list:
    q = f"site:vk.com {query}"
    engines = (
        _engine_cse,
        _engine_bing,
        _engine_google,
        _engine_ddg_lite,
        _engine_ddg_html,
        _engine_mojeek,
        _engine_ecosia,
        _engine_startpage,
        _engine_brave,
        _engine_searx,
    )
    candidates = []
    for engine in engines:
        try:
            found = await engine(session, q, want)
        except Exception as exc:
            log.warning("vk discovery engine %s crashed: %s", engine.__name__, exc)
            found = []
        log.info("vk discovery engine %s -> %d candidates", engine.__name__, len(found))
        candidates += found
        if len(candidates) >= want:
            break
    unique = list(dict.fromkeys(candidates))
    log.info("vk discovery total: %d unique candidates (want %d)", len(unique), want)
    return unique[:want]


async def _enrich_group(session: aiohttp.ClientSession, ref: str):
    try:
        if ref.isdigit():
            response = await _api_call(
                session,
                "wall.get",
                owner_id=f"-{ref}",
                count=1,
                extended=1,
                fields="members_count,description,screen_name",
            )
        else:
            response = await _api_call(
                session,
                "wall.get",
                domain=ref,
                count=1,
                extended=1,
                fields="members_count,description,screen_name",
            )
    except SourceBlocked:
        raise
    except Exception:
        return None
    groups = response.get("groups") or []
    if not groups:
        return None
    group = groups[0]
    items = response.get("items") or []
    last_post = ""
    if items and items[0].get("date"):
        last_post = time.strftime("%Y-%m-%d", time.localtime(items[0]["date"]))
    description = group.get("description") or ""
    return {
        "id": group["id"],
        "name": group.get("name", ""),
        "link": "vk.com/" + (group.get("screen_name") or f"club{group['id']}"),
        "members": group.get("members_count", 0),
        "contacts": _extract_contacts(description),
        "description": description[:500],
        "last_post": last_post,
    }


async def parse_vk_groups(query: str, limit: int = 300) -> tuple:
    limit = min(int(limit), 1000)
    async with aiohttp.ClientSession() as session:
        candidates = await _discover(session, query, limit * 3)
        if not candidates:
            raise RuntimeError(
                "vk: discovery returned no communities "
                "(search engines may block this IP; consider running the job from Termux)"
            )
        seen = set()
        groups = []
        for ref in candidates:
            if len(groups) >= limit:
                break
            info = await _enrich_group(session, ref)
            if not info or info["id"] in seen:
                continue
            seen.add(info["id"])
            groups.append(info)
            await asyncio.sleep(0.35)
        if not groups:
            raise RuntimeError("vk: no valid open communities could be enriched")
        groups.sort(key=lambda g: g["members"], reverse=True)
        rows = [
            [g["name"], g["link"], g["members"], g["contacts"], g["description"], g["last_post"]]
            for g in groups
        ]
    return HEADERS, rows[:limit]
