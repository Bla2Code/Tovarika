"""Stage, validate and publish one immutable template, resuming interrupted writes."""

import fcntl
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image
from pydantic import ValidationError

from .catalog import (
    CHANGELOG,
    MASTER,
    TEMPLATES,
    PublishConflict,
    catalog,
    local_path,
    published,
)
from .schemas import CATEGORIES, Draft


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _markdown(text: str) -> str:
    # Untrusted titles are plain text even inside Markdown headings and tables.
    return re.sub(r"([\\`*_{}\[\]()|!])", r"\\\1", html.escape(text, quote=False))


def _readme(plan: dict, draft: dict, width: int, height: int, size: int) -> str:
    image, recipe, scenarios, tags, _ = map(Path, plan["files"])
    category = plan["category_id"]
    first, second = plan["migrations"]
    rows = []
    for n, variant in enumerate(draft["variants"], 1):
        framing = variant["generationRecipe"]["framingMode"]
        mode = "Деталь, иначе весь товар" if framing == "detail" else "Товар целиком"
        rows.append(f"| {n} | {_markdown(variant['title'])} | {mode} |")
    return f"""# {_markdown(draft["name"])}

![Превью шаблона]({image.name})

| Параметр | Значение |
|---|---|
| Template ID | `{plan["template_id"]}` |
| Категория | {CATEGORIES[category]} (`{category}`) |
| Порядок | {plan["sort_order"]} |
| Asset ID | `{plan["asset_id"]}` |
| Файл | `{image}` |
| Ключ объекта | `{plan["storage_key"]}` |
| Формат и размер | `image/webp`, {width}×{height}, {size} байт |
| Оформление | [Recipe]({recipe.name}), [теги]({tags.name}) |
| Миграции | [Шаблон {Path(first).name[:3]}](../../../{first}), [сценарии {Path(second).name[:3]}](../../../{second}) |

## [Сценарии серии]({scenarios.name})

| № | Название | Кадрирование |
|---|---|---|
{chr(10).join(rows)}

При генерации использовать только подтверждённые сведения о товаре пользователя.
Штатный backend-деплой синхронизирует WebP с MinIO перед запуском Liquibase.
"""


def _migration(plan: dict, draft: dict, width: int, height: int, size: int) -> str:
    name = draft["name"].replace("'", "''")
    recipe = json.dumps(draft["recipe"], ensure_ascii=False, separators=(",", ":")).replace(
        "'", "''"
    )
    return f"""databaseChangeLog:
  - changeSet:
      id: {Path(plan["migrations"][0]).stem}
      author: codex
      runInTransaction: true
      changes:
        - sql:
            splitStatements: false
            sql: |
              SET LOCAL standard_conforming_strings = on;
              INSERT INTO assets (
                  id, purpose, media_type, size_bytes, width, height,
                  storage_key, url, expires_at, created_at
              ) VALUES (
                  '{plan["asset_id"]}', 'template_reference', 'image/webp', {size}, {width}, {height},
                  '{plan["storage_key"]}', '', NULL, CURRENT_TIMESTAMP
              );
              INSERT INTO templates (
                  id, name, category_id, sort_order, available, hidden,
                  reference_asset_id, recipe_json, created_at, updated_at
              ) VALUES (
                  '{plan["template_id"]}', '{name}', '{plan["category_id"]}', {plan["sort_order"]}, true, false,
                  '{plan["asset_id"]}', '{recipe}'::jsonb, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
              );
"""


def _check(root: Path, code: str, *args: str, **kwargs) -> None:
    result = subprocess.run(
        args,
        check=False,
        cwd=root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
        **kwargs,
    )
    if result.returncode:
        raise PublishConflict(code)


