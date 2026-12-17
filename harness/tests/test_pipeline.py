"""Behavior of the complete worker with a private checkout and simulated model responses."""

import json
import shutil
import time
from collections import deque
from pathlib import Path

import pytest
from PIL import Image

from template_harness.catalog import MASTER, TEMPLATES
from template_harness.codex import CodexError
from template_harness.pipeline import Pipeline
from template_harness.scheduler import run, scan
from template_harness.state import Busy, Queue

from .fixtures import draft
from .test_publish import create_repo


class SimulatedCodex:
    def __init__(self):
        self.generations = deque()
        self.reviews = deque()
        self.requests = []
        self.signed_in = True

    def logged_in(self):
        return self.signed_in

    def generate(self, work, image, feedback, previous):
        self.requests.append(("generate", feedback, previous))
        assert image.is_file()
        if not self.signed_in:
            raise CodexError("auth_required")
        result = self.generations.popleft() if self.generations else draft()
        if isinstance(result, Exception):
            raise result
        return result

    def review(self, work, image, webp, data):
        self.requests.append(("review", data))
        assert image.is_file() and webp.is_file()
        result = self.reviews.popleft() if self.reviews else []
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def worker(tmp_path):
    root = tmp_path / "repo"
    create_repo(root)
    pipeline = Pipeline(root, Queue(tmp_path / "state"), SimulatedCodex())
    yield pipeline
    pipeline.queue.db.close()


def add(worker, name="Обувь.PNG", color="navy") -> Path:
    source = worker.root / "assets/template-inbox" / name
    Image.new("RGB", (400, 500), color).save(source, format="PNG")
    return source


def drain(worker):
    for _ in range(60):
        if not worker.tick():
            return
    pytest.fail("Queue did not settle")


def process(worker):
    scan(worker.root, worker.queue)
    scan(worker.root, worker.queue)
    drain(worker)


def test_two_scans_duplicates_and_archive_deletion(worker):
    original = add(worker)
    scan(worker.root, worker.queue)
    assert not worker.tick()
    add(worker, color="white")
    scan(worker.root, worker.queue)
    assert not worker.tick()
    image = original.read_bytes()
    scan(worker.root, worker.queue)
    assert not original.exists()
    drain(worker)
    status = worker.queue.show()
    assert status["counts"] == {"completed": 1}
    report = status["last_completed"]
    assert report["category_id"] == "cat_shoes"
    assert len(report["files"]) == 5
    for path in [*report["files"], *report["migrations"]]:
        assert (worker.root / path).is_file()
    archive = next((worker.root / "assets/template-processed").glob("*.png"))
    assert archive.read_bytes() == image
    archive.unlink()
    before = (worker.root / MASTER).read_bytes()
    original.with_name("renamed.png").write_bytes(image)
    add(worker, "another.png", "white")
    process(worker)
    assert worker.queue.show()["counts"] == {"completed": 1, "duplicate": 2}
    assert (worker.root / MASTER).read_bytes() == before
    assert len(worker.cli.requests) == 2


def test_batch_corrupt_unsafe_duplicate_and_universal(worker, monkeypatch):
    files = add(worker)
    add(worker, "b.png", "red")
    add(worker, "c.png", "yellow")
    files.with_name("bad.jpg").write_bytes(b"invalid")
    files.with_name("symlink.png").symlink_to(files)
    files.with_name("incomplete.part").touch()
    files.with_name(".private.png").touch()
    worker.cli.generations.append({**draft(), "categoryId": "cat_universal"})
    monkeypatch.setattr("template_harness.scheduler.time.sleep", lambda _: None)
    run(worker, True, 30)
    assert worker.queue.show()["counts"] == {"completed": 3, "failed": 1}
    assert files.with_name("symlink.png").is_symlink()
    assert files.with_name("incomplete.part").exists() and files.with_name(".private.png").exists()
    assert next((worker.root / "assets/template-failed").glob("*.jpg")).read_bytes() == b"invalid"
    assert (
        "invalid_image" in next((worker.root / "assets/template-failed").glob("*.txt")).read_text()
    )
    assert len(list((worker.root / TEMPLATES).glob("tpl_*"))) == 3
    first = json.loads(worker.queue.get(1)["report"])
    assert first["category_id"] == "cat_universal" and first["template_id"] != "tpl_universal_auto"
    assert worker.queue.show()["last_completed"]["sort_order"] == 20
    webp = worker.root / first["files"][0]
    shutil.copyfile(webp, files.with_name("same.webp"))
    process(worker)
    assert worker.queue.show()["counts"]["duplicate"] == 1
    assert len(worker.cli.requests) == 6


