"""Single writer, durable checkpoints, independent CLI readers."""

import fcntl
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path


class Busy(Exception):
    pass


class Queue:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(directory / "queue.sqlite", timeout=10, autocommit=True)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY,
                sha TEXT NOT NULL,
                archive TEXT NOT NULL UNIQUE,
                duplicate_of INTEGER REFERENCES jobs(id),
                status TEXT NOT NULL DEFAULT 'pending',
                stage TEXT NOT NULL DEFAULT 'prepare',
                attempts INTEGER NOT NULL DEFAULT 0, corrections INTEGER NOT NULL DEFAULT 0,
                due REAL, error TEXT,
                draft TEXT, feedback TEXT, report TEXT, outcome TEXT,
                updated REAL NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS originals ON jobs(sha) WHERE duplicate_of IS NULL;
            CREATE TABLE IF NOT EXISTS observations (
                name TEXT PRIMARY KEY, fingerprint TEXT NOT NULL
            );
        """)

    @contextmanager
    def worker(self):
        with (self.directory / "worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Busy from None
            yield

    def add(self, sha: str, archive: str) -> int:
        result = self.db.execute(
            """
            INSERT INTO jobs(sha, archive, duplicate_of, updated)
            VALUES (?, ?, (SELECT id FROM jobs WHERE sha=? AND duplicate_of IS NULL), ?)
        """,
            (sha, archive, sha, time.time()),
        )
        return result.lastrowid

    def get(self, job_id: int) -> sqlite3.Row:
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    def update(self, job_id: int, **values):
        values["updated"] = time.time()
        keys = ", ".join(f"{key}=?" for key in values)
        self.db.execute(f"UPDATE jobs SET {keys} WHERE id=?", (*values.values(), job_id))

    def retry(self, job_id: int) -> bool:
        # The watcher owns all files. This command only signals it through SQLite.
        return bool(
            self.db.execute(
                """
                UPDATE jobs SET status='pending', due=NULL, updated=?,
                    attempts=CASE WHEN status IN ('failed','needs_review') THEN 0 ELSE attempts END,
                    corrections=CASE WHEN status IN ('failed','needs_review') THEN 0 ELSE corrections END,
                    error=CASE WHEN outcome IS NOT NULL THEN error END
                WHERE id=? AND status IN ('failed','needs_review','quota_wait','retry_wait','auth_required')
                """,
                (time.time(), job_id),
            ).rowcount
        )

    def next_job(self) -> sqlite3.Row | None:
        now = time.time()
        waiting = self.db.execute(
            "SELECT * FROM jobs WHERE status IN ('quota_wait','auth_required') ORDER BY id LIMIT 1"
        ).fetchone()
        if waiting:
            if waiting["status"] == "quota_wait" and waiting["due"] and waiting["due"] <= now:
                return waiting
            return None
        return self.db.execute(
            """
            SELECT * FROM jobs WHERE status IN ('pending','processing','validating','writing')
                OR (status='retry_wait' AND due<=?)
            ORDER BY (stage='write') DESC, id LIMIT 1
        """,
            (now,),
        ).fetchone()

    def show(self) -> dict:
        counts = dict(self.db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status"))
        rows = self.db.execute("""
            SELECT id, status, stage, attempts, error, due, archive,
                   json_extract(draft, '$.categoryId') AS category_id FROM jobs
            WHERE status NOT IN ('completed','duplicate') ORDER BY id
        """)
        jobs = []
        for row in rows:
            item = dict(row)
            if item["due"]:
                item["due"] = datetime.fromtimestamp(item["due"], UTC).isoformat()
            jobs.append(item)
        last = self.db.execute("""
            SELECT id, report FROM jobs WHERE status='completed' ORDER BY updated DESC LIMIT 1
        """).fetchone()
        return {
            "counts": counts,
            "jobs": jobs,
            "stabilizing": self.db.execute("SELECT count(*) FROM observations").fetchone()[0],
            "last_completed": {"id": last["id"], **json.loads(last["report"])} if last else None,
            "backend_tests": "run_separately",
        }
