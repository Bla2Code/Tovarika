"""One stage per tick. Persist the result before starting the next external operation."""

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from .catalog import PublishConflict, local_path
from .codex import Codex, CodexError
from .images import ImageError, prepare
from .publish import publish
from .scheduler import copy_checked, fingerprint, regular
from .state import Queue


def _sha(path: Path) -> str:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        if not regular(os.fstat(f.fileno())):
            raise PublishConflict("unsafe_path")
        return hashlib.file_digest(f, "sha256").hexdigest()


def _duplicate(root: Path, *hashes: str) -> bool:
    for path in local_path(root, "assets/templates").glob("tpl_*/*.webp"):
        if path.name.startswith(".") or path.parent.is_symlink() or path.is_symlink():
            continue
        if _sha(path) in hashes:
            return True
    return False


class Pipeline:
    def __init__(self, root: Path, queue: Queue, cli: Codex):
        self.root = root.resolve()
        self.queue = queue
        self.cli = cli
        for name in ("inbox", "processed", "failed"):
            local_path(self.root, f"assets/template-{name}").mkdir(parents=True, exist_ok=True)

    def check_login(self):
        if self.cli.logged_in():
            self.queue.db.execute(
                "UPDATE jobs SET status='pending', error=NULL WHERE status='auth_required'"
            )
        else:
            print("auth_required https://developers.openai.com/codex/auth/", flush=True)

    def tick(self) -> bool:
        job = self.queue.next_job()
        if job is None:
            return False
        started = time.monotonic()
        key = job["id"]
        try:
            self._advance(job)
        except PublishConflict as exc:
            self.queue.update(key, status="needs_review", error=exc.code)
        except ImageError as exc:
            self._finish(key, "failed", exc.code)
        except CodexError as exc:
            if exc.code == "needs_review":
                self._finish(key, "needs_review", "image_issues", feedback=json.dumps(exc.feedback))
            elif exc.code in ("auth_required", "quota_wait"):
                self.queue.update(
                    key,
                    status=exc.code,
                    error=exc.code,
                    due=exc.retry_at,
                )
            else:
                self._retry(job, exc.code, exc.feedback)
        except (OSError, subprocess.TimeoutExpired):
            self._retry(job, "filesystem_or_process_error")
        except Exception:  # noqa: BLE001 — isolate one job without logging its contents
            # Keep unknown failures isolated. Raw exception text can contain user input.
            self.queue.update(key, status="needs_review", error="unexpected_error")
        current = self.queue.get(key)
        print(
            json.dumps(
                {
                    "id": key,
                    "stage": "archive" if job["outcome"] else job["stage"],
                    "status": current["status"],
                    "error": current["error"],
                    "seconds": round(time.monotonic() - started, 2),
                }
            ),
            flush=True,
        )
        return True

    def _finish(self, key, outcome, error=None, **fields):
        # The archive has a separate checkpoint, so a failed move cannot re-run publication.
        self.queue.update(
            key, status="processing", outcome=outcome, error=error, attempts=0, due=None, **fields
        )

    def _retry(self, job, code, feedback=None):
        count = job["attempts"] + 1
        if count >= 3:
            if job["outcome"] or job["stage"] == "write":
                self.queue.update(job["id"], status="needs_review", error=code, attempts=count)
            else:
                self._finish(job["id"], "failed", code)
            return
        self.queue.update(
            job["id"],
            status="retry_wait",
            error=code,
            attempts=count,
            due=time.time() + 30 * count,
            feedback=json.dumps(feedback) if feedback else job["feedback"],
        )

    def _advance(self, job):
        key = job["id"]
        work = self.queue.directory / str(key)
        work.mkdir(exist_ok=True)
        source = self.queue.directory / job["archive"]
        if not source.exists():
            # An explicit retry of a failed job reuses its original without deleting the archive.
            source = self.root / "assets/template-failed" / job["archive"]
        if job["outcome"]:
            self._archive(job, source)
            return
        if job["duplicate_of"] is not None:
            self._finish(key, "duplicate")
            return

        stage = job["stage"]
        status = {"review": "validating", "write": "writing"}.get(stage, "processing")
        self.queue.update(key, status=status, due=None)
        if stage == "prepare":
            if _sha(source) != job["sha"]:
                raise PublishConflict("source_changed")
            _, webp = prepare(source, work)
            if _duplicate(self.root, job["sha"], _sha(webp)):
                self._finish(key, "duplicate")
                return
            self.queue.update(key, stage="generate", error=None, attempts=0)
            return

        image, webp = work / "input.png", work / "reference.webp"
        draft = json.loads(job["draft"]) if job["draft"] else None
        if stage == "generate":
            feedback = json.loads(job["feedback"] or "[]")
            draft = self.cli.generate(work, image, feedback, draft)
            if draft["imageIssues"]:
                raise CodexError("needs_review", draft["imageIssues"])
            self.queue.update(
                key, stage="review", draft=json.dumps(draft), error=None, feedback=None, attempts=0
            )
        elif stage == "review":
            feedback = self.cli.review(work, image, webp, draft)
            if feedback:
                # Count full correction cycles separately from transport/schema failures.
                corrections = job["corrections"] + 1
                if corrections >= 3:
                    self._finish(key, "failed", "review_rejected", feedback=json.dumps(feedback))
                    return
                self.queue.update(
                    key,
                    stage="generate",
                    corrections=corrections,
                    attempts=0,
                    feedback=json.dumps(feedback),
                )
            else:
                self.queue.update(key, stage="write", attempts=0, error=None)
        elif stage == "write":
            if not (work / "publication.json").exists() and _duplicate(self.root, _sha(webp)):
                self._finish(key, "duplicate")
                return
            report = publish(self.root, work, draft, webp)
            self._finish(key, "completed", report=json.dumps(report))
        else:
            raise PublishConflict("invalid_checkpoint")

    def _archive(self, job, source: Path):
        outcome = job["outcome"]
        folder = "failed" if outcome in ("failed", "needs_review") else "processed"
        dest = local_path(self.root, f"assets/template-{folder}/{job['archive']}")
        if not dest.exists():
            if not source.is_file():
                raise PublishConflict("missing_original")
            if copy_checked(source, dest, fingerprint(source.lstat())) != job["sha"]:
                raise PublishConflict("source_changed")
        elif _sha(dest) != job["sha"]:
            raise PublishConflict("archive_conflict")
        if folder == "failed":
            reason = local_path(self.root, str(dest.relative_to(self.root)) + ".txt")
            if not reason.exists():
                with reason.open("x", encoding="utf-8") as out:
                    out.write(f"job={job['id']} error={job['error']}\n")
        if source.parent == self.queue.directory:
            source.unlink(missing_ok=True)
        self.queue.update(job["id"], status=outcome, outcome=None, due=None)
        if folder == "processed":
            # The archive, checksum and report are durable. Drop the private working copies.
            shutil.rmtree(self.queue.directory / str(job["id"]), ignore_errors=True)