def _stage(root: Path, stage: Path, plan: dict, draft: dict, webp: Path) -> None:
    image, recipe, scenarios, tags, readme = [stage / p for p in plan["files"]]
    first, second = [stage / p for p in plan["migrations"]]
    image.parent.mkdir(parents=True)
    first.parent.mkdir(parents=True)
    shutil.copyfile(webp, image)
    with Image.open(image, formats=["WEBP"]) as reference:
        reference.load()
        dimensions = (*reference.size, image.stat().st_size)
    recipe.write_text(_json(draft["recipe"]), encoding="utf-8")
    tags.write_text(_json({"schemaVersion": 1, "tags": draft["tags"]}), encoding="utf-8")
    template = plan["template_id"]
    scenarios.write_text(
        _json(
            {
                "schemaVersion": 1,
                "kind": "template-card-variants",
                "templateId": template,
                "referenceFile": image.name,
                "sharedStyle": draft["sharedStyle"],
                "variants": [
                    {**variant, "position": ix, "id": f"{template}_v{ix:02}"}
                    for ix, variant in enumerate(draft["variants"], 1)
                ],
            }
        ),
        encoding="utf-8",
    )
    readme.write_text(_readme(plan, draft, *dimensions), encoding="utf-8")
    first.write_text(_migration(plan, draft, *dimensions), encoding="utf-8")

    # The seed script resolves the repository layout relative to its own file.
    script = Path("scripts/seed-card-variants.py")
    (stage / script.parent).mkdir()
    shutil.copyfile(local_path(root, script), stage / script)
    env = dict(os.environ, GIT_DIR=str(root / ".git"), GIT_WORK_TREE=str(root))
    for args in (["--check"], ["--output", str(second)]):
        _check(
            stage,
            "invalid_variants",
            sys.executable,
            str(stage / script),
            "--source",
            str(scenarios),
            *args,
            env=env,
        )

    before = local_path(root, MASTER).read_bytes()
    (stage / "original-master").write_bytes(before)
    includes = "".join(
        f"  - include:\n      file: {p.relative_to('src/main/resources')}\n"
        for p in (Path(rel) for rel in plan["migrations"])
    )
    (stage / MASTER).write_bytes(
        before + (b"" if before.endswith(b"\n") else b"\n") + includes.encode()
    )


