import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from template_harness.catalog import CHANGES, MASTER, TEMPLATES, catalog
from template_harness.publish import PublishConflict, publish

ROOT = Path(__file__).resolve().parents[2]


def create_repo(root: Path, *, current: bool = False) -> None:
    """Disposable checkout with a real baseline for git cat-file and the repository checker."""
    root.mkdir(parents=True, exist_ok=True)
    (root / TEMPLATES).mkdir(parents=True, exist_ok=True)
    for path in [
        *sorted((ROOT / CHANGES).glob("[0-9][0-9][0-9]-*.yaml")),
        *sorted((ROOT / CHANGES).glob("[0-9][0-9][0-9]-*.sql")),
        ROOT / MASTER,
        ROOT / "scripts/seed-card-variants.py",
        ROOT / ".agent/rules/check-liquibase-migrations.sh",
    ]:
        dest = root / path.relative_to(ROOT)
        if not current and dest.parent == root / CHANGES and int(path.name[:3]) > 88:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    if not current:
        # Keep exact ID and sort-order assertions independent of templates added after 088.
        master = root / MASTER
        prefix, end, _ = master.read_text().partition("088-template-categories.yaml")
        assert end
        master.write_text(prefix + end + "\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "src"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Harness",
            "-c",
            "user.email=harness@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "Fixture",
        ],
        cwd=root,
        check=True,
    )


@pytest.fixture
def publication(tmp_path):
    from .fixtures import draft

    root, work = tmp_path / "repo", tmp_path / "work"
    create_repo(root)
    work.mkdir()
    image = work / "image.webp"
    Image.new("RGB", (318, 400), "#c2d1f8").save(image, "WEBP")
    return root, work, draft(), image


def test_publish_and_replay_preserve_ids_order_and_files(publication):
    root, work, draft, image = publication
    draft["name"] = "Постер 'Тест'"
    before = (root / MASTER).read_bytes()
    first = catalog(root).last_number + 1
    plan = publish(*publication)
    assert plan == publish(*publication)
    assert plan["sort_order"] == 10
    assert plan["category_id"] == "cat_shoes"
    assert plan["template_id"] == "tpl_coffee_grid"
    template, variants = [root / p for p in plan["migrations"]]
    assert template.name.startswith(f"{first:03}-")
    assert variants.name.startswith(f"{first + 1:03}-")
    assert (root / MASTER).read_bytes().startswith(before)
    footer = (root / MASTER).read_bytes()[len(before) :].decode()
    for change in (template, variants):
        assert footer.count(change.name) == 1
    sql = template.read_text()
    assert f"'image/webp', {image.stat().st_size}, 318, 400," in sql
    assert "'Постер ''Тест''', 'cat_shoes', 10, true, false," in sql
    assert "ON CONFLICT" not in sql
    assert plan["storage_key"] in sql
    webp, recipe, scenarios, tags, readme = [root / relative for relative in plan["files"]]
    assert webp.read_bytes() == image.read_bytes()
    assert webp == root / "assets" / plan["storage_key"]
    assert json.loads(recipe.read_text()) == draft["recipe"]
    assert json.loads(tags.read_text()) == {"schemaVersion": 1, "tags": draft["tags"]}
    series = json.loads(scenarios.read_text())
    assert series["referenceFile"] == webp.name
    assert series["templateId"] == plan["template_id"]
    for i, variant in enumerate(series["variants"], 1):
        assert variant["position"] == i
        assert variant["id"] == f"tpl_coffee_grid_v{i:02}"
        assert variant["id"] in variants.read_text()
        assert variant["title"] in readme.read_text()
    assert "Обувь" in readme.read_text()
    second_work = work / "next"
    second_work.mkdir()
    second = publish(root, second_work, draft, image)
    assert second["sort_order"] == 20
    assert second["template_id"] != plan["template_id"]
    assert len(second["asset_id"]) <= 40
    assert Path(second["migrations"][0]).name.startswith(f"{first + 2:03}-")


def test_catalog_accounts_for_local_directories_and_sql(publication):
    root, _, draft, _ = publication
    (root / TEMPLATES / "tpl_coffee_grid").mkdir()
    (root / CHANGES / "350-temporary.yaml").write_text(
        "UPDATE templates SET category_id = 'cat_shoes', sort_order = 140 WHERE id = 'tpl_shoe';"
    )
    plan = catalog(root).allocate(draft)
    assert plan["template_id"] == "tpl_coffee_grid_2"
    assert plan["sort_order"] == 150
    assert Path(plan["migrations"][0]).name.startswith("351-")
    assert catalog(root).next_order("cat_fashion") >= 100
    assert catalog(root).next_order("cat_universal") >= 50


