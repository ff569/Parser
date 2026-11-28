import json
import secrets
import sqlite3
import time

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    job_type TEXT NOT NULL,
    params TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    price_stars INTEGER NOT NULL DEFAULT 0,
    file_label TEXT,
    created_at INTEGER NOT NULL,
    taken_at INTEGER,
    finished_at INTEGER,
    error TEXT,
    executor TEXT NOT NULL DEFAULT 'actions',
    worker_id TEXT,
    telegram_payment_charge_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_executor ON jobs (executor, status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs (user_id, created_at);

CREATE TABLE IF NOT EXISTS heartbeats (
    worker_id TEXT PRIMARY KEY,
    last_seen INTEGER NOT NULL,
    version TEXT
);

CREATE TABLE IF NOT EXISTS leads (
    user_id INTEGER PRIMARY KEY,
    source TEXT,
    stage TEXT DEFAULT 'new',
    note TEXT,
    updated_at INTEGER
);
"""


def now() -> int:
    return int(time.time())


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db() -> None:
    conn = _connect()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def create_job(
    user_id: int,
    job_type: str,
    params: dict,
    price_stars: int,
    executor: str,
    charge_id: str | None = None,
    max_attempts: int = 3,
) -> dict:
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO jobs (user_id, job_type, params, status, attempts, max_attempts,"
            " price_stars, created_at, executor, telegram_payment_charge_id)"
            " VALUES (?, ?, ?, 'new', 0, ?, ?, ?, ?, ?)",
            (
                user_id,
                job_type,
                json.dumps(params, ensure_ascii=False),
                max_attempts,
                price_stars,
                now(),
                executor,
                charge_id,
            ),
        )
        job_id = cur.lastrowid
        label = f"j{job_id}-{secrets.token_hex(2)}"
        conn.execute("UPDATE jobs SET file_label = ? WHERE id = ?", (label, job_id))
        conn.commit()
    finally:
        conn.close()
    return get_job(job_id)


def get_job(job_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def claim_job(executor: str, worker_id: str) -> dict | None:
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM jobs WHERE executor = ? AND status = 'new'"
            " AND attempts < max_attempts ORDER BY created_at LIMIT 1",
            (executor,),
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        job_id = row["id"]
        conn.execute(
            "UPDATE jobs SET status = 'in_progress', taken_at = ?,"
            " attempts = attempts + 1, worker_id = ? WHERE id = ?",
            (now(), worker_id, job_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_job(job_id)


def finish_job(job_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE jobs SET status = 'done', finished_at = ?, error = NULL WHERE id = ?",
            (now(), job_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_job(job_id)


def report_error(job_id: int, error_text: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        status = "new" if row["attempts"] < row["max_attempts"] else "failed"
        conn.execute(
            "UPDATE jobs SET status = ?, error = ? WHERE id = ?",
            (status, error_text, job_id),
        )
        conn.commit()
        job = get_job(job_id)
    finally:
        conn.close()
    return job


def requeue_stale_in_progress(cutoff_sec: int) -> list[dict]:
    conn = _connect()
    ids = []
    try:
        rows = conn.execute(
            "SELECT id FROM jobs WHERE status = 'in_progress' AND taken_at < ?",
            (now() - cutoff_sec,),
        ).fetchall()
        for row in rows:
            target = conn.execute(
                "SELECT attempts, max_attempts FROM jobs WHERE id = ?", (row["id"],)
            ).fetchone()
            if target["attempts"] < target["max_attempts"]:
                status = "new"
            else:
                status = "failed"
            conn.execute(
                "UPDATE jobs SET status = ?, error = ? WHERE id = ?",
                (status, "worker died (in_progress timeout)", row["id"]),
            )
            ids.append(row["id"])
        conn.commit()
    finally:
        conn.close()
    return [get_job(job_id) for job_id in ids]


def fail_stale_termux_jobs(cutoff_sec: int) -> list[dict]:
    conn = _connect()
    ids = []
    try:
        rows = conn.execute(
            "SELECT j.id FROM jobs j WHERE j.executor = 'termux'"
            " AND j.status IN ('new', 'in_progress') AND j.created_at < ?"
            " AND NOT EXISTS ("
            "   SELECT 1 FROM heartbeats h"
            "   WHERE h.worker_id LIKE 'termux%' AND h.last_seen > ?"
            ")",
            (now() - cutoff_sec, now() - cutoff_sec),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE jobs SET status = 'failed', error = ? WHERE id = ?",
                ("termux worker offline more than 24h", row["id"]),
            )
            ids.append(row["id"])
        conn.commit()
    finally:
        conn.close()
    return [get_job(job_id) for job_id in ids]


def stale_heartbeats(cutoff_sec: int) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM heartbeats WHERE last_seen < ?", (now() - cutoff_sec,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def stale_new_jobs(cutoff_sec: int) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status = 'new' AND created_at < ?",
            (now() - cutoff_sec,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def pending_count(executor: str) -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE executor = ? AND status IN ('new', 'in_progress')",
            (executor,),
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def upsert_heartbeat(worker_id: str, version: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO heartbeats (worker_id, last_seen, version) VALUES (?, ?, ?)"
            " ON CONFLICT(worker_id) DO UPDATE SET last_seen = excluded.last_seen,"
            " version = excluded.version",
            (worker_id, now(), version),
        )
        conn.commit()
    finally:
        conn.close()


def list_heartbeats() -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM heartbeats ORDER BY worker_id").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def upsert_lead(user_id: int, source: str = "chat_auto", stage: str = "new", note: str = "") -> None:
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO leads (user_id, source, stage, note, updated_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET updated_at = excluded.updated_at",
            (user_id, source, stage, note, now()),
        )
        conn.commit()
    finally:
        conn.close()


def count_leads() -> int:
    conn = _connect()
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM leads").fetchone()
        return row["n"]
    finally:
        conn.close()


def list_user_jobs(user_id: int, limit: int = 10) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def queue_stats() -> dict:
    conn = _connect()
    try:
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
        stats = {r["status"]: r["n"] for r in rows}
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE status IN ('new', 'in_progress')"
            " AND executor = 'termux'"
        ).fetchone()
        stats["termux_pending"] = row["n"]
        return stats
    finally:
        conn.close()
