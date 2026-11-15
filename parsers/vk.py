import os
import re
import time

import vk_api

HEADERS = ["name", "screen_name", "members", "contacts", "description", "last_post_date"]

_PHONE_RE = re.compile(r"[\+7\u0438]?[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_SITE_RE = re.compile(r"https?://[\w.-]+")


def _extract_contacts(description: str) -> str:
    if not description:
        return ""
    phones = _PHONE_RE.findall(description)
    emails = _EMAIL_RE.findall(description)
    found = phones[:3] + emails[:2]
    return "; ".join(found)


def parse_vk_groups(query: str, limit: int = 300) -> tuple[list, list]:
    token = os.environ.get("VK_TOKEN", "")
    if not token:
        raise RuntimeError("VK_TOKEN is not set")
    limit = min(int(limit), 1000)
    vk = vk_api.VkApi(token=token).get_api()
    found = vk.groups.search(q=query, count=min(limit, 1000))
    groups = (found.get("items") or [])[:limit]
    if not groups:
        raise RuntimeError(f"vk: no groups found for query {query!r}")
    ids = [str(g["id"]) for g in groups]
    info_by_id = {}
    for start in range(0, len(ids), 100):
        chunk = ids[start : start + 100]
        info = vk.groups.getById(
            group_ids=",".join(chunk),
            fields="members_count,description,screen_name,activity,site",
        )
        for item in info:
            info_by_id[item["id"]] = item
    rows = []
    for group in groups:
        item = info_by_id.get(group["id"], {})
        description = item.get("description") or ""
        last_post = ""
        if len(rows) < 100:
            try:
                wall = vk.wall.get(owner_id=-group["id"], count=1)
                if wall.get("items"):
                    last_post = time.strftime("%Y-%m-%d", time.localtime(wall["items"][0]["date"]))
            except Exception:
                last_post = ""
        rows.append(
            [
                item.get("name") or group.get("name", ""),
                "vk.com/" + (item.get("screen_name") or f"club{group['id']}"),
                item.get("members_count", 0),
                _extract_contacts(description),
                description[:500],
                last_post,
            ]
        )
    return HEADERS, rows
