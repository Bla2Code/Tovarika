"""Poll only the incoming directory, independently of retries and CLI wake-ups."""

import hashlib
import os
import re
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event
from uuid import uuid4

from .state import Queue


def fingerprint(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"


def regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def copy_checked(source: Path, destination: Path, expected: str) -> str | None:
    """Stream a stable snapshot; refuse a replacement, hard link, symlink or FIFO."""
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not regular(info) or fingerprint(info) != expected:
            return None
        digest = hashlib.sha256()
        with NamedTemporaryFile(dir=destination.parent, delete_on_close=False) as tmp:
            remaining = info.st_size
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    return None
                digest.update(chunk)
                tmp.write(chunk)
                remaining -= len(chunk)
            if fingerprint(os.fstat(fd)) != expected:
                return None
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.link(tmp.name, destination)
    return digest.hexdigest()


def _image_suffix(path: Path, identity: str) -> str | None:
    suffix = path.suffix.lower()
    if suffix:
        return suffix if suffix in {".png", ".jpg", ".jpeg", ".webp"} else None
    # Downloads can lack a suffix. Only admit recognized signatures here.
    # Pillow still verifies and decodes the complete stable snapshot before Codex.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not regular(info) or fingerprint(info) != identity:
            return None
        header = stream.read(12)
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith(b"RIFF") and header[8:] == b"WEBP":
        return ".webp"
    return None


def _ingest(queue: Queue, path: Path, identity: str, suffix: str):
    # Archive names remain recognizable even when the user drops two files named alike.
    stem = re.sub(r"[^\w -]", "_", path.stem)[:40]
    archive = f"{uuid4().hex}-{stem}{suffix}"
    source = queue.directory / archive
    sha = copy_checked(path, source, identity)
    if not sha:
        return
    try:
        queue.add(sha, archive)
    except Exception:
        source.unlink()
        raise
    # A restart before unlinking can only register a duplicate, never a second template.
    if fingerprint(path.lstat()) == identity:
        path.unlink()


def scan(root: Path, queue: Queue):
    inbox = root / "assets/template-inbox"
    if inbox.is_symlink():
        raise OSError("unsafe_inbox")
    seen = dict(queue.db.execute("SELECT name, fingerprint FROM observations"))
    for path in sorted(inbox.iterdir()):
        if path.name.startswith(".") or path.name == "openai_api_key":
            continue
        try:
            info = path.lstat()
            if not regular(info):
                continue
            current = fingerprint(info)
            suffix = _image_suffix(path, current)
            if not suffix:
                continue
            if seen.pop(path.name, None) == current:
                _ingest(queue, path, current, suffix)
                queue.db.execute("DELETE FROM observations WHERE name=?", (path.name,))
            else:
                queue.db.execute(
                    "INSERT OR REPLACE INTO observations VALUES (?,?)", (path.name, current)
                )
        except FileNotFoundError:
            continue
        except OSError:
            print("intake_error", flush=True)
    queue.db.executemany("DELETE FROM observations WHERE name=?", [(name,) for name in seen])


def _poll(root: Path, directory: Path, interval: int, stop: Event):
    # A model call can outlast several scans. Keep intake independent and use
    # a separate SQLite connection while a single worker processes jobs in order.
    queue = Queue(directory)
    with closing(queue.db):
        while not stop.wait(interval):
            scan(root, queue)


def run(pipeline, once: bool, interval: int):
    queue = pipeline.queue
    with queue.worker():
        pipeline.check_login()
        scan(pipeline.root, queue)
        if once:
            if queue.db.execute("SELECT 1 FROM observations LIMIT 1").fetchone():
                time.sleep(1)
                scan(pipeline.root, queue)
            while pipeline.tick():
                pass
            return
        stop = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            poller = pool.submit(_poll, pipeline.root, queue.directory, interval, stop)
            try:
                while not poller.done():
                    if not pipeline.tick():
                        time.sleep(min(2, interval))
                poller.result()
            finally:
                stop.set()
