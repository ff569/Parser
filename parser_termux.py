import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import time

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from parsers.avito import parse_avito
from parsers.base import SourceBlocked
from parsers.excel import build_xlsx
from parsers.vk import parse_vk_groups
from parsers.wb import parse_wb

POLL_INTERVAL = 60
HEARTBEAT_INTERVAL = 300
SOURCE_BLOCK_PAUSE = 900
SOURCE_BLOCK_THRESHOLD = 3

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("termux-worker")


def _battery_status() -> str:
    try:
        out = subprocess.run(
            ["termux-battery-status"], capture_output=True, text=True, timeout=10
        )
        if out.returncode == 0:
            data = json.loads(out.stdout)
            level = data.get("percentage")
            status = data.get("status")
            if level is not None and int(level) <= 20:
                return f" LOW_BATTERY({level}%, {status})"
            return ""
    except Exception:
        pass
    return ""


async def _heartbeat(session: aiohttp.ClientSession, worker_id: str, version: str) -> None:
    payload = {"worker_id": worker_id, "version": version + _battery_status()}
    try:
        async with session.post(
            f"{config.BASE_URL}/worker/heartbeat", json=payload, timeout=aiohttp.ClientTimeout(total=90)
        ) as resp:
            if resp.status != 200:
                log.warning("heartbeat %s: %s", resp.status, await resp.text())
    except Exception:
        log.exception("heartbeat failed")


async def _fetch_job(session: aiohttp.ClientSession, worker_id: str) -> dict | None:
    try:
        async with session.get(
            f"{config.BASE_URL}/worker/jobs",
            params={"worker_id": worker_id, "executor": "termux", "limit": 1},
            timeout=aiohttp.ClientTimeout(total=90),
        ) as resp:
            if resp.status != 200:
                log.warning("fetch jobs %s: %s", resp.status, await resp.text())
                return None
            data = await resp.json()
            return data.get("job")
    except Exception:
        log.exception("fetch job failed")
        return None


async def _report_done(session: aiohttp.ClientSession, job_id: int, rows: int, source: str) -> None:
    async with session.post(
        f"{config.BASE_URL}/worker/jobs/{job_id}/done",
        json={"summary": {"rows": rows, "source": source}},
        timeout=aiohttp.ClientTimeout(total=90),
    ) as resp:
        if resp.status != 200:
            raise RuntimeError(f"done {resp.status}: {await resp.text()}")


async def _report_error(
    session: aiohttp.ClientSession, job_id: int, stage: str, code: str, message: str
) -> None:
    try:
        async with session.post(
            f"{config.BASE_URL}/worker/jobs/{job_id}/error",
            json={"stage": stage, "code": code, "message": message[:500]},
            timeout=aiohttp.ClientTimeout(total=90),
        ) as resp:
            if resp.status != 200:
                log.warning("error report %s: %s", resp.status, await resp.text())
    except Exception:
        log.exception("error report failed")


