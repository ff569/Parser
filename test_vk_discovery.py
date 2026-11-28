import asyncio
import logging
import sys

from parsers.vk import parse_vk_groups

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

QUERY = sys.argv[1] if len(sys.argv) > 1 else "маникюр казань"
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 30


async def main() -> None:
    print(f"== VK discovery test: query={QUERY!r} limit={LIMIT} ==")
    headers, rows = await parse_vk_groups(QUERY, LIMIT)
    print(f"OK: {len(rows)} groups")
    print("headers:", headers)
    for row in rows[:10]:
        print("  ", row)
    if len(rows) < LIMIT:
        print(f"NOTE: got {len(rows)} < {LIMIT}; try a broader query or bigger limit")


if __name__ == "__main__":
    asyncio.run(main())
