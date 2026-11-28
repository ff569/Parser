#!/data/data/com.termux/files/usr/bin/bash
cd "$(dirname "$0")"

export BOT_TOKEN="${BOT_TOKEN:-}"
export WORKER_TOKEN="${WORKER_TOKEN:-}"
export BASE_URL="${BASE_URL:-}"
export WORKER_ID="${WORKER_ID:-termux-1}"

if [ -z "$BOT_TOKEN" ] || [ -z "$WORKER_TOKEN" ] || [ -z "$BASE_URL" ]; then
    echo "Usage: BOT_TOKEN=... WORKER_TOKEN=... BASE_URL=https://<service>.onrender.com bash start_worker.sh"
    exit 1
fi

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock
exec python parser_termux.py