async def _send_document(bot_token: str, chat_id: int, path: str, caption: str) -> None:
    form = aiohttp.FormData()
    form.add_field("chat_id", str(chat_id))
    form.add_field("caption", caption)
    with open(path, "rb") as fh:
        form.add_field("document", fh, filename=os.path.basename(path), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        async with aiohttp.ClientSession() as plain:
            async with plain.post(
                f"https://api.telegram.org/bot{bot_token}/sendDocument",
                data=form,
                timeout=aiohttp.ClientTimeout(total=300),
            ) as resp:
                body = await resp.text()
                if resp.status != 200:
                    raise RuntimeError(f"sendDocument {resp.status}: {body[:200]}")


async def _run_parser(job: dict) -> tuple[list, list, str]:
    job_type = job["job_type"]
    params = job["params"]
    if job_type == "avito_watch":
        headers, rows = await parse_avito(
            params["query"], params.get("city", "all"), params.get("limit", 200)
        )
        return headers, rows, "avito"
    if job_type == "vk_groups":
        headers, rows = await parse_vk_groups(
            params["query"], params.get("limit", 300)
        )
        return headers, rows, "vk"
    if job_type == "wb_niche":
        headers, rows = await parse_wb(
            params["query"], params.get("sort", "price_asc"), params.get("limit", 200)
        )
        return headers, rows, "wb"
    raise RuntimeError(f"unsupported job_type for termux: {job_type}")


async def _process_job(session: aiohttp.ClientSession, job: dict) -> str:
    job_id = job["id"]
    log.info("job %s taken: %s", job_id, job["job_type"])
    try:
        try:
            headers, rows, source = await _run_parser(job)
        except SourceBlocked as exc:
            await _report_error(session, job_id, "fetch", "source_blocked", str(exc))
            log.warning("job %s source blocked: %s", job_id, exc)
            await asyncio.sleep(60)
            return "blocked"
        except Exception as exc:
            await _report_error(session, job_id, "parse", type(exc).__name__, str(exc))
            log.exception("job %s parse failed", job_id)
            await asyncio.sleep(30)
            return "error"

        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        try:
            build_xlsx(path, headers, rows, job["file_label"])
            await _send_document(
                config.BOT_TOKEN,
                job["user_id"],
                path,
                f"Заказ #{job_id}: {len(rows)} строк",
            )
            await _report_done(session, job_id, len(rows), source)
            log.info("job %s done: %s rows", job_id, len(rows))
        finally:
            if os.path.exists(path):
                os.remove(path)
        return "done"
    except Exception as exc:
        await _report_error(session, job_id, "deliver", type(exc).__name__, str(exc))
        log.exception("job %s deliver failed", job_id)
        return "error"


async def _watch_public_ip(session: aiohttp.ClientSession, known_ip: str) -> str:
    try:
        async with session.get(
            "https://api.ipify.org", timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            ip = (await resp.text()).strip()
    except Exception:
        return known_ip
    if ip and ip != known_ip:
        log.warning(
            "public IP changed: %s -> %s (VK/Avito discovery needs a residential IP; if this is a VPN, turn it off)",
            known_ip or "unknown",
            ip,
        )
        return ip
    return known_ip


async def worker_loop() -> None:
    worker_id = os.environ.get("WORKER_ID", "termux-1")
    version = "1.0"
    last_heartbeat = 0.0
    blocked_streak = 0
    paused_until = 0.0
    known_ip = ""
    last_ip_check = 0.0
    async with aiohttp.ClientSession(headers={"X-Worker-Token": config.WORKER_TOKEN}) as session:
        log.info("worker %s started, polling %s", worker_id, config.BASE_URL)
        while True:
            now = time.time()
            if now - last_heartbeat >= HEARTBEAT_INTERVAL:
                await _heartbeat(session, worker_id, version)
                last_heartbeat = now
            if now - last_ip_check >= 600:
                known_ip = await _watch_public_ip(session, known_ip)
                last_ip_check = now
            if now < paused_until:
                await asyncio.sleep(POLL_INTERVAL)
                continue
            job = await _fetch_job(session, worker_id)
            if not job:
                await asyncio.sleep(POLL_INTERVAL)
                continue
            result = await _process_job(session, job)
            if result == "blocked":
                blocked_streak += 1
                if blocked_streak >= SOURCE_BLOCK_THRESHOLD:
                    log.warning("source blocked %s times, pausing 15 min", blocked_streak)
                    paused_until = time.time() + SOURCE_BLOCK_PAUSE
                    blocked_streak = 0
            elif result == "done":
                blocked_streak = 0
            await asyncio.sleep(1)


def _validate() -> None:
    missing = [
        name
        for name, value in (
            ("BOT_TOKEN", config.BOT_TOKEN),
            ("WORKER_TOKEN", config.WORKER_TOKEN),
            ("BASE_URL", config.BASE_URL),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)}")


if __name__ == "__main__":
    _validate()
    try:
        asyncio.run(worker_loop())
    except KeyboardInterrupt:
        log.info("stopped by user")