@pytest.mark.parametrize(
    ("format_name", "suffix"), [("JPEG", ".jpg"), ("PNG", ".png"), ("WEBP", ".webp")]
)
def test_extensionless_image_requires_stability_and_keeps_original(worker, format_name, suffix):
    inbox = worker.root / "assets/template-inbox"
    source = inbox / "download"
    Image.new("RGB", (36, 48), "orange").save(source, format=format_name)
    original = source.read_bytes()
    (inbox / "notes").write_text("not an image")
    (inbox / "copy.part").write_bytes(original)
    (inbox / "link").symlink_to(source)
    scan(worker.root, worker.queue)
    assert worker.queue.show()["stabilizing"] == 1
    assert not worker.tick()
    scan(worker.root, worker.queue)
    drain(worker)
    assert worker.queue.show()["counts"] == {"completed": 1}
    archive = next((worker.root / "assets/template-processed").glob(f"*{suffix}"))
    assert archive.read_bytes() == original
    assert {p.name for p in inbox.iterdir()} == {"notes", "copy.part", "link"}


def test_watch_polls_while_worker_is_busy(worker, monkeypatch):
    class StopTest(Exception):
        pass

    def busy_tick():
        add(worker, "download")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if worker.queue.get(1):
                raise StopTest
            time.sleep(0.01)
        pytest.fail("Intake stalled while worker was busy")

    monkeypatch.setattr(worker, "tick", busy_tick)
    with pytest.raises(StopTest):
        run(worker, False, 0.05)
    assert worker.queue.show()["counts"] == {"pending": 1}


def test_login_and_quota_resume_only_interrupted_stage(worker):
    add(worker)
    add(worker, "second.png", "white")
    worker.cli.signed_in = False
    process(worker)
    assert worker.queue.show()["counts"] == {"auth_required": 1, "pending": 1}
    worker.cli.signed_in = True
    worker.check_login()
    worker.cli.reviews.extend(
        [CodexError("quota_wait"), CodexError("quota_wait", retry_at=time.time() + 60)]
    )
    drain(worker)
    assert worker.queue.get(1)["status"] == "quota_wait"
    assert worker.queue.get(1)["attempts"] == 0
    assert worker.queue.retry(1)
    drain(worker)
    assert worker.queue.show()["jobs"][0]["due"]
    assert worker.queue.get(2)["status"] == "pending"
    worker.queue.update(1, due=time.time() - 1)
    drain(worker)
    assert worker.queue.show()["counts"] == {"completed": 2}
    assert [x[0] for x in worker.cli.requests] == [
        "generate",
        "generate",
        "review",
        "review",
        "review",
        "generate",
        "review",
    ]


def test_review_and_validation_feedback(worker):
    add(worker)
    worker.cli.generations.append(CodexError("invalid_response", ["categoryId"]))
    worker.cli.reviews.append(["Fix contrast"])
    process(worker)
    assert worker.queue.get(1)["status"] == "retry_wait"
    worker.queue.update(1, due=0)
    drain(worker)
    assert worker.cli.requests[1] == ("generate", ["categoryId"], None)
    assert worker.cli.requests[3] == ("generate", ["Fix contrast"], draft())
    assert worker.queue.show()["counts"] == {"completed": 1}


def test_exhausted_and_manual_retry(worker):
    add(worker)
    worker.cli.generations.extend([CodexError("codex_failed")] * 3)
    process(worker)
    for _ in range(2):
        worker.queue.update(1, due=0)
        drain(worker)
    assert worker.queue.get(1)["status"] == "failed"
    assert worker.queue.retry(1)
    drain(worker)
    assert worker.queue.get(1)["status"] == "completed"
    assert not worker.queue.retry(1)


def test_blocking_image_requires_review(worker):
    add(worker)
    worker.cli.generations.append({**draft(), "imageIssues": ["CTA"]})
    process(worker)
    assert worker.queue.get(1)["status"] == "needs_review"
    assert len(list((worker.root / "assets/template-failed").glob("*.png"))) == 1
    assert not list((worker.root / TEMPLATES).iterdir())


def test_reopen_after_write_before_ack(worker, monkeypatch):
    original_finish = worker._finish

    def crash(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "_finish", crash)
    add(worker)
    with pytest.raises(KeyboardInterrupt):
        process(worker)
    before = (worker.root / MASTER).read_bytes()
    assert worker.queue.get(1)["stage"] == "write"
    worker.queue.db.close()
    worker.queue = Queue(worker.queue.directory)
    monkeypatch.setattr(worker, "_finish", original_finish)
    drain(worker)
    assert len(worker.cli.requests) == 2
    assert (worker.root / MASTER).read_bytes() == before
    assert worker.queue.show()["counts"] == {"completed": 1}


def test_worker_exclusive(worker):
    with worker.queue.worker(), pytest.raises(Busy):
        run(worker, True, 1)
