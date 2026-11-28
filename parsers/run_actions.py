import asyncio
import json
import logging
import os
import sys
import tempfile
import time

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from parsers.excel import build_xlsx
from parsers.gis import parse_gis_places
from parsers.vk import parse_vk_groups

TG_API = "https://api.telegram.org/bot{token}/{method}"


def _report_done(render_base, worker_token, job_id, rows_count, source):
    if not render_base or not job_id:
        return
    resp = requests.post(
        f"{render_base}/worker/jobs/{job_id}/done",
        json={"summary": {"rows": rows_count, "source": source}},
        headers={"X-Worker-Token": worker_token},
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"render done {resp.status_code}: {resp.text[:200]}")


def _report_error(render_base, worker_token, job_id, stage, code, message):
    if not render_base or not job_id:
        return
    try:
        requests.post(
            f"{render_base}/worker/jobs/{job_id}/error",
            json={"stage": stage, "code": code, "message": message[:500]},
            headers={"X-Worker-Token": worker_token},
            timeout=30,
        )
    except Exception:
        pass


def _send_document(token, chat_id, path, caption):
    with open(path, "rb") as fh:
        resp = requests.post(
            TG_API.format(token=token, method="sendDocument"),
            data={"chat_id": chat_id, "caption": caption},
            files={"document": fh},
            timeout=120,
        )
    if resp.status_code != 200:
        raise RuntimeError(f"sendDocument {resp.status_code}: {resp.text[:200]}")


def main():
    job_id = int(os.environ.get("JOB_ID") or 0)
    user_id = int(os.environ.get("USER_ID") or os.environ.get("ADMIN_ID") or 0)
    job_type = os.environ.get("JOB_TYPE", "")
    file_label = os.environ.get("FILE_LABEL") or f"j{job_id}"
    render_base = os.environ.get("RENDER_BASE_URL", "").rstrip("/")
    worker_token = os.environ.get("WORKER_TOKEN", "")
    bot_token = os.environ["BOT_TOKEN"]

    params = json.loads(os.environ.get("PARAMS_JSON") or "null")
    if not params:
        raw = os.environ.get("INPUT_QUERY", "")
        if job_type == "gis_places":
            city, rubric = [p.strip() for p in raw.split(",", 1)]
            params = {"city": city, "rubric": rubric, "limit": 400}
        else:
            params = {"query": raw, "limit": 300}

    started = time.time()
    try:
        if job_type == "vk_groups":
            headers, rows = asyncio.run(
                parse_vk_groups(params["query"], params.get("limit", 300))
            )
            source = "vk"
        elif job_type == "gis_places":
            headers, rows = parse_gis_places(
                params["city"], params["rubric"], params.get("limit", 400)
            )
            source = "2gis"
        else:
            raise RuntimeError(f"unsupported job_type for actions: {job_type}")

        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        try:
            build_xlsx(path, headers, rows, file_label)
            _send_document(
                bot_token,
                user_id,
                path,
                f"Заказ #{job_id}: {len(rows)} строк, {time.time() - started:.0f} c",
            )
        finally:
            if os.path.exists(path):
                os.remove(path)

        _report_done(render_base, worker_token, job_id, len(rows), source)
        print(f"job {job_id} done: {len(rows)} rows in {time.time() - started:.0f}s")
    except Exception as exc:
        _report_error(render_base, worker_token, job_id, "actions", type(exc).__name__, str(exc))
        raise


if __name__ == "__main__":
    main()
