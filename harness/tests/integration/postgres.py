"""Opt-in smoke test. From harness/: uv run --locked python -m pytest -q tests/integration/postgres.py"""

import subprocess
from pathlib import Path

from PIL import Image

from template_harness.publish import publish

from ..fixtures import draft
from ..test_publish import ROOT, create_repo


def test_generated_catalog_migrates_on_postgres(tmp_path: Path):
    repo, work = tmp_path / "repo", tmp_path / "work"
    create_repo(repo, current=True)
    work.mkdir()
    image = work / "shoes.webp"
    with Image.new("RGB", (384, 512), "navy") as reference:
        reference.save(image)
    sample = draft()
    sample["name"] = "Стиль 'Индиго'"
    plan = publish(repo, work, sample, image)
    subprocess.run(
        [
            "./gradlew",
            "--offline",
            "--project-cache-dir",
            str(tmp_path / "gradle-cache"),
            "--init-script",
            str(Path(__file__).with_name("smoke.gradle")),
            f"-PharnessFixture={tmp_path}",
            f"-PharnessTemplateId={plan['template_id']}",
            f"-PharnessStorageKey={plan['storage_key']}",
            "harnessSmoke",
        ],
        cwd=ROOT,
        check=True,
        timeout=240,
    )