@contextmanager
def _locked(root: Path):
    # Directory lock also serializes writers using different state volumes.
    fd = os.open(local_path(root, CHANGELOG), os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _install(path: Path, data: bytes, *, replace: bool = False, before: str | None = None) -> None:
    # The state volume and the checkout can be on different filesystems.
    with NamedTemporaryFile(dir=path.parent, prefix=".harness-", delete_on_close=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(
            tmp.fileno(), (path.stat().st_mode & 0o777) if replace and path.exists() else 0o644
        )
        os.fsync(tmp.fileno())
        if replace:
            if before and (path.is_symlink() or _digest(path.read_bytes()) != before):
                raise PublishConflict("catalog_changed")
            os.replace(tmp.name, path)
        else:
            os.link(tmp.name, path)


def _save(path: Path, journal: dict) -> None:
    _install(path, _json(journal).encode(), replace=True)


def _prepare(root: Path, stage: Path, draft: dict, webp: Path) -> dict:
    current = catalog(root)
    plan = current.allocate(draft)
    paths = plan["files"] + plan["migrations"]
    for rel in paths:
        if local_path(root, rel).exists() or published(root, rel):
            raise PublishConflict("existing_path")
    if stage.exists():
        shutil.rmtree(stage)
    _stage(root, stage, plan, draft, webp)
    return {
        "plan": plan,
        "revision": current.revision,
        "catalog": current.fingerprint,
        "master_before": _digest((stage / "original-master").read_bytes()),
        "checksums": {rel: _digest((stage / rel).read_bytes()) for rel in [*paths, str(MASTER)]},
        "written": [],
        "complete": False,
    }


def _unchanged(root: Path, journal: dict) -> bool:
    plan = journal["plan"]
    ignored = (*plan["migrations"], str(TEMPLATES / plan["template_id"]))
    current = catalog(root, ignored)
    master = (
        journal["checksums"][str(MASTER)]
        if str(MASTER) in journal["written"]
        else journal["master_before"]
    )
    return (
        current.revision == journal["revision"]
        and current.fingerprint == journal["catalog"]
        and _digest(local_path(root, MASTER).read_bytes()) == master
    )


def _verify_written(root: Path, journal: dict) -> None:
    for rel in journal["written"]:
        dest = local_path(root, rel)
        if not dest.is_file() or _digest(dest.read_bytes()) != journal["checksums"][rel]:
            raise PublishConflict("edited_output")


def _rollback(root: Path, stage: Path, path: Path, journal: dict) -> None:
    # Do not remove any part of a set someone has edited or committed.
    if journal.get("rollback"):
        # A previous rollback might have restored master or removed some files.
        journal["written"] = [
            rel
            for rel in journal["written"]
            if local_path(root, rel).exists()
            and not (
                rel == str(MASTER)
                and _digest((root / MASTER).read_bytes()) == journal["master_before"]
            )
        ]
    if not _unchanged(root, journal):
        raise PublishConflict("catalog_changed")
    _verify_written(root, journal)
    before = (stage / "original-master").read_bytes()
    if _digest(before) != journal["master_before"]:
        raise PublishConflict("damaged_stage")
    journal["rollback"] = True
    _save(path, journal)
    for rel in reversed(journal["written"]):
        dest = local_path(root, rel)
        if rel == str(MASTER):
            _install(dest, before, replace=True, before=journal["checksums"][rel])
        elif not published(root, rel):
            dest.unlink()
    folder = local_path(root, TEMPLATES / journal["plan"]["template_id"])
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
    path.unlink()


def publish(root: Path, work: Path, draft: dict, webp: Path) -> dict:
    """Commit a validated draft to disk, never to Git or a running database."""
    root, work = root.resolve(), work.resolve()
    stage, path = work / "publication", work / "publication.json"
    # Treat persisted drafts as untrusted too. In particular, reject control
    # characters and Liquibase placeholders before building SQL literals.
    try:
        draft = Draft.model_validate({"imageIssues": [], **draft}).model_dump()
    except ValidationError:
        raise PublishConflict("invalid_draft") from None
    if draft["imageIssues"]:
        raise PublishConflict("image_issues")
    with _locked(root):
        if path.exists():
            journal = json.loads(path.read_text(encoding="utf-8"))
            if journal["complete"]:
                return journal["plan"]
            if journal.get("rollback"):
                _rollback(root, stage, path, journal)
                raise PublishConflict("migration_check_failed")
        else:
            for _ in range(3):
                journal = _prepare(root, stage, draft, webp)
                if _unchanged(root, journal):
                    break
            else:
                raise PublishConflict("catalog_changed")
            _save(path, journal)

        plan = journal["plan"]
        folder = local_path(root, TEMPLATES / plan["template_id"])
        folder.mkdir(exist_ok=True)
        for rel, digest in journal["checksums"].items():
            dest = local_path(root, rel)
            if dest.is_file() and _digest(dest.read_bytes()) == digest:
                # The process could have stopped between installing a file and
                # persisting its checkpoint. Reconcile before touching master.
                if rel not in journal["written"]:
                    journal["written"].append(rel)
                    _save(path, journal)
                continue
            if rel in journal["written"]:
                raise PublishConflict("edited_output")
            is_master = rel == str(MASTER)
            if is_master:
                _verify_written(root, journal)
            if not is_master and (dest.exists() or published(root, rel)):
                raise PublishConflict("existing_path")
            data = (stage / rel).read_bytes()
            if _digest(data) != digest:
                raise PublishConflict("damaged_stage")
            if not _unchanged(root, journal):
                raise PublishConflict("catalog_changed")
            try:
                _install(
                    dest,
                    data,
                    replace=is_master,
                    before=journal["master_before"] if is_master else None,
                )
            except FileExistsError as error:
                raise PublishConflict("existing_path") from error
            journal["written"].append(rel)
            _save(path, journal)

        try:
            script = local_path(root, ".agent/rules/check-liquibase-migrations.sh")
            _check(root, "migration_check_failed", "bash", str(script))
        except (PublishConflict, OSError, subprocess.TimeoutExpired):
            _rollback(root, stage, path, journal)
            raise PublishConflict("migration_check_failed") from None
        _verify_written(root, journal)
        journal["complete"] = True
        _save(path, journal)
        return plan
