import os

import requests

API_URL = "https://catalog.api.2gis.com/3.0/items"
HEADERS = ["name", "address", "phones", "website", "rubrics", "lat", "lon"]


def _extract_contacts(item: dict) -> tuple[str, str]:
    phones = []
    website = ""
    for group in item.get("contact_groups") or []:
        for contact in group.get("contacts") or []:
            ctype = contact.get("type")
            if ctype == "phone":
                phones.append(contact.get("formatted") or contact.get("value", ""))
            elif ctype == "website" and not website:
                website = contact.get("url") or contact.get("value", "")
    return "; ".join(phones), website


def _join_rubrics(rubrics) -> str:
    names = []
    for r in rubrics or []:
        if isinstance(r, dict):
            name = r.get("name") or r.get("title") or ""
            if name:
                names.append(name)
        elif isinstance(r, str) and r:
            names.append(r)
    return ", ".join(names)


def parse_gis_places(city: str, rubric: str, limit: int = 400, api_key: str = "") -> tuple[list, list]:
    key = api_key or os.environ.get("DGIS_API_KEY", "")
    if not key:
        raise RuntimeError("DGIS_API_KEY is not set")
    limit = min(int(limit), 1000)
    params = {
        "q": f"{city} {rubric}",
        "key": key,
        "page_size": 10,
        "fields": "items.point,items.contact_groups,items.address_name,items.rubrics",
        "locale": "ru_RU",
    }
    rows = []
    page = 1
    while len(rows) < limit and page <= 100:
        params["page"] = page
        resp = requests.get(API_URL, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        meta = data.get("meta") or {}
        error = meta.get("error")
        code = meta.get("code")
        if error or (code is not None and code >= 400):
            error = error or {}
            raise RuntimeError(
                f"2gis api error: {error.get('type', 'unknown')} (code {code}): {error.get('message', '')}"
            )
        items = (data.get("result") or {}).get("items") or []
        if not items:
            break
        for item in items:
            phones, website = _extract_contacts(item)
            point = item.get("point") or {}
            rows.append(
                [
                    item.get("name", ""),
                    item.get("address_name", ""),
                    phones,
                    website,
                    _join_rubrics(item.get("rubrics")),
                    point.get("lat", ""),
                    point.get("lon", ""),
                ]
            )
        page += 1
    if not rows:
        raise RuntimeError(f"2gis: no places found for {city!r} / {rubric!r}")
    return HEADERS, rows[:limit]
