import aiohttp

from parsers.base import SourceBlocked

SEARCH_URL = "https://search.wb.ru/exactmatch/ru/common/v5/search"
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.wildberries.ru",
    "Referer": "https://www.wildberries.ru/",
}

HEADERS = ["name", "brand", "price", "rating", "feedbacks", "url"]

SORT_MAP = {
    "price_asc": "priceasc",
    "price_desc": "pricedesc",
    "popular": "popular",
    "rate": "rate",
}


async def parse_wb(query: str, sort: str = "price_asc", limit: int = 200) -> tuple[list, list]:
    limit = min(int(limit), 1000)
    rows = []
    page = 1
    async with aiohttp.ClientSession(headers=BROWSER_HEADERS) as session:
        while len(rows) < limit and page <= 10:
            params = {
                "appType": "1",
                "curr": "rub",
                "dest": "-1257786",
                "sort": SORT_MAP.get(sort, "popular"),
                "resultset": "catalog",
                "query": query,
                "page": page,
                "limit": 100,
            }
            async with session.get(
                SEARCH_URL, params=params, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                if resp.status in (403, 429):
                    raise SourceBlocked(f"wb returned {resp.status}")
                resp.raise_for_status()
                data = await resp.json(content_type=None)
            products = (data.get("data") or {}).get("products") or data.get("products") or []
            if not products:
                break
            for product in products:
                price = round(product.get("salePriceU", 0) / 100, 2)
                rows.append(
                    [
                        product.get("name", ""),
                        product.get("brand", ""),
                        price,
                        product.get("rating", ""),
                        product.get("feedbacks", ""),
                        f"https://www.wildberries.ru/catalog/{product.get('id')}/detail.aspx",
                    ]
                )
            page += 1
    if not rows:
        raise RuntimeError(f"wb: no products returned for query {query!r}")
    return HEADERS, rows[:limit]
