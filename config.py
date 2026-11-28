import os


def _clean(value: str) -> str:
    return value.strip().strip('"').strip("'").strip()


def _int(name: str, default: int = 0) -> int:
    raw = os.environ.get(name, "")
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


BOT_TOKEN = _clean(os.environ.get("BOT_TOKEN", ""))
ADMIN_ID = _int("ADMIN_ID")
WORKER_TOKEN = _clean(os.environ.get("WORKER_TOKEN", ""))
BASE_URL = _clean(os.environ.get("BASE_URL", "")).rstrip("/")
WEBHOOK_PATH = os.environ.get("WEBHOOK_PATH", "")
DB_PATH = os.environ.get("DB_PATH", "data.db")
PORT = _int("PORT", 8080)

GITHUB_REPO = os.environ.get("GITHUB_REPO", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
DGIS_API_KEY = os.environ.get("DGIS_API_KEY", "")

HEARTBEAT_STALE_MIN = _int("HEARTBEAT_STALE_MIN", 60)
JOB_IN_PROGRESS_STALE_MIN = _int("JOB_IN_PROGRESS_STALE_MIN", 30)
JOB_NEW_STALE_MIN = _int("JOB_NEW_STALE_MIN", 120)
TERMUX_DEAD_REFUND_HOURS = _int("TERMUX_DEAD_REFUND_HOURS", 24)
MONITOR_INTERVAL_SEC = _int("MONITOR_INTERVAL_SEC", 1800)

MAX_LIMIT = 1000

if WEBHOOK_PATH:
    WEBHOOK_PATH = "/" + WEBHOOK_PATH.strip("/")
else:
    WEBHOOK_PATH = f"/webhook/{BOT_TOKEN}" if BOT_TOKEN else "/webhook/missing-token"


def validate() -> None:
    missing = [
        name
        for name, value in (
            ("BOT_TOKEN", BOT_TOKEN),
            ("ADMIN_ID", ADMIN_ID),
            ("WORKER_TOKEN", WORKER_TOKEN),
            ("BASE_URL", BASE_URL),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)}")