def test_invalid_seed_never_reaches_checkout(publication):
    root, _, draft, _ = publication
    draft["variants"].pop()
    master = (root / MASTER).read_bytes()
    with pytest.raises(PublishConflict, match="invalid_draft"):
        publish(*publication)
    assert (root / MASTER).read_bytes() == master
    assert not list((root / TEMPLATES).iterdir())


def test_checker_failure_rolls_back_only_harness_changes(publication):
    root, _, _, _ = publication
    foreign = root / CHANGES / "345-other-job.yaml"
    foreign.write_text("pending user edit")
    master = (root / MASTER).read_bytes()
    changes = set((root / CHANGES).iterdir())
    with pytest.raises(PublishConflict, match="migration_check_failed"):
        publish(*publication)
    assert (root / MASTER).read_bytes() == master
    assert set((root / CHANGES).iterdir()) == changes
    assert not list((root / TEMPLATES).iterdir())
    assert foreign.read_text() == "pending user edit"


def interrupt_after_install(publication, monkeypatch, filename):
    from template_harness import publish as module

    install = module._install

    def interrupted(path, *args, **kwargs):
        install(path, *args, **kwargs)
        if path.name == filename:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(module, "_install", interrupted)
        with pytest.raises(KeyboardInterrupt):
            publish(*publication)


@pytest.mark.parametrize("filename", ["card-variants.json", MASTER.name])
def test_resume_unacknowledged_write(publication, monkeypatch, filename):
    root, work, _, _ = publication
    interrupt_after_install(publication, monkeypatch, filename)
    record = json.loads((work / "publication.json").read_text())
    assert publish(*publication) == record["plan"]
    assert len(list((root / TEMPLATES).iterdir())) == 1
    assert (root / MASTER).read_text().count("coffee-grid-") == 2


def test_recovery_preserves_external_content(publication, monkeypatch):
    root, _, _, _ = publication
    before = (root / MASTER).read_bytes()
    interrupt_after_install(publication, monkeypatch, "card-variants.json")
    recipe = root / TEMPLATES / "tpl_coffee_grid/recipe.json"
    recipe.write_text("new content")
    with pytest.raises(PublishConflict, match="edited_output"):
        publish(*publication)
    assert recipe.read_text() == "new content"
    assert (root / MASTER).read_bytes() == before


def test_recovery_does_not_follow_migration_symlink(publication, monkeypatch):
    root, work, _, _ = publication
    before = (root / MASTER).read_bytes()
    interrupt_after_install(publication, monkeypatch, "card-variants.json")
    change = json.loads((work / "publication.json").read_text())["plan"]["migrations"][0]
    (root / change).symlink_to(root / MASTER)
    with pytest.raises(PublishConflict, match="unsafe_path"):
        publish(*publication)
    assert (root / MASTER).read_bytes() == before


@pytest.mark.parametrize("value", ["\nтест", "${changeSet}", "тест\u2028строка"])
def test_liquibase_interpolation_or_linebreaks_are_never_written(publication, value):
    root, _, draft, _ = publication
    draft["variants"][1]["title"] = value
    with pytest.raises(PublishConflict, match="invalid_draft"):
        publish(*publication)
    assert not list((root / TEMPLATES).iterdir())


def test_branch_switch_during_preparation_replans(publication, monkeypatch):
    from template_harness import publish as module

    root, _, _, _ = publication
    stage = module._stage
    attempts = []

    def switch(*args):
        stage(*args)
        attempts.append(args[2])
        if len(attempts) == 1:
            subprocess.run(["git", "switch", "-qc", "test-replan"], cwd=root, check=True)
            (root / TEMPLATES / attempts[0]["template_id"]).mkdir()

    monkeypatch.setattr(module, "_stage", switch)
    plan = publish(*publication)
    assert len(attempts) == 2
    assert plan["template_id"] != attempts[0]["template_id"]
    assert (root / TEMPLATES / attempts[0]["template_id"]).is_dir()


def test_interrupted_rollback_finishes_without_a_second_publication(publication, monkeypatch):
    from template_harness import publish as module

    root, _, _, _ = publication
    master = (root / MASTER).read_bytes()
    before = set((root / CHANGES).iterdir())
    (root / ".agent/rules/check-liquibase-migrations.sh").write_text("exit 1\n")
    install = module._install

    def interrupted(path, *args, **kwargs):
        install(path, *args, **kwargs)
        if path.name == MASTER.name and path.read_bytes() == master:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(module, "_install", interrupted)
        with pytest.raises(KeyboardInterrupt):
            publish(*publication)
    with pytest.raises(PublishConflict, match="migration_check_failed"):
        publish(*publication)
    assert (root / MASTER).read_bytes() == master
    assert set((root / CHANGES).iterdir()) == before
    assert not list((root / TEMPLATES).iterdir())
